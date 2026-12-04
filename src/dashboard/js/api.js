/* API interactions */

const API_BASE = "http://localhost:8000/api/v1";

/**
 * Fetch available swarms to populate the select dropdown.
 */
async function fetchSwarms() {
    try {
        const res = await fetch(`${API_BASE}/swarms`, { headers: window.authManager.getAuthHeader() });
        if (res.status === 401) { window.authManager.clearSession(); throw new Error("Unauthorized"); }
        if (!res.ok) throw new Error("Failed to fetch swarms");
        const json = await res.json();
        return { swarms: json.swarms || json.data || [] };
    } catch (e) {
        console.error(e);
        return { swarms: [] };
    }
}

/**
 * Submit a SMEAC order to a specific swarm.
 */
async function submitSmeac(swarmId, orderData) {
    try {
        const payload = { project_id: getActiveProjectId(), ...orderData };
        const res = await fetch(`${API_BASE}/swarms/${swarmId}/orders`, {
            method: 'POST',
            headers: {
                'Content-Type': 'application/json',
                ...window.authManager.getAuthHeader()
            },
            body: JSON.stringify(payload)
        });
        
        if (res.status === 401) { window.authManager.clearSession(); throw new Error("Unauthorized"); }
        if (!res.ok) {
            const err = await res.json();
            throw new Error(err.error || err.detail || "Submission failed");
        }
        
        const json = await res.json();
        return json.data || json;
    } catch (e) {
        console.error(e);
        throw e;
    }
}

/**
 * Poll for HITL decisions.
 */
async function checkPendingHitl(swarmId) {
    try {
        const res = await fetch(`${API_BASE}/swarms/${swarmId}/hitl/pending`, { headers: window.authManager.getAuthHeader() });
        if (res.status === 401) { window.authManager.clearSession(); throw new Error("Unauthorized"); }
        if (!res.ok) return { pending: [] };
        const json = await res.json();
        return { pending: json.pending || json.data || [] };
    } catch (e) {
        return { pending: [] };
    }
}

/**
 * Fetch latest MQTT-ingested telemetry state via central ISC API facade.
 */
async function fetchTelemetry(swarmId) {
    try {
        const res = await fetch(`${API_BASE}/swarms/${swarmId}/telemetry`, { headers: window.authManager.getAuthHeader() });
        if (res.status === 401) { window.authManager.clearSession(); throw new Error("Unauthorized"); }
        if (!res.ok) throw new Error("Failed to fetch telemetry");
        const json = await res.json();
        if (json && Array.isArray(json.drones)) {
            return json;
        }
        const pos = json.position || {};
        return {
            drones: [
                {
                    id: `${swarmId}-drone-1`,
                    status: json.status || 'unknown',
                    battery_pct: json.battery !== undefined ? json.battery : null,
                    position: {
                        lat: pos.lat ?? null,
                        lng: pos.lng ?? pos.lon ?? null,
                        alt_m: pos.alt ?? pos.alt_m ?? null
                    },
                    heading: json.heading ?? 0,
                    speed: json.speed || 0,
                    current_mission: json.status || 'patrol'
                }
            ]
        };
    } catch (e) {
        console.error(e);
        return { drones: [] };
    }
}

/**
 * Provision a new swarm instance.
 */
async function createSwarm(swarmData) {
    try {
        const res = await fetch(`${API_BASE}/swarms`, {
            method: 'POST',
            headers: {
                'Content-Type': 'application/json',
                ...window.authManager.getAuthHeader()
            },
            body: JSON.stringify(swarmData)
        });
        if (res.status === 401) { window.authManager.clearSession(); throw new Error("Unauthorized"); }
        if (!res.ok) {
            const err = await res.json().catch(() => ({}));
            throw new Error(err.error || err.detail || "Failed to create swarm");
        }
        const json = await res.json();
        return json.data || json;
    } catch (e) {
        console.error(e);
        throw e;
    }
}

/**
 * Get status of an existing order.
 */
async function getOrderStatus(swarmId, orderId) {
    try {
        const res = await fetch(`${API_BASE}/swarms/${swarmId}/orders/${orderId}`, {
            headers: window.authManager.getAuthHeader()
        });
        if (res.status === 401) { window.authManager.clearSession(); throw new Error("Unauthorized"); }
        if (!res.ok) {
            const err = await res.json().catch(() => ({}));
            throw new Error(err.error || err.detail || "Failed to fetch order status");
        }
        const json = await res.json();
        return json.data || json;
    } catch (e) {
        console.error(e);
        throw e;
    }
}

function getActiveProjectId() {
    const el = document.getElementById('project-id-input');
    const val = el && el.value ? el.value.trim() : '';
    return val || 'default-theater';
}

