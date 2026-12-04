/* Synchronized Multi-Drone Mission Replay Controller */

const _REPLAY_PREFETCH_MAX_CACHE = 6;
const _REPLAY_CHUNK_SPAN_MS = 10 * 60 * 1000;
const _inFlightPrefetchKeys = new Set();
let _discoverRequestSeq = 0;

const _replayState = {
    mode: 'live',
    projectId: 'default-theater',
    windows: [],
    fromMs: null,
    toMs: null,
    cursorMs: null,
    bucketSeconds: 5,
    playing: false,
    playbackRate: 1,
    rafId: null,
    lastRafTs: null,
    layers: {
        tracks: true,
        detections: true,
        hitl: true,
        c2: true,
        corridor: true
    },
    tracksByDrone: new Map(), // drone_id -> sorted Array<{ tsMs, lat, lon, alt_m, heading_deg, speed_ms, battery_pct, flight_status, swarm_id }>
    events: [],
    corridors: [],
    selectedDroneId: null,
    selectedEventId: null,
    prefetchedWindows: new Map(), // cacheKey -> { tracksByDrone, events, objectUrls }
    objectUrls: [],
    onModeChange: null,
    onSwitchToLiveHitl: null
};

function _getEl(id) {
    return document.getElementById(id);
}

function _parseMs(iso) {
    if (!iso) return null;
    const ms = Date.parse(String(iso));
    return Number.isFinite(ms) ? ms : null;
}

function _fmtUtc(ms) {
    if (!Number.isFinite(ms)) return '--';
    return new Date(ms).toISOString();
}

function _revokeReplayObjectUrls() {
    for (const url of _replayState.objectUrls) {
        try {
            URL.revokeObjectURL(url);
        } catch (_e) {
            // ignore
        }
    }
    _replayState.objectUrls = [];
}

function _lerpAngleDeg(a0, a1, t) {
    const start = ((Number(a0) || 0) % 360 + 360) % 360;
    const end = ((Number(a1) || 0) % 360 + 360) % 360;
    const delta = ((end - start + 540) % 360) - 180;
    return (start + delta * t + 360) % 360;
}

function _interpolateDroneState(points, targetMs, bucketSeconds) {
    if (!Array.isArray(points) || points.length === 0) return null;
    const staleThresholdMs = 10000;
    const maxWindowMs = Math.max(Number(bucketSeconds || 5) * 60000, 300000);

    if (targetMs < points[0].tsMs) return null;
    const last = points[points.length - 1];
    if (targetMs >= last.tsMs) {
        const ageMs = targetMs - last.tsMs;
        if (ageMs > maxWindowMs) return null;
        return { ...last, stale: ageMs > staleThresholdMs };
    }

    let lo = 0;
    let hi = points.length - 1;
    while (lo < hi) {
        const mid = (lo + hi + 1) >> 1;
        if (points[mid].tsMs <= targetMs) {
            lo = mid;
        } else {
            hi = mid - 1;
        }
    }

    const p0 = points[lo];
    const p1 = points[lo + 1];
    if (!p1 || p1.tsMs <= p0.tsMs) return { ...p0, stale: (targetMs - p0.tsMs) > staleThresholdMs };
    if (p1.tsMs - p0.tsMs > staleThresholdMs && targetMs - p0.tsMs > staleThresholdMs) {
        return { ...p0, tsMs: targetMs, stale: true };
    }

    const span = p1.tsMs - p0.tsMs;
    const ratio = span > 0 ? Math.max(0, Math.min(1, (targetMs - p0.tsMs) / span)) : 0;
    return {
        drone_id: p0.drone_id,
        swarm_id: p0.swarm_id,
        tsMs: targetMs,
        lat: p0.lat + (p1.lat - p0.lat) * ratio,
        lon: p0.lon + (p1.lon - p0.lon) * ratio,
        alt_m: p0.alt_m + (p1.alt_m - p0.alt_m) * ratio,
        heading_deg: _lerpAngleDeg(p0.heading_deg, p1.heading_deg, ratio),
        speed_ms: p0.speed_ms + (p1.speed_ms - p0.speed_ms) * ratio,
        battery_pct: p0.battery_pct + (p1.battery_pct - p0.battery_pct) * ratio,
        flight_status: p0.flight_status,
        stale: false
    };
}

function _indexTrackRows(rows) {
    const byDrone = new Map();
    for (const r of rows || []) {
        const droneId = r.drone_id ? String(r.drone_id) : null;
        const tsMs = _parseMs(r.bucket_ts || r.source_ts || r.timestamp);
        if (!droneId || tsMs === null || r.lat == null || r.lon == null) continue;
        if (!byDrone.has(droneId)) byDrone.set(droneId, []);
        byDrone.get(droneId).push({
            drone_id: droneId,
            swarm_id: r.swarm_id || '',
            tsMs,
            lat: Number(r.lat),
            lon: Number(r.lon),
            alt_m: Number(r.alt_m ?? 0),
            heading_deg: Number(r.heading_deg ?? 0),
            speed_ms: Number(r.speed_ms ?? 0),
            battery_pct: Number(r.battery_pct ?? 0),
            flight_status: r.flight_status || 'unknown'
        });
    }
    for (const pts of byDrone.values()) {
        pts.sort((a, b) => a.tsMs - b.tsMs);
    }
    return byDrone;
}

