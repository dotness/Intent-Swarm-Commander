/* Map initialization and rendering using Leaflet.js */

let map;
let liveDroneLayerGroup = null;
let droneMarkers = new Map(); // swarm_id-drone_id -> L.marker
let replayLayerGroup = null;
let replayDetectionLayerGroup = null;
let replayCorridorLayerGroup = null;
let replayDroneMarkers = new Map(); // drone_id -> L.circleMarker
let replayTrailLayers = new Map(); // drone_id -> L.polyline
let replayModeActive = false;
let targetAreaLayer = null;
let threatLayerGroup = null;
let targetEntityLayerGroup = null;
let _lineageObjectUrls = [];

function _buildSafePopupElement(title, rows) {
    const container = document.createElement('div');
    const heading = document.createElement('strong');
    heading.textContent = String(title);
    container.appendChild(heading);

    for (const [label, value] of rows) {
        const line = document.createElement('div');
        line.textContent = `${label}: ${value}`;
        container.appendChild(line);
    }
    return container;
}

/**
 * Initialize the Leaflet map in the #tactical-map container.
 */
function initMap() {
    map = L.map('tactical-map').setView([52.5200, 13.4050], 13);

    L.tileLayer('https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png', {
        attribution: '&copy; OpenStreetMap contributors',
        maxZoom: 19
    }).addTo(map);

    liveDroneLayerGroup = L.layerGroup().addTo(map);
    replayLayerGroup = L.layerGroup().addTo(map);
    replayDetectionLayerGroup = L.layerGroup().addTo(map);
    replayCorridorLayerGroup = L.layerGroup().addTo(map);
    threatLayerGroup = L.layerGroup().addTo(map);
    targetEntityLayerGroup = L.layerGroup().addTo(map);
    console.log("Tactical map initialized");
}

/**
 * Update the map with current drone positions using safe DOM popups.
 * @param {string} swarmId - The ID of the swarm
 * @param {Array} drones - Array of drone objects from telemetry API
 */
function updateDronePositions(swarmId, drones) {
    if (!map || replayModeActive) return;

    const targetGroup = liveDroneLayerGroup || map;
    const currentIds = new Set();

    drones.forEach(drone => {
        if (!drone.position || drone.position.lat == null || drone.position.lng == null) {
            return;
        }
        const markerId = `${swarmId}-${drone.id}`;
        currentIds.add(markerId);
        const popupEl = _buildSafePopupElement(drone.id, [
            ['Alt', `${drone.position.alt_m ?? 'n/a'}m`],
            ['Bat', `${drone.battery_pct ?? 'n/a'}%`],
            ['Task', `${drone.current_mission || 'unknown'}`]
        ]);

        if (droneMarkers.has(markerId)) {
            const marker = droneMarkers.get(markerId);
            marker.setLatLng([drone.position.lat, drone.position.lng]);
            marker.setPopupContent(popupEl);
        } else {
            const marker = L.circleMarker([drone.position.lat, drone.position.lng], {
                color: '#3b82f6',
                fillColor: '#3b82f6',
                fillOpacity: 0.8,
                radius: 6,
                className: 'drone-marker'
            }).addTo(targetGroup);

            marker.bindPopup(popupEl);
            droneMarkers.set(markerId, marker);
        }
    });

    for (const [id, marker] of droneMarkers.entries()) {
        if (!currentIds.has(id)) {
            targetGroup.removeLayer(marker);
            droneMarkers.delete(id);
        }
    }
}

/**
 * Render active Memgraph ThreatZones cleanly.
 */
