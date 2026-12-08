// ==========================================
// DevGit — Pre-Push Secret & Hygiene Guard
// ==========================================

const SECRET_GUARD_MODAL_ID = 'devgitSecretGuardModal';

function createSecretGuardModalDom() {
    devgitModal({
        id: SECRET_GUARD_MODAL_ID,
        icon: '🛡️',
        title: 'Pre-Push Secret & Hygiene Guard',
        width: 860,
        body: `
            <div style="display:flex; flex-direction:column; gap:10px;">
                <div style="display:flex; gap:8px; align-items:flex-end; flex-wrap:wrap;">
                    <label style="flex:1; min-width:240px; font-size:12px; color:#94a3b8;">Scope
                        <select id="guardRepoSelect" class="ui-input" style="width:100%; margin-top:4px;" onchange="runSecretGuardScan()"></select>
                    </label>
                    <button class="ui-button" data-variant="primary" data-size="sm" type="button" onclick="runSecretGuardScan()">🛡️ Scan Now</button>
                </div>
                <div id="guardSummary" style="font-size:12px; color:#94a3b8;"></div>
                <div id="guardFindingsList" style="display:flex; flex-direction:column; gap:8px;"></div>
            </div>
        `
    });
}

async function openSecretGuardModal(repoPath) {
    createSecretGuardModalDom();
    devgitShowModal(SECRET_GUARD_MODAL_ID);
    const select = document.getElementById('guardRepoSelect');
    const repos = await devgitListRepos();
    const want = repoPath || 'all';
    select.innerHTML = `<option value="all" ${want === 'all' ? 'selected' : ''}>All Workspace Repos (${repos.length})</option>` +
        repos.map(r => `<option value="${escapeHtml(r.path)}" ${r.path === want ? 'selected' : ''}>${escapeHtml(r.name)}</option>`).join('');
    await runSecretGuardScan();
}

async function runSecretGuardScan() {
    const repoPath = document.getElementById('guardRepoSelect').value || 'all';
    const summary = document.getElementById('guardSummary');
    const listEl = document.getElementById('guardFindingsList');
    summary.textContent = 'Scanning staged, working tree, and unpushed diffs…';
    listEl.innerHTML = '';

    try {
        const data = await devgitGet('/api/git/guard/scan', { repoPath });
        if (!data.success) {
            summary.innerHTML = `<span style="color:#ef4444;">❌ ${escapeHtml(data.error || 'Scan failed')}</span>`;
            return;
        }
        const s = data.summary || {};
        if (s.clean) {
            summary.innerHTML = `<span style="color:#10b981;">✅ Clean — no secrets, sensitive files, or large files found across ${data.repoCount} repo(s).</span>`;
            listEl.innerHTML = devgitMessage('All scanned diffs and untracked files look clean.', 'success');
            return;
        }
        summary.innerHTML = `<span style="color:#f59e0b;">⚠️ Found <strong>${s.total}</strong> issue(s) across ${data.repoCount} repo(s) — High: <strong style="color:#ef4444;">${s.high}</strong>, Medium: <strong>${s.medium}</strong></span>`;
        listEl.innerHTML = (data.findings || []).map(f => {
            const sevColor = f.severity === 'high' ? '#ef4444' : '#f59e0b';
            const loc = f.line ? `:${f.line}` : '';
            return `
                <div style="border:1px solid rgba(255,255,255,0.08); border-left:3px solid ${sevColor}; border-radius:6px; padding:8px 12px; background:rgba(255,255,255,0.02); font-size:12px;">
                    <div style="display:flex; justify-content:space-between; gap:8px; flex-wrap:wrap;">
                        <span><strong style="color:${sevColor}; text-transform:uppercase;">${escapeHtml(f.severity)}</strong> · <strong>${escapeHtml(f.repo)}</strong> · <code>${escapeHtml(f.rule)}</code></span>
                        <span style="font-size:11px; color:#94a3b8; text-transform:uppercase;">${escapeHtml(f.scope)}</span>
                    </div>
                    <div style="color:#cbd5e1; margin-top:4px;"><code>${escapeHtml(f.file)}${escapeHtml(loc)}</code> — match: <code>${escapeHtml(f.preview)}</code></div>
                </div>
            `;
        }).join('');
    } catch (err) {
        summary.innerHTML = `<span style="color:#ef4444;">❌ Error: ${escapeHtml(err.message)}</span>`;
    }
}

window.openSecretGuardModal = openSecretGuardModal;
window.runSecretGuardScan = runSecretGuardScan;

devgitRegisterTool({
    key: 'secret-guard',
    icon: '🛡️',
    title: 'Secret & Hygiene Guard',
    desc: 'Scan staged, working tree, and unpushed diffs for secrets, .env, and large files.',
    open: openSecretGuardModal
});
