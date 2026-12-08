// ==========================================
// DevGit — GitHub Actions CI Monitor & Rerun
// ==========================================

const ACTIONS_CI_MODAL_ID = 'devgitActionsCiModal';
let _actionsRunsCache = [];

function createActionsCiModalDom() {
    devgitModal({
        id: ACTIONS_CI_MODAL_ID,
        icon: '⚡',
        title: 'GitHub Actions CI Monitor',
        width: 900,
        body: `
            <div style="display:flex; flex-direction:column; gap:10px;">
                <div style="display:flex; gap:8px; flex-wrap:wrap; align-items:flex-end;">
                    <label style="flex:1; min-width:200px; font-size:12px; color:#94a3b8;">Scope
                        <select id="actionsRepoSelect" class="ui-input" style="width:100%; margin-top:4px;" onchange="loadActionsRuns()"></select>
                    </label>
                    <label style="width:150px; font-size:12px; color:#94a3b8;">Branch (optional)
                        <input id="actionsBranchInput" class="ui-input" style="width:100%; margin-top:4px;" placeholder="e.g. main" />
                    </label>
                    <label style="width:140px; font-size:12px; color:#94a3b8;">Status
                        <select id="actionsStatusSelect" class="ui-input" style="width:100%; margin-top:4px;" onchange="loadActionsRuns()">
                            <option value="">All</option>
                            <option value="failure">Failure</option>
                            <option value="in_progress">In Progress</option>
                            <option value="success">Success</option>
                            <option value="completed">Completed</option>
                        </select>
                    </label>
                    <button class="ui-button" data-variant="secondary" data-size="sm" type="button" onclick="loadActionsRuns()">🔄 Refresh</button>
                </div>
                <div id="actionsSummary" style="font-size:12px; color:#94a3b8;"></div>
                <div id="actionsErrors"></div>
                <div id="actionsRunsList" style="display:flex; flex-direction:column; gap:8px;"></div>
            </div>
        `
    });
}

async function openActionsCiModal(repoPath) {
    createActionsCiModalDom();
    devgitShowModal(ACTIONS_CI_MODAL_ID);
    const select = document.getElementById('actionsRepoSelect');
    const repos = await devgitListRepos();
    const want = repoPath || 'all';
    select.innerHTML = `<option value="all" ${want === 'all' ? 'selected' : ''}>All Workspace Repos (${repos.length})</option>` +
        repos.map(r => `<option value="${escapeHtml(r.path)}" ${r.path === want ? 'selected' : ''}>${escapeHtml(r.name)}</option>`).join('');
    await loadActionsRuns();
}

async function loadActionsRuns() {
    const repoPath = document.getElementById('actionsRepoSelect').value || 'all';
    const branch = document.getElementById('actionsBranchInput').value.trim();
    const status = document.getElementById('actionsStatusSelect').value;
    const summary = document.getElementById('actionsSummary');
    const errsEl = document.getElementById('actionsErrors');
    const listEl = document.getElementById('actionsRunsList');

    summary.textContent = 'Loading GitHub Actions runs…';
    errsEl.innerHTML = '';
    listEl.innerHTML = '';

    try {
        const data = await devgitPost('/api/git/actions/runs', {
            repoPath, branch, status, limit: 15, githubToken: devgitGithubToken()
        });
        if (!data.success) {
            summary.innerHTML = `<span style="color:#ef4444;">❌ ${escapeHtml(data.error || 'Failed to load runs')}</span>`;
            return;
        }
        _actionsRunsCache = Array.isArray(data.runs) ? data.runs : [];
        const failedCount = _actionsRunsCache.filter(r => r.conclusion === 'failure').length;
        summary.innerHTML = `Showing <strong>${_actionsRunsCache.length}</strong> run(s) across ${data.repoCount || 0} repo(s) · Failed: <strong style="color:${failedCount ? '#ef4444' : '#10b981'};">${failedCount}</strong>`;

        if (Array.isArray(data.repoErrors) && data.repoErrors.length) {
            errsEl.innerHTML = data.repoErrors.map(e =>
                `<div style="font-size:11.5px; color:#f59e0b; padding:4px 8px; background:rgba(245,158,11,0.08); border-radius:4px; margin-bottom:4px;">⚠️ ${escapeHtml(e.repo)}: ${escapeHtml(e.error)}</div>`
            ).join('');
        }
        if (!_actionsRunsCache.length) {
            listEl.innerHTML = devgitMessage('No workflow runs found.');
            return;
        }

        listEl.innerHTML = _actionsRunsCache.map((r, idx) => {
            const badge = r.status !== 'completed'
                ? `<span style="color:#f59e0b;">⏳ ${escapeHtml(r.status)}</span>`
                : (r.conclusion === 'success'
                    ? '<span style="color:#10b981;">✅ success</span>'
                    : `<span style="color:#ef4444;">❌ ${escapeHtml(r.conclusion || 'failed')}</span>`);
            const rerunBtn = r.conclusion === 'failure'
                ? `<button class="ui-button" data-variant="secondary" data-size="xs" type="button" onclick="rerunActionsRun(${idx}, true)">↻ Rerun Failed</button>`
                : '';
            return `
                <div style="border:1px solid rgba(255,255,255,0.08); border-radius:8px; padding:10px 12px; background:rgba(255,255,255,0.02);">
                    <div style="display:flex; justify-content:space-between; gap:10px; align-items:flex-start; flex-wrap:wrap;">
                        <div style="flex:1; min-width:240px;">
                            <div style="display:flex; gap:6px; align-items:center; flex-wrap:wrap;">
                                <span style="font-size:11px; font-weight:700; color:#93c5fd; background:rgba(59,130,246,0.12); padding:1px 6px; border-radius:4px;">${escapeHtml(r.repo)}</span>
                                <span style="font-size:11.5px; font-weight:600;">${badge}</span>
                                <a href="${escapeHtml(r.htmlUrl)}" target="_blank" rel="noopener noreferrer" style="font-size:13px; font-weight:600; color:#f8fafc; text-decoration:none;">${escapeHtml(r.name)} #${escapeHtml(String(r.runNumber || ''))}</a>
                            </div>
                            <div style="font-size:11.5px; color:#94a3b8; margin-top:4px;">
                                ${escapeHtml(r.displayTitle)} · <code>${escapeHtml(r.headBranch)}</code> (${escapeHtml(r.headSha)}) · ${escapeHtml(r.event)} · ${escapeHtml((r.updatedAt || '').slice(0, 16).replace('T', ' '))}
                            </div>
                        </div>
                        <div style="display:flex; gap:6px; align-items:center;">
                            <button class="ui-button" data-variant="outline" data-size="xs" type="button" onclick="inspectActionsJobs(${idx})">Jobs</button>
                            ${rerunBtn}
                        </div>
                    </div>
                    <div id="actionsJobs_${idx}" style="margin-top:8px; display:none;"></div>
                </div>
            `;
        }).join('');
    } catch (err) {
        summary.innerHTML = `<span style="color:#ef4444;">❌ Network error: ${escapeHtml(err.message)}</span>`;
    }
}

