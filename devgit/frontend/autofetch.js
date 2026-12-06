// ==========================================
// DevGit — Background Auto-fetch & Behind Notifications
// ==========================================

const AUTOFETCH_POLL_MS = 60 * 1000;
const AUTOFETCH_OFFLINE_POLL_MS = 5 * 60 * 1000;

let _autofetchLastRunId = null;
let _autofetchUnseen = 0;
let _autofetchStatus = null;
let _autofetchTimer = null;
let _autofetchFastTimer = null;
let _autofetchBadgeObserver = null;

function openAutofetchModal() {
    devgitModal({
        id: 'devgitAutofetchModal',
        icon: '⏱️',
        title: 'Auto-fetch & Notifications',
        width: 820,
        body: `
            <div style="display:flex; flex-wrap:wrap; align-items:center; gap:14px; margin-bottom:12px;">
                <label style="display:flex; align-items:center; gap:6px; font-size:13px; color:#e2e8f0;">
                    <input type="checkbox" id="autofetchEnabled"> Fetch all repos in the background
                </label>
                <label style="display:flex; align-items:center; gap:6px; font-size:13px; color:#cbd5e1;">
                    Every <input type="number" id="autofetchInterval" class="ui-input" min="2" max="240" style="width:80px;"> minutes
                </label>
            </div>
            <div id="autofetchSummary" style="font-size:12px; color:#94a3b8; margin-bottom:10px;"></div>
            <div id="autofetchTable"></div>
        `,
        footer: `
            <button class="ui-button" data-variant="primary" data-size="sm" type="button" onclick="saveAutofetchConfig()">Save</button>
            <button class="ui-button" data-variant="secondary" data-size="sm" type="button" onclick="runAutofetchNow()">Fetch now</button>
        `
    });

    _autofetchUnseen = 0;
    _autofetchUpdateTitle();
    devgitShowModal('devgitAutofetchModal');
    refreshAutofetchStatus(true);
}

async function saveAutofetchConfig() {
    const enabled = document.getElementById('autofetchEnabled').checked;
    const interval = Number(document.getElementById('autofetchInterval').value || 10);
    if (enabled) requestNotificationPermission();
    try {
        const data = await devgitPost('/api/git/autofetch/config', {
            enabled,
            intervalMinutes: interval,
            githubToken: devgitGithubToken()
        });
        if (!data.success) {
            showToast(data.error || 'Could not save auto-fetch settings', 'error');
            return;
        }
        showToast(enabled ? `Auto-fetch on: every ${data.config.intervalMinutes} min` : 'Auto-fetch off', 'success');
        _autofetchApplyStatus(data, true);
        _autofetchWatchWhileRunning();
    } catch (err) {
        showToast('Network error: ' + err.message, 'error');
    }
}

async function runAutofetchNow() {
    try {
        const data = await devgitPost('/api/git/autofetch/run', { githubToken: devgitGithubToken() });
        if (!data.success) {
            showToast(data.error || 'Could not start fetch', 'error');
            return;
        }
        showToast(data.message || 'Fetching…', 'info');
        _autofetchWatchWhileRunning();
    } catch (err) {
        showToast('Network error: ' + err.message, 'error');
    }
}

// Poll quickly while a run is in progress so the table and notifications update promptly.
function _autofetchWatchWhileRunning() {
    clearTimeout(_autofetchFastTimer);
    _autofetchFastTimer = setTimeout(async () => {
        const status = await refreshAutofetchStatus(false);
        if (status && status.running) _autofetchWatchWhileRunning();
    }, 1500);
}

async function refreshAutofetchStatus(syncForm) {
    let data;
    try {
        data = await devgitGet('/api/git/autofetch/status');
    } catch (_) {
        return null; // server not reachable; the scheduled poll backs off
    }
    if (!data || !data.success) return null;
    _autofetchApplyStatus(data, syncForm);
    return data;
}

function _autofetchApplyStatus(data, syncForm) {
    _autofetchStatus = data;
    const isFirst = _autofetchLastRunId === null;
    if (!isFirst && data.runId !== _autofetchLastRunId) {
        const newly = (data.repos || []).filter(r => r.newlyBehind);
        if (newly.length) _autofetchNotify(newly);
        if (typeof loadGitRepos === 'function') loadGitRepos(true);
    }
    _autofetchLastRunId = data.runId;
    _autofetchApplyBadges();
    _autofetchRender(syncForm);
}

function _autofetchNotify(repos) {
    const names = repos.map(r => `${r.name} (${r.behind} behind)`).join(', ');
    const text = repos.length === 1 ? `New remote commits: ${names}` : `${repos.length} repos have new remote commits: ${names}`;
    showToast(text, 'info');
    if ('Notification' in window && Notification.permission === 'granted') {
        try { new Notification('DevGit', { body: text }); } catch (_) { /* some browsers need a service worker */ }
    }
    const modal = document.getElementById('devgitAutofetchModal');
    if (!modal || modal.classList.contains('hidden')) {
        _autofetchUnseen += repos.length;
        _autofetchUpdateTitle();
    }
}

function _autofetchUpdateTitle() {
    const base = document.title.replace(/^\(\d+\)\s/, '');
    document.title = _autofetchUnseen > 0 ? `(${_autofetchUnseen}) ${base}` : base;
}

