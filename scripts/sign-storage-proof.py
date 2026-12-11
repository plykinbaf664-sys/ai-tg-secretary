"""Sign an operator attestation for an already verified encrypted deployment."""
import argparse
import base64
from datetime import datetime
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

from cryptography.hazmat.primitives.serialization import load_pem_private_key

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tg_secretary.storage_proof import canonical, marker_identity
from tg_secretary.telegram import utc_now


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--pgdata", type=Path, required=True)
    parser.add_argument("--signing-key", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--disk-evidence", required=True)
    parser.add_argument("--backup-evidence", required=True)
    parser.add_argument("--keys-and-failure-verified", action="store_true", required=True)
    parser.add_argument("--expires-at", help="Optional ISO 8601 date and time with timezone")
    args = parser.parse_args()
    data = args.pgdata.resolve(strict=True)
    if not args.disk_evidence.strip() or not args.backup_evidence.strip():
        raise SystemExit("Individual disk and backup verifications are required.")
    if args.signing_key.resolve(strict=True).is_relative_to(data) or args.output.resolve().is_relative_to(data):
        raise SystemExit("The signing key and published proof must remain outside PGDATA.")
    subprocess.run(["bash", str(Path(__file__).with_name("check-encrypted-storage.sh")), str(data)], check=True)
    proc = subprocess.run(["pg_controldata", str(data)], env={**os.environ, "LC_ALL": "C"},
                          capture_output=True, text=True, check=True)
    cluster = re.search(r"^Database system identifier:\s*(\d+)\s*$", proc.stdout, re.MULTILINE)
    if not cluster:
        raise SystemExit("PostgreSQL cluster identifier is unavailable.")
    anchor = data / ".v1-storage"
    anchor.mkdir(exist_ok=True, mode=0o755)
    if anchor.is_symlink() or anchor.stat().st_dev != data.stat().st_dev:
        raise SystemExit("Storage anchor must be on the verified data volume.")
    marker = anchor / "marker"
    if not marker.exists():
        with marker.open("xb") as stream:
            stream.write(os.urandom(32))
            stream.flush()
            os.fsync(stream.fileno())
        marker.chmod(0o444)
    if marker.is_symlink() or marker.stat().st_dev != data.stat().st_dev:
        raise SystemExit("Storage marker must be on the verified data volume.")
    digest, device = marker_identity(marker)
    payload = {
        "version": 1, "verified_at": int(utc_now().timestamp()), "data_directory": str(data),
        "database_cluster": cluster[1], "marker_sha256": digest, "mount_device": device,
        "disk_key_separated": True, "backup_key_separated": True, "without_disk_key_rejected": True,
        "without_backup_key_rejected": True, "disk_evidence": args.disk_evidence,
        "backup_evidence": args.backup_evidence,
    }
    if args.expires_at:
        expires = datetime.fromisoformat(args.expires_at.replace("Z", "+00:00"))
        if expires.tzinfo is None or int(expires.timestamp()) <= payload["verified_at"]:
            raise SystemExit("Expiration must be a date and time in the future with timezone.")
        payload["expires_at"] = int(expires.timestamp())
    key = load_pem_private_key(args.signing_key.read_bytes(), password=None)
    signature = base64.b64encode(key.sign(canonical(payload))).decode("ascii")
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=args.output.parent, delete=False) as stream:
        staged = Path(stream.name)
        json.dump({"payload": payload, "signature": signature}, stream)
    staged.chmod(0o644)
    os.replace(staged, args.output)


if __name__ == "__main__":
    main()
