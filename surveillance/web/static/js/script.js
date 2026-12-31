let isFetchingStatus = false;
let pollTimerId = null;
let selectedMonitorIndex = 0;
let lastStatusData = null;
let lastStreamsSig = null;
let lastMonitorsSig = null;
let lastNetSig = null;
let lastTabsSig = null;
let lastPillsSig = null;

function setOnlineStatus(online) {
    const badge = document.getElementById('status-badge');
    const statusText = document.getElementById('system-status');
    if (statusText) {
        statusText.textContent = online ? 'Online' : 'Offline';
    }
    if (badge) {
        badge.classList.toggle('offline', !online);
    }
}

function showToast(message, type = 'info') {
    const container = document.getElementById('toast-container');
    if (!container) return;
    const toast = document.createElement('div');
    toast.className = `toast ${type}`;
    const dot = document.createElement('span');
    dot.className = 'toast-dot';
    const text = document.createElement('span');
    text.textContent = message;
    toast.appendChild(dot);
    toast.appendChild(text);
    container.appendChild(toast);
    setTimeout(() => {
        toast.style.opacity = '0';
        toast.style.transition = 'opacity 180ms ease';
        setTimeout(() => toast.remove(), 200);
    }, 4200);
}

function confirmAction({ title, message, confirmLabel = 'Confirm', danger = false }) {
    return new Promise(resolve => {
        const modal = document.getElementById('confirm-modal');
        const titleEl = document.getElementById('confirm-title');
        const msgEl = document.getElementById('confirm-message');
        const okBtn = document.getElementById('confirm-ok');
        const cancelBtn = document.getElementById('confirm-cancel');

        if (!modal || !okBtn || !cancelBtn) {
            resolve(window.confirm(message));
            return;
        }

        titleEl.textContent = title;
        msgEl.textContent = message;
        okBtn.textContent = confirmLabel;
        okBtn.className = `btn btn-sm ${danger ? 'btn-danger-solid' : 'btn-primary'}`;
        modal.style.display = 'flex';

        const cleanup = result => {
            modal.style.display = 'none';
            okBtn.onclick = null;
            cancelBtn.onclick = null;
            modal.onclick = null;
            document.removeEventListener('keydown', onKey);
            resolve(result);
        };

        const onKey = e => {
            if (e.key === 'Escape') cleanup(false);
        };

        okBtn.onclick = () => cleanup(true);
        cancelBtn.onclick = () => cleanup(false);
        modal.onclick = e => {
            if (e.target === modal) cleanup(false);
        };
        document.addEventListener('keydown', onKey);
        cancelBtn.focus();
    });
}

function parsePercent(val) {
    if (typeof val === 'number') return Math.max(0, Math.min(100, val));
    if (typeof val === 'string') {
        const parsed = parseFloat(val);
        if (!Number.isNaN(parsed)) return Math.max(0, Math.min(100, parsed));
    }
    return 0;
}

function updateMeter(id, pct) {
    const prefix = id.replace('-bar', '');
    const segWrap = document.getElementById(`${prefix}-segs`);
    if (!segWrap) return;

    if (segWrap.children.length === 0) {
        for (let i = 0; i < 12; i++) {
            const seg = document.createElement('span');
            seg.className = 'seg-cell';
            segWrap.appendChild(seg);
        }
    }
    const lit = Math.round((pct / 100) * 12);
    Array.from(segWrap.children).forEach((seg, idx) => {
        if (idx < lit) {
            seg.style.background = idx >= 10 ? '#ef4444' : (idx >= 8 ? '#eab308' : '#22c55e');
        } else {
            seg.style.background = '#1d2028';
        }
    });
}

function formatScreenName(rawName, index) {
    if (!rawName) return 'No Active Screen';
    const match = rawName.match(/screen(\d+)$/i);
    if (match) return `Screen ${match[1]}`;
    if (typeof index === 'number') return `Screen ${index + 1}`;
    return rawName;
}

function formatStreamName(rawName, index) {
    if (!rawName) return `Stream ${index + 1}`;
    const match = rawName.match(/stream(\d+)$/i);
    if (match) return `Stream ${match[1]}`;
    return rawName;
}

function detectProtocol(stream) {
    if (stream.is_image) return 'IMG';
    const url = (stream.url || '').toLowerCase();
    if (url.startsWith('rtsp://')) return 'RTSP';
    if (url.startsWith('rtmp://')) return 'RTMP';
    if (url.startsWith('https://')) return 'HTTPS';
    if (url.startsWith('http://')) return 'HTTP';
    if (url.startsWith('file://')) return 'FILE';
    return 'STREAM';
}

async function fetchData() {
    if (isFetchingStatus) return;
    isFetchingStatus = true;

    const controller = new AbortController();
    const timeoutId = setTimeout(() => controller.abort(), 5000);

    try {
        const response = await fetch('/api/status', { signal: controller.signal });
        if (!response.ok) {
            throw new Error(`HTTP ${response.status}`);
        }
        const data = await response.json();
        if (data.status && data.status !== 'online') {
            throw new Error(data.message || 'Service reported error');
        }
        lastStatusData = data;
        setOnlineStatus(true);
        updateUI(data);
    } catch (error) {
        if (error.name !== 'AbortError') {
            console.error('Error fetching status:', error);
        }
        setOnlineStatus(false);
    } finally {
        clearTimeout(timeoutId);
        isFetchingStatus = false;
    }
}

