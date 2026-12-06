// ==========================================
// DevGit — Create & Push GitHub Project panel
// ==========================================

const PROJECT_INIT_MODAL_ID = 'devgitProjectInitModal';

function createProjectInitModalDom() {
    devgitModal({
        id: PROJECT_INIT_MODAL_ID,
        icon: '🆕',
        title: 'Create & Push GitHub Project',
        width: 780,
        body: `
            <div style="display:flex; flex-direction:column; gap:10px;">
                <div style="display:flex; gap:8px; align-items:flex-end;">
                    <label style="flex:1; font-size:12px; color:#94a3b8;">Local Project Path (inside active or saved workspace) *
                        <input id="piPathInput" class="ui-input" style="width:100%; margin-top:4px; font-family:monospace; font-size:12px;" placeholder="/path/to/workspace/my-project" />
                    </label>
                    <button class="ui-button" data-variant="secondary" data-size="sm" type="button" onclick="previewProjectInit(false)">Inspect Path</button>
                </div>
                <div id="piInfoLine" style="font-size:12px; color:#94a3b8;"></div>
                <div style="display:flex; gap:10px; flex-wrap:wrap;">
                    <label style="flex:1; min-width:220px; font-size:12px; color:#94a3b8;">GitHub Repository Name *
                        <input id="piNameInput" class="ui-input" style="width:100%; margin-top:4px;" placeholder="my-project" />
                    </label>
                    <label style="flex:1; min-width:200px; font-size:12px; color:#94a3b8;">Owner / Organization (optional)
                        <input id="piOwnerInput" class="ui-input" style="width:100%; margin-top:4px;" placeholder="leave blank for personal account" />
                    </label>
                    <label style="width:140px; font-size:12px; color:#94a3b8;">Default Branch
                        <input id="piBranchInput" class="ui-input" style="width:100%; margin-top:4px;" value="main" />
                    </label>
                </div>
                <label style="font-size:12px; color:#94a3b8;">Description (optional)
                    <input id="piDescInput" class="ui-input" style="width:100%; margin-top:4px;" placeholder="Short repository description" />
                </label>
                <div style="display:flex; gap:10px; flex-wrap:wrap;">
                    <label style="flex:1; min-width:220px; font-size:12px; color:#94a3b8;">Homepage URL (optional)
                        <input id="piHomepageInput" class="ui-input" style="width:100%; margin-top:4px;" placeholder="https://example.com" />
                    </label>
                    <label style="flex:1; min-width:220px; font-size:12px; color:#94a3b8;">Topics (optional, comma-separated)
                        <input id="piTopicsInput" class="ui-input" style="width:100%; margin-top:4px;" placeholder="git, tool, automation" />
                    </label>
                </div>
                <div style="display:flex; gap:10px; flex-wrap:wrap;">
                    <label style="flex:1; min-width:180px; font-size:12px; color:#94a3b8;">.gitignore Template (optional)
                        <input id="piGitignoreInput" class="ui-input" style="width:100%; margin-top:4px;" placeholder="e.g. Python, Node, Dart" />
                    </label>
                    <label style="flex:1; min-width:180px; font-size:12px; color:#94a3b8;">License Key (optional)
                        <input id="piLicenseInput" class="ui-input" style="width:100%; margin-top:4px;" placeholder="e.g. mit, apache-2.0" />
                    </label>
                    <label style="flex:1; min-width:200px; font-size:12px; color:#94a3b8;">Initial Commit Message
                        <input id="piCommitMsgInput" class="ui-input" style="width:100%; margin-top:4px;" value="chore: initial commit" />
                    </label>
                </div>
                <div style="display:flex; gap:16px; flex-wrap:wrap; font-size:12px; color:#cbd5e1; padding:4px 0;">
                    <label><input type="checkbox" id="piPrivateCheck" checked /> Private repository</label>
                    <label><input type="checkbox" id="piCreateReadmeCheck" /> Create README.md (if missing)</label>
                    <label><input type="checkbox" id="piCreateGitignoreCheck" /> Create default .gitignore (if missing)</label>
                    <label><input type="checkbox" id="piPushCheck" checked /> Push to GitHub</label>
                </div>
                <div id="piResultBox"></div>
            </div>
        `,
        footer: `
            <button class="ui-button" data-variant="secondary" data-size="sm" type="button" id="piDryRunBtn" onclick="submitProjectInit(true)">Dry Run</button>
            <button class="ui-button" data-variant="primary" data-size="sm" type="button" id="piCreateBtn" onclick="submitProjectInit(false)">Create & Push</button>
        `
    });
}