function renderThreatZones(threats = [], onDeactivate = null) {
    if (!map || replayModeActive) return;
    if (!threatLayerGroup) {
        threatLayerGroup = L.layerGroup().addTo(map);
    }
    threatLayerGroup.clearLayers();

    for (const threat of threats) {
        const layer = L.circle([threat.lat, threat.lon], {
            radius: threat.radius_m || 500,
            color: threat.severity === 'critical' ? '#dc2626' : '#f97316',
            fillColor: '#ef4444',
            fillOpacity: 0.2,
            weight: 2,
            className: 'threat-zone-layer'
        });

        const popupEl = _buildSafePopupElement(threat.name || 'Threat Zone', [
            ['Type', `${threat.threat_type || 'RESTRICTED'} (${threat.severity || 'high'})`],
            ['Alt Envelope', `${threat.min_alt_m ?? 0}m - ${threat.max_alt_m ?? 500}m`],
            ['Source', threat.source || 'memgraph']
        ]);

        if (typeof onDeactivate === 'function' && threat.active !== false) {
            const controls = document.createElement('div');
            controls.style.marginTop = '0.5rem';

            const reasonInput = document.createElement('input');
            reasonInput.type = 'text';
            reasonInput.placeholder = 'Deactivation reason (>=5 chars)';
            reasonInput.style.width = '100%';
            reasonInput.style.marginBottom = '0.35rem';

            const btn = document.createElement('button');
            btn.type = 'button';
            btn.textContent = 'Deactivate Threat';
            btn.className = 'btn btn--danger';
            btn.addEventListener('click', () => {
                const reason = reasonInput.value.trim();
                if (reason.length >= 5) {
                    onDeactivate(threat.threat_id, reason);
                } else {
                    reasonInput.focus();
                }
            });
            controls.append(reasonInput, btn);
            popupEl.appendChild(controls);
        }

        layer.bindPopup(popupEl);
        layer.addTo(threatLayerGroup);

        if (threat.polygon_geojson) {
            L.geoJSON(threat.polygon_geojson, {
                style: { color: '#dc2626', weight: 2, fillOpacity: 0.15 }
            }).addTo(threatLayerGroup);
        }
    }
}

/**
 * Draw a target area polygon on the map.
 * @param {Object} geoJson - GeoJSON geometry object
 */
function drawTargetArea(geoJson) {
    if (!map) return;

    if (targetAreaLayer) {
        map.removeLayer(targetAreaLayer);
    }

    if (geoJson && (geoJson.type === 'Polygon' || geoJson.type === 'Point' || geoJson.type === 'LineString')) {
        if (geoJson.type === 'LineString' && Array.isArray(geoJson.coordinates) && typeof geoJson.coordinates[0] === 'number') {
            geoJson = { type: 'Point', coordinates: geoJson.coordinates };
        }
        if (!Array.isArray(geoJson.coordinates) || geoJson.coordinates.length === 0) return;
        targetAreaLayer = L.geoJSON(geoJson, {
            style: {
                color: '#ef4444',
                weight: 3,
                dashArray: '6, 6',
                fillOpacity: 0.2
            }
        }).addTo(map);

        // Fit map bounds to show the area or flight corridor
        if (geoJson.type === 'Polygon' || geoJson.type === 'LineString') {
            map.fitBounds(targetAreaLayer.getBounds(), { padding: [30, 30] });
        } else {
            map.setView(targetAreaLayer.getBounds().getCenter(), 15);
        }
    }
}

// Export for use in main.js and test harness
/**
 * Render correlated TargetEntity markers on the map and open Target Lineage modal cleanly.
 */