function _autofetchApplyBadges() {
    if (!_autofetchStatus) return;
    const behindByPath = new Map((_autofetchStatus.repos || []).map(r => [r.path, r.behind]));
    document.querySelectorAll('.git-repo[data-repo-path-enc]').forEach(card => {
        const path = decodeURIComponent(card.getAttribute('data-repo-path-enc') || '');
        const behind = behindByPath.get(path) || 0;
        let badge = card.querySelector('.devgit-autofetch-badge');
        if (behind <= 0) {
            if (badge) badge.remove();
            return;
        }
        if (!badge) {
            badge = document.createElement('span');
            badge.className = 'devgit-autofetch-badge';
            badge.style.cssText = 'position:absolute; top:6px; right:6px; font-size:10px; font-weight:700; padding:1px 6px; border-radius:999px; background:#f59e0b; color:#000; pointer-events:none; z-index:2;';
            if (getComputedStyle(card).position === 'static') card.style.position = 'relative';
            card.appendChild(badge);
        }
        const text = `⬇ ${behind}`;
        if (badge.textContent !== text) badge.textContent = text;
        badge.title = `${behind} commit(s) behind upstream (auto-fetch)`;
    });
}

function _autofetchRelative(ts) {
    if (!ts) return '—';
    const secs = Math.max(0, Math.round(Date.now() / 1000 - ts));
    if (secs < 60) return `${secs}s ago`;
    if (secs < 3600) return `${Math.round(secs / 60)} min ago`;
    return `${Math.round(secs / 3600)} h ago`;
}

function _autofetchRender(syncForm) {
    const data = _autofetchStatus;
    const table = document.getElementById('autofetchTable');
    if (!data || !table) return;

    if (syncForm) {
        document.getElementById('autofetchEnabled').checked = !!data.config.enabled;
        document.getElementById('autofetchInterval').value = data.config.intervalMinutes;
    }

    const summary = document.getElementById('autofetchSummary');
    const parts = [];
    parts.push(data.config.enabled ? `On, every ${data.config.intervalMinutes} min` : 'Off');
    if (data.running) parts.push('fetching now…');
    else if (data.lastRunAt) parts.push(`last run ${_autofetchRelative(data.lastRunAt)}`);
    if (data.nextRunAt && !data.running) parts.push(`next in ~${Math.max(0, Math.round((data.nextRunAt - Date.now() / 1000) / 60))} min`);
    parts.push(`${data.behindCount} repo(s) behind`);
    summary.textContent = parts.join(' · ');

    const repos = data.repos || [];
    if (!repos.length) {
        table.innerHTML = devgitMessage(data.running ? 'Fetching repositories…' : 'No fetch has run yet. Click "Fetch now" or enable auto-fetch.');
        return;
    }
    table.innerHTML = `
        <table style="width:100%; border-collapse:collapse; font-size:12px; color:#cbd5e1;">
            <thead>
                <tr style="text-align:left; color:#94a3b8; border-bottom:1px solid rgba(255,255,255,0.08);">
                    <th style="padding:6px;">Repository</th><th style="padding:6px;">Branch</th>
                    <th style="padding:6px;">Behind</th><th style="padding:6px;">Ahead</th>
                    <th style="padding:6px;">Fetched</th><th style="padding:6px;">Status</th>
                </tr>
            </thead>
            <tbody>
                ${repos.map(r => `
                    <tr style="border-bottom:1px solid rgba(255,255,255,0.04);">
                        <td style="padding:6px; font-weight:600;">${escapeHtml(r.name)}${r.newlyBehind ? ' <span style="color:#f59e0b;">● new</span>' : ''}</td>
                        <td style="padding:6px; font-family:monospace;">${escapeHtml(r.branch || '')}</td>
                        <td style="padding:6px; color:${r.behind > 0 ? '#f59e0b' : '#64748b'};">${r.behind}</td>
                        <td style="padding:6px; color:${r.ahead > 0 ? '#38bdf8' : '#64748b'};">${r.ahead}</td>
                        <td style="padding:6px;">${_autofetchRelative(r.fetchedAt)}</td>
                        <td style="padding:6px; color:${r.error ? '#ef4444' : '#10b981'};">${r.error ? escapeHtml(r.error) : 'OK'}</td>
                    </tr>
                `).join('')}
            </tbody>
        </table>
    `;
}

async function _autofetchPollLoop() {
    const status = await refreshAutofetchStatus(false);
    _autofetchTimer = setTimeout(_autofetchPollLoop, status ? AUTOFETCH_POLL_MS : AUTOFETCH_OFFLINE_POLL_MS);
}

// Repo cards are re-rendered by app.js; re-apply badges after each render.
function _autofetchObserveCards() {
    if (_autofetchBadgeObserver || !window.MutationObserver) return;
    let pending = null;
    _autofetchBadgeObserver = new MutationObserver(() => {
        if (pending) return;
        pending = setTimeout(() => { pending = null; _autofetchApplyBadges(); }, 300);
    });
    _autofetchBadgeObserver.observe(document.body, { childList: true, subtree: true });
}

window.openAutofetchModal = openAutofetchModal;
window.saveAutofetchConfig = saveAutofetchConfig;
window.runAutofetchNow = runAutofetchNow;

devgitRegisterTool({
    key: 'autofetch',
    icon: '⏱️',
    title: 'Auto-fetch',
    desc: 'Fetch every repo in the background and get notified when one falls behind.',
    open: () => openAutofetchModal()
});

window.addEventListener('load', () => {
    _autofetchObserveCards();
    _autofetchPollLoop();
});