function _defaultWorkspacePath() {
    const el = document.getElementById('currentWorkspacePath');
    const wsText = el ? el.textContent.trim() : '';
    if (wsText && wsText !== 'Loading...') return wsText;
    return devgitCurrentRepo() || '';
}

async function openProjectInitModal(repoPath) {
    createProjectInitModalDom();
    devgitShowModal(PROJECT_INIT_MODAL_ID);
    document.getElementById('piResultBox').innerHTML = '';
    const pathInput = document.getElementById('piPathInput');
    if (!pathInput.value.trim()) {
        pathInput.value = repoPath || _defaultWorkspacePath();
    }
    await previewProjectInit(true);
}

async function previewProjectInit(fillSuggestedName) {
    const pathVal = document.getElementById('piPathInput').value.trim();
    const nameEl = document.getElementById('piNameInput');
    const info = document.getElementById('piInfoLine');
    if (!pathVal) {
        info.innerHTML = '<span style="color:#94a3b8;">Enter a folder path inside the active or a saved workspace.</span>';
        return;
    }
    info.textContent = 'Inspecting directory…';
    try {
        const data = await devgitGet('/api/git/project/preview', { path: pathVal, name: nameEl.value.trim() });
        if (!data.success) {
            info.innerHTML = `<span style="color:#ef4444;">${escapeHtml(data.error || 'Preview failed')}</span>`;
            return;
        }
        if (fillSuggestedName && !nameEl.value.trim() && data.suggestedName) {
            nameEl.value = data.suggestedName;
        }
        const parts = [];
        parts.push(data.exists ? `Existing folder (${data.fileCount} item(s))` : 'New folder (will be created)');
        parts.push(data.isGitRepo ? 'Git initialized' : 'No .git yet');
        if (data.hasOrigin) parts.push(`origin: ${data.originUrl}`);
        let html = `<span style="color:#cbd5e1;">${escapeHtml(parts.join(' · '))}</span>`;
        if (Array.isArray(data.sensitiveFiles) && data.sensitiveFiles.length) {
            html += `<div style="margin-top:4px; color:#f59e0b;">⚠️ Sensitive file(s) detected: ${escapeHtml(data.sensitiveFiles.join(', '))}. Consider adding a .gitignore before pushing.</div>`;
        }
        info.innerHTML = html;
    } catch (err) {
        info.innerHTML = `<span style="color:#ef4444;">Error: ${escapeHtml(err.message)}</span>`;
    }
}

function _collectProjectInitPayload(dryRun) {
    return {
        path: document.getElementById('piPathInput').value.trim(),
        name: document.getElementById('piNameInput').value.trim(),
        owner: document.getElementById('piOwnerInput').value.trim(),
        defaultBranch: document.getElementById('piBranchInput').value.trim() || 'main',
        description: document.getElementById('piDescInput').value.trim(),
        homepage: document.getElementById('piHomepageInput').value.trim(),
        topics: document.getElementById('piTopicsInput').value.trim(),
        gitignoreTemplate: document.getElementById('piGitignoreInput').value.trim(),
        licenseTemplate: document.getElementById('piLicenseInput').value.trim(),
        commitMessage: document.getElementById('piCommitMsgInput').value.trim() || 'chore: initial commit',
        private: document.getElementById('piPrivateCheck').checked,
        createReadme: document.getElementById('piCreateReadmeCheck').checked,
        createGitignore: document.getElementById('piCreateGitignoreCheck').checked,
        push: document.getElementById('piPushCheck').checked,
        githubToken: devgitGithubToken(),
        dryRun: Boolean(dryRun)
    };
}