function renderTargets(targets = [], onSelectTarget = null) {
    if (!map || replayModeActive) return;
    if (!targetEntityLayerGroup) {
        targetEntityLayerGroup = L.layerGroup().addTo(map);
    }
    targetEntityLayerGroup.clearLayers();

    for (const target of targets) {
        if (target.last_lat == null || target.last_lon == null) continue;
        const color = target.status === 'confirmed' ? '#22c55e' : '#eab308';
        const marker = L.circleMarker([target.last_lat, target.last_lon], {
            radius: 8,
            color,
            fillColor: color,
            fillOpacity: 0.85,
            className: 'target-entity-marker'
        });

        const popupEl = _buildSafePopupElement(
            `${String(target.canonical_class || 'target').toUpperCase()} (${target.status})`,
            [
                ['Observations', String(target.observation_count || 1)],
                ['Target ID', String(target.target_id || '')]
            ]
        );
        const btn = document.createElement('button');
        btn.type = 'button';
        btn.className = 'btn btn--secondary';
        btn.style.marginTop = '0.4rem';
        btn.textContent = 'View Target Lineage';
        btn.addEventListener('click', () => {
            if (typeof onSelectTarget === 'function') {
                onSelectTarget(target.target_id);
            } else {
                openTargetLineageModal(target.target_id);
            }
        });
        popupEl.appendChild(btn);

        marker.bindPopup(popupEl);
        marker.addTo(targetEntityLayerGroup);
    }
}

function _cleanupLineageObjectUrls() {
    for (const url of _lineageObjectUrls) {
        URL.revokeObjectURL(url);
    }
    _lineageObjectUrls = [];
}

async function openTargetLineageModal(targetId, onReviewed = null, options = {}) {
    const modal = document.getElementById('target-lineage-modal');
    const titleEl = document.getElementById('lineage-title');
    const bodyEl = document.getElementById('lineage-observations');
    const errorEl = document.getElementById('lineage-error');
    const confirmBtn = document.getElementById('lineage-confirm');
    const closeBtn = document.getElementById('lineage-close');
    if (!modal || !titleEl || !bodyEl) return;

    const highlightEventId = options && options.highlightEventId ? String(options.highlightEventId) : null;
    const cursorMs = options && options.cursorTs ? Date.parse(String(options.cursorTs)) : NaN;

    _cleanupLineageObjectUrls();
    if (errorEl) {
        errorEl.textContent = '';
        errorEl.hidden = true;
    }

    try {
        const lineage = await window.ApiClient.fetchTargetLineage(targetId);
        titleEl.textContent = `Target Lineage — ${String(lineage.canonical_class || '').toUpperCase()} (${lineage.status})`;

        const cards = [];
        for (const obs of lineage.observations || []) {
            const isHighlighted = Boolean(highlightEventId && String(obs.event_id) === highlightEventId);
            const obsMs = obs.detected_at ? Date.parse(String(obs.detected_at)) : NaN;
            const isPostCursor = Number.isFinite(cursorMs) && Number.isFinite(obsMs) && obsMs > cursorMs;

            const card = document.createElement('div');
            card.style.padding = '0.5rem';
            card.style.marginBottom = '0.5rem';
            card.style.border = isHighlighted ? '2px solid #f59e0b' : '1px solid #374151';
            card.style.borderRadius = '4px';

            const hdr = document.createElement('div');
            const badges = [];
            if (isHighlighted) badges.push('[Selected Event]');
            if (isPostCursor) badges.push('[Post-cursor]');
            hdr.textContent = `Drone: ${obs.drone_id} | Conf: ${(Number(obs.confidence || 0) * 100).toFixed(0)}% | Method: ${obs.match_method}${badges.length ? ' ' + badges.join(' ') : ''}`;
            const meta = document.createElement('div');
            meta.style.fontSize = '0.85rem';
            meta.textContent = `Detected: ${obs.detected_at} (${Number(obs.lat).toFixed(4)}, ${Number(obs.lon).toFixed(4)})`;
            card.append(hdr, meta);

            if (obs.snapshot_proxy_url && window.ApiClient.fetchSnapshotBlobUrl) {
                const imgWrap = document.createElement('div');
                imgWrap.style.marginTop = '0.35rem';
                card.appendChild(imgWrap);
                window.ApiClient.fetchSnapshotBlobUrl(obs.snapshot_proxy_url).then((blobUrl) => {
                    if (blobUrl) {
                        _lineageObjectUrls.push(blobUrl);
                        const img = document.createElement('img');
                        img.src = blobUrl;
                        img.alt = `Snapshot ${obs.target_class}`;
                        img.style.maxWidth = '160px';
                        img.style.borderRadius = '4px';
                        imgWrap.replaceChildren(img);
                    }
                }).catch(() => {});
            }

            if ((lineage.observations || []).length > 1) {
                const splitBtn = document.createElement('button');
                splitBtn.type = 'button';
                splitBtn.className = 'btn btn--secondary';
                splitBtn.style.marginTop = '0.35rem';
                splitBtn.textContent = 'Split Observation';
                splitBtn.addEventListener('click', async () => {
                    try {
                        await window.ApiClient.reviewTarget(targetId, 'split_event', obs.event_id);
                        _cleanupLineageObjectUrls();
                        modal.close();
                        if (typeof onReviewed === 'function') onReviewed();
                    } catch (err) {
                        if (errorEl) {
                            errorEl.textContent = err.message || 'Split failed';
                            errorEl.hidden = false;
                        }
                    }
                });
                card.appendChild(splitBtn);
            }

            cards.push(card);
        }
        bodyEl.replaceChildren(...cards);

        if (confirmBtn) {
            confirmBtn.onclick = async () => {
                try {
                    await window.ApiClient.reviewTarget(targetId, 'confirm');
                    _cleanupLineageObjectUrls();
                    modal.close();
                    if (typeof onReviewed === 'function') onReviewed();
                } catch (err) {
                    if (errorEl) {
                        errorEl.textContent = err.message || 'Confirm failed';
                        errorEl.hidden = false;
                    }
                }
            };
        }
        if (closeBtn) {
            closeBtn.onclick = () => {
                _cleanupLineageObjectUrls();
                modal.close();
            };
        }

        modal.showModal();
    } catch (err) {
        if (errorEl) {
            errorEl.textContent = err.message || 'Failed to load lineage';
            errorEl.hidden = false;
        }
    }
}