async function fetchThreats(projectId = getActiveProjectId(), includeInactive = false) {
    try {
        const params = new URLSearchParams({ project_id: projectId, include_inactive: String(includeInactive) });
        const res = await fetch(`${API_BASE}/threats?${params.toString()}`, { headers: window.authManager.getAuthHeader() });
        if (res.status === 401) { window.authManager.clearSession(); throw new Error("Unauthorized"); }
        if (!res.ok) throw new Error("Failed to fetch threats");
        const json = await res.json();
        const data = json.data || {};
        return {
            threats: data.threats || [],
            meta: json.meta || {}
        };
    } catch (e) {
        console.error(e);
        return { threats: [], meta: {} };
    }
}

async function createThreat(threatPayload) {
    const payload = { project_id: getActiveProjectId(), ...threatPayload };
    const res = await fetch(`${API_BASE}/threats`, {
        method: 'POST',
        headers: {
            'Content-Type': 'application/json',
            ...window.authManager.getAuthHeader()
        },
        body: JSON.stringify(payload)
    });
    if (res.status === 401) { window.authManager.clearSession(); throw new Error("Unauthorized"); }
    if (!res.ok) {
        const err = await res.json().catch(() => ({}));
        throw new Error(err.detail || err.error || "Failed to create threat");
    }
    const json = await res.json();
    return json.data || json;
}

async function deactivateThreat(threatId, reason, projectId = getActiveProjectId()) {
    const res = await fetch(`${API_BASE}/threats/${encodeURIComponent(threatId)}/deactivate`, {
        method: 'PATCH',
        headers: {
            'Content-Type': 'application/json',
            ...window.authManager.getAuthHeader()
        },
        body: JSON.stringify({ project_id: projectId, reason })
    });
    if (res.status === 401) { window.authManager.clearSession(); throw new Error("Unauthorized"); }
    if (!res.ok) {
        const err = await res.json().catch(() => ({}));
        throw new Error(err.detail || err.error || "Failed to deactivate threat");
    }
    const json = await res.json();
    return json.data || json;
}

async function fetchTargets(projectId = getActiveProjectId()) {
    try {
        const params = new URLSearchParams({ project_id: projectId });
        const res = await fetch(`${API_BASE}/targets?${params.toString()}`, { headers: window.authManager.getAuthHeader() });
        if (res.status === 401) { window.authManager.clearSession(); throw new Error("Unauthorized"); }
        if (!res.ok) return [];
        const json = await res.json();
        return (json.data && json.data.items) || [];
    } catch (e) {
        console.error(e);
        return [];
    }
}

async function fetchTargetLineage(targetId, projectId = getActiveProjectId()) {
    const params = new URLSearchParams({ project_id: projectId });
    const res = await fetch(`${API_BASE}/targets/${encodeURIComponent(targetId)}/lineage?${params.toString()}`, {
        headers: window.authManager.getAuthHeader()
    });
    if (res.status === 401) { window.authManager.clearSession(); throw new Error("Unauthorized"); }
    if (!res.ok) {
        const err = await res.json().catch(() => ({}));
        throw new Error(err.detail || err.error || "Failed to load target lineage");
    }
    const json = await res.json();
    return json.data || json;
}

async function reviewTarget(targetId, action, splitEventId = null, projectId = getActiveProjectId()) {
    const res = await fetch(`${API_BASE}/targets/${encodeURIComponent(targetId)}/review`, {
        method: 'POST',
        headers: {
            'Content-Type': 'application/json',
            ...window.authManager.getAuthHeader()
        },
        body: JSON.stringify({
            project_id: projectId,
            action,
            split_event_id: splitEventId
        })
    });
    if (res.status === 401) { window.authManager.clearSession(); throw new Error("Unauthorized"); }
    if (!res.ok) {
        const err = await res.json().catch(() => ({}));
        throw new Error(err.detail || err.error || "Failed to submit target review");
    }
    const json = await res.json();
    return json.data || json;
}

async function fetchSnapshotBlobUrl(proxyUrl) {
    if (typeof proxyUrl !== "string" || !proxyUrl.startsWith("/api/v1/")) {
        throw new Error("Invalid snapshot proxy URL");
    }
    const origin = API_BASE.replace(/\/api\/v1$/, "");
    const res = await fetch(`${origin}${proxyUrl}`, { headers: window.authManager.getAuthHeader() });
    if (res.status === 401) { window.authManager.clearSession(); throw new Error("Unauthorized"); }
    if (!res.ok) return null;
    const blob = await res.blob();
    return URL.createObjectURL(blob);
}

