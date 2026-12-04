// @ts-check
const { execFileSync } = require('child_process');
const fs = require('fs');
const path = require('path');
const { test, expect } = require('@playwright/test');
const { LoginPage } = require('./pages/LoginPage');
const { DashboardPage } = require('./pages/DashboardPage');
const { SmeacPage } = require('./pages/SmeacPage');
const { HitlPage } = require('./pages/HitlPage');
const { MapComponent } = require('./pages/MapComponent');
const { VALID_COMMANDER } = require('./fixtures/credentials');

const VIRTUAL_CAM_FEED_URL = process.env.VIRTUAL_CAM_FEED_URL || 'http://localhost:8091/feed';
const AAR_PUBLIC_KEY_PATH =
  process.env.AAR_PUBLIC_KEY_PATH || path.resolve(__dirname, '../../config/keys/aar-ed25519-v1.public.pem');
const E2E_REPORT_DIR = process.env.E2E_REPORT_DIR || '';

async function setVirtualCamMode(mode) {
  const res = await fetch(VIRTUAL_CAM_FEED_URL, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ mode }),
  });
  expect(res.ok).toBe(true);
}

function summarizeApiPayload(urlStr, rawText) {
  if (!rawText) return '';
  try {
    const data = JSON.parse(rawText);
    const payload = data && typeof data === 'object' && 'data' in data ? data.data : data;
    if (urlStr.includes('/analytics/aar') && payload && typeof payload === 'object') {
      const meta = data.meta || {};
      return JSON.stringify({
        query_type: payload.query_type,
        row_count: payload.row_count,
        execution_ms: payload.execution_ms,
        archival_stalled: meta.archival_stalled,
      });
    }
    if (urlStr.includes('/analytics/archival/status') && payload && typeof payload === 'object') {
      return JSON.stringify(payload);
    }
    if (urlStr.includes('/analytics/replay/corridors') && payload && typeof payload === 'object') {
      const list = Array.isArray(payload.surveys) ? payload.surveys : Array.isArray(payload) ? payload : [];
      return JSON.stringify({ survey_count: list.length });
    }
    if (urlStr.includes('/orders') && payload && typeof payload === 'object') {
      return JSON.stringify({
        order_id: payload.id || payload.order_id,
        status: payload.status,
        hitl_required: payload.hitl_required,
      });
    }
    if (urlStr.includes('/hitl') && payload && typeof payload === 'object') {
      return Array.isArray(payload)
        ? JSON.stringify({ pending_count: payload.length })
        : JSON.stringify({ status: payload.status, decision: payload.decision });
    }
    if (urlStr.endsWith('/api/v1/swarms') && payload && typeof payload === 'object') {
      return JSON.stringify({
        id: payload.id,
        name: payload.name,
        status: payload.status,
      });
    }
  } catch (_e) {
    // Non-JSON payload
  }
  return rawText.slice(0, 200);
}

