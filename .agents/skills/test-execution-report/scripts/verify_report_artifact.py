#!/usr/bin/env python3
"""Validate generated Markdown test execution report artifacts for images and secret leaks."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import sys
from typing import Any

_IMAGE_RE = re.compile(r"!\[[^\]]*\]\(([^)]+)\)")
_SECRET_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("PRIVATE_KEY_MATERIAL", re.compile(r"PRIVATE KEY")),
    ("JWT_BEARER_TOKEN", re.compile(r"Bearer\s+eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+")),
    ("GOOGLE_API_KEY", re.compile(r"AIza[0-9A-Za-z\-_]{20,}")),
    ("SK_API_KEY", re.compile(r"\bsk-[A-Za-z0-9\-_]{16,}\b")),
    ("GITHUB_TOKEN", re.compile(r"\bgh[pousr]_[A-Za-z0-9_]{16,}\b")),
    (
        "JSON_SECRET_LITERAL",
        re.compile(
            r'"(?:passphrase|password|secret_key|access_token|refresh_token)"'
            r'\s*:\s*"(?![\[<]?(?:redacted|hidden|placeholder|example))[^"\n]{4,}"',
            re.IGNORECASE,
        ),
    ),
)


def _strip_md_target(raw_target: str) -> str:
    target = raw_target.strip()
    if target.startswith("<") and ">" in target:
        return target[1 : target.index(">")].strip()
    # Handle optional Markdown title suffix: /path/img.png "caption"
    if ' "' in target:
        target = target.split(' "', 1)[0].strip()
    elif " '" in target:
        target = target.split(" '", 1)[0].strip()
    return target


def _scan_secrets(source_label: str, text: str) -> list[dict[str, str]]:
    findings: list[dict[str, str]] = []
    for rule_name, pattern in _SECRET_RULES:
        for match in pattern.finditer(text):
            findings.append(
                {
                    "source": source_label,
                    "rule": rule_name,
                    "snippet_preview": match.group(0)[:24] + "...",
                }
            )
    return findings


def validate_report(
    report_path: Path,
    *,
    json_data_paths: list[Path],
    min_images: int,
    allow_external_images: bool,
) -> tuple[int, dict[str, Any]]:
    """Run image existence, co-location, and secret redaction checks on report artifacts."""
    try:
        report_resolved = report_path.resolve()
        md_text = report_resolved.read_text(encoding="utf-8")
    except OSError as exc:
        return 2, {"valid": False, "error": f"Unable to read report {report_path}: {exc}"}

    report_dir = report_resolved.parent
    raw_images = _IMAGE_RE.findall(md_text)
    missing_images: list[str] = []
    empty_images: list[str] = []
    external_images: list[str] = []

    for raw_target in raw_images:
        cleaned = _strip_md_target(raw_target)
        if cleaned.startswith(("http://", "https://", "data:")):
            if not allow_external_images:
                external_images.append(cleaned)
            continue
        if cleaned.startswith("file://"):
            cleaned = cleaned[len("file://") :]
        img_path = Path(cleaned)
        if not img_path.is_absolute():
            img_path = (report_dir / img_path).resolve()
        else:
            img_path = img_path.resolve()

        if not allow_external_images and not img_path.is_relative_to(report_dir):
            external_images.append(str(img_path))
        if not img_path.is_file():
            missing_images.append(cleaned)
        elif img_path.stat().st_size <= 0:
            empty_images.append(cleaned)

    secret_findings = _scan_secrets(report_resolved.name, md_text)
    for jp in json_data_paths:
        try:
            jp_resolved = jp.resolve()
            jp_text = jp_resolved.read_text(encoding="utf-8")
        except OSError as exc:
            return 2, {"valid": False, "error": f"Unable to read json-data {jp}: {exc}"}
        secret_findings.extend(_scan_secrets(jp_resolved.name, jp_text))

    errors: list[str] = []
    if len(md_text.strip()) == 0:
        errors.append("Report file is empty")
    if len(raw_images) < min_images:
        errors.append(f"Expected at least {min_images} embedded image(s), found {len(raw_images)}")
    if missing_images:
        errors.append(f"Missing embedded image file(s): {missing_images}")
    if empty_images:
        errors.append(f"Zero-byte embedded image file(s): {empty_images}")
    if external_images:
        errors.append(f"Embedded image(s) outside artifact directory {report_dir}: {external_images}")
    if secret_findings:
        errors.append(f"Detected {len(secret_findings)} potential unredacted secret pattern(s)")

    valid = len(errors) == 0
    payload: dict[str, Any] = {
        "valid": valid,
        "report_path": str(report_resolved),
        "report_bytes": len(md_text.encode("utf-8")),
        "image_count": len(raw_images),
        "missing_images": missing_images,
        "empty_images": empty_images,
        "external_images": external_images,
        "secret_findings": secret_findings,
        "errors": errors,
    }
    return (0 if valid else 1), payload


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Validate Markdown test execution reports for broken/non-colocated images and secrets."
    )
    parser.add_argument("--report", required=True, help="Path to generated Markdown test report")
    parser.add_argument(
        "--json-data",
        action="append",
        default=[],
        help="Optional companion JSON capture file(s) to scan for secret leaks",
    )
    parser.add_argument(
        "--min-images",
        type=int,
        default=1,
        help="Minimum required embedded Markdown images (default: 1; pass 0 for log-only reports)",
    )
    parser.add_argument(
        "--allow-external-images",
        action="store_true",
        help="Allow image paths outside the report directory",
    )
    args = parser.parse_args(argv)

    if args.min_images < 0:
        print(json.dumps({"valid": False, "error": "--min-images must be >= 0"}), file=sys.stderr)
        return 2

    code, result = validate_report(
        Path(args.report),
        json_data_paths=[Path(p) for p in args.json_data],
        min_images=args.min_images,
        allow_external_images=args.allow_external_images,
    )
    print(json.dumps(result, indent=2))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
