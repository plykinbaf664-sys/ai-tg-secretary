import base64
from dataclasses import replace
from datetime import timedelta
import json

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
import pytest

from tg_secretary.runtime import Runtime, StorageUnavailable
from tg_secretary.storage_proof import StorageProof, canonical, marker_identity

from conftest import NOW


def test_signed_storage_proof_must_match_mount_cluster_directory_and_age(tmp_path):
    mount = tmp_path / "anchor"
    mount.write_bytes(b"z" * 32)
    marker, device = marker_identity(mount)
    signed = tmp_path / "proof.json"
    authority = Ed25519PrivateKey.generate()
    public = authority.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    proof = StorageProof(signed, base64.b64encode(public).decode(), mount, "/encrypted/data", "123")
    assert not proof.valid(NOW)
    payload = {"version": 1, "verified_at": int(NOW.timestamp()), "data_directory": "/encrypted/data",
               "database_cluster": "123", "marker_sha256": marker, "mount_device": device,
               "disk_key_separated": True, "backup_key_separated": True, "without_disk_key_rejected": True,
               "without_backup_key_rejected": True, "disk_evidence": "DISK-CHECK", "backup_evidence": "BACKUP-CHECK"}

    def write(signature):
        signed.write_text(json.dumps({"payload": payload, "signature": base64.b64encode(signature).decode()}),
                          encoding="utf-8")

    signature = authority.sign(canonical(payload))
    write(signature)
    assert proof.valid(NOW)
    assert not replace(proof, cluster="456").valid(NOW)
    assert not replace(proof, directory="/plain").valid(NOW)
    assert proof.valid(NOW + timedelta(days=365))
    assert not proof.valid(NOW - timedelta(seconds=1))
    payload["expires_at"] = int((NOW + timedelta(hours=1)).timestamp())
    write(authority.sign(canonical(payload)))
    assert proof.valid(NOW)
    assert not proof.valid(NOW + timedelta(hours=1))
    del payload["expires_at"]
    payload["mount_device"] = "wrong-device"
    write(authority.sign(canonical(payload)))
    assert not proof.valid(NOW)
    payload["mount_device"] = device
    payload["without_backup_key_rejected"] = False
    write(authority.sign(canonical(payload)))
    assert not proof.valid(NOW)
    payload["without_backup_key_rejected"] = True
    payload["disk_evidence"] = "tampered"
    write(signature)
    assert not proof.valid(NOW)
    payload["disk_evidence"] = "DISK-CHECK"
    write(signature)
    mount.write_bytes(b"x" * 32)
    assert not proof.valid(NOW)


async def test_network_retries_verification_without_restart(store, tmp_path):
    import asyncio

    from tg_secretary.telegram import PollingConflict

    store.settings.enable_network = True
    cluster = store.storage_cluster_identity()
    assert cluster.isdigit()
    marker = tmp_path / "marker"
    marker.write_bytes(b"E" * 32)
    marker_hash, device = marker_identity(marker)
    proof_path = tmp_path / "proof.json"
    authority = Ed25519PrivateKey.generate()
    signing_key = base64.b64encode(authority.public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw)).decode()
    payload = {"version": 1, "verified_at": int(NOW.timestamp()), "data_directory": "/encrypted/data",
               "database_cluster": cluster, "marker_sha256": marker_hash, "mount_device": device,
               "disk_key_separated": True, "backup_key_separated": True, "without_disk_key_rejected": True,
               "without_backup_key_rejected": True, "disk_evidence": "DISK-CHECK", "backup_evidence": "BACKUP-CHECK"}

    def sign():
        proof_path.write_text(json.dumps({"payload": payload, "signature":
            base64.b64encode(authority.sign(canonical(payload))).decode()}), encoding="utf-8")

    class FakeTelegram:
        def __init__(self):
            self.polls = asyncio.Queue()

        async def verify_polling(self):
            pass

        async def updates(self, offset):
            await self.polls.put(offset)
            proof_path.unlink()
            return []

    transport = FakeTelegram()
    runtime = Runtime(store, transport, clock=lambda: NOW, storage_proof=StorageProof(
        proof_path, signing_key, marker, "/encrypted/data", "",
    ))
    with pytest.raises(StorageUnavailable):
        await runtime.poll_once()
    with store.instance() as instance:
        polling = asyncio.create_task(runtime.poll(instance))
        try:
            await asyncio.sleep(0.05)
            assert runtime.state.polling == "storage_proof_unverified" and transport.polls.empty()
            sign()
            await asyncio.wait_for(transport.polls.get(), 4)
            await asyncio.sleep(0.1)
            assert not runtime.storage_ready() and not polling.done()
            sign()
            await asyncio.wait_for(transport.polls.get(), 4)
        finally:
            polling.cancel()
            await asyncio.gather(polling, return_exceptions=True)