async function inspectActionsJobs(idx) {
    const run = _actionsRunsCache[idx];
    const box = document.getElementById(`actionsJobs_${idx}`);
    if (!run || !box) return;
    if (box.style.display === 'block' && box.dataset.loaded === '1') {
        box.style.display = 'none';
        return;
    }
    box.style.display = 'block';
    box.innerHTML = '<div style="font-size:11.5px; color:#94a3b8;">Loading jobs…</div>';
    try {
        const data = await devgitPost('/api/git/actions/jobs', {
            repoPath: run.repoPath, runId: run.id, githubToken: devgitGithubToken()
        });
        if (!data.success) {
            box.innerHTML = `<div style="font-size:11.5px; color:#ef4444;">❌ ${escapeHtml(data.error || 'Failed to load jobs')}</div>`;
            return;
        }
        box.dataset.loaded = '1';
        box.innerHTML = (data.jobs || []).map(j => {
            const icon = j.conclusion === 'success' ? '✅' : (j.status !== 'completed' ? '⏳' : '❌');
            const steps = (j.failedSteps || []).length ? ` — failed steps: <code>${escapeHtml(j.failedSteps.join(', '))}</code>` : '';
            return `<div style="font-size:11.5px; color:#cbd5e1; padding:2px 0;">${icon} <a href="${escapeHtml(j.htmlUrl || '#')}" target="_blank" rel="noopener noreferrer" style="color:#93c5fd;">${escapeHtml(j.name)}</a> (${escapeHtml(j.conclusion || j.status)})${steps}</div>`;
        }).join('') || devgitMessage('No jobs reported.');
    } catch (err) {
        box.innerHTML = `<div style="font-size:11.5px; color:#ef4444;">❌ ${escapeHtml(err.message)}</div>`;
    }
}

async function rerunActionsRun(idx, failedOnly) {
    const run = _actionsRunsCache[idx];
    if (!run) return;
    const token = devgitGithubToken();
    if (!token) {
        showToast('Set a GitHub token in Settings first to re-run jobs.', 'error');
        return;
    }
    try {
        const data = await devgitPost('/api/git/actions/rerun', {
            repoPath: run.repoPath, runId: run.id, failedOnly, githubToken: token
        });
        if (!data.success) {
            showToast(data.error || 'Re-run failed', 'error');
            return;
        }
        showToast(data.message || 'Re-run triggered', 'success');
        await loadActionsRuns();
    } catch (err) {
        showToast(err.message, 'error');
    }
}

window.openActionsCiModal = openActionsCiModal;
window.loadActionsRuns = loadActionsRuns;
window.inspectActionsJobs = inspectActionsJobs;
window.rerunActionsRun = rerunActionsRun;

devgitRegisterTool({
    key: 'actions-ci',
    icon: '⚡',
    title: 'GitHub Actions CI',
    desc: 'Monitor workflow runs across repos, inspect failed steps, and re-run failed jobs.',
    open: openActionsCiModal
});