function updateUI(data) {
    if (data.version) {
        setElemText('local-version-display', data.version);
        setElemText('header-version', `v${data.version}`);
    }
    if (data.gui_editor_installed === false) {
        setElemText('gui-version-display', 'Not installed');
    } else if (data.gui_editor_version) {
        setElemText('gui-version-display', data.gui_editor_version);
    }

    // Update System Telemetry & KPI Meters
    if (data.system) {
        setElemText('sys-os', data.system.os || '--');
        setElemText('sys-hw', data.system.hardware || '--');
        setElemText('sys-host', data.system.hostname || '--');
        setElemText('sys-ip', data.system.ip_address || '--');
        setElemText('sys-cpu', data.system.cpu_usage || '--');
        setElemText('sys-mem', data.system.memory || '--');
        setElemText('sys-uptime', formatUptime(data.system.uptime));

        const netList = document.getElementById('sys-net-list');
        if (netList) {
            const ifaces = Array.isArray(data.system.network_interfaces) ? data.system.network_interfaces : [];
            const netSig = JSON.stringify(ifaces);
            if (netSig !== lastNetSig) {
                lastNetSig = netSig;
                netList.replaceChildren();
                if (ifaces.length === 0) {
                    netList.textContent = data.system.ip_address || '--';
                } else {
                    for (const nic of ifaces) {
                        const row = document.createElement('span');
                        const dot = document.createElement('span');
                        dot.className = 'spec-dot';
                        const label = document.createElement('span');
                        label.textContent = `${nic.type} (${nic.name}) · `;
                        const ipSpan = document.createElement('span');
                        ipSpan.className = 'spec-ip';
                        ipSpan.textContent = nic.ip;
                        row.appendChild(dot);
                        row.appendChild(label);
                        row.appendChild(ipSpan);
                        netList.appendChild(row);
                    }
                }
            }
        }

        updateMeter('cpu-bar', parsePercent(data.system.cpu_usage));
        updateMeter('mem-bar', parsePercent(data.system.memory));

        const managerLink = document.getElementById('manager-link');
        if (managerLink) {
            const targetHost = window.location.hostname || data.system.ip_address;
            if (targetHost) {
                const proto = window.location.protocol === 'https:' ? 'https:' : 'http:';
                managerLink.href = `${proto}//${targetHost}:6453`;
            }
        }
    }

    // Update Display List (only re-render when monitor topology changes)
    const monitors = Array.isArray(data.monitors) ? data.monitors : [];
    const monitorsSig = JSON.stringify(monitors);
    if (monitorsSig !== lastMonitorsSig) {
        lastMonitorsSig = monitorsSig;
        const monitorList = document.getElementById('monitor-list');
        if (monitorList) {
            monitorList.replaceChildren();
            if (monitors.length === 0) {
                monitorList.textContent = '--';
            } else {
                monitors.forEach(m => {
                    const line = document.createElement('div');
                    const dot = document.createElement('span');
                    dot.className = 'spec-dot';
                    const nameSpan = document.createElement('span');
                    nameSpan.textContent = `${m.monitor_id || `Monitor ${m.monitor_number + 1}`} · `;
                    const resSpan = document.createElement('span');
                    resSpan.className = 'spec-res';
                    const w = m.resolution ? m.resolution.width : '?';
                    const h = m.resolution ? m.resolution.height : '?';
                    resSpan.textContent = `${w}×${h}`;
                    line.appendChild(dot);
                    line.appendChild(nameSpan);
                    line.appendChild(resSpan);
                    monitorList.appendChild(line);
                });
            }
        }
    }

    const managers = Array.isArray(data.screenmanagers) ? data.screenmanagers : [];
    if (managers.length === 0) {
        setElemText('kpi-streams', '0 / 0');
        setElemText('kpi-streams-sub', 'Starting');
        return;
    }

    if (selectedMonitorIndex >= managers.length) {
        selectedMonitorIndex = 0;
    }

    // Aggregate live stream count across all monitors for top KPI
    let totalOnline = 0;
    let totalStreams = 0;
    managers.forEach(m => {
        const list = (m.active_screen && Array.isArray(m.active_screen.streams)) ? m.active_screen.streams : [];
        totalStreams += list.length;
        totalOnline += list.filter(s => s.online).length;
    });
    setElemText('kpi-streams', `${totalOnline} / ${totalStreams}`);
    if (totalStreams === 0) {
        setElemText('kpi-streams-sub', 'None configured');
    } else if (totalOnline === totalStreams) {
        setElemText('kpi-streams-sub', 'All healthy');
    } else if (totalOnline === 0) {
        setElemText('kpi-streams-sub', 'All offline');
    } else {
        setElemText('kpi-streams-sub', `${totalStreams - totalOnline} offline`);
    }

    // Multi-monitor segmented tabs (only rendered when >1 monitor)
    const monitorTabs = document.getElementById('monitor-tabs');
    const tabsSig = `${managers.length}:${selectedMonitorIndex}`;
    if (monitorTabs && tabsSig !== lastTabsSig) {
        lastTabsSig = tabsSig;
        if (managers.length > 1) {
            monitorTabs.style.display = 'inline-flex';
            monitorTabs.replaceChildren();
            managers.forEach((m, idx) => {
                const tab = document.createElement('button');
                tab.className = `seg-btn${idx === selectedMonitorIndex ? ' active' : ''}`;
                tab.textContent = (m.monitor && m.monitor.monitor_id) ? m.monitor.monitor_id : `Mon ${idx + 1}`;
                tab.onclick = () => {
                    selectedMonitorIndex = idx;
                    lastStreamsSig = null;
                    lastTabsSig = null;
                    lastPillsSig = null;
                    if (lastStatusData) updateUI(lastStatusData);
                };
                monitorTabs.appendChild(tab);
            });
        } else {
            monitorTabs.style.display = 'none';
        }
    }

    const sm = managers[selectedMonitorIndex];
    const activeScreen = sm.active_screen || {};
    const mon = sm.monitor || {};
    const monRes = mon.resolution ? `${mon.resolution.width}×${mon.resolution.height}` : '';
    setElemText('active-monitor-meta', `${mon.monitor_id || `Monitor ${selectedMonitorIndex + 1}`}${monRes ? ` · ${monRes}` : ''}`);

    // Display Playback Header & Progress
    setElemText('screen-name', formatScreenName(activeScreen.name, sm.active_index));

    const modeBadge = document.getElementById('rotation-mode-badge');
    const isSingleScreen = (sm.screens_count || 0) <= 1;
    const isPaused = Boolean(sm.disable_autorotation);
    if (modeBadge) {
        modeBadge.classList.remove('auto', 'paused');
        if (isSingleScreen) {
            modeBadge.textContent = 'Single Screen';
        } else if (isPaused) {
            modeBadge.textContent = 'Paused';
            modeBadge.classList.add('paused');
        } else {
            modeBadge.textContent = 'Auto-Rotate';
            modeBadge.classList.add('auto');
        }
    }

    const duration = Number(activeScreen.duration) || 0;
    const runTime = Number(activeScreen.run_time) || 0;
    const timingEl = document.getElementById('screen-duration');
    if (timingEl) {
        if (isSingleScreen) {
            timingEl.textContent = `Active for ${formatDurationShort(runTime)}`;
        } else if (isPaused) {
            timingEl.textContent = duration > 0
                ? `Rotation paused · ${runTime}s / ${duration}s`
                : 'Manual screen control';
        } else {
            timingEl.textContent = duration > 0
                ? `Rotating in ${Math.max(0, duration - runTime)}s (${runTime}s / ${duration}s)`
                : 'Manual screen control';
        }
    }

    const progressWrap = document.getElementById('rotation-progress-wrap');
    const progressBar = document.getElementById('rotation-progress-bar');
    if (progressWrap && progressBar) {
        if (!isSingleScreen && duration > 0) {
            progressWrap.style.display = 'block';
            progressWrap.classList.toggle('paused', isPaused);
            const pct = Math.min(100, Math.max(0, (runTime / duration) * 100));
            progressBar.style.width = `${pct}%`;
        } else {
            progressWrap.style.display = 'none';
        }
    }

    const pauseBtn = document.getElementById('pause-btn');
    if (pauseBtn) {
        pauseBtn.textContent = isPaused ? 'Resume' : 'Pause';
        pauseBtn.disabled = isSingleScreen;
    }

    const nextBtn = document.getElementById('next-btn');
    if (nextBtn) {
        nextBtn.disabled = isSingleScreen;
    }

    // Direct screen jump chips
    const screenPills = document.getElementById('screen-pills');
    const screensCount = sm.screens_count || 0;
    const pillsSig = `${screensCount}:${sm.active_index}`;
    if (screenPills && pillsSig !== lastPillsSig) {
        lastPillsSig = pillsSig;
        if (screensCount > 1) {
            screenPills.style.display = 'flex';
            screenPills.replaceChildren();
            for (let i = 0; i < screensCount; i++) {
                const chip = document.createElement('button');
                chip.className = `screen-chip${i === sm.active_index ? ' active' : ''}`;
                chip.textContent = `Screen ${i + 1}`;
                chip.onclick = () => selectScreen(i);
                screenPills.appendChild(chip);
            }
        } else {
            screenPills.style.display = 'none';
        }
    }

    // Active Streams Table (diff signature to prevent DOM thrashing on every 2s poll)
    const streams = Array.isArray(activeScreen.streams) ? activeScreen.streams : [];
    setElemText('stream-count-meta', `${streams.length} configured`);

    const streamsSig = JSON.stringify(streams.map(s => [s.name, s.url, s.online, s.is_image]));
    if (streamsSig !== lastStreamsSig) {
        lastStreamsSig = streamsSig;
        const streamList = document.getElementById('stream-list');
        if (streamList) {
            streamList.replaceChildren();
            if (streams.length === 0) {
                const empty = document.createElement('div');
                empty.className = 'empty-state';
                empty.textContent = 'No camera streams configured on this screen.';
                streamList.appendChild(empty);
            } else {
                streams.forEach((stream, idx) => {
                    const row = document.createElement('div');
                    row.className = 'stream-row';

                    const main = document.createElement('div');
                    main.className = 'stream-main';

                    const meta = document.createElement('div');
                    meta.className = 'stream-meta';

                    const titleLine = document.createElement('div');
                    titleLine.className = 'stream-title-line';

                    const nameEl = document.createElement('span');
                    nameEl.className = 'stream-name';
                    nameEl.textContent = formatStreamName(stream.name, idx);

                    const protoEl = document.createElement('span');
                    protoEl.className = 'proto-tag';
                    protoEl.textContent = detectProtocol(stream);

                    titleLine.appendChild(nameEl);
                    titleLine.appendChild(protoEl);

                    const urlEl = document.createElement('div');
                    urlEl.className = 'stream-url';
                    urlEl.textContent = stream.url || '';
                    urlEl.title = stream.url || '';

                    meta.appendChild(titleLine);
                    meta.appendChild(urlEl);

                    main.appendChild(meta);

                    const badge = document.createElement('span');
                    badge.className = `stream-badge ${stream.online ? 'online' : 'offline'}`;
                    badge.textContent = stream.online ? 'Online' : 'Offline';

                    row.appendChild(main);
                    row.appendChild(badge);
                    streamList.appendChild(row);
                });
            }
        }
    }
}

