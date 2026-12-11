import base64
from dataclasses import dataclass
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey


def canonical(payload):
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")


def marker_identity(path: Path):
    with path.open("rb") as marker:
        value = marker.read(128)
        attributes = os.fstat(marker.fileno())
    if len(value) != 32:
        raise ValueError("storage_marker_invalid")
    device = f"{os.major(attributes.st_dev)}:{os.minor(attributes.st_dev)}" if hasattr(os, "major") else str(attributes.st_dev)
    return sha256(value).hexdigest(), device


@dataclass(frozen=True)
class StorageProof:
    file: Path | None
    key: str
    marker: Path | None
    directory: str
    cluster: str

    def valid(self, now: datetime) -> bool:
        if not (self.file and self.marker and self.key and self.directory and self.cluster):
            return False
        try:
            with self.file.open("rb") as stream:
                record = json.loads(stream.read(8192))
            if not isinstance(record, dict) or set(record) != {"payload", "signature"}:
                return False
            payload = record["payload"]
            public = Ed25519PublicKey.from_public_bytes(base64.b64decode(self.key, validate=True))
            public.verify(base64.b64decode(record["signature"], validate=True), canonical(payload))
            if type(payload["verified_at"]) is not int:
                return False
            observed = datetime.fromtimestamp(payload["verified_at"], timezone.utc)
            expires = payload.get("expires_at")
            if expires is not None and (
                type(expires) is not int or datetime.fromtimestamp(expires, timezone.utc) <= now
            ):
                return False
            marker, device = marker_identity(self.marker)
            return (
                payload["version"] == 1
                and payload["data_directory"] == self.directory
                and payload["database_cluster"] == self.cluster
                and payload["marker_sha256"] == marker
                and payload["mount_device"] == device
                and observed <= now
                and payload["disk_key_separated"] is True
                and payload["backup_key_separated"] is True
                and payload["without_disk_key_rejected"] is True
                and payload["without_backup_key_rejected"] is True
                and isinstance(payload["disk_evidence"], str) and bool(payload["disk_evidence"].strip())
                and isinstance(payload["backup_evidence"], str) and bool(payload["backup_evidence"].strip())
            )
        except (OSError, ValueError, TypeError, KeyError, InvalidSignature, OverflowError):
            return False