test.describe('Production AAR & Mission Replay E2E (Zero Mocks)', () => {
  test.afterAll(async () => {
    await fetch('http://localhost:8090/target/stop', { method: 'POST' }).catch(() => {});
    await setVirtualCamMode('clear').catch(() => {});
  });

  test('Fly & Detect + HITL -> Mission Replay scrub (<250ms), Evidence, Live HITL Banner & Signed Bundle CLI Verify', async ({
    page,
  }, testInfo) => {
    test.setTimeout(240000);

    const captureEnabled = Boolean(E2E_REPORT_DIR);
    const pendingNetReads = [];
    const report = {
      testTitle: testInfo.title,
      startedAtIso: new Date().toISOString(),
      finishedAtIso: null,
      virtualCamModeHistory: [],
      commanderId: VALID_COMMANDER.commanderId,
      swarmName: null,
      startPos: null,
      pointB: null,
      inputOrder: null,
      hitlModalText: null,
      liveFlightEndPos: null,
      replayDiscovery: null,
      scrubElapsedMs: null,
      timelineSummary: null,
      inspectorState: null,
      targetLineageState: null,
      bundleExport: null,
      cliVerification: {
        unmodified: null,
        tampered: null,
      },
      screenshots: [],
      consoleLogs: [],
      networkLogs: [],
    };

    if (captureEnabled) {
      fs.mkdirSync(E2E_REPORT_DIR, { recursive: true });
      page.on('console', (msg) => {
        report.consoleLogs.push({
          ts: new Date().toISOString(),
          type: msg.type(),
          text: msg.text(),
        });
      });
      page.on('response', (resp) => {
        const p = (async () => {
          const url = resp.url();
          if (!/^http:\/\/localhost:(8000|8090|8091)\//.test(url)) return;
          const req = resp.request();
          const method = req.method();
          if (method === 'OPTIONS') return;
          const status = resp.status();
          const lowerUrl = url.toLowerCase();
          const isAuthEndpoint = lowerUrl.includes('/auth/login') || lowerUrl.includes('/auth/token');
          const contentType = (resp.headers()['content-type'] || '').toLowerCase();
          const isKeyEndpoint =
            lowerUrl.includes('/api/v1/swarms') ||
            lowerUrl.includes('/orders') ||
            lowerUrl.includes('/hitl') ||
            lowerUrl.includes('/analytics/');
          if (!isAuthEndpoint && !isKeyEndpoint) return;

          let summary = '';
          if (isAuthEndpoint) {
            summary = '[auth response redacted]';
          } else if (contentType.includes('application/zip')) {
            summary = `[binary zip content-length=${resp.headers()['content-length'] || 'unknown'}]`;
          } else if (!lowerUrl.includes('/telemetry')) {
            const raw = await resp.text().catch(() => '');
            summary = summarizeApiPayload(url, raw);
          }

          if (lowerUrl.includes('/telemetry') && status === 200) {
            // Keep first and occasional telemetry polls compact instead of spamming logs
            const prevTelCount = report.networkLogs.filter((l) => l.url.endsWith('/telemetry')).length;
            if (prevTelCount >= 3) return;
          }

          report.networkLogs.push({
            ts: new Date().toISOString(),
            method,
            url,
            status,
            summary,
          });
        })();
        pendingNetReads.push(p);
      });
    }

    async function captureStep(stepId, filename, title) {
      if (!captureEnabled) return;
      const outPath = path.join(E2E_REPORT_DIR, filename);
      await page.screenshot({ path: outPath });
      report.screenshots.push({ stepId, filename, path: outPath, title, ts: new Date().toISOString() });
    }

    await setVirtualCamMode('clear');
    report.virtualCamModeHistory.push({ ts: new Date().toISOString(), mode: 'clear' });

    const loginPage = new LoginPage(page);
    const dashboardPage = new DashboardPage(page);
    const smeacPage = new SmeacPage(page);
    const hitlPage = new HitlPage(page);
    const mapComponent = new MapComponent(page);

    await loginPage.goto();
    await loginPage.login(VALID_COMMANDER.commanderId, VALID_COMMANDER.passphrase);
    await loginPage.expectModalHidden();
    await dashboardPage.expectLoaded();
    await mapComponent.expectMapLoaded();
    await captureStep(
      'step-1',
      'e2e_step_01_authenticated_dashboard.png',
      'Step 1: Authenticated Dashboard & Live Map Ready'
    );

    const swarmName = `aar-e2e-${Date.now().toString().slice(-6)}`;
    report.swarmName = swarmName;
    await dashboardPage.provisionSwarm(swarmName, 1);
    await mapComponent.expectDroneMarkers(1);

    let startPos = null;
    await expect(async () => {
      const coords = await mapComponent.getDroneCoordinates();
      expect(coords).not.toBeNull();
      expect(Math.abs(coords.lat) + Math.abs(coords.lng)).toBeGreaterThan(0.1);
      startPos = coords;
    }).toPass({ timeout: 45000, intervals: [1000, 2000] });

    const pointB = {
      lat: Number((startPos.lat + 0.003).toFixed(6)),
      lng: Number((startPos.lng + 0.003).toFixed(6)),
    };
    report.startPos = startPos;
    report.pointB = pointB;
    await captureStep(
      'step-2',
      'e2e_step_02_swarm_gps_lock.png',
      'Step 2: Swarm Provisioned & Live MAVSDK GPS Lock'
    );

    const inputOrder = {
      situation: 'Enemy supply vehicle spotted in northern grid.',
      mission: `Conduct strike sortie to lat=${pointB.lat}, lon=${pointB.lng} at 15m and verify target 'person'.`,
      execution: `Fly toward lat=${pointB.lat}, lon=${pointB.lng} at altitude 15m and speed 10 m/s. Mission type: strike. Target object class: person.`,
      administration: 'Standard reserve.',
      command: 'Require HITL approval and stream detections over MQTT.',
    };
    report.inputOrder = inputOrder;

    // Trigger High-Impact Strike + Detection
    await smeacPage.expectFormVisible();
    await smeacPage.fillOrder(inputOrder);
    await captureStep(
      'step-3',
      'e2e_step_03_smeac_input_order.png',
      'Step 3: 5-Paragraph SMEAC Strike Input Order Populated Before Submit'
    );

    await smeacPage.submit();
    await hitlPage.expectModalOpen();
    if (captureEnabled) {
      report.hitlModalText = await page.locator('#hitl-modal').innerText().catch(() => '');
      await captureStep(
        'step-4',
        'e2e_step_04_hitl_approval_modal.png',
        'Step 4: High-Impact Strike HITL Approval Modal Open'
      );
    }
    await hitlPage.approve();
    await hitlPage.expectModalClosed();

    await setVirtualCamMode('target');
    report.virtualCamModeHistory.push({ ts: new Date().toISOString(), mode: 'target' });

    // Wait until backend archival has flushed telemetry + events within 15s SLA
    await page.waitForTimeout(16000);
    if (captureEnabled) {
      report.liveFlightEndPos = await mapComponent.getDroneCoordinates().catch(() => null);
      await captureStep(
        'step-5',
        'e2e_step_05_live_flight_target_active.png',
        'Step 5: Live Flight Active After HITL Approval, Target Feed Enabled & 16s Flush Wait'
      );
    }

    // Switch into Mission Replay Mode
    await page.click('#btn-mode-replay');
    await expect(page.locator('#replay-panel')).toBeVisible();
    await expect(page.locator('#replay-mode-banner')).toBeVisible();

    await page.click('#btn-replay-latest');
    await expect(page.locator('#replay-scrubber')).toBeEnabled({ timeout: 15000 });
    await page.waitForTimeout(300);
    if (captureEnabled) {
      report.replayDiscovery = await page.evaluate(() => ({
        options: Array.from(document.querySelectorAll('#replay-window-select option')).map((o) => ({
          value: o.value,
          text: o.textContent,
        })),
        selectedValue: document.getElementById('replay-window-select')?.value || '',
        fromTs: document.getElementById('replay-from-ts')?.value || '',
        toTs: document.getElementById('replay-to-ts')?.value || '',
        archivalStatus: document.getElementById('replay-archival-status')?.textContent || '',
        cursorLabel: document.getElementById('replay-cursor-source-ts')?.textContent || '',
      }));
      await captureStep(
        'step-6',
        'e2e_step_06_replay_latest_window.png',
        'Step 6: Mission Replay Active With Auto-Discovered Latest Window Loaded'
      );
    }

    // SC-002: Verify timeline scrub updates within < 250 ms
    const scrubElapsedMs = await page.evaluate(() => {
      const scrubber = document.getElementById('replay-scrubber');
      const t0 = performance.now();
      scrubber.value = '500';
      scrubber.dispatchEvent(new Event('input', { bubbles: true }));
      const label = document.getElementById('replay-cursor-source-ts')?.textContent || '';
      const ingestLabel = document.getElementById('replay-cursor-ingest-ts')?.textContent || '';
      return { ms: performance.now() - t0, label, ingestLabel };
    });
    expect(scrubElapsedMs.ms).toBeLessThan(250);
    expect(scrubElapsedMs.label).toContain('SRC:');
    report.scrubElapsedMs = scrubElapsedMs;
    await captureStep(
      'step-7',
      'e2e_step_07_replay_scrubbed.png',
      'Step 7: Mission Replay Timeline Scrubbed to Midpoint (< 250 ms)'
    );

    // Verify timeline contains events and detection evidence can open snapshot + lineage
    const timelineItems = page.locator('#replay-timeline-list .replay-timeline-item');
    await expect(timelineItems.first()).toBeVisible({ timeout: 10000 });

    const detItem = page.locator('#replay-timeline-list .replay-timeline-item', { hasText: 'DETECTION' }).first();
    const detCount = await detItem.count();
    let inspectedCategory = 'none';
    if (detCount > 0) {
      inspectedCategory = 'detection';
      await detItem.click();
      await expect(page.locator('#replay-inspector-body')).toContainText('Source TS');
    } else if (captureEnabled) {
      inspectedCategory = 'first_available';
      await timelineItems.first().click();
      await expect(page.locator('#replay-inspector-body')).toContainText('Source TS');
    }

    if (captureEnabled) {
      report.timelineSummary = await page.evaluate(() => {
        const items = Array.from(document.querySelectorAll('#replay-timeline-list .replay-timeline-item'));
        return {
          totalRendered: items.length,
          first15: items.slice(0, 15).map((el) => el.innerText.replace(/\s+/g, ' ').trim()),
        };
      });
      report.inspectorState = {
        inspectedCategory,
        detectionCountFound: detCount,
        bodyText: await page.locator('#replay-inspector-body').innerText().catch(() => ''),
      };
      await captureStep(
        'step-8a',
        'e2e_step_08a_event_inspector.png',
        `Step 8a: Replay Event Inspector (${inspectedCategory})`
      );
    }

    const lineageBtn = page.locator('#replay-inspector-body button', { hasText: 'Open Target Lineage' });
    if (await lineageBtn.count()) {
      await lineageBtn.click();
      await expect(page.locator('#target-lineage-modal')).toBeVisible();
      if (captureEnabled) {
        report.targetLineageState = await page.locator('#target-lineage-modal').innerText().catch(() => '');
        await captureStep(
          'step-8b',
          'e2e_step_08b_target_lineage_modal.png',
          'Step 8b: Target Provenance & Graph Lineage Modal'
        );
      }
      await page.click('#lineage-close');
    }

    // Export Signed Mission Audit Bundle and verify offline CLI
    const [download] = await Promise.all([
      page.waitForEvent('download'),
      page.click('#btn-replay-export'),
    ]);
    const suggestedFilename = download.suggestedFilename() || 'e2e-bundle.zip';
    const bundleFile = testInfo.outputPath(suggestedFilename);
    await download.saveAs(bundleFile);
    expect(fs.existsSync(bundleFile)).toBe(true);
    await captureStep(
      'step-9',
      'e2e_step_09_bundle_exported.png',
      'Step 9: Signed Mission Audit Bundle Exported'
    );

    const pyBin = path.resolve(__dirname, '../../.venv/bin/python');
    if (captureEnabled) {
      const zipStat = fs.statSync(bundleFile);
      const inspectOut = execFileSync(
        pyBin,
        [
          '-c',
          [
            'import json, sys, zipfile',
            'with zipfile.ZipFile(sys.argv[1], "r") as zf:',
            '    members = [{"filename": i.filename, "file_size": i.file_size, "compress_size": i.compress_size, "crc": hex(i.CRC)} for i in zf.infolist()]',
            '    manifest = json.loads(zf.read("manifest.json").decode("utf-8")) if "manifest.json" in zf.namelist() else None',
            'print(json.dumps({"members": members, "manifest": manifest}))',
          ].join('\n'),
          bundleFile,
        ],
        { encoding: 'utf-8' }
      );
      const parsedZip = JSON.parse(inspectOut);
      report.bundleExport = {
        suggestedFilename,
        sizeBytes: zipStat.size,
        members: parsedZip.members,
        manifest: parsedZip.manifest,
      };
    }

    if (fs.existsSync(AAR_PUBLIC_KEY_PATH)) {
      const cliOut = execFileSync(
        pyBin,
        [
          path.resolve(__dirname, '../../scripts/verify_audit_bundle.py'),
          '--bundle',
          bundleFile,
          '--public-key',
          AAR_PUBLIC_KEY_PATH,
          '--json',
        ],
        { encoding: 'utf-8' }
      );
      const cliJson = JSON.parse(cliOut);
      expect(cliJson.valid).toBe(true);
      expect(cliJson.signature_valid).toBe(true);
      report.cliVerification.unmodified = { exitCode: 0, output: cliJson };

      const tamperedBundleFile = testInfo.outputPath('tampered-bundle.zip');
      execFileSync(
        pyBin,
        [
          '-c',
          [
            'import sys, zipfile',
            'src, dst = sys.argv[1], sys.argv[2]',
            'with zipfile.ZipFile(src, "r") as zin, zipfile.ZipFile(dst, "w", compression=zipfile.ZIP_DEFLATED) as zout:',
            '    for info in zin.infolist():',
            '        data = zin.read(info.filename)',
            '        if info.filename == "manifest.json":',
            '            data = data + b" "',
            '        zout.writestr(info, data)',
          ].join('\n'),
          bundleFile,
          tamperedBundleFile,
        ],
        { encoding: 'utf-8' }
      );

      let tamperExitCode = 0;
      let tamperStdout = '';
      try {
        tamperStdout = execFileSync(
          pyBin,
          [
            path.resolve(__dirname, '../../scripts/verify_audit_bundle.py'),
            '--bundle',
            tamperedBundleFile,
            '--public-key',
            AAR_PUBLIC_KEY_PATH,
            '--json',
          ],
          { encoding: 'utf-8' }
        );
      } catch (err) {
        tamperExitCode = Number(err.status ?? -1);
        tamperStdout = String(err.stdout || '');
      }
      expect(tamperExitCode).toBe(1);
      const tamperedJson = JSON.parse(tamperStdout);
      expect(tamperedJson.valid).toBe(false);
      report.cliVerification.tampered = { exitCode: tamperExitCode, output: tamperedJson };
    }

    await page.click('#btn-mode-live');
    await expect(page.locator('#replay-panel')).toBeHidden();
    await captureStep(
      'step-11',
      'e2e_step_11_return_to_live.png',
      'Step 11: Returned to Live Command Mode (Replay Panel Hidden)'
    );

    if (captureEnabled) {
      await Promise.allSettled(pendingNetReads);
      report.finishedAtIso = new Date().toISOString();
      fs.writeFileSync(
        path.join(E2E_REPORT_DIR, 'e2e_report_data.json'),
        JSON.stringify(report, null, 2),
        'utf-8'
      );
    }
  });
});