function setElemText(id, text) {
    const el = document.getElementById(id);
    if (el && el.textContent !== String(text)) {
        el.textContent = text;
    }
}

function formatUptime(seconds) {
    if (typeof seconds !== 'number' || Number.isNaN(seconds) || seconds < 0) {
        return '--';
    }
    const d = Math.floor(seconds / 86400);
    const h = Math.floor((seconds % 86400) / 3600);
    const m = Math.floor((seconds % 3600) / 60);
    return `${d}d ${h}h ${m}m`;
}

function formatDurationShort(seconds) {
    const s = Math.max(0, Math.floor(seconds));
    const h = Math.floor(s / 3600);
    const m = Math.floor((s % 3600) / 60);
    const rem = s % 60;
    if (h > 0) return `${h}h ${m}m`;
    if (m > 0) return `${m}m ${rem}s`;
    return `${rem}s`;
}

async function postAction(url, body = null, buttonId = null) {
    const btn = buttonId ? document.getElementById(buttonId) : null;
    if (btn) btn.disabled = true;
    try {
        const opts = { method: 'POST' };
        if (body !== null) {
            opts.headers = { 'Content-Type': 'application/json' };
            opts.body = JSON.stringify(body);
        }
        const response = await fetch(url, opts);
        const data = await response.json().catch(() => ({}));
        if (!response.ok || data.status === 'error') {
            throw new Error(data.message || `Request failed (${response.status})`);
        }
        return data;
    } finally {
        if (btn) btn.disabled = false;
    }
}

