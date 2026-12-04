# Quickstart Validation Guide: After-Action Review & Mission Replay UI

**Feature**: `013-aar-replay-ui` | **Date**: `2026-11-25` | **Spec**: [spec.md](file:///home/remi/Projects/Intent-Swarm-Commander/specs/013-aar-replay-ui/spec.md)

## Prerequisites

1. **Python & Playwright Environment**: Python 3.12+ virtual environment (`.venv`) synchronized via `uv sync` and Playwright installed (`npx playwright --version`).
2. **Design References**:
   - Schemas & outbox state transitions: [data-model.md](file:///home/remi/Projects/Intent-Swarm-Commander/specs/013-aar-replay-ui/data-model.md)
   - API, Export, Offline CLI & UI contracts: [aar-replay-contract.md](file:///home/remi/Projects/Intent-Swarm-Commander/specs/013-aar-replay-ui/contracts/aar-replay-contract.md)

---

## Step 1: Provision Local Ed25519 Audit Signing Keypair

Generate a local Ed25519 keypair into a non-committed directory (for example `/tmp/isc_aar_keys/`) and export the backend signing environment variables:

```bash
.venv/bin/python scripts/generate_aar_signing_key.py --out-dir /tmp/isc_aar_keys --key-id dev-ed25519-1
export AAR_SIGNING_PRIVATE_KEY_PATH=/tmp/isc_aar_keys/aar_signing_private.pem
export AAR_SIGNING_KEY_ID=dev-ed25519-1
```

**Expected Outcome**:
- Private signing key and trusted out-of-band public verification key (`aar_signing_public.pem`) exist in `/tmp/isc_aar_keys/`.
- Never commit private keys to git.

---

## Step 2: Run Hermetic Unit & Contract Tests

Run all unit, API security, and contract tests covering DuckDB `track` / `timeline` / `windows`, PostgreSQL outbox durability & stall alerting, clock-skew ordering, signed bundle export limits, fail-closed errors, and offline bundle verification (all local test harnesses bound strictly to `127.0.0.1`):

```bash
.venv/bin/pytest \
  tests/unit/test_aar_replay_queries.py \
  tests/unit/test_unified_event_outbox.py \
  tests/unit/test_aar_bundle_export_and_verify.py \
  tests/contract/test_aar_replay_contract.py \
  -v
```

Plus static security & Constitution VI/VII checks:

```bash
grep -rnE '_AVAILABLE|except ImportError' src/ || echo "CONSTITUTION_VII_CLEAN"
grep -rnE 'innerHTML|outerHTML|insertAdjacentHTML|document\.write|confirm\(|alert\(|eval\(' src/dashboard/js/replay.js || echo "FRONTEND_XSS_CLEAN"
```

**Expected Outcome**:
- All unit and contract tests pass without outbound network calls.
- Missing signing key fails closed (`HTTP 503`), missing referenced snapshot fails export (`HTTP 404`), oversized exports return `HTTP 422`, cross-project queries/exports enforce isolation, and tampered/incomplete bundles fail offline verification.
- Zero `ImportError` guards or `*_AVAILABLE` flags in `src/`, and zero unsafe DOM calls in `src/dashboard/js/replay.js`.

---

## Step 3: Live End-to-End Mission + Replay + Export Verification (Playwright)

Start the Docker Compose simulation stack with `AAR_SIGNING_PRIVATE_KEY_PATH` / `AAR_SIGNING_KEY_ID` configured, then run the Playwright E2E scenario:

```bash
docker compose up -d --build
npx playwright test tests/e2e/prod_aar_replay.spec.js
```

**Expected Outcome**:
1. A live fly-and-detect mission executes, records flight telemetry, captures a target detection snapshot, records a HITL decision, and flushes unified events into MinIO within `<= 15 s` (`SC-003`).
2. Switching the dashboard to **Replay** mode suspends live map overwrites (`SC-007`), discovers the latest archived mission window, plays interpolated drone tracks, and renders a non-blocking live HITL alert banner if a new pending HITL request arrives (`Clarify Q2`).
3. Scrubbing to the detection timestamp displays the interpolated drone marker, detection marker, archived visual snapshot, target lineage modal, and HITL decision with operator ID and rationale (`SC-005`).
4. Clicking **Export Signed Bundle** downloads a self-contained `.zip` archive and logs an `AAR_BUNDLE_EXPORTED` audit entry.

---

## Step 4: Standalone Offline Verification & Tamper Detection

Verify the exported bundle in complete isolation (no running backend, database, or network needed) using only the out-of-band trusted public key:

```bash
# 1. Valid unmodified bundle -> exit code 0, valid: true
.venv/bin/python scripts/verify_audit_bundle.py \
  --bundle /path/to/isc-audit-bundle.zip \
  --public-key /tmp/isc_aar_keys/aar_signing_public.pem \
  --json

# 2. Tamper check -> modifying, deleting, or adding any archive entry exits 1 naming the affected artifact
```

**Expected Outcome**:
- Unmodified bundle passes with exit code `0`, `valid: true`, `signature_valid: true`, and full artifact count.
- Any modified artifact, altered manifest/signature, deleted file, or injected extra file fails with exit code `1` and reports the exact compromised path (`SC-006`).