function clearReplayLayers() {
    if (replayLayerGroup) {
        replayLayerGroup.clearLayers();
    }
    if (replayDetectionLayerGroup) {
        replayDetectionLayerGroup.clearLayers();
    }
    if (replayCorridorLayerGroup) {
        replayCorridorLayerGroup.clearLayers();
    }
    replayDroneMarkers.clear();
    replayTrailLayers.clear();
}

function setReplayMode(active) {
    replayModeActive = Boolean(active);
    if (!map) return;
    if (replayModeActive) {
        if (liveDroneLayerGroup && map.hasLayer(liveDroneLayerGroup)) {
            map.removeLayer(liveDroneLayerGroup);
        }
        if (targetEntityLayerGroup && map.hasLayer(targetEntityLayerGroup)) {
            map.removeLayer(targetEntityLayerGroup);
        }
        if (targetAreaLayer && map.hasLayer(targetAreaLayer)) {
            map.removeLayer(targetAreaLayer);
        }
        if (replayLayerGroup && !map.hasLayer(replayLayerGroup)) {
            replayLayerGroup.addTo(map);
        }
        if (replayDetectionLayerGroup && !map.hasLayer(replayDetectionLayerGroup)) {
            replayDetectionLayerGroup.addTo(map);
        }
        if (replayCorridorLayerGroup && !map.hasLayer(replayCorridorLayerGroup)) {
            replayCorridorLayerGroup.addTo(map);
        }
    } else {
        clearReplayLayers();
        if (liveDroneLayerGroup && !map.hasLayer(liveDroneLayerGroup)) {
            liveDroneLayerGroup.addTo(map);
        }
        if (targetEntityLayerGroup && !map.hasLayer(targetEntityLayerGroup)) {
            targetEntityLayerGroup.addTo(map);
        }
        if (targetAreaLayer && !map.hasLayer(targetAreaLayer)) {
            targetAreaLayer.addTo(map);
        }
    }
}