function _eventVisibleForLayers(ev) {
    const cat = String(ev?.category || '');
    if (cat === 'detection') return _replayState.layers.detections;
    if (cat === 'hitl') return _replayState.layers.hitl;
    if (cat === 'corridor') return _replayState.layers.corridor;
    if (cat === 'order' || cat === 'command' || cat === 'verdict') return _replayState.layers.c2;
    return true;
}

function _getVisibleEvents() {
    return (_replayState.events || []).filter(_eventVisibleForLayers);
}

function _cachePrefetch(cacheKey, payload) {
    if (_replayState.prefetchedWindows.has(cacheKey)) {
        _replayState.prefetchedWindows.delete(cacheKey);
    }
    _replayState.prefetchedWindows.set(cacheKey, payload);
    if (_replayState.prefetchedWindows.size > _REPLAY_PREFETCH_MAX_CACHE) {
        const oldestKey = _replayState.prefetchedWindows.keys().next().value;
        _replayState.prefetchedWindows.delete(oldestKey);
    }
}

async function _prefetchWindowSlice(fromMs, toMs, bucketSeconds) {
    if (!window.ApiClient || !window.ApiClient.fetchAarReplay) return;
    if (!Number.isFinite(fromMs) || !Number.isFinite(toMs) || fromMs >= toMs) return;
    const boundedToMs = Math.min(toMs, fromMs + _REPLAY_CHUNK_SPAN_MS);
    const projectId = window.ApiClient.getActiveProjectId ? window.ApiClient.getActiveProjectId() : _replayState.projectId;
    const swarmId = (_getEl('replay-swarm-filter')?.value || '').trim() || null;
    const droneId = (_getEl('replay-drone-filter')?.value || '').trim() || null;
    const cacheKey = `${projectId}|${swarmId || ''}|${droneId || ''}|${fromMs}|${boundedToMs}|${bucketSeconds}`;
    if (_replayState.prefetchedWindows.has(cacheKey) || _inFlightPrefetchKeys.has(cacheKey)) return;

    _inFlightPrefetchKeys.add(cacheKey);
    try {
        const [trackRes, timelineRes] = await Promise.all([
            window.ApiClient.fetchAarReplay({
                project_id: projectId,
                query_type: 'track',
                swarm_id: swarmId,
                drone_id: droneId,
                from_ts: new Date(fromMs).toISOString(),
                to_ts: new Date(boundedToMs).toISOString(),
                bucket_seconds: bucketSeconds,
                limit: 5000
            }),
            window.ApiClient.fetchAarReplay({
                project_id: projectId,
                query_type: 'timeline',
                swarm_id: swarmId,
                drone_id: droneId,
                from_ts: new Date(fromMs).toISOString(),
                to_ts: new Date(boundedToMs).toISOString(),
                limit: 5000
            })
        ]);
        _cachePrefetch(cacheKey, {
            tracksByDrone: _indexTrackRows(trackRes.rows || []),
            events: timelineRes.rows || []
        });
    } catch (_e) {
        // Non-fatal speculative prefetch
    } finally {
        _inFlightPrefetchKeys.delete(cacheKey);
    }
}

function _buildAndRenderFrame(targetMs) {
    if (!window.MapController || typeof window.MapController.renderReplayFrame !== 'function') return;

    const drones = [];
    const trails = {};
    if (_replayState.layers.tracks) {
        for (const [droneId, pts] of _replayState.tracksByDrone.entries()) {
            const state = _interpolateDroneState(pts, targetMs, _replayState.bucketSeconds);
            if (state) {
                drones.push(state);
            }
            const trail = [];
            for (const pt of pts) {
                if (pt.tsMs <= targetMs) {
                    trail.push([pt.lat, pt.lon]);
                } else {
                    break;
                }
            }
            trails[droneId] = trail;
        }
    }

    window.MapController.renderReplayFrame({
        drones,
        trails,
        selectedDroneId: _replayState.selectedDroneId,
        onSelectDrone: (droneId) => {
            _replayState.selectedDroneId = droneId;
            _buildAndRenderFrame(_replayState.cursorMs);
        }
    });

    if (typeof window.MapController.renderReplayDetections === 'function') {
        const detections = _replayState.layers.detections
            ? (_replayState.events || []).filter((e) => e.category === 'detection')
            : [];
        window.MapController.renderReplayDetections(detections, {
            cursorMs: targetMs,
            selectedEventId: _replayState.selectedEventId,
            onSelect: (det) => selectEvent(det)
        });
    }

    if (typeof window.MapController.renderReplayCorridor === 'function') {
        window.MapController.renderReplayCorridor(
            _replayState.layers.corridor ? _replayState.corridors : [],
            targetMs
        );
    }
    if (window.CorridorController && typeof window.CorridorController.renderReplayState === 'function') {
        window.CorridorController.renderReplayState(
            _replayState.layers.corridor ? _replayState.corridors : [],
            targetMs
        );
    }

    const srcEl = _getEl('replay-cursor-source-ts');
    const ingEl = _getEl('replay-cursor-ingest-ts');
    if (srcEl) srcEl.textContent = `SRC: ${_fmtUtc(targetMs)}`;
    if (ingEl && !_replayState.selectedEventId) {
        ingEl.textContent = `ING: ${_fmtUtc(targetMs)}`;
    }
}

