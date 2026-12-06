// ==========================================
// DevGit — Shared helpers for tool panels + Tools launcher
// ==========================================

// Toolbar panels open with `window.selectedRepoPath`, but nothing set it.
// Resolve it from the repo detail screen or Gitflow selection unless set explicitly.
(function initSelectedRepoPath() {
    let _explicitRepo = '';
    Object.defineProperty(window, 'selectedRepoPath', {
        configurable: true,
        get() {
            if (_explicitRepo) return _explicitRepo;
            if (typeof _gs2ActiveRepoPath !== 'undefined' && _gs2ActiveRepoPath) return _gs2ActiveRepoPath;
            if (typeof _selectedGitflowRepo !== 'undefined' && _selectedGitflowRepo) return _selectedGitflowRepo;
            return '';
        },
        set(v) { _explicitRepo = String(v || ''); }
    });
})();

function devgitCurrentRepo() {
    return window.selectedRepoPath || '';
}

function devgitRepoName(repoPath) {
    return String(repoPath || '').split('/').filter(Boolean).pop() || String(repoPath || '');
}

function devgitGithubToken() {
    try { return localStorage.getItem('devgit_github_token_v1') || ''; } catch (_) { return ''; }
}

async function devgitGet(path, params) {
    let url = path;
    if (params) {
        const qs = Object.entries(params)
            .filter(([, v]) => v !== undefined && v !== null && v !== '')
            .map(([k, v]) => `${encodeURIComponent(k)}=${encodeURIComponent(String(v))}`)
            .join('&');
        if (qs) url += (url.includes('?') ? '&' : '?') + qs;
    }
    const res = await fetch(apiUrl(url));
    return res.json();
}

async function devgitPost(path, body) {
    const res = await fetch(apiUrl(path), {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body || {})
    });
    return res.json();
}

let _devgitReposCache = null;

async function devgitListRepos(force = false) {
    if (_devgitReposCache && !force) return _devgitReposCache;
    const data = await devgitGet('/api/git/repos');
    _devgitReposCache = (data && data.success && Array.isArray(data.repos)) ? data.repos : [];
    return _devgitReposCache;
}

// Fill a <select> with workspace repos; keeps `selected` (or the current repo) chosen.
async function devgitFillRepoSelect(selectEl, selected) {
    if (!selectEl) return '';
    const repos = await devgitListRepos();
    const want = selected || devgitCurrentRepo() || (repos[0] && repos[0].path) || '';
    selectEl.innerHTML = repos.map(r =>
        `<option value="${escapeHtml(r.path)}" ${r.path === want ? 'selected' : ''}>${escapeHtml(r.name)} (${escapeHtml(r.branch || '?')})</option>`
    ).join('');
    return selectEl.value;
}

// Build a modal once (id must be unique); returns the backdrop element.
function devgitModal({ id, icon, title, width = 760, body = '', footer = '' }) {
    let modal = document.getElementById(id);
    if (modal) return modal;
    modal = document.createElement('div');
    modal.id = id;
    modal.className = 'ui-modal-backdrop hidden';
    modal.style.zIndex = '99999';
    modal.innerHTML = `
        <div class="ui-modal" style="max-width: ${Number(width)}px; width: 95%; max-height: 90vh;">
            <div class="ui-modal-header" style="display:flex; align-items:center; justify-content:space-between;">
                <div style="display:flex; align-items:center; gap:8px;">
                    <span style="font-size:18px;">${icon || ''}</span>
                    <h3 class="ui-modal-title">${escapeHtml(title || '')}</h3>
                </div>
                <button type="button" class="ui-modal-close" onclick="devgitCloseModal('${id}')">&times;</button>
            </div>
            <div class="ui-modal-body" style="padding:16px; overflow-y:auto; max-height:70vh;">${body}</div>
            <div class="ui-modal-footer" style="display:flex; justify-content:space-between; gap:8px;">
                <div style="display:flex; gap:8px; flex-wrap:wrap;">${footer}</div>
                <button class="ui-button" data-variant="outline" data-size="sm" type="button" onclick="devgitCloseModal('${id}')">Close</button>
            </div>
        </div>
    `;
    modal.addEventListener('click', (e) => { if (e.target === modal) devgitCloseModal(id); });
    document.body.appendChild(modal);
    return modal;
}

function devgitShowModal(id) {
    const m = document.getElementById(id);
    if (m) m.classList.remove('hidden');
}

function devgitCloseModal(id) {
    const m = document.getElementById(id);
    if (m) m.classList.add('hidden');
}

function devgitMessage(text, kind) {
    const color = kind === 'error' ? '#ef4444' : (kind === 'success' ? '#10b981' : '#94a3b8');
    return `<div style="color:${color}; font-size:13px; padding:16px; text-align:center;">${escapeHtml(text)}</div>`;
}

// ---------- Tools launcher ----------

const DEVGIT_TOOLS = [];

// Feature panels call this once at load: { key, icon, title, desc, open }
function devgitRegisterTool(tool) {
    if (!tool || !tool.key || DEVGIT_TOOLS.some(t => t.key === tool.key)) return;
    DEVGIT_TOOLS.push(tool);
}

function openDevgitToolsLauncher() {
    devgitModal({
        id: 'devgitToolsLauncher',
        icon: '🧰',
        title: 'DevGit Tools',
        width: 820,
        body: '<div id="devgitToolsGrid" style="display:grid; grid-template-columns:repeat(auto-fill, minmax(230px, 1fr)); gap:10px;"></div>'
    });
    const grid = document.getElementById('devgitToolsGrid');
    grid.innerHTML = DEVGIT_TOOLS.map(t => `
        <button type="button" class="ui-button" data-variant="outline" onclick="devgitLaunchTool('${escapeHtml(t.key)}')"
            style="display:flex; flex-direction:column; align-items:flex-start; gap:4px; height:auto; padding:12px; text-align:left; white-space:normal;">
            <span style="font-size:14px; font-weight:700;">${t.icon || ''} ${escapeHtml(t.title)}</span>
            <span style="font-size:11px; opacity:0.7; font-weight:400;">${escapeHtml(t.desc || '')}</span>
        </button>
    `).join('') || devgitMessage('No tools loaded.');
    devgitShowModal('devgitToolsLauncher');
}

function devgitLaunchTool(key) {
    const tool = DEVGIT_TOOLS.find(t => t.key === key);
    if (!tool) return;
    devgitCloseModal('devgitToolsLauncher');
    tool.open(devgitCurrentRepo());
}

document.addEventListener('keydown', (e) => {
    const el = document.activeElement;
    const isTyping = el && (el.tagName === 'INPUT' || el.tagName === 'TEXTAREA' || el.tagName === 'SELECT' || el.isContentEditable);
    if (isTyping || e.ctrlKey || e.metaKey || e.altKey) return;
    if (e.key.toLowerCase() === 'm') {
        e.preventDefault();
        openDevgitToolsLauncher();
    } else if (e.key === 'Escape') {
        document.querySelectorAll('.ui-modal-backdrop[id^="devgit"]:not(.hidden)').forEach(m => m.classList.add('hidden'));
    }
});