async function submitProjectInit(dryRun) {
    const payload = _collectProjectInitPayload(dryRun);
    if (!payload.path || !payload.name) {
        showToast('Project path and repository name are required.', 'error');
        return;
    }
    if (!payload.githubToken) {
        showToast('Set a GitHub Personal Access Token in Settings first.', 'error');
        document.getElementById('piResultBox').innerHTML =
            '<div style="font-size:12px; color:#ef4444;">❌ Missing GitHub token: open Settings and save a PAT with repo creation permissions.</div>';
        return;
    }

    const dryBtn = document.getElementById('piDryRunBtn');
    const createBtn = document.getElementById('piCreateBtn');
    const resultBox = document.getElementById('piResultBox');
    dryBtn.disabled = true;
    createBtn.disabled = true;
    resultBox.innerHTML = `<div style="font-size:12px; color:#94a3b8;">⏳ ${dryRun ? 'Running dry run…' : 'Validating token, creating GitHub repository, committing, and pushing…'}</div>`;

    try {
        const data = await devgitPost('/api/git/project/create', payload);
        if (!data.success) {
            const extraUrl = data.url
                ? `<div style="margin-top:4px; color:#f59e0b;">Remote created at <a href="${escapeHtml(data.url)}" target="_blank" rel="noopener noreferrer" style="color:#93c5fd;">${escapeHtml(data.url)}</a></div>`
                : '';
            resultBox.innerHTML = `<div style="font-size:12px; color:#ef4444; background:rgba(239,68,68,0.08); border:1px solid rgba(239,68,68,0.25); padding:10px; border-radius:6px;">❌ ${escapeHtml(data.error || 'Operation failed')}${extraUrl}</div>`;
            showToast(dryRun ? 'Dry run failed' : 'Project creation failed', 'error');
            return;
        }

        if (data.dryRun) {
            const files = (data.filesToCreate && data.filesToCreate.length) ? data.filesToCreate.join(', ') : 'none';
            resultBox.innerHTML = `<div style="font-size:12px; color:#cbd5e1; background:rgba(59,130,246,0.08); border:1px solid rgba(59,130,246,0.25); padding:10px; border-radius:6px;">
                <strong>Dry Run Plan</strong><br/>
                Path: <code>${escapeHtml(data.path)}</code><br/>
                Target: <code>${escapeHtml(data.owner)}/${escapeHtml(data.name)}</code> (${data.private ? 'private' : 'public'}, branch <code>${escapeHtml(data.defaultBranch)}</code>)<br/>
                Create folder: ${data.willCreateDir ? 'yes' : 'no'} · Init .git: ${data.willInitGit ? 'yes' : 'no'} · Files to generate: ${escapeHtml(files)} · Push: ${data.push ? 'yes' : 'no'}
            </div>`;
            return;
        }

        const warnHtml = (Array.isArray(data.warnings) && data.warnings.length)
            ? `<div style="margin-top:6px; color:#f59e0b;">⚠️ ${escapeHtml(data.warnings.join(' | '))}</div>`
            : '';
        resultBox.innerHTML = `<div style="font-size:12px; color:#10b981; background:rgba(16,185,129,0.08); border:1px solid rgba(16,185,129,0.25); padding:10px; border-radius:6px;">
            ✅ ${escapeHtml(data.message || 'Project created')}<br/>
            <a href="${escapeHtml(data.url || '#')}" target="_blank" rel="noopener noreferrer" style="color:#93c5fd;">${escapeHtml(data.url || '')}</a>
            ${warnHtml}
        </div>`;
        showToast(data.message || 'GitHub project created', 'success');
        if (typeof loadGitRepos === 'function') loadGitRepos(true);
    } catch (err) {
        resultBox.innerHTML = `<div style="font-size:12px; color:#ef4444;">❌ Network Error: ${escapeHtml(err.message)}</div>`;
    } finally {
        dryBtn.disabled = false;
        createBtn.disabled = false;
    }
}

window.openProjectInitModal = openProjectInitModal;
window.previewProjectInit = previewProjectInit;
window.submitProjectInit = submitProjectInit;

devgitRegisterTool({
    key: 'project-init',
    icon: '🆕',
    title: 'Create & Push Project',
    desc: 'Initialize a new or existing folder with Git, create on GitHub, and push.',
    open: openProjectInitModal
});
