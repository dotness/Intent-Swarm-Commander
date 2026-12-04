#!/usr/bin/env python3
"""Generate an Ed25519 keypair in PEM format for Mission Audit Bundle signing."""

from __future__ import annotations

import argparse
import hashlib
import os
import re
import sys
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

_KEY_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")


def compute_public_key_fingerprint(public_pem: bytes) -> str:
    """Return the SHA-256 hex fingerprint of the DER-encoded SPKI public key."""
    public_key = serialization.load_pem_public_key(public_pem)
    der_bytes = public_key.public_bytes(
        encoding=serialization.Encoding.DER,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    return hashlib.sha256(der_bytes).hexdigest()


def generate_ed25519_keypair(
    out_dir: Path,
    key_id: str = "aar-ed25519-v1",
    *,
    force: bool = False,
) -> dict[str, str]:
    """Generate and persist Ed25519 private/public PEM files with safe permissions."""
    if not _KEY_ID_RE.match(key_id):
        raise ValueError(
            "Invalid key_id: must match ^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$"
        )

    resolved_dir = out_dir.resolve()
    resolved_dir.mkdir(parents=True, exist_ok=True)

    private_path = (resolved_dir / f"{key_id}.private.pem").resolve()
    public_path = (resolved_dir / f"{key_id}.public.pem").resolve()

    if not private_path.is_relative_to(resolved_dir):
        raise ValueError("Resolved private key path escapes output directory")
    if not public_path.is_relative_to(resolved_dir):
        raise ValueError("Resolved public key path escapes output directory")

    if not force and (private_path.exists() or public_path.exists()):
        raise FileExistsError(
            f"Key files already exist in {resolved_dir} for key_id={key_id!r}; pass --force to overwrite"
        )

    private_key = Ed25519PrivateKey.generate()
    private_pem = private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    public_pem = private_key.public_key().public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    )

    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(private_path, flags, 0o600)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "wb") as f_priv:
            f_priv.write(private_pem)
    except Exception:
        try:
            os.close(fd)
        except OSError:
            pass
        raise

    pub_fd = os.open(public_path, flags, 0o644)
    try:
        os.fchmod(pub_fd, 0o644)
        with os.fdopen(pub_fd, "wb") as f_pub:
            f_pub.write(public_pem)
    except Exception:
        try:
            os.close(pub_fd)
        except OSError:
            pass
        raise

    fingerprint = compute_public_key_fingerprint(public_pem)
    return {
        "key_id": key_id,
        "private_key_path": str(private_path),
        "public_key_path": str(public_path),
        "fingerprint_sha256": fingerprint,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Generate an Ed25519 signing keypair for AAR Mission Audit Bundles."
    )
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=Path("config/keys"),
        help="Directory where PEM files will be written (default: config/keys).",
    )
    parser.add_argument(
        "--key-id",
        default="aar-ed25519-v1",
        help="Logical key identifier used in bundle manifests (default: aar-ed25519-v1).",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Overwrite existing key files for the same key-id.",
    )
    args = parser.parse_args(argv)

    try:
        info = generate_ed25519_keypair(args.out_dir, args.key_id, force=args.force)
    except (ValueError, FileExistsError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    print(f"key_id={info['key_id']}")
    print(f"private_key_path={info['private_key_path']}")
    print(f"public_key_path={info['public_key_path']}")
    print(f"fingerprint_sha256={info['fingerprint_sha256']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