async function nextScreen() {
    try {
        await postAction('/api/next', { monitor_index: selectedMonitorIndex }, 'next-btn');
        showToast('Switching to next screen', 'info');
        setTimeout(fetchData, 300);
    } catch (e) {
        showToast(`Could not switch screen: ${e.message}`, 'error');
    }
}

async function selectScreen(screenIndex) {
    try {
        await postAction(`/api/screen/${screenIndex}`, { monitor_index: selectedMonitorIndex });
        showToast(`Switching to Screen ${screenIndex + 1}`, 'info');
        setTimeout(fetchData, 300);
    } catch (e) {
        showToast(`Could not switch screen: ${e.message}`, 'error');
    }
}

async function toggleRotation() {
    try {
        await postAction('/api/toggle-rotation', { monitor_index: selectedMonitorIndex }, 'pause-btn');
        fetchData();
    } catch (e) {
        showToast(`Could not toggle rotation: ${e.message}`, 'error');
    }
}

async function restartService() {
    const ok = await confirmAction({
        title: 'Restart OpenSurv Service?',
        message: 'All active camera streams will briefly disconnect while OpenSurv restarts.',
        confirmLabel: 'Restart Service',
    });
    if (!ok) return;
    try {
        await postAction('/api/restart-service', null, 'restart-btn');
        showToast('Restarting OpenSurv service...', 'success');
    } catch (e) {
        showToast(`Failed to restart: ${e.message}`, 'error');
    }
}

async function stopService() {
    const ok = await confirmAction({
        title: 'Stop Display Service?',
        message: 'This stops LightDM and turns off the surveillance display until manually started again.',
        confirmLabel: 'Stop Service',
        danger: true,
    });
    if (!ok) return;
    try {
        await postAction('/api/stop-service', null, 'stop-btn');
        showToast('Stopping OpenSurv display service...', 'info');
    } catch (e) {
        showToast(`Failed to stop service: ${e.message}`, 'error');
    }
}

async function rebootHost() {
    const ok = await confirmAction({
        title: 'Reboot Host Machine?',
        message: 'The Raspberry Pi will immediately reboot and this dashboard will briefly go offline.',
        confirmLabel: 'Reboot Host',
        danger: true,
    });
    if (!ok) return;
    try {
        await postAction('/api/reboot-host', null, 'reboot-btn');
        showToast('Host is rebooting...', 'info');
    } catch (e) {
        showToast(`Failed to reboot: ${e.message}`, 'error');
    }
}

