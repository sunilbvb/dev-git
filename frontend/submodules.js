// ==========================================
// DevGit — Submodule Manager
// ==========================================

let _currentSubmodulesRepo = null;

const _SUBMODULE_STATE_STYLE = {
    ok: { label: 'UP TO DATE', bg: '#10b981', fg: '#ffffff' },
    uninitialized: { label: 'NOT INITIALIZED', bg: '#64748b', fg: '#ffffff' },
    modified: { label: 'DIFFERS FROM RECORDED', bg: '#f59e0b', fg: '#000000' },
    conflict: { label: 'CONFLICT', bg: '#ef4444', fg: '#ffffff' },
    unregistered: { label: 'NOT REGISTERED', bg: '#8b5cf6', fg: '#ffffff' },
    unknown: { label: 'UNKNOWN', bg: '#475569', fg: '#ffffff' }
};

window.openSubmodulesModal = async function openSubmodulesModal(repoPath) {
    devgitModal({
        id: 'devgitSubmodulesModal',
        icon: '🧩',
        title: 'Submodules',
        width: 860,
        body: `
            <div style="display:flex; flex-direction:column; gap:12px;">
                <label style="display:flex; align-items:center; gap:8px; font-size:12px; color:#cbd5e1;">
                    Repository
                    <select id="submodulesRepoSelect" class="ui-input" style="width:auto; max-width:360px;"></select>
                </label>
                <div id="submodulesResults"></div>
                <pre id="submodulesOutput" style="display:none; max-height:160px; overflow:auto; font-size:11px; background:rgba(0,0,0,0.3); color:#cbd5e1; padding:8px; border-radius:6px; white-space:pre-wrap;"></pre>
            </div>
        `,
        footer: `
            <button class="ui-button" data-variant="primary" data-size="sm" type="button" onclick="runSubmodulesUpdate({})">Init + Update all</button>
            <button class="ui-button" data-variant="secondary" data-size="sm" type="button" onclick="runSubmodulesUpdate({ remote: true })" title="Move submodules to the latest commit of their tracked branch">Update (remote)</button>
            <button class="ui-button" data-variant="secondary" data-size="sm" type="button" onclick="runSubmodulesSync()" title="Copy URLs from .gitmodules into submodule config">Sync URLs</button>
            <button class="ui-button" data-variant="ghost" data-size="sm" type="button" onclick="loadSubmodules()">Refresh</button>
        `
    });

    const select = document.getElementById('submodulesRepoSelect');
    if (!select.dataset.bound) {
        select.dataset.bound = '1';
        select.addEventListener('change', () => {
            _currentSubmodulesRepo = select.value;
            loadSubmodules();
        });
    }
    _currentSubmodulesRepo = await devgitFillRepoSelect(select, repoPath);
    devgitShowModal('devgitSubmodulesModal');
    await loadSubmodules();
};