function _renderTimelineList() {
    const listEl = _getEl('replay-timeline-list');
    if (!listEl) return;

    const visible = _getVisibleEvents();
    if (visible.length === 0) {
        const empty = document.createElement('li');
        empty.className = 'roster-table__empty';
        empty.textContent = 'No timeline events matching selected layers';
        listEl.replaceChildren(empty);
        return;
    }

    const items = visible.map((ev) => {
        const li = document.createElement('li');
        li.className = ev.event_id === _replayState.selectedEventId
            ? 'replay-timeline-item replay-timeline-item--active'
            : 'replay-timeline-item';

        const hdr = document.createElement('div');
        const catStrong = document.createElement('strong');
        catStrong.textContent = `[${String(ev.category || '').toUpperCase()}:${ev.event_type}] `;
        hdr.appendChild(catStrong);

        const tsText = document.createTextNode(
            `SRC ${ev.source_ts || ''} | Actor: ${ev.actor_id || 'system'}`
        );
        hdr.appendChild(tsText);

        if (ev.clock_skew_flagged) {
            const skewBadge = document.createElement('span');
            skewBadge.className = 'replay-skew-badge';
            skewBadge.textContent = `SKEW ${Number(ev.skew_s || 0).toFixed(2)}s`;
            hdr.appendChild(skewBadge);
        }
        if (ev.replayed) {
            const ddilBadge = document.createElement('span');
            ddilBadge.className = 'replay-skew-badge';
            ddilBadge.textContent = 'DDIL';
            hdr.appendChild(ddilBadge);
        }

        const sub = document.createElement('div');
        sub.style.color = '#94a3b8';
        sub.textContent = ev.summary || '';

        li.append(hdr, sub);
        li.addEventListener('click', () => selectEvent(ev, { seekCursor: true }));
        return li;
    });
    listEl.replaceChildren(...items);
}

function selectEvent(ev, { seekCursor = false } = {}) {
    if (!ev) return;
    _replayState.selectedEventId = ev.event_id;
    _revokeReplayObjectUrls();

    if (seekCursor) {
        const evMs = _parseMs(ev.source_ts);
        if (evMs !== null) {
            scrubTo(evMs);
        }
    } else {
        _buildAndRenderFrame(_replayState.cursorMs);
    }
    _renderTimelineList();

    const ingEl = _getEl('replay-cursor-ingest-ts');
    if (ingEl && ev.ingest_ts) {
        ingEl.textContent = `ING: ${ev.ingest_ts}`;
    }

    if (ev.lat != null && ev.lon != null && window.MapController && typeof window.MapController.focusMapPoint === 'function') {
        window.MapController.focusMapPoint(ev.lat, ev.lon);
    }

    const bodyEl = _getEl('replay-inspector-body');
    if (!bodyEl) return;

    const wrap = document.createElement('div');

    const title = document.createElement('div');
    title.style.fontWeight = '600';
    title.style.marginBottom = '0.35rem';
    title.textContent = `${ev.event_type} (${ev.category}) — ${ev.event_id}`;
    wrap.appendChild(title);

    const metaRows = [
        ['Summary', ev.summary || ''],
        ['Source TS', String(ev.source_ts || '--')],
        ['Ingest TS', String(ev.ingest_ts || '--')],
        ['Skew', `${Number(ev.skew_s || 0).toFixed(3)}s${ev.clock_skew_flagged ? ' (FLAGGED > threshold)' : ''}`],
        ['DDIL Replayed', ev.replayed ? 'Yes' : 'No'],
        ['Actor', `${ev.actor_id || 'unknown'} (${ev.actor_type || 'system'})`],
        ['Swarm / Drone', `${ev.swarm_id || 'n/a'} / ${ev.drone_id || 'n/a'}`]
    ];

    if (ev.order_id) metaRows.push(['Order ID', ev.order_id]);
    if (ev.command_id) metaRows.push(['Command ID', ev.command_id]);
    if (ev.detection_event_id) metaRows.push(['Detection ID', ev.detection_event_id]);
    if (ev.target_id) metaRows.push(['Target ID', ev.target_id]);
    if (ev.survey_id) metaRows.push(['Survey ID', ev.survey_id]);

    const details = ev.details && typeof ev.details === 'object' ? ev.details : {};
    if (details.decision) metaRows.push(['Decision', String(details.decision)]);
    if (details.rationale) metaRows.push(['Rationale', String(details.rationale)]);
    if (details.override_justification) metaRows.push(['Override Rationale', String(details.override_justification)]);
    if (details.ruleset_hash) metaRows.push(['Ruleset Hash', String(details.ruleset_hash)]);
    if (details.ir_hash) metaRows.push(['IR Hash', String(details.ir_hash)]);
    if (details.proof_ref) metaRows.push(['Proof Ref', String(details.proof_ref)]);

    for (const [k, v] of metaRows) {
        const line = document.createElement('div');
        const lbl = document.createElement('strong');
        lbl.textContent = `${k}: `;
        line.append(lbl, document.createTextNode(String(v)));
        wrap.appendChild(line);
    }

    if (ev.target_id && window.MapController && typeof window.MapController.openTargetLineageModal === 'function') {
        const lineageBtn = document.createElement('button');
        lineageBtn.type = 'button';
        lineageBtn.className = 'btn btn--secondary btn--sm';
        lineageBtn.style.marginTop = '0.45rem';
        lineageBtn.style.marginRight = '0.45rem';
        lineageBtn.textContent = 'Open Target Lineage';
        lineageBtn.addEventListener('click', () => {
            window.MapController.openTargetLineageModal(ev.target_id, null, {
                highlightEventId: ev.detection_event_id || ev.event_id,
                cursorTs: _fmtUtc(_replayState.cursorMs)
            });
        });
        wrap.appendChild(lineageBtn);
    }

    if (ev.snapshot_proxy_url && window.ApiClient && typeof window.ApiClient.fetchSnapshotBlobUrl === 'function') {
        const snapBox = document.createElement('div');
        snapBox.style.marginTop = '0.5rem';
        const loading = document.createElement('span');
        loading.style.color = '#94a3b8';
        loading.textContent = 'Loading archived snapshot…';
        snapBox.appendChild(loading);
        wrap.appendChild(snapBox);

        window.ApiClient.fetchSnapshotBlobUrl(ev.snapshot_proxy_url)
            .then((blobUrl) => {
                if (!blobUrl) {
                    loading.textContent = 'Snapshot unavailable in MinIO archive';
                    return;
                }
                if (ev.event_id !== _replayState.selectedEventId || _replayState.mode !== 'replay') {
                    try {
                        URL.revokeObjectURL(blobUrl);
                    } catch (_e) {
                        // ignore
                    }
                    return;
                }
                _replayState.objectUrls.push(blobUrl);
                const img = document.createElement('img');
                img.src = blobUrl;
                img.alt = `Archived snapshot ${ev.event_id}`;
                img.style.maxWidth = '100%';
                img.style.maxHeight = '160px';
                img.style.borderRadius = '4px';
                img.style.border = '1px solid #334155';
                snapBox.replaceChildren(img);
            })
            .catch(() => {
                loading.textContent = 'Failed loading archived snapshot';
            });
    }

    bodyEl.replaceChildren(wrap);
}