function renderReplayCorridor(surveys = [], cursorMs = null) {
    if (!map || !replayModeActive) return;
    if (!replayCorridorLayerGroup) {
        replayCorridorLayerGroup = L.layerGroup().addTo(map);
    }
    replayCorridorLayerGroup.clearLayers();

    for (const srv of surveys || []) {
        const origin = srv?.origin_pose;
        if (!origin || !Number.isFinite(Number(origin.lat)) || !Number.isFinite(Number(origin.lon))) {
            // Coordinate-free survey without geographic anchor renders strictly in relative 3D SVG panel
            continue;
        }
        const originLat = Number(origin.lat);
        const originLon = Number(origin.lon);
        const cosLat = Math.max(0.01, Math.cos((originLat * Math.PI) / 180));
        const coords = [];
        for (const pt of srv.discovered_path || []) {
            const ptMs = pt?.timestamp ? Date.parse(String(pt.timestamp)) : NaN;
            if (Number.isFinite(cursorMs) && Number.isFinite(ptMs) && ptMs > cursorMs) {
                continue;
            }
            const relX = Number(pt?.rel_x_m ?? 0);
            const relY = Number(pt?.rel_y_m ?? 0);
            const lat = originLat + relY / 111320.0;
            const lon = originLon + relX / (111320.0 * cosLat);
            coords.push([lat, lon]);
        }
        if (coords.length >= 2) {
            const line = L.polyline(coords, {
                color: '#10b981',
                weight: 3,
                opacity: 0.9
            });
            line.bindPopup(
                _buildSafePopupElement(`Corridor: ${String(srv.corridor_descriptor || srv.survey_id)}`, [
                    ['Phase', String(srv.phase || 'unknown')],
                    ['Distance', `${Number(srv.surveyed_distance_m || 0).toFixed(1)}m`]
                ])
            );
            line.addTo(replayCorridorLayerGroup);
        }
    }
}

function renderReplayDetections(detections = [], { cursorMs = null, onSelect = null, selectedEventId = null } = {}) {
    if (!map || !replayModeActive) return;
    if (!replayDetectionLayerGroup) {
        replayDetectionLayerGroup = L.layerGroup().addTo(map);
    }
    replayDetectionLayerGroup.clearLayers();

    for (const det of detections || []) {
        if (!det || det.lat == null || det.lon == null) continue;
        const tsMs = det.source_ts ? Date.parse(String(det.source_ts)) : NaN;
        if (Number.isFinite(cursorMs) && Number.isFinite(tsMs) && tsMs > cursorMs) continue;

        const isSelected = Boolean(selectedEventId && det.event_id === selectedEventId);
        const marker = L.circleMarker([Number(det.lat), Number(det.lon)], {
            color: isSelected ? '#fef08a' : '#f97316',
            fillColor: '#f97316',
            fillOpacity: 0.9,
            radius: isSelected ? 9 : 7,
            weight: isSelected ? 3 : 2,
            className: 'replay-detection-marker'
        });

        const popupEl = _buildSafePopupElement(
            `Detection: ${String(det.target_class || 'target').toUpperCase()}`,
            [
                ['Drone', String(det.drone_id || 'n/a')],
                ['Confidence', det.confidence != null ? `${(Number(det.confidence) * 100).toFixed(0)}%` : 'n/a'],
                ['Source TS', String(det.source_ts || '')]
            ]
        );
        if (typeof onSelect === 'function') {
            const btn = document.createElement('button');
            btn.type = 'button';
            btn.className = 'btn btn--secondary btn--sm';
            btn.style.marginTop = '0.35rem';
            btn.textContent = 'Inspect Evidence';
            btn.addEventListener('click', () => onSelect(det));
            popupEl.appendChild(btn);
        }
        marker.bindPopup(popupEl);
        marker.on('click', () => {
            if (typeof onSelect === 'function') onSelect(det);
        });
        marker.addTo(replayDetectionLayerGroup);
    }
}