function formatGuiUpdateLabel(gui) {
    if (!gui) return '';
    if (gui.remote_version && gui.remote_version !== gui.local_version) {
        return `(v${gui.remote_version})`;
    }
    if (gui.remote_commit) {
        return gui.remote_version
            ? `(v${gui.remote_version} · ${gui.remote_commit})`
            : `(${gui.remote_commit})`;
    }
    return '';
}

function setUpdateModalStatus(actionEl, label, dotClass = '') {
    if (!actionEl) return;
    actionEl.replaceChildren();
    const wrap = document.createElement('span');
    wrap.className = 'update-status-text';
    if (dotClass) {
        const dot = document.createElement('span');
        dot.className = `update-status-dot ${dotClass}`;
        wrap.appendChild(dot);
    }
    const text = document.createElement('span');
    text.textContent = label;
    wrap.appendChild(text);
    actionEl.appendChild(wrap);
}

function renderUpdateModalData(data) {
    const coreMeta = document.getElementById('upd-core-versions');
    const coreAction = document.getElementById('upd-core-action');
    const guiMeta = document.getElementById('upd-gui-versions');
    const guiAction = document.getElementById('upd-gui-action');

    // OpenSurv Pro row
    if (coreMeta && coreAction) {
        const localStr = data.local ? `v${data.local}` : 'Unknown';
        if (data.error) {
            coreMeta.textContent = `Installed ${localStr} · ${data.error}`;
            setUpdateModalStatus(coreAction, 'Unavailable', 'err');
        } else if (data.update_available) {
            coreMeta.textContent = `Installed ${localStr} → GitHub v${data.remote}`;
            coreAction.replaceChildren();
            const btn = document.createElement('button');
            btn.className = 'btn btn-primary btn-sm';
            btn.textContent = 'Update & Reboot';
            btn.onclick = () => {
                closeUpdateModal();
                applyUpdate();
            };
            coreAction.appendChild(btn);
        } else {
            const remotePart = data.remote ? ` · GitHub v${data.remote}` : '';
            coreMeta.textContent = `Installed ${localStr}${remotePart}`;
            setUpdateModalStatus(coreAction, 'Up to date', 'ok');
        }
    }

    // OpenSurv Manager (GUI Editor) row
    const gui = data.gui_editor || null;
    if (guiMeta && guiAction) {
        if (!gui || !gui.installed) {
            guiMeta.textContent = 'Not installed on this host';
            setUpdateModalStatus(guiAction, 'Not installed');
        } else {
            const localVer = gui.local_version ? `v${gui.local_version}` : 'Installed';
            const localSha = gui.local_commit ? ` (${gui.local_commit})` : '';
            if (gui.error) {
                guiMeta.textContent = `Installed ${localVer}${localSha} · ${gui.error}`;
                setUpdateModalStatus(guiAction, 'Unavailable', 'err');
            } else if (gui.update_available) {
                const remoteVer = gui.remote_version ? `v${gui.remote_version}` : 'latest';
                const remoteSha = gui.remote_commit ? ` (${gui.remote_commit})` : '';
                guiMeta.textContent = `Installed ${localVer}${localSha} → GitHub ${remoteVer}${remoteSha}`;
                guiAction.replaceChildren();
                const btn = document.createElement('button');
                btn.className = 'btn btn-primary btn-sm';
                btn.id = 'modal-apply-gui-btn';
                btn.textContent = 'Update Now';
                btn.onclick = () => applyGuiUpdate(true);
                guiAction.appendChild(btn);
            } else {
                guiMeta.textContent = `Installed ${localVer}${localSha}`;
                setUpdateModalStatus(guiAction, 'Up to date', 'ok');
            }
        }
    }
}

let _sysPackages = [];
let _sysPollTimer = null;

function openUpdateModal() {
    const modal = document.getElementById('update-modal');
    if (!modal) {
        checkForUpdates(true, false);
        return;
    }

    setElemText('upd-core-versions', 'Checking GitHub...');
    setElemText('upd-gui-versions', 'Checking GitHub...');
    setUpdateModalStatus(document.getElementById('upd-core-action'), 'Checking...');
    setUpdateModalStatus(document.getElementById('upd-gui-action'), 'Checking...');

    modal.style.display = 'flex';
    modal.onclick = e => {
        if (e.target === modal) closeUpdateModal();
    };
    document.addEventListener('keydown', _onUpdateModalKey);
    checkForUpdates(true, true);
}

function recheckAllUpdates() {
    checkForUpdates(true, true);
}

function _renderMpvRow(mpv) {
    const meta = document.getElementById('upd-mpv-versions');
    const action = document.getElementById('upd-mpv-action');
    if (!meta || !action) return;

    if (!mpv || !mpv.installed) {
        meta.textContent = 'mpv not detected';
        setUpdateModalStatus(action, 'Not found', 'err');
        return;
    }
    const curVer = mpv.dpkg_version || mpv.version || 'Installed';
    if (mpv.update_available) {
        meta.textContent = `Installed ${curVer} → ${mpv.candidate_version}`;
        action.replaceChildren();
        const btn = document.createElement('button');
        btn.className = 'btn btn-primary btn-sm';
        btn.textContent = 'Update mpv';
        btn.onclick = () => applySystemUpdates('single', ['mpv']);
        action.appendChild(btn);
    } else {
        meta.textContent = `Installed ${curVer}`;
        setUpdateModalStatus(action, 'Up to date', 'ok');
    }
}

