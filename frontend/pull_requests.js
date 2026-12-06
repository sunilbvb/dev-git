// ==========================================
// DevGit — Create Pull Request panel
// ==========================================

const PR_MODAL_ID = 'devgitPullRequestModal';

function createPullRequestModalDom() {
    devgitModal({
        id: PR_MODAL_ID,
        icon: '🔀',
        title: 'Create Pull Request',
        width: 780,
        body: `
            <div style="display:flex; flex-direction:column; gap:10px;">
                <label style="font-size:12px; color:#94a3b8;">Repository
                    <select id="prRepoSelect" class="ui-input" style="width:100%; margin-top:4px;" onchange="loadPullRequestPreview(true)"></select>
                </label>
                <div style="display:flex; gap:10px; flex-wrap:wrap;">
                    <label style="flex:1; min-width:200px; font-size:12px; color:#94a3b8;">Head branch
                        <input id="prHeadInput" class="ui-input" style="width:100%; margin-top:4px;" placeholder="current branch" />
                    </label>
                    <label style="flex:1; min-width:200px; font-size:12px; color:#94a3b8;">Base branch
                        <input id="prBaseInput" class="ui-input" style="width:100%; margin-top:4px;" placeholder="develop / main" />
                    </label>
                    <button class="ui-button" data-variant="secondary" data-size="sm" type="button" style="align-self:flex-end;" onclick="loadPullRequestPreview(false)">Refresh preview</button>
                </div>
                <div id="prInfoLine" style="font-size:12px; color:#94a3b8;"></div>
                <label style="font-size:12px; color:#94a3b8;">Title
                    <input id="prTitleInput" class="ui-input" style="width:100%; margin-top:4px;" />
                </label>
                <label style="font-size:12px; color:#94a3b8;">Description (Markdown)
                    <textarea id="prBodyInput" class="ui-input" rows="12" style="width:100%; margin-top:4px; font-family:monospace; font-size:12px; resize:vertical;"></textarea>
                </label>
                <div style="display:flex; gap:16px; flex-wrap:wrap; font-size:12px; color:#cbd5e1;">
                    <label><input type="checkbox" id="prDraftCheck" /> Draft</label>
                    <label><input type="checkbox" id="prPushCheck" checked /> Push branch first</label>
                    <label><input type="checkbox" id="prAllReposCheck" /> Create for all repos on this head branch</label>
                </div>
                <div id="prResults"></div>
            </div>
        `,
        footer: `<button class="ui-button" data-variant="primary" data-size="sm" type="button" id="prCreateBtn" onclick="submitPullRequest()">Create PR</button>`
    });
}

async function openPullRequestModal(repoPath) {
    createPullRequestModalDom();
    devgitShowModal(PR_MODAL_ID);
    document.getElementById('prResults').innerHTML = '';
    await devgitFillRepoSelect(document.getElementById('prRepoSelect'), repoPath || devgitCurrentRepo());
    await loadPullRequestPreview(true);
}

// resetBranches: clear head/base so the backend picks defaults for the newly chosen repo.
async function loadPullRequestPreview(resetBranches) {
    const repo = document.getElementById('prRepoSelect').value;
    const headEl = document.getElementById('prHeadInput');
    const baseEl = document.getElementById('prBaseInput');
    const info = document.getElementById('prInfoLine');
    if (resetBranches) {
        headEl.value = '';
        baseEl.value = '';
    }
    if (!repo) {
        info.innerHTML = devgitMessage('No repositories found.', 'error');
        return;
    }
    info.textContent = 'Loading preview…';
    try {
        const data = await devgitGet('/api/git/pr/preview', { repoPath: repo, head: headEl.value.trim(), base: baseEl.value.trim() });
        if (!data.success) {
            info.innerHTML = `<span style="color:#ef4444;">${escapeHtml(data.error || 'Preview failed')}</span>`;
            return;
        }
        headEl.value = data.head;
        baseEl.value = data.base;
        document.getElementById('prTitleInput').value = data.title || '';
        document.getElementById('prBodyInput').value = data.body || '';
        const remote = data.remote ? `${data.remote.owner}/${data.remote.repo}` : '<span style="color:#f59e0b;">origin is not a GitHub URL</span>';
        const pushState = !data.pushed
            ? `<span style="color:#f59e0b;">not pushed yet</span>`
            : (data.upToDate ? '<span style="color:#10b981;">pushed, up to date</span>' : `<span style="color:#f59e0b;">${data.unpushedCount} unpushed commit(s)</span>`);
        info.innerHTML = `${data.remote ? escapeHtml(remote) : remote} · ${data.commits.length} commit(s) · ${pushState}`;
    } catch (err) {
        info.innerHTML = `<span style="color:#ef4444;">Error: ${escapeHtml(err.message)}</span>`;
    }
}

