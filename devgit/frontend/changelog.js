// ==========================================
// DevGit — Changelog generator panel
// ==========================================

const CHANGELOG_MODAL_ID = 'devgitChangelogModal';

function createChangelogModalDom() {
    devgitModal({
        id: CHANGELOG_MODAL_ID,
        icon: '📝',
        title: 'Changelog Generator',
        width: 780,
        body: `
            <div style="display:flex; flex-direction:column; gap:10px;">
                <label style="font-size:12px; color:#94a3b8;">Repository
                    <select id="changelogRepoSelect" class="ui-input" style="width:100%; margin-top:4px;" onchange="previewChangelog()"></select>
                </label>
                <div style="display:flex; gap:10px; flex-wrap:wrap;">
                    <label style="flex:1; min-width:140px; font-size:12px; color:#94a3b8;">From ref
                        <input id="changelogFromInput" class="ui-input" style="width:100%; margin-top:4px;" placeholder="latest tag" />
                    </label>
                    <label style="flex:1; min-width:140px; font-size:12px; color:#94a3b8;">To ref
                        <input id="changelogToInput" class="ui-input" style="width:100%; margin-top:4px;" value="HEAD" />
                    </label>
                    <label style="flex:1; min-width:140px; font-size:12px; color:#94a3b8;">Version
                        <input id="changelogVersionInput" class="ui-input" style="width:100%; margin-top:4px;" placeholder="Unreleased" />
                    </label>
                    <label style="flex:1; min-width:140px; font-size:12px; color:#94a3b8;">File
                        <input id="changelogFileInput" class="ui-input" style="width:100%; margin-top:4px;" value="CHANGELOG.md" />
                    </label>
                </div>
                <div id="changelogInfo" style="font-size:12px; color:#94a3b8;"></div>
                <pre id="changelogPreview" style="background:rgba(255,255,255,0.03); border:1px solid rgba(148,163,184,0.2); border-radius:6px; padding:12px; font-size:12px; color:#e2e8f0; white-space:pre-wrap; max-height:46vh; overflow:auto; margin:0;"></pre>
            </div>
        `,
        footer: `
            <button class="ui-button" data-variant="secondary" data-size="sm" type="button" onclick="previewChangelog()">Preview</button>
            <button class="ui-button" data-variant="outline" data-size="sm" type="button" onclick="copyChangelogPreview()">Copy</button>
            <button class="ui-button" data-variant="primary" data-size="sm" type="button" id="changelogWriteBtn" onclick="writeChangelog()">Write to file</button>
        `
    });
}

async function openChangelogModal(repoPath) {
    createChangelogModalDom();
    devgitShowModal(CHANGELOG_MODAL_ID);
    await devgitFillRepoSelect(document.getElementById('changelogRepoSelect'), repoPath || devgitCurrentRepo());
    await previewChangelog();
}

function _changelogPayload() {
    return {
        repoPath: document.getElementById('changelogRepoSelect').value,
        fromRef: document.getElementById('changelogFromInput').value.trim(),
        toRef: document.getElementById('changelogToInput').value.trim() || 'HEAD',
        version: document.getElementById('changelogVersionInput').value.trim(),
        file: document.getElementById('changelogFileInput').value.trim() || 'CHANGELOG.md'
    };
}

function _changelogInfo(data) {
    const from = data.fromRef ? escapeHtml(data.fromRef) : 'first commit';
    return `${data.commitCount} commit(s) from <b>${from}</b> to <b>${escapeHtml(data.toRef)}</b>`;
}

async function previewChangelog() {
    const payload = _changelogPayload();
    const info = document.getElementById('changelogInfo');
    const pre = document.getElementById('changelogPreview');
    if (!payload.repoPath) {
        info.innerHTML = devgitMessage('No repositories found.', 'error');
        return;
    }
    info.textContent = 'Generating…';
    pre.textContent = '';
    try {
        const data = await devgitPost('/api/git/changelog/preview', payload);
        if (!data.success) {
            info.innerHTML = `<span style="color:#ef4444;">${escapeHtml(data.error || 'Preview failed')}</span>`;
            return;
        }
        info.innerHTML = _changelogInfo(data);
        pre.textContent = data.markdown || '';
    } catch (err) {
        info.innerHTML = `<span style="color:#ef4444;">Error: ${escapeHtml(err.message)}</span>`;
    }
}

function copyChangelogPreview() {
    const text = document.getElementById('changelogPreview').textContent || '';
    if (!text) return;
    if (typeof _copyText === 'function') {
        _copyText(text);
    } else if (navigator.clipboard) {
        navigator.clipboard.writeText(text);
    }
    showToast('Changelog copied', 'success');
}

async function writeChangelog() {
    const payload = _changelogPayload();
    if (!payload.repoPath) return;
    const version = payload.version || 'Unreleased';
    if (!confirm(`Add the "${version}" section to ${payload.file} in ${devgitRepoName(payload.repoPath)}?\n\nThe file is changed but not committed.`)) return;
    const btn = document.getElementById('changelogWriteBtn');
    btn.disabled = true;
    try {
        const data = await devgitPost('/api/git/changelog/write', payload);
        if (data.success) {
            document.getElementById('changelogInfo').innerHTML = _changelogInfo(data);
            document.getElementById('changelogPreview').textContent = data.markdown || '';
            showToast(data.message || 'Changelog written', 'success');
            if (typeof loadGitRepos === 'function') loadGitRepos(false);
        } else {
            showToast(data.error || 'Write failed', 'error');
        }
    } catch (err) {
        showToast('Network error: ' + err.message, 'error');
    } finally {
        btn.disabled = false;
    }
}

window.openChangelogModal = openChangelogModal;
window.previewChangelog = previewChangelog;
window.copyChangelogPreview = copyChangelogPreview;
window.writeChangelog = writeChangelog;

devgitRegisterTool({
    key: 'changelog',
    icon: '📝',
    title: 'Changelog Generator',
    desc: 'Group conventional commits since the last tag and write CHANGELOG.md.',
    open: openChangelogModal
});