function stepEvent(direction) {
    pause();
    const visible = _getVisibleEvents();
    if (visible.length === 0) return;

    const currentMs = _replayState.cursorMs ?? _replayState.fromMs ?? 0;
    if (direction >= 0) {
        const next = visible.find((ev) => {
            const ms = _parseMs(ev.source_ts);
            return ms !== null && (ms > currentMs || (ms === currentMs && ev.event_id !== _replayState.selectedEventId));
        }) || visible[visible.length - 1];
        selectEvent(next, { seekCursor: true });
    } else {
        const rev = [...visible].reverse();
        const prev = rev.find((ev) => {
            const ms = _parseMs(ev.source_ts);
            return ms !== null && ms < currentMs;
        }) || visible[0];
        selectEvent(prev, { seekCursor: true });
    }
}

function _syncScrubberToCursor() {
    const scrubber = _getEl('replay-scrubber');
    if (!scrubber || !Number.isFinite(_replayState.fromMs) || !Number.isFinite(_replayState.toMs)) return;
    const span = Math.max(1, _replayState.toMs - _replayState.fromMs);
    const pct = Math.max(0, Math.min(1000, Math.round(((_replayState.cursorMs - _replayState.fromMs) / span) * 1000)));
    scrubber.value = String(pct);
}

function scrubTo(targetMs) {
    if (!Number.isFinite(_replayState.fromMs) || !Number.isFinite(_replayState.toMs)) return;
    const clamped = Math.max(_replayState.fromMs, Math.min(_replayState.toMs, Number(targetMs)));
    _replayState.cursorMs = clamped;
    _syncScrubberToCursor();
    _buildAndRenderFrame(clamped);
}

function _setTransportEnabled(enabled) {
    const ids = [
        'replay-play-pause',
        'replay-step-back',
        'replay-step-fwd',
        'replay-event-prev',
        'replay-event-next',
        'replay-scrubber'
    ];
    for (const id of ids) {
        const el = _getEl(id);
        if (el) el.disabled = !enabled;
    }
}

function pause() {
    _replayState.playing = false;
    _replayState.lastRafTs = null;
    if (_replayState.rafId !== null) {
        cancelAnimationFrame(_replayState.rafId);
        _replayState.rafId = null;
    }
    const btn = _getEl('replay-play-pause');
    if (btn) btn.textContent = 'Play';
}

