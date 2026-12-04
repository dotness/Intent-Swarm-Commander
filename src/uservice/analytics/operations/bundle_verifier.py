"""Zero-network offline cryptographic verifier for Signed Mission Audit Bundles."""

from __future__ import annotations

import base64
import hashlib
import json
from pathlib import Path
import posixpath
import stat
import zipfile
import zlib

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from pydantic import ValidationError

from src.uservice.analytics.models.contract.aar import (
    BundleManifest,
    BundleVerificationError,
    BundleVerificationResult,
)

DEFAULT_MAX_BUNDLE_BYTES = 104_857_600  # 100 MiB


def _load_ed25519_public_key(public_key_path: Path) -> Ed25519PublicKey:
    raw = public_key_path.read_bytes()
    key = serialization.load_pem_public_key(raw)
    if not isinstance(key, Ed25519PublicKey):
        raise ValueError(f"Public key {public_key_path} is not an Ed25519 public key")
    return key


def _is_unsafe_zip_info(info: zipfile.ZipInfo) -> str | None:
    name = info.filename
    if not name:
        return "Empty ZIP entry filename"
    if "\x00" in name:
        return f"NUL byte in ZIP entry {name!r}"
    if "\\" in name:
        return f"Backslash not allowed in ZIP entry {name!r}"
    if name.startswith("/"):
        return f"Absolute path not allowed in ZIP entry {name!r}"
    if name.endswith("/"):
        return f"Unexpected directory entry {name!r}"
    if ":" in name.split("/", 1)[0]:
        return f"Drive prefix not allowed in ZIP entry {name!r}"
    parts = name.split("/")
    if any(part in ("", ".", "..") for part in parts):
        return f"Path traversal component in ZIP entry {name!r}"
    if posixpath.normpath(name) != name:
        return f"Non-canonical member path {name!r}"

    unix_mode = (info.external_attr >> 16) & 0o170000
    if unix_mode != 0:
        if stat.S_ISLNK(unix_mode):
            return f"Symlink entry forbidden in bundle: {name!r}"
        if not stat.S_ISREG(unix_mode):
            return f"Non-regular file mode {oct(unix_mode)} forbidden in bundle: {name!r}"
    elif (info.external_attr & 0x10) != 0:
        return f"DOS directory entry forbidden in bundle: {name!r}"
    return None


def _read_bounded_member(zf: zipfile.ZipFile, info: zipfile.ZipInfo, remaining_budget: int) -> bytes:
    """Stream member bytes with chunked cap so headers cannot spoof zip bombs."""
    if info.file_size > remaining_budget:
        raise ValueError(f"Member {info.filename} declared size exceeds limit")
    buf = bytearray()
    with zf.open(info, "r") as stream:
        while True:
            chunk = stream.read(65536)
            if not chunk:
                break
            if len(buf) + len(chunk) > remaining_budget:
                raise ValueError(f"Member {info.filename} actual size exceeds limit")
            buf.extend(chunk)
    return bytes(buf)