function _renderSubmodules(subs) {
    const container = document.getElementById('submodulesResults');
    if (!subs.length) {
        container.innerHTML = devgitMessage('This repository has no submodules.');
        return;
    }
    container.innerHTML = `
        <table style="width:100%; border-collapse:collapse; font-size:12px;">
            <thead>
                <tr style="text-align:left; color:#94a3b8; border-bottom:1px solid rgba(148,163,184,0.2);">
                    <th style="padding:6px;">Path</th>
                    <th style="padding:6px;">State</th>
                    <th style="padding:6px;">Commit</th>
                    <th style="padding:6px;">URL / Branch</th>
                    <th style="padding:6px;"></th>
                </tr>
            </thead>
            <tbody>
                ${subs.map(s => {
                    const st = _SUBMODULE_STATE_STYLE[s.state] || _SUBMODULE_STATE_STYLE.unknown;
                    return `
                        <tr style="border-bottom:1px solid rgba(148,163,184,0.08); color:#e2e8f0;">
                            <td style="padding:6px; font-family:monospace;">${escapeHtml(s.path)}</td>
                            <td style="padding:6px;"><span style="font-size:10px; font-weight:700; padding:2px 6px; border-radius:4px; background:${st.bg}; color:${st.fg};">${st.label}</span></td>
                            <td style="padding:6px; font-family:monospace;" title="${escapeHtml(s.sha)}">${escapeHtml((s.sha || '').slice(0, 8))}${s.describe ? ` <span style="color:#94a3b8;">(${escapeHtml(s.describe)})</span>` : ''}</td>
                            <td style="padding:6px; color:#94a3b8; word-break:break-all;">${escapeHtml(s.url || '')}${s.branch ? ` <span style="color:#a5b4fc;">@${escapeHtml(s.branch)}</span>` : ''}</td>
                            <td style="padding:6px; text-align:right;">
                                <button class="ui-button" data-variant="outline" data-size="xs" type="button" data-sub-path="${encodeURIComponent(s.path)}">Update</button>
                            </td>
                        </tr>
                    `;
                }).join('')}
            </tbody>
        </table>
    `;
    container.querySelectorAll('button[data-sub-path]').forEach(btn => {
        btn.addEventListener('click', () => runSubmodulesUpdate({ path: decodeURIComponent(btn.dataset.subPath) }));
    });
}

async function loadSubmodules() {
    const container = document.getElementById('submodulesResults');
    if (!container) return;
    if (!_currentSubmodulesRepo) {
        container.innerHTML = devgitMessage('Select a repository.');
        return;
    }
    container.innerHTML = devgitMessage('Reading submodules…');
    try {
        const data = await devgitGet('/api/git/submodules', { repoPath: _currentSubmodulesRepo });
        if (!data.success) {
            container.innerHTML = devgitMessage(data.error || 'Failed to read submodules', 'error');
            return;
        }
        _renderSubmodules(data.submodules || []);
    } catch (err) {
        container.innerHTML = devgitMessage('Error: ' + err.message, 'error');
    }
}

function _showSubmodulesOutput(text) {
    const out = document.getElementById('submodulesOutput');
    if (!out) return;
    out.textContent = text || '';
    out.style.display = text ? 'block' : 'none';
}

async function _runSubmodulesAction(path, body, busyText) {
    if (!_currentSubmodulesRepo) return;
    const container = document.getElementById('submodulesResults');
    container.innerHTML = devgitMessage(busyText);
    _showSubmodulesOutput('');
    try {
        const data = await devgitPost(path, { repoPath: _currentSubmodulesRepo, githubToken: devgitGithubToken(), ...body });
        _showSubmodulesOutput(data.output || data.error || '');
        if (data.success) {
            showToast(data.message || 'Done', 'success');
            _renderSubmodules(data.submodules || []);
            if (typeof loadGitRepos === 'function') loadGitRepos(false);
        } else {
            showToast(data.error || 'Submodule command failed', 'error');
            await loadSubmodules();
        }
    } catch (err) {
        showToast('Network error: ' + err.message, 'error');
        await loadSubmodules();
    }
}

function runSubmodulesUpdate(opts) {
    const body = { init: true, recursive: true, remote: !!opts.remote };
    if (opts.path) body.path = opts.path;
    const label = opts.path ? `Updating ${opts.path}…` : (opts.remote ? 'Fetching latest submodule commits…' : 'Initializing and updating submodules…');
    return _runSubmodulesAction('/api/git/submodules/update', body, label);
}

function runSubmodulesSync() {
    return _runSubmodulesAction('/api/git/submodules/sync', { recursive: true }, 'Syncing submodule URLs…');
}

window.loadSubmodules = loadSubmodules;
window.runSubmodulesUpdate = runSubmodulesUpdate;
window.runSubmodulesSync = runSubmodulesSync;

devgitRegisterTool({
    key: 'submodules',
    icon: '🧩',
    title: 'Submodules',
    desc: 'See submodule state; init, update or sync them.',
    open: (repoPath) => openSubmodulesModal(repoPath)
});