function _rafStep(now) {
    if (!_replayState.playing) return;
    if (_replayState.lastRafTs === null) {
        _replayState.lastRafTs = now;
    }
    const dtMs = Math.max(0, Math.min(250, now - _replayState.lastRafTs));
    _replayState.lastRafTs = now;

    const nextMs = _replayState.cursorMs + dtMs * _replayState.playbackRate;
    const span = Math.max(1, _replayState.toMs - _replayState.fromMs);
    if ((nextMs - _replayState.fromMs) / span >= 0.65) {
        _prefetchWindowSlice(_replayState.toMs, _replayState.toMs + span, _replayState.bucketSeconds);
    }

    if (nextMs >= _replayState.toMs) {
        scrubTo(_replayState.toMs);
        pause();
        return;
    }
    scrubTo(nextMs);
    _replayState.rafId = requestAnimationFrame(_rafStep);
}

function play() {
    if (!Number.isFinite(_replayState.toMs)) return;
    if (_replayState.tracksByDrone.size === 0 && _replayState.events.length === 0) return;
    if (_replayState.cursorMs >= _replayState.toMs) {
        _replayState.cursorMs = _replayState.fromMs;
    }
    _replayState.playing = true;
    _replayState.lastRafTs = null;
    const btn = _getEl('replay-play-pause');
    if (btn) btn.textContent = 'Pause';
    _replayState.rafId = requestAnimationFrame(_rafStep);
}

function togglePlayPause() {
    if (_replayState.playing) {
        pause();
    } else {
        play();
    }
}

function stepBy(direction) {
    pause();
    const stepMs = Number(_replayState.bucketSeconds || 5) * 1000;
    scrubTo((_replayState.cursorMs ?? _replayState.fromMs ?? 0) + direction * stepMs);
}

function _updateArchivalBadge(stalled, statusObj = null) {
    const badge = _getEl('replay-archival-status');
    if (!badge) return;
    if (stalled) {
        badge.className = 'replay-archival-chip replay-archival-chip--stalled';
        const err = statusObj?.last_error ? ` (${statusObj.last_error})` : '';
        badge.textContent = `Archival: STALLED${err}`;
    } else {
        badge.className = 'replay-archival-chip';
        const pend = statusObj ? ` (pending: ${statusObj.pending_count ?? 0})` : '';
        badge.textContent = `Archival: Healthy${pend}`;
    }
}

function _applyWindowToInputs(win) {
    const fromInput = _getEl('replay-from-ts');
    const toInput = _getEl('replay-to-ts');
    if (fromInput && win.window_start_ts) fromInput.value = String(win.window_start_ts);
    if (toInput && win.window_end_ts) toInput.value = String(win.window_end_ts);
}

async function discoverWindows({ selectLatest = false } = {}) {
    if (!window.ApiClient || !window.ApiClient.fetchReplayWindows) return [];
    const reqSeq = ++_discoverRequestSeq;
    const emptyEl = _getEl('replay-empty-state');
    const selectEl = _getEl('replay-window-select');
    const projectId = window.ApiClient.getActiveProjectId ? window.ApiClient.getActiveProjectId() : 'default-theater';
    const swarmFilter = (_getEl('replay-swarm-filter')?.value || '').trim() || null;

    try {
        const res = await window.ApiClient.fetchReplayWindows({ projectId, swarmId: swarmFilter, gapSeconds: 60.0 });
        if (reqSeq !== _discoverRequestSeq || _replayState.mode !== 'replay') {
            return [];
        }
        const windows = res.rows || [];
        _replayState.windows = windows;
        _replayState.projectId = projectId;

        if (selectEl) {
            const opts = [];
            const placeholder = document.createElement('option');
            placeholder.value = '';
            placeholder.textContent = windows.length ? 'Select discovered window…' : 'No historical activity found';
            opts.push(placeholder);

            windows.forEach((win, idx) => {
                const opt = document.createElement('option');
                opt.value = String(idx);
                const dronesText = Array.isArray(win.drone_ids) ? win.drone_ids.join(',') : '';
                opt.textContent = `${win.window_start_ts} (${Number(win.duration_s || 0).toFixed(0)}s | drones: ${dronesText || 'none'})`;
                opts.push(opt);
            });
            selectEl.replaceChildren(...opts);
            if (windows.length > 0 && selectLatest) {
                selectEl.value = '0';
            }
        }

        if (windows.length === 0) {
            if (emptyEl) {
                emptyEl.hidden = false;
                emptyEl.textContent = `No archived mission activity found for theater "${projectId}".`;
            }
            return [];
        }

        if (selectLatest && windows.length > 0) {
            _applyWindowToInputs(windows[0]);
            await loadWindow();
        }
        return windows;
    } catch (err) {
        if (emptyEl) {
            emptyEl.hidden = false;
            emptyEl.textContent = err.message || 'Window discovery failed';
        }
        return [];
    }
}