def verify_audit_bundle(
    bundle_path: Path,
    public_key_path: Path,
    *,
    max_bytes: int = DEFAULT_MAX_BUNDLE_BYTES,
) -> BundleVerificationResult:
    """Verify ZIP integrity, Ed25519 manifest signature, and SHA-256 digests offline.

    Raises FileNotFoundError/OSError/ValueError when caller-supplied paths or the
    trusted out-of-band public key cannot be read or parsed.
    """
    if max_bytes <= 0:
        raise ValueError("max_bytes must be a positive integer")
    bundle_path = Path(bundle_path)
    public_key_path = Path(public_key_path)
    if not bundle_path.is_file():
        raise FileNotFoundError(f"Bundle file not found: {bundle_path}")
    if not public_key_path.is_file():
        raise FileNotFoundError(f"Public key file not found: {public_key_path}")

    public_key = _load_ed25519_public_key(public_key_path)
    errors: list[BundleVerificationError] = []

    try:
        zf_ctx = zipfile.ZipFile(bundle_path, "r")
    except (zipfile.BadZipFile, OSError) as exc:
        errors.append(
            BundleVerificationError(
                code="ARCHIVE_INVALID",
                path=None,
                detail=f"Invalid ZIP archive: {exc}",
            )
        )
        return BundleVerificationResult(
            valid=False,
            bundle_path=str(bundle_path),
            bundle_id=None,
            signature_valid=False,
            verified_artifact_count=0,
            errors=errors,
        )

    with zf_ctx as zf:
        infos_by_name: dict[str, zipfile.ZipInfo] = {}
        declared_total = 0

        for info in zf.infolist():
            if info.filename in infos_by_name:
                errors.append(
                    BundleVerificationError(
                        code="ARCHIVE_INVALID",
                        path=info.filename,
                        detail=f"Duplicate ZIP member entry: {info.filename}",
                    )
                )
                continue
            unsafe_reason = _is_unsafe_zip_info(info)
            if unsafe_reason is not None:
                errors.append(
                    BundleVerificationError(
                        code="PATH_TRAVERSAL",
                        path=info.filename,
                        detail=unsafe_reason,
                    )
                )
                continue
            infos_by_name[info.filename] = info
            declared_total += max(0, int(info.file_size))

        if errors:
            return BundleVerificationResult(
                valid=False,
                bundle_path=str(bundle_path),
                bundle_id=None,
                signature_valid=False,
                verified_artifact_count=0,
                errors=errors,
            )

        if declared_total > max_bytes:
            errors.append(
                BundleVerificationError(
                    code="ARCHIVE_LIMIT_EXCEEDED",
                    path=None,
                    detail=f"Declared uncompressed archive size {declared_total} exceeds {max_bytes} bytes",
                )
            )
            return BundleVerificationResult(
                valid=False,
                bundle_path=str(bundle_path),
                bundle_id=None,
                signature_valid=False,
                verified_artifact_count=0,
                errors=errors,
            )

        if "manifest.json" not in infos_by_name:
            errors.append(
                BundleVerificationError(
                    code="MANIFEST_INVALID",
                    path="manifest.json",
                    detail="Missing manifest.json in archive",
                )
            )
        if "manifest.sig" not in infos_by_name:
            errors.append(
                BundleVerificationError(
                    code="SIGNATURE_MISSING",
                    path="manifest.sig",
                    detail="Missing manifest.sig in archive",
                )
            )
        if errors:
            return BundleVerificationResult(
                valid=False,
                bundle_path=str(bundle_path),
                bundle_id=None,
                signature_valid=False,
                verified_artifact_count=0,
                errors=errors,
            )

        remaining_budget = max_bytes
        try:
            manifest_bytes = _read_bounded_member(zf, infos_by_name["manifest.json"], remaining_budget)
            remaining_budget -= len(manifest_bytes)
            sig_raw_bytes = _read_bounded_member(zf, infos_by_name["manifest.sig"], remaining_budget)
            remaining_budget -= len(sig_raw_bytes)
        except (ValueError, zipfile.BadZipFile, RuntimeError, NotImplementedError, zlib.error, EOFError) as exc:
            code = "ARCHIVE_LIMIT_EXCEEDED" if "exceeds limit" in str(exc) else "ARCHIVE_INVALID"
            errors.append(BundleVerificationError(code=code, path=None, detail=str(exc)))
            return BundleVerificationResult(
                valid=False,
                bundle_path=str(bundle_path),
                bundle_id=None,
                signature_valid=False,
                verified_artifact_count=0,
                errors=errors,
            )

        signature_valid = False
        try:
            sig_bytes = base64.b64decode(sig_raw_bytes.decode("ascii").strip(), validate=True)
            public_key.verify(sig_bytes, manifest_bytes)
            signature_valid = True
        except (UnicodeDecodeError, ValueError, InvalidSignature) as exc:
            errors.append(
                BundleVerificationError(
                    code="SIGNATURE_INVALID",
                    path="manifest.sig",
                    detail=f"Ed25519 manifest signature check failed: {exc}",
                )
            )

        try:
            manifest = BundleManifest.model_validate_json(manifest_bytes.decode("utf-8"))
        except (UnicodeDecodeError, ValidationError, json.JSONDecodeError) as exc:
            errors.append(
                BundleVerificationError(
                    code="MANIFEST_INVALID",
                    path="manifest.json",
                    detail=f"Invalid manifest schema: {exc}",
                )
            )
            return BundleVerificationResult(
                valid=False,
                bundle_path=str(bundle_path),
                bundle_id=None,
                signature_valid=signature_valid,
                verified_artifact_count=0,
                errors=errors,
            )

        if manifest.digest_algorithm != "SHA-256" or manifest.signature_algorithm != "Ed25519":
            errors.append(
                BundleVerificationError(
                    code="MANIFEST_INVALID",
                    path="manifest.json",
                    detail="Unsupported manifest digest or signature algorithm",
                )
            )

        manifest_entries: dict[str, tuple[str, int]] = {}
        for entry in manifest.artifacts:
            if entry.path in ("manifest.json", "manifest.sig") or entry.path in manifest_entries:
                errors.append(
                    BundleVerificationError(
                        code="MANIFEST_INVALID",
                        path=entry.path,
                        detail=f"Invalid or duplicate manifest entry path: {entry.path}",
                    )
                )
            else:
                manifest_entries[entry.path] = (entry.sha256, entry.size_bytes)

        actual_artifacts = set(infos_by_name.keys()) - {"manifest.json", "manifest.sig"}
        expected_artifacts = set(manifest_entries.keys())

        for missing_path in sorted(expected_artifacts - actual_artifacts):
            errors.append(
                BundleVerificationError(
                    code="ARTIFACT_MISSING",
                    path=missing_path,
                    detail=f"Manifested artifact missing from ZIP: {missing_path}",
                )
            )

        for extra_path in sorted(actual_artifacts - expected_artifacts):
            errors.append(
                BundleVerificationError(
                    code="ARTIFACT_UNEXPECTED",
                    path=extra_path,
                    detail=f"Unlisted artifact present in ZIP: {extra_path}",
                )
            )

        verified_count = 0
        for path in sorted(expected_artifacts & actual_artifacts):
            expected_sha, expected_size = manifest_entries[path]
            try:
                data = _read_bounded_member(zf, infos_by_name[path], remaining_budget)
                remaining_budget -= len(data)
            except ValueError as exc:
                errors.append(
                    BundleVerificationError(
                        code="ARCHIVE_LIMIT_EXCEEDED",
                        path=path,
                        detail=str(exc),
                    )
                )
                break
            except (zipfile.BadZipFile, RuntimeError, NotImplementedError, zlib.error, EOFError) as exc:
                errors.append(
                    BundleVerificationError(
                        code="ARCHIVE_INVALID",
                        path=path,
                        detail=f"Failed reading artifact {path}: {exc}",
                    )
                )
                continue

            actual_sha = hashlib.sha256(data).hexdigest()
            if len(data) != expected_size or actual_sha != expected_sha:
                errors.append(
                    BundleVerificationError(
                        code="ARTIFACT_TAMPERED",
                        path=path,
                        detail=(
                            f"Digest/size mismatch for {path}: "
                            f"expected size={expected_size} sha256={expected_sha[:12]}..., "
                            f"got size={len(data)} sha256={actual_sha[:12]}..."
                        ),
                    )
                )
            else:
                verified_count += 1

        return BundleVerificationResult(
            valid=(len(errors) == 0 and signature_valid),
            bundle_path=str(bundle_path),
            bundle_id=manifest.bundle_id,
            signature_valid=signature_valid,
            verified_artifact_count=verified_count,
            errors=errors,
        )
