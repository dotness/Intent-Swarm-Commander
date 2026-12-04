---
name: test-execution-report
description: >-
  Generate reproducible, evidence-backed step-by-step test execution reports (Markdown artifact
  with embedded live screenshots, exact inputs/orders, structured assertions/metrics, and scoped
  browser/API/container logs) for any Playwright, pytest, contract, integration, or CLI test.
  Use whenever the user asks for a test execution report with screenshots, logs, and input payloads.
---

# Test Execution Report Generator

Produce a self-contained, zero-fabrication Markdown artifact under `<appDataDir>/brain/<conversation-id>/<slug>_test_report.md` documenting a real test execution from start to finish.

## Core Rules

- **Zero Fabricated Evidence**: Every metric, screenshot, DOM snippet, payload, HTTP status, and log line MUST come directly from the observed run. Never fabricate missing steps—explicitly record if a conditional branch (e.g., an optional modal or detection callback) did not fire during the run.
- **Artifact Image Co-Location**: Save or copy every screenshot PNG directly inside `<appDataDir>/brain/<conversation-id>/` and embed using its full absolute path (`![Step N - Title](/abs/path/to/brain/<id>/step_NN_slug.png)`). Never use external temp paths in the Markdown artifact.
- **Opt-In Instrumentation**: Gate Playwright capture logic behind `const E2E_REPORT_DIR = process.env.E2E_REPORT_DIR || '';` using [`playwright-capture-snippet.js`](./examples/playwright-capture-snippet.js) so default CI runs remain unchanged and zero-overhead.
- **Strict Secret Redaction**: Never write or print passphrases, Bearer JWTs, `/auth/login` or `/auth/token` response bodies, private PEM keys, or API keys (`AIza...`, `sk-...`) into `report_data.json` or the Markdown report.
- **Artifact Handoff**: After writing the artifact with `ArtifactMetadata: { UserFacing: true, RequestFeedback: false }`, link directly to the artifact in chat and highlight only key exceptions/open items without re-summarizing the report body.

## Procedure

### 1. Inventory Test Steps, Inputs & Target Observables
- Inspect the target spec or test command and list:
  - Test metadata (`testTitle`, target suite, command, actor/credentials ID excluding secrets).
  - Exact structured test inputs (e.g., multi-part orders such as SMEAC inputs, JSON request bodies, CLI arguments, environment fixtures).
  - Sequential step boundaries (pre-submit state, open confirmation modals, post-flush UI state, scrub/interaction metrics, inspector/detail views, exported files, return/teardown state).
  - SLAs and key backend/infrastructure services to scope logs from (`isc_backend`, `isc_edge`, `autonomous_drone_env`, `isc_virtual_cam`, etc.).

### 2. Instrument & Execute Live Test
- **UI / Playwright tests**: Add non-intrusive opt-in `E2E_REPORT_DIR` instrumentation modeled on [`playwright-capture-snippet.js`](./examples/playwright-capture-snippet.js) to record `startedAtIso`, console logs, redacted HTTP API summaries, input payloads, DOM/performance metrics, exported artifact inspection, CLI verification outputs, and viewport PNG screenshots directly into `<appDataDir>/brain/<conversation-id>/`. Run syntax check (`node --check`) before executing.
- **API / Contract / Pytest / CLI tests**: Run the exact command cleanly, capturing UTC start/end timestamps (`startedAtIso`/`finishedAtIso`), exact input fixtures, HTTP/CLI outputs (including positive + negative/tamper verification where applicable), and service logs.

### 3. Collect Scoped Container / Service Logs
- Using the exact `startedAtIso` recorded at test start, slice service logs cleanly instead of dumping unrelated history:
  - Backend HTTP logs: filter noisy health/telemetry polling (`grep -v "/telemetry HTTP"`) while keeping auth status, provisioning, orders, HITL, analytics/AAR, and exports.
  - Edge / worker / simulator containers: collect complete `--since <startedAtIso>` output (`docker logs --since <startedAtIso> <container> 2>&1`).
- Confirm every referenced PNG exists with non-zero bytes before composing Markdown.

### 4. Compose Report From Template
- Read [`report-template.md`](./resources/report-template.md) and populate every section cleanly:
  1. **Executive Summary & Run Metadata** (verdict, duration, UTC window, key SLA/timing checks).
  2. **Test Inputs & Order / Payload Specification** (callout/field table + verbatim JSON/CLI input block).
  3. **Step-by-Step Execution Walkthrough** (repeating step blocks with timestamp, assertions, observed state/metrics, embedded PNG, plus archive member tables & positive/tamper CLI JSON results when applicable).
  4. **Captured Logs Appendix** (browser console log table, redacted API response summary table, scoped container logs).
- Write `<appDataDir>/brain/<conversation-id>/<slug>_test_report.md` as a UserFacing artifact.

### 5. Validate Report Before Handoff
- Run [`verify_report_artifact.py`](./scripts/verify_report_artifact.py) to confirm zero missing/external images and zero leaked secret patterns:

```bash
python3 .agents/skills/test-execution-report/scripts/verify_report_artifact.py \
  --report /abs/path/to/brain/<id>/<slug>_test_report.md \
  --json-data /abs/path/to/brain/<id>/e2e_report_data.json \
  --min-images 1
```

- Deliver the clickable `file://` link to the validated report artifact.
