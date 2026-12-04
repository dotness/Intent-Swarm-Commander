#!/usr/bin/env python3
"""Offline cryptographic verifier CLI for signed ISC Mission Audit Bundles."""

from __future__ import annotations

import argparse
from pathlib import Path
import sys

_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from src.uservice.analytics.operations.bundle_verifier import (  # noqa: E402
    DEFAULT_MAX_BUNDLE_BYTES,
    verify_audit_bundle,
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Verify an exported ISC Mission Audit Bundle ZIP offline using an out-of-band Ed25519 public key."
    )
    parser.add_argument(
        "--bundle",
        required=True,
        type=Path,
        help="Path to the signed mission audit bundle .zip archive.",
    )
    parser.add_argument(
        "--public-key",
        required=True,
        type=Path,
        help="Path to the out-of-band trusted Ed25519 public key PEM file.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Emit machine-readable BundleVerificationResult JSON.",
    )
    parser.add_argument(
        "--max-bytes",
        type=int,
        default=DEFAULT_MAX_BUNDLE_BYTES,
        help=f"Maximum uncompressed byte ceiling (default: {DEFAULT_MAX_BUNDLE_BYTES}).",
    )
    args = parser.parse_args(argv)
    if args.max_bytes <= 0:
        print("Error: --max-bytes must be a positive integer", file=sys.stderr)
        return 2

    try:
        result = verify_audit_bundle(
            bundle_path=args.bundle,
            public_key_path=args.public_key,
            max_bytes=args.max_bytes,
        )
    except (FileNotFoundError, OSError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2

    if args.json:
        print(result.model_dump_json(indent=2))
    else:
        status = "VALID" if result.valid else "INVALID"
        print(
            f"{status}: bundle_id={result.bundle_id} signature_valid={result.signature_valid} "
            f"verified_artifacts={result.verified_artifact_count}"
        )
        for err in result.errors:
            loc = err.path or "<archive>"
            print(f"  - [{err.code}] {loc}: {err.detail}")

    return 0 if result.valid else 1


if __name__ == "__main__":
    raise SystemExit(main())
