let isFetchingStatus = false;
let pollTimerId = null;
let selectedMonitorIndex = 0;
let lastStatusData = null;
let lastStreamsSig = null;
let lastMonitorsSig = null;
let lastNetSig = null;
let lastTabsSig = null;
let lastPillsSig = null;
let lastScheduleSig = null;
let currentScheduleState = null;
let allTimezones = [];
let currentTimeInfo = null;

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

    const isDeactivated = Boolean(sm.is_deactivated);
    const sched = data.schedule || null;
    if (sched) {
        currentScheduleState = sched;
        renderSchedulePanel(sched);
        const msgCb = document.getElementById('manual-standby-msg-toggle');
        if (msgCb && typeof sched.show_standby_message === 'boolean') {
            msgCb.checked = sched.show_standby_message;
        }
        const touchCb = document.getElementById('manual-touch-override-toggle');
        if (touchCb && typeof sched.allow_touch_override === 'boolean') {
            touchCb.checked = sched.allow_touch_override;
        }
        const timeoutEl = document.getElementById('manual-touch-timeout');
        const timeoutRow = document.getElementById('manual-touch-timeout-row');
        if (timeoutEl && typeof sched.touch_override_timeout === 'number' && document.activeElement !== timeoutEl) {
            timeoutEl.value = String(sched.touch_override_timeout);
        }
        if (timeoutRow) {
            timeoutRow.style.display = sched.allow_touch_override ? 'flex' : 'none';
        }
    }

    if (data.time_info) {
        updateTimeDisplay(data.time_info);
    }

    // Display Playback Header & Progress
    setElemText('screen-name', isDeactivated ? 'Display Deactivated' : formatScreenName(activeScreen.name, sm.active_index));

    const modeBadge = document.getElementById('rotation-mode-badge');
    const effectiveCount = sm.effective_screens_count != null ? sm.effective_screens_count : (sm.screens_count || 0);
    const isSingleScreen = effectiveCount <= 1;
    const isPaused = Boolean(sm.disable_autorotation);
    if (modeBadge) {
        modeBadge.classList.remove('auto', 'paused', 'standby');
        if (isDeactivated) {
            const reason = sched && sched.reason;
            modeBadge.textContent = reason === 'scheduled_deactivate' ? 'Scheduled Off' : 'Standby';
            modeBadge.classList.add('standby');
        } else if (isSingleScreen) {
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
        if (isDeactivated) {
            const ruleName = sched && sched.active_rule ? ` · Rule: ${sched.active_rule.name}` : '';
            timingEl.textContent = `Video output paused · streams stopped${ruleName}`;
        } else if (sched && sched.reason === 'touch_override' && sched.override_remaining != null) {
            timingEl.textContent = `Manual override · returning to off in ${sched.override_remaining}s`;
        } else if (isSingleScreen) {
            const ruleName = sched && sched.active_rule ? ` · Rule: ${sched.active_rule.name}` : '';
            timingEl.textContent = `Active for ${formatDurationShort(runTime)}${ruleName}`;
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
        if (!isDeactivated && !isSingleScreen && duration > 0) {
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
        pauseBtn.disabled = isDeactivated || isSingleScreen;
    }

    const nextBtn = document.getElementById('next-btn');
    if (nextBtn) {
        nextBtn.disabled = isDeactivated || isSingleScreen;
    }

    const standbyBtn = document.getElementById('standby-btn');
    if (standbyBtn) {
        const manualStandby = Boolean(sched && sched.manual_standby);
        standbyBtn.textContent = manualStandby ? 'Reactivate' : 'Deactivate';
        standbyBtn.className = manualStandby ? 'btn btn-primary' : 'btn btn-secondary';
    }

    // Direct screen jump chips
    const screenPills = document.getElementById('screen-pills');
    const screensCount = sm.screens_count || 0;
    const allowedSet = Array.isArray(sm.allowed_screens) ? sm.allowed_screens : null;
    const pillsSig = `${screensCount}:${sm.active_index}:${isDeactivated}:${JSON.stringify(allowedSet)}`;
    if (screenPills && pillsSig !== lastPillsSig) {
        lastPillsSig = pillsSig;
        if (screensCount > 1) {
            screenPills.style.display = 'flex';
            screenPills.replaceChildren();
            for (let i = 0; i < screensCount; i++) {
                const isAllowed = !allowedSet || allowedSet.includes(i);
                const chip = document.createElement('button');
                chip.className = `screen-chip${!isDeactivated && i === sm.active_index ? ' active' : ''}`;
                chip.textContent = `Screen ${i + 1}`;
                chip.disabled = isDeactivated || !isAllowed;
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

// ===== Display Standby & Schedule Management =====

const DAY_NAMES = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'];

function formatDaysSummary(days) {
    if (!Array.isArray(days) || days.length === 0) return 'No days';
    const sorted = [...days].sort((a, b) => a - b);
    if (sorted.length === 7) return 'Every day';
    if (sorted.join(',') === '0,1,2,3,4') return 'Weekdays';
    if (sorted.join(',') === '5,6') return 'Weekends';
    return sorted.map(d => DAY_NAMES[d] || d).join(', ');
}

function formatTime12h(hhmm) {
    if (!hhmm || typeof hhmm !== 'string') return hhmm || '';
    const parts = hhmm.trim().split(':');
    if (parts.length < 2) return hhmm;
    const h = parseInt(parts[0], 10);
    const m = parts[1];
    if (Number.isNaN(h)) return hhmm;
    const period = h >= 12 ? 'PM' : 'AM';
    const h12 = h % 12 === 0 ? 12 : h % 12;
    return `${h12}:${m} ${period}`;
}

function formatRuleActionSummary(rule) {
    if (rule.action === 'deactivate') return 'Deactivate Display';
    const screens = Array.isArray(rule.screens) ? rule.screens : [];
    if (screens.length === 0) return 'All Screens';
    return screens.map(s => `Screen ${s + 1}`).join(', ');
}

function renderSchedulePanel(sched) {
    const sig = JSON.stringify(sched);
    if (sig === lastScheduleSig) return;
    lastScheduleSig = sig;

    const meta = document.getElementById('schedule-status-meta');
    const toggleBtn = document.getElementById('schedule-toggle-btn');
    const listEl = document.getElementById('schedule-rules-list');

    if (meta) {
        if (sched.manual_standby) {
            meta.textContent = 'Manual Standby Active';
        } else if (!sched.enabled) {
            meta.textContent = `Disabled · ${sched.rules_count || 0} rule(s)`;
        } else if (sched.active_rule) {
            meta.textContent = `Active: ${sched.active_rule.name}`;
        } else {
            meta.textContent = `Enabled · ${sched.server_time || ''}`;
        }
    }

    if (toggleBtn) {
        toggleBtn.textContent = sched.enabled ? 'Disable Schedule' : 'Enable Schedule';
        toggleBtn.className = sched.enabled ? 'btn btn-secondary btn-sm' : 'btn btn-primary btn-sm';
    }

    if (!listEl) return;
    const rules = Array.isArray(sched.rules) ? sched.rules : [];
    listEl.replaceChildren();

    if (rules.length === 0) {
        const empty = document.createElement('div');
        empty.className = 'empty-state';
        empty.textContent = 'No schedule rules configured. Add a rule to switch screen setups or deactivate the display at specific times.';
        listEl.appendChild(empty);
        return;
    }

    const activeRuleId = sched.active_rule ? sched.active_rule.id : null;

    rules.forEach(rule => {
        const isActiveNow = Boolean(sched.enabled && !sched.manual_standby && activeRuleId === rule.id);
        const row = document.createElement('div');
        row.className = `schedule-row${rule.enabled ? '' : ' disabled'}`;

        const main = document.createElement('div');
        main.className = 'schedule-row-main';

        const dot = document.createElement('span');
        dot.className = `schedule-dot${isActiveNow ? ' active' : ''}${rule.action === 'deactivate' ? ' deactivate' : ''}`;

        const info = document.createElement('div');
        info.className = 'schedule-info';

        const titleLine = document.createElement('div');
        titleLine.className = 'schedule-title-line';

        const nameEl = document.createElement('span');
        nameEl.className = 'schedule-name';
        nameEl.textContent = rule.name || 'Untitled Rule';
        titleLine.appendChild(nameEl);

        if (isActiveNow) {
            const badge = document.createElement('span');
            badge.className = `schedule-badge${rule.action === 'deactivate' ? ' deactivate' : ''}`;
            badge.textContent = rule.action === 'deactivate' ? 'Standby Active' : 'Active Now';
            titleLine.appendChild(badge);
        }

        const metaLine = document.createElement('div');
        metaLine.className = 'schedule-meta mono';
        const monText = rule.monitor_index != null ? ` · Mon ${rule.monitor_index + 1}` : '';
        metaLine.textContent = `${formatTime12h(rule.start_time)}–${formatTime12h(rule.end_time)} · ${formatDaysSummary(rule.days)} · ${formatRuleActionSummary(rule)}${monText}`;

        info.appendChild(titleLine);
        info.appendChild(metaLine);
        main.appendChild(dot);
        main.appendChild(info);

        const actions = document.createElement('div');
        actions.className = 'schedule-row-actions';

        const enableBtn = document.createElement('button');
        enableBtn.className = 'btn btn-secondary btn-xs';
        enableBtn.textContent = rule.enabled ? 'On' : 'Off';
        enableBtn.onclick = () => toggleRuleEnabled(rule.id);

        const editBtn = document.createElement('button');
        editBtn.className = 'btn btn-secondary btn-xs';
        editBtn.textContent = 'Edit';
        editBtn.onclick = () => openScheduleModal(rule);

        const delBtn = document.createElement('button');
        delBtn.className = 'btn btn-danger-outline btn-xs';
        delBtn.textContent = 'Delete';
        delBtn.onclick = () => deleteScheduleRule(rule.id, rule.name);

        actions.appendChild(enableBtn);
        actions.appendChild(editBtn);
        actions.appendChild(delBtn);

        row.appendChild(main);
        row.appendChild(actions);
        listEl.appendChild(row);
    });
}

async function toggleStandby() {
    const manualStandby = Boolean(currentScheduleState && currentScheduleState.manual_standby);
    const nextStandby = !manualStandby;
    try {
        const res = await postAction('/api/display/standby', { standby: nextStandby });
        if (res.schedule) {
            currentScheduleState = res.schedule;
            lastScheduleSig = null;
        }
        showToast(nextStandby ? 'Display deactivated (standby).' : 'Display reactivated.', 'success');
        fetchData();
    } catch (e) {
        showToast(`Failed to toggle standby: ${e.message}`, 'error');
    }
}

async function toggleScheduleEnabled() {
    const enabled = Boolean(currentScheduleState && currentScheduleState.enabled);
    try {
        const res = await postAction('/api/schedule/toggle', { enabled: !enabled });
        if (res.schedule) {
            currentScheduleState = res.schedule;
            lastScheduleSig = null;
        }
        showToast(!enabled ? 'Schedule system enabled.' : 'Schedule system disabled.', 'success');
        fetchData();
    } catch (e) {
        showToast(`Failed to toggle schedule: ${e.message}`, 'error');
    }
}

async function persistScheduleRules(rules, autoEnable = false) {
    const enabled = autoEnable ? true : Boolean(currentScheduleState && currentScheduleState.enabled);
    const res = await postAction('/api/schedule', { enabled, rules });
    if (res.schedule) {
        currentScheduleState = res.schedule;
        lastScheduleSig = null;
    }
    fetchData();
}

async function toggleRuleEnabled(ruleId) {
    const rules = (currentScheduleState && currentScheduleState.rules) ? [...currentScheduleState.rules] : [];
    const updated = rules.map(r => (r.id === ruleId ? { ...r, enabled: !r.enabled } : r));
    try {
        await persistScheduleRules(updated);
    } catch (e) {
        showToast(`Failed to update rule: ${e.message}`, 'error');
    }
}

async function deleteScheduleRule(ruleId, ruleName) {
    const ok = await confirmAction({
        title: 'Delete Schedule Rule?',
        message: `Remove "${ruleName || 'this rule'}" from the display schedule?`,
        confirmLabel: 'Delete',
        danger: true,
    });
    if (!ok) return;
    const rules = (currentScheduleState && currentScheduleState.rules) ? currentScheduleState.rules : [];
    const updated = rules.filter(r => r.id !== ruleId);
    try {
        await persistScheduleRules(updated);
        showToast('Schedule rule deleted.', 'success');
    } catch (e) {
        showToast(`Failed to delete rule: ${e.message}`, 'error');
    }
}

function setScheduleDays(days) {
    const set = new Set(days);
    document.querySelectorAll('#sched-days-pills input[data-day]').forEach(cb => {
        cb.checked = set.has(Number(cb.dataset.day));
    });
}

function onScheduleActionChange() {
    const action = document.getElementById('sched-action').value;
    const screensField = document.getElementById('sched-screens-field');
    const standbyMsgField = document.getElementById('sched-standby-msg-field');
    if (screensField) {
        screensField.style.display = action === 'screens' ? 'flex' : 'none';
    }
    if (standbyMsgField) {
        standbyMsgField.style.display = action === 'deactivate' ? 'flex' : 'none';
    }
}

function renderScheduleScreenCheckboxes(selectedScreens = []) {
    const grid = document.getElementById('sched-screens-grid');
    if (!grid) return;
    const monSel = document.getElementById('sched-monitor');
    const monIdx = monSel && monSel.value !== '' ? Number(monSel.value) : 0;
    const managers = (lastStatusData && Array.isArray(lastStatusData.screenmanagers)) ? lastStatusData.screenmanagers : [];
    const sm = managers[monIdx] || managers[0];
    const count = sm ? (sm.screens_count || 0) : 0;
    const selectedSet = new Set(selectedScreens);

    grid.replaceChildren();
    if (count === 0) {
        const span = document.createElement('span');
        span.className = 'form-hint';
        span.textContent = 'No screens detected.';
        grid.appendChild(span);
        return;
    }

    for (let i = 0; i < count; i++) {
        const label = document.createElement('label');
        label.className = 'sched-screen-opt';
        const cb = document.createElement('input');
        cb.type = 'checkbox';
        cb.value = String(i);
        cb.checked = selectedSet.has(i);
        const text = document.createElement('span');
        text.textContent = `Screen ${i + 1}`;
        label.appendChild(cb);
        label.appendChild(text);
        grid.appendChild(label);
    }
}

function openScheduleModal(rule = null) {
    const modal = document.getElementById('schedule-modal');
    if (!modal) return;

    document.getElementById('schedule-modal-title').textContent = rule ? 'Edit Schedule Rule' : 'Add Schedule Rule';
    document.getElementById('sched-rule-id').value = rule ? rule.id : '';
    document.getElementById('sched-rule-name').value = rule ? rule.name : '';
    document.getElementById('sched-start-time').value = rule ? rule.start_time : '08:00';
    document.getElementById('sched-end-time').value = rule ? rule.end_time : '18:00';
    setScheduleDays(rule ? rule.days : [0, 1, 2, 3, 4, 5, 6]);

    const managers = (lastStatusData && Array.isArray(lastStatusData.screenmanagers)) ? lastStatusData.screenmanagers : [];
    const monField = document.getElementById('sched-monitor-field');
    const monSel = document.getElementById('sched-monitor');
    if (monField && monSel) {
        monSel.replaceChildren();
        const allOpt = document.createElement('option');
        allOpt.value = '';
        allOpt.textContent = 'All Monitors';
        monSel.appendChild(allOpt);
        managers.forEach((m, idx) => {
            const opt = document.createElement('option');
            opt.value = String(idx);
            opt.textContent = (m.monitor && m.monitor.monitor_id) ? m.monitor.monitor_id : `Monitor ${idx + 1}`;
            monSel.appendChild(opt);
        });
        monSel.value = (rule && rule.monitor_index != null) ? String(rule.monitor_index) : '';
        monField.style.display = managers.length > 1 ? 'flex' : 'none';
    }

    const actionEl = document.getElementById('sched-action');
    if (actionEl) actionEl.value = rule ? rule.action : 'screens';
    onScheduleActionChange();
    const schedMsgCb = document.getElementById('sched-standby-msg');
    if (schedMsgCb) {
        schedMsgCb.checked = rule && typeof rule.show_standby_message === 'boolean'
            ? rule.show_standby_message
            : true;
    }
    const schedTouchCb = document.getElementById('sched-touch-override');
    if (schedTouchCb) {
        schedTouchCb.checked = rule && typeof rule.allow_touch_override === 'boolean'
            ? rule.allow_touch_override
            : false;
    }
    const schedTimeoutEl = document.getElementById('sched-touch-timeout');
    if (schedTimeoutEl) {
        schedTimeoutEl.value = rule && typeof rule.touch_override_timeout === 'number'
            ? String(rule.touch_override_timeout)
            : '60';
    }
    onSchedTouchOverrideChange();
    renderScheduleScreenCheckboxes(rule ? (rule.screens || []) : []);

    modal.style.display = 'flex';
}

function closeScheduleModal() {
    const modal = document.getElementById('schedule-modal');
    if (modal) modal.style.display = 'none';
}

async function saveScheduleRule(event) {
    event.preventDefault();
    const id = document.getElementById('sched-rule-id').value.trim();
    const name = document.getElementById('sched-rule-name').value.trim() || 'Untitled Rule';
    const startTime = document.getElementById('sched-start-time').value || '08:00';
    const endTime = document.getElementById('sched-end-time').value || '18:00';
    const days = Array.from(document.querySelectorAll('#sched-days-pills input[data-day]:checked'))
        .map(cb => Number(cb.dataset.day));

    if (days.length === 0) {
        showToast('Select at least one day of the week.', 'error');
        return;
    }

    const monVal = document.getElementById('sched-monitor').value;
    const monitorIndex = monVal === '' ? null : Number(monVal);
    const action = document.getElementById('sched-action').value;
    const screens = action === 'screens'
        ? Array.from(document.querySelectorAll('#sched-screens-grid input[type="checkbox"]:checked'))
            .map(cb => Number(cb.value))
        : [];

    const existingRules = (currentScheduleState && Array.isArray(currentScheduleState.rules))
        ? [...currentScheduleState.rules]
        : [];

    const newRule = {
        id: id || undefined,
        name,
        enabled: true,
        days,
        start_time: startTime,
        end_time: endTime,
        monitor_index: monitorIndex,
        action,
        screens,
        show_standby_message: action === 'deactivate'
            ? Boolean(document.getElementById('sched-standby-msg')?.checked ?? true)
            : false,
        allow_touch_override: action === 'deactivate'
            ? Boolean(document.getElementById('sched-touch-override')?.checked ?? false)
            : false,
        touch_override_timeout: action === 'deactivate'
            ? Math.max(0, Number(document.getElementById('sched-touch-timeout')?.value ?? 60) || 0)
            : 60,
    };

    let updatedRules;
    const isNew = !id;
    if (id) {
        const old = existingRules.find(r => r.id === id);
        if (old) newRule.enabled = old.enabled;
        updatedRules = existingRules.map(r => (r.id === id ? newRule : r));
    } else {
        updatedRules = [...existingRules, newRule];
    }

    try {
        // Auto-enable schedule when adding the first rule
        const shouldAutoEnable = isNew && existingRules.length === 0;
        await persistScheduleRules(updatedRules, shouldAutoEnable);
        closeScheduleModal();
        showToast(id ? 'Schedule rule updated.' : 'Schedule rule added.', 'success');
    } catch (e) {
        showToast(`Failed to save rule: ${e.message}`, 'error');
    }
}

async function toggleManualStandbyMessage(enabled) {
    try {
        const res = await postAction('/api/display/standby', { show_standby_message: Boolean(enabled) });
        if (res.schedule) {
            currentScheduleState = res.schedule;
            lastScheduleSig = null;
        }
        showToast(enabled ? 'Standby message enabled.' : 'Standby message hidden.', 'success');
        fetchData();
    } catch (e) {
        showToast(`Failed to update standby message: ${e.message}`, 'error');
    }
}

async function toggleManualTouchOverride(enabled) {
    try {
        const res = await postAction('/api/display/standby', { allow_touch_override: Boolean(enabled) });
        if (res.schedule) {
            currentScheduleState = res.schedule;
            lastScheduleSig = null;
        }
        showToast(enabled ? 'Touchscreen override buttons enabled.' : 'Touchscreen override buttons disabled.', 'success');
        fetchData();
    } catch (e) {
        showToast(`Failed to update touchscreen override: ${e.message}`, 'error');
    }
}

function onSchedTouchOverrideChange() {
    const cb = document.getElementById('sched-touch-override');
    const row = document.getElementById('sched-touch-timeout-row');
    if (row && cb) {
        row.style.display = cb.checked ? 'flex' : 'none';
    }
}

async function updateManualTouchTimeout(val) {
    const seconds = Math.max(0, Math.min(86400, Number(val) || 0));
    try {
        const res = await postAction('/api/display/standby', { touch_override_timeout: seconds });
        if (res.schedule) {
            currentScheduleState = res.schedule;
            lastScheduleSig = null;
        }
        showToast(seconds > 0 ? `Auto-return set to ${seconds}s.` : 'Auto-return disabled (stays on).', 'success');
        fetchData();
    } catch (e) {
        showToast(`Failed to update timeout: ${e.message}`, 'error');
    }
}

// ===== System Time, NTP & Timezone Management =====

function updateTimeDisplay(ti) {
    currentTimeInfo = ti;
    const clockText = document.getElementById('topbar-clock-text');
    if (clockText) {
        const tzPart = ti.tz_abbr || ti.timezone || '';
        clockText.textContent = `${ti.time || '--:--:--'}${tzPart ? ` ${tzPart}` : ''}`;
    }
    const sysTimeEl = document.getElementById('sys-time-display');
    if (sysTimeEl) {
        const ntpTag = ti.ntp_enabled === true ? 'NTP' : (ti.ntp_enabled === false ? 'Manual' : '');
        sysTimeEl.textContent = `${ti.display || ti.time || '--'} · ${ti.timezone || 'Local'}${ntpTag ? ` (${ntpTag})` : ''}`;
    }
    const modalCur = document.getElementById('modal-current-time');
    if (modalCur) {
        modalCur.textContent = `${ti.date || ''} ${ti.time || ''}`.trim();
    }
    const ntpBadge = document.getElementById('modal-ntp-badge');
    if (ntpBadge) {
        ntpBadge.classList.remove('auto', 'paused');
        if (ti.ntp_synchronized) {
            ntpBadge.textContent = 'NTP Synced';
            ntpBadge.classList.add('auto');
        } else if (ti.ntp_enabled) {
            ntpBadge.textContent = 'NTP Pending';
        } else {
            ntpBadge.textContent = 'Manual';
            ntpBadge.classList.add('paused');
        }
    }
}

function filterTimezoneOptions(query = '') {
    const select = document.getElementById('time-timezone');
    if (!select) return;
    const q = query.trim().toLowerCase();
    const currentVal = select.value || (currentTimeInfo && currentTimeInfo.timezone) || '';
    const filtered = q ? allTimezones.filter(tz => tz.toLowerCase().includes(q)) : allTimezones;

    select.replaceChildren();
    filtered.forEach(tz => {
        const opt = document.createElement('option');
        opt.value = tz;
        opt.textContent = tz;
        if (tz === currentVal) opt.selected = true;
        select.appendChild(opt);
    });
}

function onNtpToggleChange() {
    const ntpCb = document.getElementById('time-ntp-enabled');
    const manualField = document.getElementById('time-manual-field');
    if (manualField && ntpCb) {
        manualField.style.display = ntpCb.checked ? 'none' : 'flex';
    }
}

async function openTimeModal() {
    const modal = document.getElementById('time-modal');
    if (!modal) return;
    modal.style.display = 'flex';

    try {
        const res = await fetch('/api/time');
        const data = await res.json();
        if (data.timezones) {
            allTimezones = data.timezones;
        }
        if (data.time_info) {
            updateTimeDisplay(data.time_info);
            const ntpCb = document.getElementById('time-ntp-enabled');
            if (ntpCb) {
                ntpCb.checked = data.time_info.ntp_enabled !== false;
            }
            const manualInput = document.getElementById('time-manual-input');
            if (manualInput) {
                manualInput.value = `${data.time_info.date || ''} ${data.time_info.time_24 || data.time_info.time || ''}`.trim();
            }
            onNtpToggleChange();
        }
        const filterEl = document.getElementById('time-tz-filter');
        if (filterEl) filterEl.value = '';
        filterTimezoneOptions('');
    } catch (e) {
        showToast(`Failed to load time settings: ${e.message}`, 'error');
    }
}

function closeTimeModal() {
    const modal = document.getElementById('time-modal');
    if (modal) modal.style.display = 'none';
}

async function saveTimeSettings(event) {
    event.preventDefault();
    const saveBtn = document.getElementById('save-time-btn');
    const tz = document.getElementById('time-timezone').value;
    const ntpEnabled = document.getElementById('time-ntp-enabled').checked;
    const manualTime = document.getElementById('time-manual-input').value.trim();

    if (saveBtn) saveBtn.disabled = true;
    try {
        const payload = { timezone: tz, ntp_enabled: ntpEnabled };
        if (!ntpEnabled && manualTime) {
            payload.manual_time = manualTime;
        }
        const res = await postAction('/api/time', payload);
        if (res.time_info) {
            updateTimeDisplay(res.time_info);
        }
        closeTimeModal();
        showToast('Time and NTP settings updated.', 'success');
        fetchData();
    } catch (e) {
        showToast(`Failed to update time settings: ${e.message}`, 'error');
    } finally {
        if (saveBtn) saveBtn.disabled = false;
    }
}