function _renderReplayCorridorSummary(surveys = []) {
    const container = _getEl('replay-corridor-list');
    if (!container) return;

    if (!Array.isArray(surveys) || surveys.length === 0 || !_replayState.layers.corridor) {
        const empty = document.createElement('span');
        empty.className = 'roster-table__empty';
        empty.textContent = _replayState.layers.corridor
            ? 'No overlapping corridor surveys in window'
            : 'Corridor layer hidden';
        container.replaceChildren(empty);
        return;
    }

    const blocks = surveys.map((srv) => {
        const box = document.createElement('div');
        box.style.marginBottom = '0.5rem';
        box.style.paddingBottom = '0.4rem';
        box.style.borderBottom = '1px solid #1e293b';

        const hdr = document.createElement('div');
        const strong = document.createElement('strong');
        strong.textContent = `${srv.corridor_descriptor || srv.survey_id} [${srv.phase}/${srv.status}]`;
        hdr.appendChild(strong);
        box.appendChild(hdr);

        const meta = document.createElement('div');
        meta.style.color = '#94a3b8';
        const geoMode = srv.origin_pose && srv.origin_pose.lat != null ? 'WGS84+3D' : 'Coordinate-Free 3D';
        meta.textContent = `Dist: ${Number(srv.surveyed_distance_m || 0).toFixed(1)}/${Number(srv.requested_distance_m || 0).toFixed(0)}m | Snaps: ${(srv.snapshots || []).length} | Findings: ${(srv.findings || []).length} (${geoMode})`;
        box.appendChild(meta);

        if (Array.isArray(srv.snapshots) && srv.snapshots.length > 0 && window.ApiClient?.fetchSnapshotBlobUrl) {
            const thumbRow = document.createElement('div');
            thumbRow.style.display = 'flex';
            thumbRow.style.gap = '0.35rem';
            thumbRow.style.marginTop = '0.3rem';
            thumbRow.style.overflowX = 'auto';

            for (const snap of srv.snapshots.slice(0, 6)) {
                const card = document.createElement('button');
                card.type = 'button';
                card.className = 'btn btn--secondary btn--sm';
                card.style.padding = '0.2rem 0.35rem';
                card.textContent = `#${snap.sequence_num} (${Number(snap.cumulative_distance_m || 0).toFixed(0)}m)`;
                card.addEventListener('click', () => {
                    selectEvent(
                        {
                            event_id: snap.snapshot_id,
                            category: 'corridor',
                            event_type: 'corridor_snapshot',
                            source_ts: snap.captured_at,
                            ingest_ts: snap.captured_at,
                            skew_s: 0,
                            clock_skew_flagged: false,
                            actor_id: srv.lead_scout_drone_id || 'lead-scout',
                            actor_type: 'system',
                            swarm_id: srv.swarm_id,
                            drone_id: srv.lead_scout_drone_id,
                            survey_id: srv.survey_id,
                            snapshot_proxy_url: snap.image_proxy_url,
                            summary: `Corridor snapshot #${snap.sequence_num} (${snap.phase})`
                        },
                        { seekCursor: true }
                    );
                });
                thumbRow.appendChild(card);
            }
            box.appendChild(thumbRow);
        }
        return box;
    });
    container.replaceChildren(...blocks);
}

async function loadWindow() {
    if (!window.ApiClient || !window.ApiClient.fetchAarReplay) return;
    pause();
    _revokeReplayObjectUrls();
    _replayState.selectedEventId = null;

    const emptyEl = _getEl('replay-empty-state');
    const fromStr = (_getEl('replay-from-ts')?.value || '').trim();
    const toStr = (_getEl('replay-to-ts')?.value || '').trim();
    const fromMs = _parseMs(fromStr);
    const toMs = _parseMs(toStr);

    if (fromMs === null || toMs === null || fromMs > toMs) {
        if (emptyEl) {
            emptyEl.hidden = false;
            emptyEl.textContent = 'Enter valid UTC start and end timestamps (or click "Latest Activity").';
        }
        return;
    }

    const projectId = window.ApiClient.getActiveProjectId ? window.ApiClient.getActiveProjectId() : 'default-theater';
    const bucketSeconds = parseInt(_getEl('replay-bucket-select')?.value || '5', 10) || 5;
    const swarmId = (_getEl('replay-swarm-filter')?.value || '').trim() || null;
    const droneId = (_getEl('replay-drone-filter')?.value || '').trim() || null;

    _replayState.projectId = projectId;
    _replayState.fromMs = fromMs;
    _replayState.toMs = toMs;
    _replayState.bucketSeconds = bucketSeconds;

    try {
        const fromIso = new Date(fromMs).toISOString();
        const toIso = new Date(toMs).toISOString();
        const requests = [
            window.ApiClient.fetchAarReplay({
                project_id: projectId,
                query_type: 'track',
                swarm_id: swarmId,
                drone_id: droneId,
                from_ts: fromIso,
                to_ts: toIso,
                bucket_seconds: bucketSeconds,
                limit: 5000
            }),
            window.ApiClient.fetchAarReplay({
                project_id: projectId,
                query_type: 'timeline',
                swarm_id: swarmId,
                drone_id: droneId,
                from_ts: fromIso,
                to_ts: toIso,
                limit: 5000
            })
        ];
        if (typeof window.ApiClient.fetchArchivalStatus === 'function') {
            requests.push(window.ApiClient.fetchArchivalStatus(projectId).catch(() => null));
        } else {
            requests.push(Promise.resolve(null));
        }
        if (typeof window.ApiClient.fetchReplayCorridors === 'function') {
            requests.push(
                window.ApiClient.fetchReplayCorridors({
                    projectId,
                    swarmId,
                    fromTs: fromIso,
                    toTs: toIso
                }).catch(() => ({ surveys: [] }))
            );
        } else {
            requests.push(Promise.resolve({ surveys: [] }));
        }

        const [trackRes, timelineRes, archStatus, corridorRes] = await Promise.all(requests);
        if (_replayState.mode !== 'replay') {
            return;
        }
        _replayState.tracksByDrone = _indexTrackRows(trackRes.rows || []);
        _replayState.events = timelineRes.rows || [];
        _replayState.corridors = Array.isArray(corridorRes?.surveys) ? corridorRes.surveys : [];
        _updateArchivalBadge(Boolean(archStatus?.stalled || timelineRes?.meta?.archival_stalled), archStatus);
        _renderReplayCorridorSummary(_replayState.corridors);

        const exportBtn = _getEl('btn-replay-export');
        if (exportBtn) exportBtn.disabled = false;

        if (_replayState.tracksByDrone.size === 0 && _replayState.events.length === 0 && _replayState.corridors.length === 0) {
            _setTransportEnabled(false);
            if (window.MapController && window.MapController.clearReplayLayers) {
                window.MapController.clearReplayLayers();
            }
            _renderTimelineList();
            if (emptyEl) {
                emptyEl.hidden = false;
                emptyEl.textContent = 'No archived drone trajectories or events recorded in the selected window.';
            }
            return;
        }

        if (emptyEl) emptyEl.hidden = true;
        _setTransportEnabled(true);
        _renderTimelineList();
        scrubTo(fromMs);

        const spanMs = Math.max(60000, Math.min(_REPLAY_CHUNK_SPAN_MS, toMs - fromMs));
        _prefetchWindowSlice(toMs, toMs + spanMs, bucketSeconds);
    } catch (err) {
        _setTransportEnabled(false);
        if (emptyEl) {
            emptyEl.hidden = false;
            emptyEl.textContent = err.message || 'Failed to load replay window';
        }
    }
}