async function fetchAar(queryType = 'summary', swarmId = null, projectId = getActiveProjectId()) {
    const params = new URLSearchParams({ project_id: projectId, query_type: queryType });
    if (swarmId) params.set('swarm_id', swarmId);
    const res = await fetch(`${API_BASE}/analytics/aar?${params.toString()}`, {
        headers: window.authManager.getAuthHeader()
    });
    if (res.status === 401) { window.authManager.clearSession(); throw new Error("Unauthorized"); }
    if (!res.ok) {
        const err = await res.json().catch(() => ({}));
        throw new Error(err.detail || err.error || "Failed to fetch AAR report");
    }
    const json = await res.json();
    return json.data || json;
}

async function draftSmeacWithCopilot(commanderIntent, projectId = getActiveProjectId()) {
    const res = await fetch(`${API_BASE}/smeac/draft`, {
        method: 'POST',
        headers: {
            'Content-Type': 'application/json',
            ...window.authManager.getAuthHeader()
        },
        body: JSON.stringify({
            project_id: projectId,
            commander_intent: commanderIntent,
            include_aar_context: true,
            include_threat_context: true
        })
    });
    if (res.status === 401) { window.authManager.clearSession(); throw new Error("Unauthorized"); }
    if (!res.ok) {
        const err = await res.json().catch(() => ({}));
        throw new Error(err.detail || err.error || "Copilot draft generation failed");
    }
    const json = await res.json();
    return { draft: json.data, meta: json.meta || {} };
}

async function fetchCorridorSurveys(swarmId, projectId = getActiveProjectId()) {
    if (!swarmId) return { surveys: [] };
    try {
        const params = new URLSearchParams({ project_id: projectId });
        const res = await fetch(
            `${API_BASE}/swarms/${encodeURIComponent(swarmId)}/corridor-surveys?${params.toString()}`,
            { headers: window.authManager.getAuthHeader() }
        );
        if (res.status === 401) { window.authManager.clearSession(); throw new Error("Unauthorized"); }
        if (!res.ok) return { surveys: [] };
        const json = await res.json();
        return { surveys: json.data || [] };
    } catch (e) {
        console.error(e);
        return { surveys: [] };
    }
}

async function fetchCorridorSurveyReport(swarmId, surveyId, projectId = getActiveProjectId()) {
    const params = new URLSearchParams({ project_id: projectId });
    const res = await fetch(
        `${API_BASE}/swarms/${encodeURIComponent(swarmId)}/corridor-surveys/${encodeURIComponent(surveyId)}?${params.toString()}`,
        { headers: window.authManager.getAuthHeader() }
    );
    if (res.status === 401) { window.authManager.clearSession(); throw new Error("Unauthorized"); }
    if (!res.ok) {
        const err = await res.json().catch(() => ({}));
        throw new Error(err.detail || err.error || "Failed to fetch corridor survey report");
    }
    const json = await res.json();
    return json.data || json;
}

async function _postCorridorOverride(swarmId, surveyId, actionPath, rationale = null, projectId = getActiveProjectId()) {
    const params = new URLSearchParams({ project_id: projectId });
    const res = await fetch(
        `${API_BASE}/swarms/${encodeURIComponent(swarmId)}/corridor-surveys/${encodeURIComponent(surveyId)}/${actionPath}?${params.toString()}`,
        {
            method: 'POST',
            headers: {
                'Content-Type': 'application/json',
                ...window.authManager.getAuthHeader()
            },
            body: JSON.stringify({ rationale })
        }
    );
    if (res.status === 401) { window.authManager.clearSession(); throw new Error("Unauthorized"); }
    if (!res.ok) {
        const err = await res.json().catch(() => ({}));
        throw new Error(err.detail || err.error || `Corridor ${actionPath} failed`);
    }
    const json = await res.json();
    return json.data || json;
}

async function recallCorridorSurvey(swarmId, surveyId, rationale = null, projectId = getActiveProjectId()) {
    return _postCorridorOverride(swarmId, surveyId, 'recall', rationale, projectId);
}

async function emergencyAbortCorridorSurvey(swarmId, surveyId, rationale = null, projectId = getActiveProjectId()) {
    return _postCorridorOverride(swarmId, surveyId, 'emergency-abort', rationale, projectId);
}