function renderReplayFrame({ drones = [], trails = {}, selectedDroneId = null, onSelectDrone = null } = {}) {
    if (!map || !replayModeActive) return;
    if (!replayLayerGroup) {
        replayLayerGroup = L.layerGroup().addTo(map);
    }

    const activeIds = new Set();
    for (const d of drones) {
        if (!d || !d.drone_id || d.lat == null || d.lon == null) continue;
        const id = String(d.drone_id);
        activeIds.add(id);

        const isSelected = selectedDroneId === id;
        const isStale = Boolean(d.stale);
        const strokeColor = isSelected ? '#f59e0b' : (isStale ? '#94a3b8' : '#06b6d4');
        const trailCoords = Array.isArray(trails[id]) ? trails[id] : [];

        if (replayTrailLayers.has(id)) {
            const poly = replayTrailLayers.get(id);
            poly.setLatLngs(trailCoords);
            poly.setStyle({ color: strokeColor, opacity: isSelected ? 0.95 : 0.65 });
        } else {
            const poly = L.polyline(trailCoords, {
                color: strokeColor,
                weight: isSelected ? 3 : 2,
                opacity: isSelected ? 0.95 : 0.65,
                dashArray: '4 4'
            }).addTo(replayLayerGroup);
            replayTrailLayers.set(id, poly);
        }

        const popupEl = _buildSafePopupElement(`Replay: ${id}`, [
            ['Swarm', String(d.swarm_id || 'n/a')],
            ['Alt', `${Number(d.alt_m ?? 0).toFixed(1)}m`],
            ['Bat', `${Number(d.battery_pct ?? 0).toFixed(0)}%`],
            ['Status', isStale ? `${d.flight_status || 'unknown'} (signal gap >10s)` : String(d.flight_status || 'unknown')]
        ]);

        const markerStyle = {
            color: strokeColor,
            fillColor: strokeColor,
            fillOpacity: isStale ? 0.45 : 0.9,
            dashArray: isStale ? '3 3' : null,
            radius: isSelected ? 8 : 6
        };

        if (replayDroneMarkers.has(id)) {
            const marker = replayDroneMarkers.get(id);
            marker.setLatLng([d.lat, d.lon]);
            marker.setStyle(markerStyle);
            marker.setPopupContent(popupEl);
        } else {
            const marker = L.circleMarker([d.lat, d.lon], {
                ...markerStyle,
                className: isStale ? 'replay-drone-marker replay-drone-marker--stale' : 'replay-drone-marker'
            }).addTo(replayLayerGroup);
            marker.bindPopup(popupEl);
            if (typeof onSelectDrone === 'function') {
                marker.on('click', () => onSelectDrone(id));
            }
            replayDroneMarkers.set(id, marker);
        }
    }

    for (const [id, marker] of replayDroneMarkers.entries()) {
        if (!activeIds.has(id)) {
            replayLayerGroup.removeLayer(marker);
            replayDroneMarkers.delete(id);
        }
    }
    for (const [id, poly] of replayTrailLayers.entries()) {
        if (!activeIds.has(id)) {
            replayLayerGroup.removeLayer(poly);
            replayTrailLayers.delete(id);
        }
    }
}

function focusMapPoint(lat, lon) {
    if (!map || lat == null || lon == null) return;
    map.panTo([Number(lat), Number(lon)]);
}

window.MapController = {
    initMap,
    updateDronePositions,
    setReplayMode,
    renderReplayFrame,
    renderReplayTracks: renderReplayFrame,
    renderReplayDetections,
    renderReplayCorridor,
    clearReplayLayers,
    focusMapPoint,
    renderThreatZones,
    renderTargets,
    openTargetLineageModal,
    drawTargetArea,
    getDroneMarkers: () => droneMarkers,
    getReplayDroneMarkers: () => replayDroneMarkers,
    getTargetAreaLayer: () => targetAreaLayer,
    getThreatLayerGroup: () => threatLayerGroup,
    getTargetEntityLayerGroup: () => targetEntityLayerGroup
};
