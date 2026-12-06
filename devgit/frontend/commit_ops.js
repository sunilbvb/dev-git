// ==========================================
// DevGit — Cherry-pick / Revert commits
// ==========================================

let _commitOpsRepo = '';
let _commitOpsFocusHash = '';

async function openCommitOpsModal(repoPath, opts = {}) {
    _commitOpsFocusHash = (opts && opts.hash) || '';
    devgitModal({
        id: 'devgitCommitOpsModal',
        icon: '🍒',
        title: 'Cherry-pick / Revert',
        width: 900,
        body: `
            <div style="display:flex; align-items:center; gap:8px; margin-bottom:10px; flex-wrap:wrap;">
                <label style="font-size:12px; color:#94a3b8;">Repository</label>
                <select id="commitOpsRepoSelect" class="ui-input" style="min-width:240px;" onchange="loadCommitOpsBranches(this.value)"></select>
            </div>
            <div style="display:flex; align-items:center; gap:8px; margin-bottom:12px; flex-wrap:wrap;">
                <label style="font-size:12px; color:#94a3b8;">Show commits from</label>
                <select id="commitOpsSourceSelect" class="ui-input" style="min-width:180px;" onchange="loadCommitOpsCommits()"></select>
                <label style="font-size:12px; color:#94a3b8;">Cherry-pick into</label>
                <select id="commitOpsTargetSelect" class="ui-input" style="min-width:180px;"></select>
                <button class="ui-button" data-variant="primary" data-size="sm" type="button" onclick="commitOpsCherryPickSelected()">Cherry-pick selected</button>
            </div>
            <div style="font-size:12px; color:#94a3b8; margin-bottom:10px;">
                Revert always applies to the branch that is currently checked out (<span id="commitOpsCurrentBranch">?</span>).
            </div>
            <div id="commitOpsStatus"></div>
            <div id="commitOpsList"></div>
        `,
        footer: `<button class="ui-button" data-variant="secondary" data-size="sm" type="button" onclick="loadCommitOpsBranches(_commitOpsRepo)">Refresh</button>`
    });
    const chosen = await devgitFillRepoSelect(document.getElementById('commitOpsRepoSelect'), repoPath);
    devgitShowModal('devgitCommitOpsModal');
    await loadCommitOpsBranches(chosen);
}

async function loadCommitOpsBranches(repoPath) {
    _commitOpsRepo = repoPath || '';
    const list = document.getElementById('commitOpsList');
    document.getElementById('commitOpsStatus').innerHTML = '';
    if (!_commitOpsRepo) {
        list.innerHTML = devgitMessage('No repository selected.');
        return;
    }
    list.innerHTML = devgitMessage('Loading branches...');
    try {
        const data = await devgitGet('/api/git/branches', { repoPath: _commitOpsRepo, quick: 'true' });
        if (!data.success) {
            list.innerHTML = devgitMessage(data.error || 'Failed to load branches', 'error');
            return;
        }
        const branches = data.branches || [];
        const head = data.currentBranch || '';
        document.getElementById('commitOpsCurrentBranch').textContent = head || 'detached HEAD';
        const options = (sel) => branches.map(b =>
            `<option value="${escapeHtml(b)}" ${b === sel ? 'selected' : ''}>${escapeHtml(b)}${b === head ? ' (current)' : ''}</option>`
        ).join('');
        document.getElementById('commitOpsSourceSelect').innerHTML = options(head);
        document.getElementById('commitOpsTargetSelect').innerHTML = options(head);
        await loadCommitOpsCommits();
    } catch (err) {
        list.innerHTML = devgitMessage('Error: ' + err.message, 'error');
    }
}

