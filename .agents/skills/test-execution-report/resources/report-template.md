# <Suite / Feature Title> Test Execution Report

> [!NOTE]
> Executed live against `<Target Environment / Stack>` via [`<spec_or_test_file>`](file:///abs/path/to/test_file), capturing screenshots, exact test input payloads, observed assertions/metrics, and scoped execution logs.

---

## 1. Executive Summary & Run Metadata

| Field | Observed Value |
| --- | --- |
| **Test Suite** | `<Suite Name>` |
| **Test Case / Command** | `<Test Name or Command>` |
| **Status / Outcome** | **<PASSED / FAILED>** (`<summary count & duration>`, exit code `<N>`) |
| **UTC Time Window** | `<startedAtIso>` → `<finishedAtIso>` |
| **Actor / Subject** | `<commander / user / service ID (no secrets)>` |
| **Target Environment** | `<e.g., 10-container Docker Compose stack | project/theater ID>` |
| **Key Latency / SLA Metrics** | `<e.g., Scrub: 3 ms (< 250 ms); Query: 1989 ms (< 2000 ms)>` |
| **Artifact / CLI Verification** | `<e.g., Unmodified exit 0 (valid: true) | Tampered exit 1 (valid: false)>` |

---

## 2. Test Inputs & Order / Payload Specification

Submitted via `<UI form / API endpoint / CLI command>` targeting `<target resource or waypoint>` (`<HTTP status / ID / initial state>`):

| Input Field / Section | Exact Value Submitted |
| --- | --- |
| `<Field 1>` | `<Exact value 1>` |
| `<Field 2>` | `<Exact value 2>` |

```json
{
  "example_field_1": "<exact input payload>",
  "example_field_2": "<exact parameters>"
}
```

---

## 3. Step-by-Step Execution Walkthrough

<!-- Repeat Step N block for each captured execution checkpoint -->

### Step 1: <Checkpoint Title>
- **Timestamp**: `<UTC ISO-8601>`
- **Action & Assertions**: `<What action executed and what assertions passed>`
- **Observed State / Metrics**:
  - `<Metric or state bullet 1>`
  - `<Metric or state bullet 2>`
- **Captured UI / DOM Output** *(omit if not applicable)*:
```text
<Exact visible modal/inspector/DOM text captured at this step>
```

![Step 1 - <Checkpoint Title>](/abs/path/to/artifact_dir/e2e_step_01_slug.png)

---

### Conditional Branch / Skipped Check Example *(include explicitly when a conditional branch did not trigger)*
- **Conditional Step (<e.g., Step 8b: Target Lineage Modal>)**: Not executed during this run because `<exact observed condition, e.g., detectionCountFound === 0 inside the 16 s window>`. Documented transparently rather than fabricating output.

---

### Exported Artifact Breakdown *(include if the test produces a bundle, report, or archive)*
- **Archive / Output**: `<filename>` (`<size_bytes>` bytes, `<member_count>` entries)

| Member / Artifact Path | Uncompressed Bytes | Compressed Bytes | Checksum / Hash |
| --- | ---: | ---: | --- |
| `<path/to/file>` | `<size>` | `<compressed>` | `<sha256 / crc>` |

### CLI / Verification Output *(include for positive + negative/tamper checks)*
- **Positive Verification (`exitCode: 0`)**:
```json
{
  "valid": true
}
```
- **Tampered / Negative Verification (`exitCode: 1`)**:
```json
{
  "valid": false
}
```

---

## 4. Captured Logs Appendix

### Browser Console Log *(for browser/Playwright tests)*
| UTC Timestamp | Level | Message |
| --- | --- | --- |
| `<UTC ISO-8601>` | `log` | `<console message>` |

### Sanitized API Response Log *(auth bodies, tokens, and credentials MUST be redacted)*
| UTC Timestamp | Method | Endpoint | Status | Response Summary |
| --- | --- | --- | ---: | --- |
| `<UTC ISO-8601>` | `POST` | `/api/v1/auth/login` | 200 | `[auth response redacted]` |
| `<UTC ISO-8601>` | `<METHOD>` | `<endpoint>` | 200 | `<safe JSON summary>` |

### Scoped Service / Container Logs (`--since <startedAtIso>`)

#### Backend (`<service_name>`, noisy health/telemetry polls filtered)
```text
<Exact filtered stdout/stderr lines from startedAtIso..finishedAtIso>
```

#### Edge / Worker / Simulator (`<container_name>`)
```text
<Exact log lines observed during the test window>
```