function _updateSelectedPkgButtons() {
    const checkboxes = document.querySelectorAll('.sys-pkg-checkbox');
    const checked = Array.from(checkboxes).filter(cb => cb.checked).length;
    const selBtn = document.getElementById('upgrade-selected-btn');
    if (selBtn) {
        selBtn.disabled = checked === 0;
        selBtn.textContent = checked > 0 ? `Upgrade Selected (${checked})` : 'Upgrade Selected';
    }
}

function toggleAllSystemPackages(checked) {
    document.querySelectorAll('.sys-pkg-checkbox').forEach(cb => {
        cb.checked = Boolean(checked);
    });
    _updateSelectedPkgButtons();
}

function _renderSystemPackages(packages) {
    _sysPackages = Array.isArray(packages) ? packages : [];
    const toolbar = document.getElementById('sys-pkg-toolbar');
    const list = document.getElementById('sys-pkg-list');
    const countEl = document.getElementById('sys-pkg-count');
    if (!toolbar || !list) return;

    list.replaceChildren();
    if (_sysPackages.length === 0) {
        toolbar.style.display = 'none';
        list.style.display = 'none';
        return;
    }

    toolbar.style.display = 'flex';
    list.style.display = 'block';
    if (countEl) {
        countEl.textContent = `${_sysPackages.length} upgradable`;
    }

    for (const pkg of _sysPackages) {
        const label = document.createElement('label');
        label.className = 'sys-pkg-item';

        const cb = document.createElement('input');
        cb.type = 'checkbox';
        cb.className = 'sys-pkg-checkbox';
        cb.value = pkg.name;
        cb.checked = false;
        cb.addEventListener('change', _updateSelectedPkgButtons);

        const info = document.createElement('div');
        info.className = 'sys-pkg-info';

        const nameRow = document.createElement('div');
        nameRow.className = 'sys-pkg-name-row';

        const nameSpan = document.createElement('span');
        nameSpan.className = 'sys-pkg-name';
        nameSpan.textContent = pkg.name;
        nameRow.appendChild(nameSpan);

        const vers = document.createElement('div');
        vers.className = 'sys-pkg-vers';
        vers.textContent = `${pkg.current_version} → ${pkg.new_version}`;

        info.appendChild(nameRow);
        info.appendChild(vers);
        label.appendChild(cb);
        label.appendChild(info);
        list.appendChild(label);
    }
    _updateSelectedPkgButtons();
}

function _showSysTerminal(initialText = null) {
    const col = document.getElementById('sys-terminal-col');
    const cols = document.querySelector('#update-modal .update-columns');
    const card = document.querySelector('#update-modal .modal-card-wide');
    const outEl = document.getElementById('sys-pkg-output');
    if (col) col.style.display = 'block';
    if (cols) cols.classList.add('has-terminal');
    if (card) card.classList.add('has-terminal');
    if (outEl) {
        if (initialText !== null) outEl.textContent = initialText;
        requestAnimationFrame(() => {
            outEl.scrollTop = outEl.scrollHeight;
        });
    }
}

function _appendSysTerminal(line) {
    const outEl = document.getElementById('sys-pkg-output');
    if (!outEl) return;
    _showSysTerminal();
    outEl.textContent = outEl.textContent ? `${outEl.textContent}\n${line}` : line;
    requestAnimationFrame(() => {
        outEl.scrollTop = outEl.scrollHeight;
    });
}

async function checkSystemUpdates(refresh = true) {
    const checkBtn = document.getElementById('check-sys-updates-btn');
    const mpvMeta = document.getElementById('upd-mpv-versions');
    const mpvAction = document.getElementById('upd-mpv-action');
    if (checkBtn) {
        checkBtn.disabled = true;
        checkBtn.textContent = 'Checking...';
    }
    if (mpvMeta) mpvMeta.textContent = 'Refreshing apt package lists...';
    if (mpvAction) setUpdateModalStatus(mpvAction, 'Checking...');
    _showSysTerminal(
        refresh
            ? '$ sudo apt-get update\nRefreshing package index...'
            : '$ apt list --upgradable'
    );

    try {
        const res = await fetch(`/api/check-system-updates?refresh=${refresh ? '1' : '0'}`);
        const data = await res.json();
        if (res.status === 409) {
            _startSysUpgradePolling();
            return;
        }
        _renderMpvRow(data.mpv);
        if (!res.ok || data.error) {
            if (mpvMeta && (!data.mpv || !data.mpv.installed)) {
                mpvMeta.textContent = data.error || 'Could not check packages';
            }
            _appendSysTerminal(`Error: ${data.error || 'Failed to check system packages.'}`);
            _renderSystemPackages([]);
            showToast(data.error || 'Failed to check system packages.', 'error');
            return;
        }
        const pkgs = data.packages || [];
        const mpvVer = data.mpv && (data.mpv.dpkg_version || data.mpv.version);
        _appendSysTerminal(
            `Done. ${pkgs.length} upgradable package(s) found.` +
            (mpvVer ? ` (mpv ${mpvVer}${data.mpv.update_available ? ` -> ${data.mpv.candidate_version}` : ' up to date'})` : '')
        );
        _renderSystemPackages(pkgs);
    } catch (e) {
        if (mpvMeta) mpvMeta.textContent = 'Could not reach system update API';
        setUpdateModalStatus(mpvAction, 'Error', 'err');
        _appendSysTerminal('Error: Could not reach system update API.');
        _renderSystemPackages([]);
    } finally {
        if (checkBtn) {
            checkBtn.disabled = false;
            checkBtn.textContent = 'Check Packages';
        }
    }
}