function _prResultRow(repoName, data) {
    if (data.success) {
        const label = data.existing ? 'Existing' : 'Opened';
        return `<div style="font-size:12px; color:#10b981;">✅ ${escapeHtml(repoName)}: ${label} PR #${escapeHtml(String(data.number || ''))} —
            <a href="${escapeHtml(data.url || '#')}" target="_blank" rel="noopener noreferrer" style="color:#93c5fd;">${escapeHtml(data.url || '')}</a></div>`;
    }
    return `<div style="font-size:12px; color:#ef4444;">❌ ${escapeHtml(repoName)}: ${escapeHtml(data.error || 'Failed')}</div>`;
}

async function submitPullRequest() {
    const token = devgitGithubToken();
    if (!token) {
        showToast('Set a GitHub token first (it is needed to create pull requests).', 'error');
        return;
    }
    const repo = document.getElementById('prRepoSelect').value;
    const head = document.getElementById('prHeadInput').value.trim();
    const base = document.getElementById('prBaseInput').value.trim();
    const title = document.getElementById('prTitleInput').value.trim();
    const body = document.getElementById('prBodyInput').value;
    const draft = document.getElementById('prDraftCheck').checked;
    const push = document.getElementById('prPushCheck').checked;
    const allRepos = document.getElementById('prAllReposCheck').checked;
    if (!repo || !head || !base || !title) {
        showToast('Repository, head, base and title are required.', 'error');
        return;
    }

    let targets = [{ path: repo, name: devgitRepoName(repo) }];
    if (allRepos) {
        const repos = await devgitListRepos(true);
        targets = repos.filter(r => r.branch === head).map(r => ({ path: r.path, name: r.name }));
        if (!targets.length) {
            showToast(`No repositories are on branch "${head}".`, 'error');
            return;
        }
        if (!confirm(`Create a PR ${head} → ${base} in ${targets.length} repositories?\n\n${targets.map(t => t.name).join('\n')}`)) return;
    }

    const btn = document.getElementById('prCreateBtn');
    const results = document.getElementById('prResults');
    btn.disabled = true;
    results.innerHTML = '';
    let ok = 0;
    try {
        for (const t of targets) {
            results.insertAdjacentHTML('beforeend', `<div id="prPending" style="font-size:12px; color:#94a3b8;">⏳ ${escapeHtml(t.name)}…</div>`);
            let data;
            try {
                data = await devgitPost('/api/git/pr/create', {
                    repoPath: t.path, head, base, title, body, draft, push, githubToken: token
                });
            } catch (err) {
                data = { success: false, error: err.message };
            }
            const pending = document.getElementById('prPending');
            if (pending) pending.remove();
            if (data.success) ok++;
            results.insertAdjacentHTML('beforeend', _prResultRow(t.name, data));
        }
        showToast(`${ok}/${targets.length} pull request(s) ready`, ok === targets.length ? 'success' : 'error');
        if (typeof loadGitRepos === 'function') loadGitRepos(false);
    } finally {
        btn.disabled = false;
    }
}

window.openPullRequestModal = openPullRequestModal;
window.loadPullRequestPreview = loadPullRequestPreview;
window.submitPullRequest = submitPullRequest;

devgitRegisterTool({
    key: 'pull-request',
    icon: '🔀',
    title: 'Create Pull Request',
    desc: 'Open a GitHub PR with a title and description built from the commits.',
    open: openPullRequestModal
});
