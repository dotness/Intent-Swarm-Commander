// Opt-in Playwright step screenshot, input, console, and API response recorder.
// Gate activation behind process.env.E2E_REPORT_DIR so CI runs remain unchanged.

const fs = require('fs');
const path = require('path');

/**
 * Default safe response summarizer that strips credentials and large payloads.
 * @param {string} urlStr
 * @param {string} rawText
 * @returns {string}
 */
function defaultSummarizePayload(urlStr, rawText) {
  if (!rawText) return '';
  try {
    const parsed = JSON.parse(rawText);
    const data = parsed && typeof parsed === 'object' && 'data' in parsed ? parsed.data : parsed;
    if (Array.isArray(data)) {
      return JSON.stringify({ count: data.length });
    }
    if (data && typeof data === 'object') {
      const redacted = {};
      for (const [k, v] of Object.entries(data)) {
        if (/pass|token|secret|key|auth/i.test(k)) {
          redacted[k] = '[redacted]';
        } else if (typeof v !== 'object' || v === null) {
          redacted[k] = v;
        }
      }
      return JSON.stringify(redacted).slice(0, 200);
    }
  } catch (_err) {
    // Non-JSON response
  }
  return rawText.slice(0, 200);
}

/**
 * Create an opt-in step reporter attached to a Playwright Page.
 * @param {import('@playwright/test').Page} page
 * @param {import('@playwright/test').TestInfo} testInfo
 * @param {object} [options]
 * @param {RegExp} [options.apiHostRegex]
 * @param {RegExp} [options.redactPathRegex]
 * @param {RegExp} [options.throttlePathRegex]
 * @param {number} [options.maxThrottledLogs]
 * @param {(urlStr: string, rawText: string) => string} [options.summarizePayload]
 */
function createStepReporter(page, testInfo, options = {}) {
  const reportDir = process.env.E2E_REPORT_DIR || '';
  const enabled = Boolean(reportDir);
  const apiHostRegex = options.apiHostRegex || /^http:\/\/(?:localhost|127\.0\.0\.1):(?:8000|8090|8091)\//;
  const redactPathRegex = options.redactPathRegex || /\/auth\/(login|token|refresh)/i;
  const throttlePathRegex = options.throttlePathRegex || /\/telemetry$/i;
  const maxThrottledLogs = Number.isFinite(options.maxThrottledLogs) ? options.maxThrottledLogs : 3;
  const summarizePayload = options.summarizePayload || defaultSummarizePayload;

  const pendingReads = [];
  const report = {
    testTitle: testInfo.title,
    startedAtIso: new Date().toISOString(),
    finishedAtIso: null,
    inputs: null,
    state: {},
    screenshots: [],
    consoleLogs: [],
    networkLogs: [],
  };

  if (enabled) {
    fs.mkdirSync(reportDir, { recursive: true });

    page.on('console', (msg) => {
      report.consoleLogs.push({
        ts: new Date().toISOString(),
        type: msg.type(),
        text: msg.text(),
      });
    });

    page.on('response', (resp) => {
      const readPromise = (async () => {
        const rawUrl = resp.url();
        if (!apiHostRegex.test(rawUrl)) return;
        const method = resp.request().method();
        if (method === 'OPTIONS') return;

        const urlObj = new URL(rawUrl);
        for (const key of Array.from(urlObj.searchParams.keys())) {
          if (/pass|token|secret|key|auth/i.test(key)) {
            urlObj.searchParams.set(key, 'REDACTED');
          }
        }
        const safeUrl = urlObj.toString();
        const status = resp.status();
        const contentType = (resp.headers()['content-type'] || '').toLowerCase();

        if (throttlePathRegex.test(urlObj.pathname) && status === 200) {
          const seen = report.networkLogs.filter((entry) => entry.url === safeUrl).length;
          if (seen >= maxThrottledLogs) return;
        }

        let summary = '';
        if (redactPathRegex.test(urlObj.pathname)) {
          summary = '[auth response redacted]';
        } else if (contentType.includes('application/zip') || contentType.includes('octet-stream')) {
          summary = `[binary content-type=${contentType} content-length=${resp.headers()['content-length'] || 'unknown'}]`;
        } else {
          const rawBody = await resp.text().catch(() => '');
          summary = summarizePayload(safeUrl, rawBody);
        }

        report.networkLogs.push({
          ts: new Date().toISOString(),
          method,
          url: safeUrl,
          status,
          summary,
        });
      })();
      pendingReads.push(readPromise);
    });
  }

  return {
    enabled,
    reportDir,

    recordInput(payload) {
      if (!enabled) return;
      report.inputs = payload;
    },

    recordState(key, value) {
      if (!enabled) return;
      report.state[key] = value;
    },

    async captureStep(stepId, filename, title) {
      if (!enabled) return null;
      const outPath = path.join(reportDir, filename);
      await page.screenshot({ path: outPath });
      const entry = {
        stepId,
        filename,
        path: outPath,
        title,
        ts: new Date().toISOString(),
      };
      report.screenshots.push(entry);
      return entry;
    },

    async finalize(filename = 'e2e_report_data.json') {
      if (!enabled) return null;
      await Promise.allSettled(pendingReads);
      report.finishedAtIso = new Date().toISOString();
      const outJsonPath = path.join(reportDir, filename);
      fs.writeFileSync(outJsonPath, JSON.stringify(report, null, 2), 'utf-8');
      return outJsonPath;
    },
  };
}

module.exports = { createStepReporter };