function toggleLayer(layerName, visible) {
    if (!Object.prototype.hasOwnProperty.call(_replayState.layers, layerName)) return;
    _replayState.layers[layerName] = Boolean(visible);
    _renderTimelineList();
    _renderReplayCorridorSummary(_replayState.corridors);
    if (_replayState.cursorMs !== null) {
        _buildAndRenderFrame(_replayState.cursorMs);
    }
}

function _showExportStatus(message, isError = false) {
    const el = _getEl('replay-export-status');
    if (!el) return;
    el.hidden = false;
    el.style.color = isError ? '#fca5a5' : '#86efac';
    el.style.borderColor = isError ? 'var(--color-danger)' : '#15803d';
    el.textContent = String(message || '');
}

async function exportSignedBundle() {
    if (!window.ApiClient || typeof window.ApiClient.exportAarBundle !== 'function') return;
    if (!Number.isFinite(_replayState.fromMs) || !Number.isFinite(_replayState.toMs)) {
        _showExportStatus('Load a valid Replay window before exporting an Audit Bundle.', true);
        return;
    }

    const btn = _getEl('btn-replay-export');
    const projectId = window.ApiClient.getActiveProjectId ? window.ApiClient.getActiveProjectId() : _replayState.projectId;
    const swarmId = (_getEl('replay-swarm-filter')?.value || '').trim() || null;
    const droneId = (_getEl('replay-drone-filter')?.value || '').trim() || null;

    if (btn) btn.disabled = true;
    _showExportStatus('Packaging and signing Mission Audit Bundle…', false);

    let objectUrl = null;
    try {
        const res = await window.ApiClient.exportAarBundle({
            projectId,
            swarmId,
            droneId,
            fromTs: new Date(_replayState.fromMs).toISOString(),
            toTs: new Date(_replayState.toMs).toISOString()
        });
        objectUrl = URL.createObjectURL(res.blob);
        const link = document.createElement('a');
        link.href = objectUrl;
        link.download = res.filename || 'isc-audit-bundle.zip';
        document.body.appendChild(link);
        link.click();
        link.remove();
        _showExportStatus(
            `Exported signed bundle ${res.filename} (key_id=${res.keyId || 'n/a'}).`,
            false
        );
    } catch (err) {
        _showExportStatus(err.message || 'Failed exporting signed Audit Bundle', true);
    } finally {
        if (objectUrl) {
            setTimeout(() => {
                try {
                    URL.revokeObjectURL(objectUrl);
                } catch (_e) {
                    // ignore
                }
            }, 1000);
        }
        if (btn) btn.disabled = false;
    }
}

function setLiveHitlAlert(decision) {
    _replayState.pendingLiveHitlDecision = decision || null;
    const banner = _getEl('replay-live-hitl-banner');
    const textEl = _getEl('replay-live-hitl-text');
    if (!banner) return;
    if (_replayState.mode === 'replay' && decision) {
        if (textEl) {
            textEl.textContent = `Live HITL pending review (command ${decision.command_id || decision.id || 'active'}).`;
        }
        banner.hidden = false;
    } else {
        banner.hidden = true;
    }
}