function _setSysUpgradeBusy(busy) {
    const ids = ['check-sys-updates-btn', 'upgrade-selected-btn', 'upgrade-all-btn', 'recheck-updates-btn'];
    ids.forEach(id => {
        const el = document.getElementById(id);
        if (el) el.disabled = busy;
    });
    if (!busy) _updateSelectedPkgButtons();
}

function _startSysUpgradePolling() {
    if (_sysPollTimer !== null) return;
    _setSysUpgradeBusy(true);
    const outEl = document.getElementById('sys-pkg-output');
    _showSysTerminal(outEl && !outEl.textContent ? 'Starting apt-get upgrade...' : null);

    _sysPollTimer = setInterval(async () => {
        try {
            const res = await fetch('/api/system-update-status');
            const st = await res.json();
            if (outEl && st.output) {
                outEl.textContent = st.output;
                requestAnimationFrame(() => {
                    outEl.scrollTop = outEl.scrollHeight;
                });
            }
            if (!st.running && st.done) {
                clearInterval(_sysPollTimer);
                _sysPollTimer = null;
                _setSysUpgradeBusy(false);
                if (st.success) {
                    const extra = st.mpv_upgraded ? ' Restart OpenSurv to apply any mpv changes.' : '';
                    showToast(`${st.message || 'Packages upgraded.'}${extra}`, 'success');
                    checkSystemUpdates(false);
                } else {
                    showToast(st.message || 'Package upgrade failed.', 'error');
                }
            }
        } catch (e) {
            clearInterval(_sysPollTimer);
            _sysPollTimer = null;
            _setSysUpgradeBusy(false);
        }
    }, 1500);
}

async function applySystemUpdates(mode, explicitPackages = null) {
    let packages = [];
    if (mode === 'single' && Array.isArray(explicitPackages)) {
        packages = explicitPackages;
        mode = 'selected';
    } else if (mode === 'selected') {
        packages = Array.from(document.querySelectorAll('.sys-pkg-checkbox:checked')).map(cb => cb.value);
        if (packages.length === 0) {
            showToast('Select at least one package to upgrade.', 'error');
            return;
        }
    }

    const msg = mode === 'all'
        ? `Upgrade all ${_sysPackages.length || ''} available system packages using apt-get?`
        : `Upgrade selected package(s): ${packages.join(', ')}?`;

    const ok = await confirmAction({
        title: mode === 'all' ? 'Upgrade All System Packages?' : 'Upgrade Selected Packages?',
        message: msg,
        confirmLabel: mode === 'all' ? 'Upgrade All' : 'Upgrade Selected',
    });
    if (!ok) return;

    try {
        const res = await fetch('/api/apply-system-updates', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ mode, packages }),
        });
        const data = await res.json();
        if (!res.ok) {
            showToast(data.message || 'Could not start package upgrade.', 'error');
            return;
        }
        showToast(data.message || 'Package upgrade started...', 'info');
        _startSysUpgradePolling();
    } catch (e) {
        showToast(`Package upgrade error: ${e.message}`, 'error');
    }
}

function closeUpdateModal() {
    const modal = document.getElementById('update-modal');
    if (modal) modal.style.display = 'none';
    document.removeEventListener('keydown', _onUpdateModalKey);
}

function _onUpdateModalKey(e) {
    if (e.key === 'Escape') closeUpdateModal();
}