async function loadCommitOpsCommits() {
    const list = document.getElementById('commitOpsList');
    const source = document.getElementById('commitOpsSourceSelect').value;
    list.innerHTML = devgitMessage('Loading commits...');
    try {
        const data = await devgitGet('/api/git/commits', { repoPath: _commitOpsRepo, branch: source, limit: 60 });
        if (!data.success) {
            list.innerHTML = devgitMessage(data.error || 'Failed to load commits', 'error');
            return;
        }
        const commits = data.commits || [];
        if (!commits.length) {
            list.innerHTML = devgitMessage('No commits found.');
            return;
        }
        const focus = _commitOpsFocusHash;
        list.innerHTML = `
            <div style="display:flex; flex-direction:column; gap:4px; font-size:12px;">
                ${commits.map(c => {
                    const isFocus = focus && (c.fullSha === focus || c.fullSha.startsWith(focus));
                    return `
                    <label style="display:flex; align-items:center; gap:10px; padding:6px 8px; border-radius:4px; cursor:pointer;
                        background:${isFocus ? 'rgba(59,130,246,0.15)' : 'rgba(255,255,255,0.02)'};">
                        <input type="checkbox" class="commit-ops-check" value="${escapeHtml(c.fullSha)}" ${isFocus ? 'checked' : ''} />
                        <span style="font-family:monospace; color:#64748b; width:62px; flex-shrink:0;">${escapeHtml(c.sha)}</span>
                        <span style="color:#f8fafc; flex:1; min-width:0; overflow:hidden; text-overflow:ellipsis; white-space:nowrap;" title="${escapeHtml(c.message)}">${escapeHtml(c.message)}</span>
                        <span style="color:#94a3b8; flex-shrink:0;">${escapeHtml(c.author)}</span>
                        <span style="color:#64748b; flex-shrink:0;">${escapeHtml(c.date)}</span>
                        <button class="ui-button" data-variant="outline" data-size="xs" type="button"
                            onclick="event.preventDefault(); devgitRevertCommit(_commitOpsRepo, '${escapeHtml(c.fullSha)}')">Revert</button>
                    </label>`;
                }).join('')}
            </div>
        `;
        if (focus) {
            const el = list.querySelector('input.commit-ops-check:checked');
            if (el) el.scrollIntoView({ block: 'center' });
        }
    } catch (err) {
        list.innerHTML = devgitMessage('Error: ' + err.message, 'error');
    }
}

function _commitOpsShowResult(data) {
    const status = document.getElementById('commitOpsStatus');
    if (data.success) {
        showToast(data.message || 'Done', 'success');
        if (status) status.innerHTML = '';
        if (typeof loadGitRepos === 'function') loadGitRepos(false);
        return;
    }
    showToast(data.error || 'Operation failed', 'error');
    if (!status) return;
    const files = (data.conflicts || []).map(f => `<li style="font-family:monospace;">${escapeHtml(f)}</li>`).join('');
    status.innerHTML = `
        <div style="border:1px solid rgba(239,68,68,0.35); border-radius:6px; padding:10px 12px; margin-bottom:12px; font-size:12px; color:#fca5a5;">
            <div>${escapeHtml(data.error || 'Operation failed')}</div>
            ${files ? `<ul style="margin:6px 0 0 18px;">${files}</ul>` : ''}
            ${data.inProgress ? `
                <div style="display:flex; gap:8px; margin-top:8px;">
                    ${typeof openConflictsModal === 'function' ? `<button class="ui-button" data-variant="secondary" data-size="xs" type="button" onclick="openConflictsModal(_commitOpsRepo)">Open Conflict Resolver</button>` : ''}
                    <button class="ui-button" data-variant="outline" data-size="xs" type="button" onclick="commitOpsAbort()">Abort ${escapeHtml(data.operation || '')}</button>
                </div>` : ''}
        </div>
    `;
}

async function commitOpsCherryPickSelected() {
    // List is newest-first; apply oldest-first so history keeps its order.
    const hashes = Array.from(document.querySelectorAll('#commitOpsList input.commit-ops-check:checked')).map(i => i.value).reverse();
    if (!hashes.length) {
        showToast('Select at least one commit to cherry-pick', 'error');
        return;
    }
    const target = document.getElementById('commitOpsTargetSelect').value;
    if (!confirm(`Cherry-pick ${hashes.length} commit(s) into "${target}"?\n\nDevGit switches to "${target}" first if needed (requires a clean working tree).`)) return;
    const data = await devgitPost('/api/git/cherry-pick', { repoPath: _commitOpsRepo, hashes, targetBranch: target });
    _commitOpsShowResult(data);
    if (data.success) loadCommitOpsBranches(_commitOpsRepo);
}

async function commitOpsAbort() {
    const data = await devgitPost('/api/git/conflict/abort', { repoPath: _commitOpsRepo });
    _commitOpsShowResult(data);
}

// Shared with the commit graph: revert a commit on the current branch.
async function devgitRevertCommit(repoPath, hash) {
    if (!repoPath || !hash) return null;
    if (!confirm(`Revert commit ${String(hash).slice(0, 7)} on the current branch?\n\nThis adds a new commit that undoes its changes.`)) return null;
    const data = await devgitPost('/api/git/revert', { repoPath, hash });
    if (document.getElementById('commitOpsStatus') && repoPath === _commitOpsRepo) {
        _commitOpsShowResult(data);
        if (data.success) loadCommitOpsCommits();
    } else {
        showToast(data.success ? (data.message || 'Reverted') : (data.error || 'Revert failed'), data.success ? 'success' : 'error');
        if (data.success && typeof loadGitRepos === 'function') loadGitRepos(false);
    }
    return data;
}

window.openCommitOpsModal = openCommitOpsModal;
window.devgitRevertCommit = devgitRevertCommit;

devgitRegisterTool({
    key: 'commit-ops',
    icon: '🍒',
    title: 'Cherry-pick / Revert',
    desc: 'Copy commits to another branch, or undo a commit with a revert.',
    open: openCommitOpsModal
});