async function fetchAarReplay(payload = {}) {
    const projectId = payload.project_id || getActiveProjectId();
    const res = await fetch(`${API_BASE}/analytics/aar`, {
        method: 'POST',
        headers: {
            'Content-Type': 'application/json',
            ...window.authManager.getAuthHeader()
        },
        body: JSON.stringify({
            project_id: projectId,
            query_type: payload.query_type || 'track',
            swarm_id: payload.swarm_id || null,
            drone_id: payload.drone_id || null,
            from_ts: payload.from_ts || null,
            to_ts: payload.to_ts || null,
            limit: payload.limit || 5000,
            bucket_seconds: payload.bucket_seconds || 5,
            categories: payload.categories || null,
            skew_threshold_s: payload.skew_threshold_s || 2.0,
            gap_seconds: payload.gap_seconds || 60.0
        })
    });
    if (res.status === 401) { window.authManager.clearSession(); throw new Error("Unauthorized"); }
    if (!res.ok) {
        const err = await res.json().catch(() => ({}));
        throw new Error(err.detail || err.error || "Replay query failed");
    }
    const json = await res.json();
    return json.data || json;
}

async function fetchReplayWindows({ projectId = getActiveProjectId(), swarmId = null, gapSeconds = 60.0 } = {}) {
    return fetchAarReplay({
        project_id: projectId,
        query_type: 'windows',
        swarm_id: swarmId,
        gap_seconds: gapSeconds,
        limit: 100
    });
}

async function fetchArchivalStatus(projectId = getActiveProjectId()) {
    const params = new URLSearchParams();
    if (projectId) params.set('project_id', projectId);
    const res = await fetch(`${API_BASE}/analytics/archival/status?${params.toString()}`, {
        headers: window.authManager.getAuthHeader()
    });
    if (res.status === 401) { window.authManager.clearSession(); throw new Error("Unauthorized"); }
    if (!res.ok) {
        const err = await res.json().catch(() => ({}));
        throw new Error(err.detail || err.error || "Failed to fetch archival status");
    }
    const json = await res.json();
    return json.data || json;
}

async function fetchReplayCorridors({ projectId = getActiveProjectId(), swarmId = null, fromTs = null, toTs = null } = {}) {
    const params = new URLSearchParams({ project_id: projectId });
    if (swarmId) params.set('swarm_id', swarmId);
    if (fromTs) params.set('from_ts', fromTs);
    if (toTs) params.set('to_ts', toTs);
    const res = await fetch(`${API_BASE}/analytics/replay/corridors?${params.toString()}`, {
        headers: window.authManager.getAuthHeader()
    });
    if (res.status === 401) { window.authManager.clearSession(); throw new Error("Unauthorized"); }
    if (!res.ok) {
        const err = await res.json().catch(() => ({}));
        throw new Error(err.detail || err.error || "Failed to fetch corridor replay overlays");
    }
    const json = await res.json();
    return json.data || json;
}

async function exportAarBundle({
    projectId = getActiveProjectId(),
    swarmId = null,
    droneId = null,
    fromTs,
    toTs
} = {}) {
    const res = await fetch(`${API_BASE}/analytics/aar/export`, {
        method: 'POST',
        headers: {
            'Content-Type': 'application/json',
            ...window.authManager.getAuthHeader()
        },
        body: JSON.stringify({
            project_id: projectId,
            swarm_id: swarmId || null,
            drone_id: droneId || null,
            from_ts: fromTs,
            to_ts: toTs
        })
    });
    if (res.status === 401) { window.authManager.clearSession(); throw new Error("Unauthorized"); }
    if (!res.ok) {
        const err = await res.json().catch(() => ({}));
        throw new Error(err.detail || err.error || `Audit bundle export failed (${res.status})`);
    }
    const blob = await res.blob();
    const disp = res.headers.get('Content-Disposition') || '';
    const match = disp.match(/filename="([^"]+)"/);
    const rawName = match ? match[1] : `isc-audit-bundle-${Date.now()}.zip`;
    const baseName = rawName.split(/[\\/]/).pop() || `isc-audit-bundle-${Date.now()}.zip`;
    const filename = baseName.replace(/[^A-Za-z0-9._-]/g, '_');
    return {
        blob,
        filename,
        bundleId: res.headers.get('X-Bundle-Id') || '',
        keyId: res.headers.get('X-Bundle-Key-Id') || ''
    };
}

window.ApiClient = Object.assign(window.ApiClient || {}, {
    getActiveProjectId,
    fetchSwarms,
    createSwarm,
    submitSmeac,
    getOrderStatus,
    checkPendingHitl,
    fetchTelemetry,
    fetchThreats,
    createThreat,
    deactivateThreat,
    fetchTargets,
    fetchTargetLineage,
    reviewTarget,
    fetchSnapshotBlobUrl,
    fetchAar,
    fetchAarReplay,
    fetchReplayWindows,
    fetchAarWindows: fetchReplayWindows,
    fetchArchivalStatus,
    fetchReplayCorridors,
    exportAarBundle,
    draftSmeacWithCopilot,
    fetchCorridorSurveys,
    fetchCorridorSurveyReport,
    recallCorridorSurvey,
    emergencyAbortCorridorSurvey
});