async function checkForUpdates(manual = false, inModal = false) {
    const btn = document.getElementById('check-update-btn');
    const recheckBtn = document.getElementById('recheck-updates-btn');
    if (manual && btn) btn.disabled = true;
    if (recheckBtn) recheckBtn.disabled = true;

    try {
        const response = await fetch('/api/check-update');
        const data = await response.json();

        if (data.local) {
            setElemText('local-version-display', data.local);
            setElemText('header-version', `v${data.local}`);
        }

        const gui = data.gui_editor || null;
        if (gui) {
            if (!gui.installed) {
                setElemText('gui-version-display', 'Not installed');
            } else if (gui.local_version) {
                setElemText('gui-version-display', gui.local_version);
            } else if (gui.local_commit) {
                setElemText('gui-version-display', gui.local_commit);
            }
        }

        const coreUpdate = Boolean(data.update_available);
        const guiUpdate = Boolean(gui && gui.installed && gui.update_available);

        const dot = document.getElementById('update-indicator-dot');
        if (dot) {
            dot.style.display = (coreUpdate || guiUpdate) ? 'inline-block' : 'none';
        }

        const coreBanner = document.getElementById('update-notification');
        if (coreUpdate) {
            const tag = document.getElementById('remote-version-tag');
            if (tag) tag.textContent = `v${data.remote}`;
            if (coreBanner) coreBanner.style.display = 'block';
        } else if (coreBanner) {
            coreBanner.style.display = 'none';
        }

        const guiBanner = document.getElementById('gui-update-notification');
        const inlineGuiBtn = document.getElementById('inline-gui-update-btn');
        if (guiUpdate) {
            const guiTag = document.getElementById('gui-remote-version-tag');
            if (guiTag) guiTag.textContent = formatGuiUpdateLabel(gui);
            if (guiBanner) guiBanner.style.display = 'block';
            if (inlineGuiBtn) inlineGuiBtn.style.display = 'inline-flex';
        } else {
            if (guiBanner) guiBanner.style.display = 'none';
            if (inlineGuiBtn) inlineGuiBtn.style.display = 'none';
        }

        if (inModal) {
            renderUpdateModalData(data);
        } else if (manual) {
            if (coreUpdate && guiUpdate) {
                showToast(`Updates available: OpenSurv Pro v${data.remote} and OpenSurv Manager ${formatGuiUpdateLabel(gui)}`, 'info');
            } else if (coreUpdate) {
                showToast(`Tonys OpenSurv Pro update available: v${data.remote}`, 'info');
            } else if (guiUpdate) {
                showToast(`OpenSurv Manager update available ${formatGuiUpdateLabel(gui)}`, 'info');
            } else if (data.error && (!gui || gui.error)) {
                showToast(`Update check failed: ${data.error}`, 'error');
            } else {
                const guiVerText = gui && gui.installed && gui.local_version
                    ? ` · OpenSurv Manager v${gui.local_version}`
                    : '';
                showToast(`All up to date (OpenSurv Pro v${data.local}${guiVerText})`, 'success');
            }
        }
    } catch (e) {
        if (inModal) {
            setElemText('upd-core-versions', 'Could not reach local update API');
            setElemText('upd-gui-versions', 'Could not reach local update API');
            setUpdateModalStatus(document.getElementById('upd-core-action'), 'Error', 'err');
            setUpdateModalStatus(document.getElementById('upd-gui-action'), 'Error', 'err');
        } else if (manual) {
            showToast('Could not reach local update API.', 'error');
        }
    } finally {
        if (manual && btn) btn.disabled = false;
        if (recheckBtn) recheckBtn.disabled = false;
    }
}

async function applyGuiUpdate(fromModal = false) {
    if (fromModal) closeUpdateModal();
    const ok = await confirmAction({
        title: 'Update OpenSurv Manager?',
        message: 'Pulls the latest OpenSurv Manager from GitHub and restarts port 6453 in place. Live camera displays stay running and no reboot is required.',
        confirmLabel: 'Update Manager',
    });
    if (!ok) return;

    const bannerBtn = document.getElementById('apply-gui-update-btn');
    const inlineBtn = document.getElementById('inline-gui-update-btn');
    const prevLabel = bannerBtn ? bannerBtn.textContent : 'Update GUI Editor';
    if (bannerBtn) {
        bannerBtn.disabled = true;
        bannerBtn.textContent = 'Updating...';
    }
    if (inlineBtn) inlineBtn.disabled = true;

    try {
        const res = await postAction('/api/apply-gui-update');
        if (res.version) {
            setElemText('gui-version-display', res.version);
        }
        closeGuiUpdateNotification();
        if (inlineBtn) inlineBtn.style.display = 'none';
        showToast(res.message || 'OpenSurv Manager updated and restarted.', 'success');
        setTimeout(() => {
            fetchData();
            checkForUpdates(false, false);
        }, 500);
    } catch (e) {
        showToast(`OpenSurv Manager update failed: ${e.message}`, 'error');
    } finally {
        if (bannerBtn) {
            bannerBtn.disabled = false;
            bannerBtn.textContent = prevLabel;
        }
        if (inlineBtn) inlineBtn.disabled = false;
    }
}

async function applyUpdate() {
    const ok = await confirmAction({
        title: 'Install Update & Reboot?',
        message: 'This will pull the latest OpenSurvPro release, run the installer, and reboot the host.',
        confirmLabel: 'Install & Reboot',
    });
    if (!ok) return;
    try {
        await postAction('/api/apply-update');
        showToast('Update started — host will reboot shortly.', 'success');
        closeUpdateNotification();
    } catch (e) {
        showToast(`Update failed: ${e.message}`, 'error');
    }
}

function closeUpdateNotification() {
    const banner = document.getElementById('update-notification');
    if (banner) banner.style.display = 'none';
}

function closeGuiUpdateNotification() {
    const banner = document.getElementById('gui-update-notification');
    if (banner) banner.style.display = 'none';
}

function startPolling() {
    if (pollTimerId !== null) return;
    pollTimerId = setInterval(() => {
        if (!document.hidden) {
            fetchData();
        }
    }, 2000);
}

document.addEventListener('DOMContentLoaded', () => {
    fetchData();
    checkForUpdates(false);
    startPolling();

    document.addEventListener('visibilitychange', () => {
        if (!document.hidden) {
            fetchData();
        }
    });
});