function setMode(mode) {
    const normalized = mode === 'replay' ? 'replay' : 'live';
    _replayState.mode = normalized;

    const btnLive = _getEl('btn-mode-live');
    const btnReplay = _getEl('btn-mode-replay');
    const replayPanel = _getEl('replay-panel');

    if (btnLive) {
        btnLive.className = normalized === 'live' ? 'btn btn--primary btn--sm' : 'btn btn--secondary btn--sm';
        btnLive.setAttribute('aria-pressed', normalized === 'live' ? 'true' : 'false');
    }
    if (btnReplay) {
        btnReplay.className = normalized === 'replay' ? 'btn btn--primary btn--sm' : 'btn btn--secondary btn--sm';
        btnReplay.setAttribute('aria-pressed', normalized === 'replay' ? 'true' : 'false');
    }
    if (replayPanel) {
        replayPanel.hidden = normalized !== 'replay';
    }

    if (normalized !== 'replay') {
        pause();
        _revokeReplayObjectUrls();
        setLiveHitlAlert(null);
    }
    if (window.MapController && typeof window.MapController.setReplayMode === 'function') {
        window.MapController.setReplayMode(normalized === 'replay');
    }
    if (typeof _replayState.onModeChange === 'function') {
        _replayState.onModeChange(normalized);
    }
    if (normalized === 'replay' && _replayState.windows.length === 0) {
        discoverWindows({ selectLatest: false });
    }
}

function init({ onModeChange = null, onSwitchToLiveHitl = null } = {}) {
    _replayState.onModeChange = onModeChange;
    _replayState.onSwitchToLiveHitl = onSwitchToLiveHitl;

    _getEl('btn-mode-live')?.addEventListener('click', () => setMode('live'));
    _getEl('btn-mode-replay')?.addEventListener('click', () => setMode('replay'));
    _getEl('btn-replay-discover')?.addEventListener('click', () => discoverWindows({ selectLatest: false }));
    _getEl('btn-replay-latest')?.addEventListener('click', () => discoverWindows({ selectLatest: true }));
    _getEl('btn-replay-load')?.addEventListener('click', () => loadWindow());
    _getEl('btn-replay-export')?.addEventListener('click', () => exportSignedBundle());

    _getEl('replay-window-select')?.addEventListener('change', (e) => {
        const idx = parseInt(e.target.value, 10);
        if (Number.isInteger(idx) && _replayState.windows[idx]) {
            _applyWindowToInputs(_replayState.windows[idx]);
        }
    });

    _getEl('replay-play-pause')?.addEventListener('click', togglePlayPause);
    _getEl('replay-step-back')?.addEventListener('click', () => stepBy(-1));
    _getEl('replay-step-fwd')?.addEventListener('click', () => stepBy(1));
    _getEl('replay-event-prev')?.addEventListener('click', () => stepEvent(-1));
    _getEl('replay-event-next')?.addEventListener('click', () => stepEvent(1));

    _getEl('replay-speed-select')?.addEventListener('change', (e) => {
        _replayState.playbackRate = parseFloat(e.target.value) || 1;
    });

    _getEl('replay-scrubber')?.addEventListener('input', (e) => {
        if (!Number.isFinite(_replayState.fromMs) || !Number.isFinite(_replayState.toMs)) return;
        pause();
        const frac = (parseInt(e.target.value, 10) || 0) / 1000;
        const target = _replayState.fromMs + (_replayState.toMs - _replayState.fromMs) * frac;
        scrubTo(target);
    });

    _getEl('replay-category-filters')?.addEventListener('change', (e) => {
        const target = e.target;
        if (target && target.matches('input[type="checkbox"][data-layer]')) {
            toggleLayer(target.getAttribute('data-layer'), target.checked);
        }
    });

    _getEl('btn-replay-switch-live-hitl')?.addEventListener('click', () => {
        const pending = _replayState.pendingLiveHitlDecision;
        setMode('live');
        if (typeof _replayState.onSwitchToLiveHitl === 'function') {
            _replayState.onSwitchToLiveHitl(pending);
        }
    });
}

window.ReplayController = {
    init,
    setMode,
    enterReplay: () => setMode('replay'),
    exitReplay: () => setMode('live'),
    isActive: () => _replayState.mode === 'replay',
    getMode: () => _replayState.mode,
    discoverWindows,
    loadWindows: discoverWindows,
    jumpToLatestWindow: () => discoverWindows({ selectLatest: true }),
    selectWindow: (fromTs, toTs) => {
        _applyWindowToInputs({ window_start_ts: fromTs, window_end_ts: toTs });
        return loadWindow();
    },
    loadWindow,
    exportSignedBundle,
    scrubTo,
    stepEvent,
    setSpeed: (mult) => {
        _replayState.playbackRate = Number(mult) || 1;
        const sel = _getEl('replay-speed-select');
        if (sel) sel.value = String(_replayState.playbackRate);
    },
    toggleLayer,
    selectEvent,
    play,
    pause,
    togglePlayPause,
    setLiveHitlAlert,
    showLiveHitlAlert: setLiveHitlAlert,
    clearLiveHitlAlert: () => setLiveHitlAlert(null),
    getState: () => _replayState
};
