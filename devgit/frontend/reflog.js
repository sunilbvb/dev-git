// ==========================================
// DevGit — Undo / Reflog safety net
// ==========================================

let _reflogRepo = '';

async function openReflogModal(repoPath) {
    devgitModal({
        id: 'devgitReflogModal',
        icon: '⏪',
        title: 'Undo History (Reflog)',
        width: 880,
        body: `
            <div style="display:flex; align-items:center; gap:8px; margin-bottom:12px; flex-wrap:wrap;">
                <label style="font-size:12px; color:#94a3b8;">Repository</label>
                <select id="reflogRepoSelect" class="ui-input" style="min-width:260px;" onchange="loadReflog(this.value)"></select>
                <span id="reflogBranchLabel" style="font-size:12px; color:#64748b;"></span>
            </div>
            <div style="font-size:12px; color:#94a3b8; margin-bottom:12px;">
                Every move of HEAD is recorded here. Restore any earlier state as a new branch (safe),
                or reset the current branch to it — a backup branch is saved first so the reset can be undone too.
            </div>
            <div id="reflogDeletedContainer"></div>
            <div id="reflogEntriesContainer"></div>
        `,
        footer: `<button class="ui-button" data-variant="secondary" data-size="sm" type="button" onclick="loadReflog(_reflogRepo)">Refresh</button>`
    });
    const select = document.getElementById('reflogRepoSelect');
    const chosen = await devgitFillRepoSelect(select, repoPath);
    devgitShowModal('devgitReflogModal');
    await loadReflog(chosen);
}

function _reflogActionColor(action) {
    const colors = {
        commit: '#34d399', checkout: '#38bdf8', merge: '#a78bfa', reset: '#f87171',
        rebase: '#fbbf24', pull: '#60a5fa', 'cherry-pick': '#f472b6', revert: '#fb923c'
    };
    return colors[action] || '#94a3b8';
}

async function loadReflog(repoPath) {
    _reflogRepo = repoPath || '';
    const list = document.getElementById('reflogEntriesContainer');
    const deletedEl = document.getElementById('reflogDeletedContainer');
    const branchLabel = document.getElementById('reflogBranchLabel');
    if (!list) return;
    if (!_reflogRepo) {
        list.innerHTML = devgitMessage('No repository selected.');
        return;
    }
    list.innerHTML = devgitMessage('Reading reflog...');
    deletedEl.innerHTML = '';

    try {
        const data = await devgitGet('/api/git/reflog', { repoPath: _reflogRepo, limit: 100 });
        if (!data.success) {
            list.innerHTML = devgitMessage(data.error || 'Failed to read reflog', 'error');
            return;
        }
        if (branchLabel) {
            branchLabel.textContent = data.currentBranch ? `On branch ${data.currentBranch}` : 'Detached HEAD';
        }

        const deleted = data.deletedBranches || [];
        if (deleted.length) {
            deletedEl.innerHTML = `
                <div style="border:1px solid rgba(245,158,11,0.35); border-radius:6px; padding:10px 12px; margin-bottom:12px;">
                    <div style="font-size:13px; font-weight:700; color:#f59e0b; margin-bottom:6px;">Recently deleted branches (${deleted.length})</div>
                    ${deleted.map(b => `
                        <div style="display:flex; align-items:center; gap:10px; padding:4px 0; font-size:12px;">
                            <span style="color:#f8fafc; font-family:monospace;">${escapeHtml(b.name)}</span>
                            <span style="color:#64748b; font-family:monospace;">${escapeHtml(b.shortHash)}</span>
                            <span style="color:#64748b;">${escapeHtml(b.date || '')}</span>
                            <button class="ui-button" data-variant="secondary" data-size="xs" type="button" style="margin-left:auto;"
                                onclick="reflogRecoverBranch('${escapeHtml(b.hash)}', decodeURIComponent('${encodeURIComponent(b.name)}'))">Recover</button>
                        </div>
                    `).join('')}
                </div>
            `;
        }

        const entries = data.entries || [];
        if (!entries.length) {
            list.innerHTML = devgitMessage('Reflog is empty.');
            return;
        }
        list.innerHTML = `
            <div style="display:flex; flex-direction:column; gap:4px; font-size:12px;">
                ${entries.map(e => `
                    <div style="display:flex; align-items:center; gap:10px; padding:6px 8px; border-radius:4px; background:rgba(255,255,255,0.02);">
                        <span style="font-family:monospace; color:#64748b; width:78px; flex-shrink:0;">${escapeHtml(e.selector)}</span>
                        <span style="font-family:monospace; color:#cbd5e1; width:62px; flex-shrink:0;">${escapeHtml(e.shortHash)}</span>
                        <span style="font-size:10px; font-weight:700; padding:1px 6px; border-radius:4px; flex-shrink:0;
                            background:rgba(255,255,255,0.06); color:${_reflogActionColor(e.action)};">${escapeHtml(e.actionDetail || e.action)}</span>
                        <span style="color:#f8fafc; flex:1; min-width:0; overflow:hidden; text-overflow:ellipsis; white-space:nowrap;" title="${escapeHtml(e.message)}">${escapeHtml(e.message)}</span>
                        <span style="color:#64748b; flex-shrink:0;">${escapeHtml(e.date || '')}</span>
                        <button class="ui-button" data-variant="outline" data-size="xs" type="button"
                            onclick="reflogRestoreAsBranch('${escapeHtml(e.hash)}', '${escapeHtml(e.shortHash)}')">Restore as branch</button>
                        ${e.index === 0 ? '' : `<button class="ui-button" data-variant="secondary" data-size="xs" type="button"
                            onclick="devgitResetToCommit(_reflogRepo, '${escapeHtml(e.hash)}')">Reset branch here</button>`}
                    </div>
                `).join('')}
            </div>
        `;
    } catch (err) {
        list.innerHTML = devgitMessage('Error: ' + err.message, 'error');
    }
}

async function _reflogRestore(body) {
    const data = await devgitPost('/api/git/reflog/restore', body);
    if (data.success) {
        showToast(data.message || 'Restored', 'success');
        if (typeof loadGitRepos === 'function') loadGitRepos(false);
    } else {
        showToast(data.error || 'Restore failed', 'error');
    }
    return data;
}

async function reflogRestoreAsBranch(hash, shortHash) {
    const name = prompt('New branch name for this state:', `restore/${shortHash}`);
    if (!name) return;
    const data = await _reflogRestore({ repoPath: _reflogRepo, hash, mode: 'branch', name: name.trim() });
    if (data.success) loadReflog(_reflogRepo);
}

async function reflogRecoverBranch(hash, name) {
    const finalName = prompt('Recover deleted branch as:', name);
    if (!finalName) return;
    const data = await _reflogRestore({ repoPath: _reflogRepo, hash, mode: 'branch', name: finalName.trim() });
    if (data.success) loadReflog(_reflogRepo);
}

// Shared with the commit graph: move the current branch to a commit (backup branch saved first).
async function devgitResetToCommit(repoPath, hash) {
    if (!repoPath || !hash) return null;
    const ok = confirm(
        `Reset the current branch to ${String(hash).slice(0, 7)}?\n\n` +
        `• The branch tip moves to this commit (git reset --keep).\n` +
        `• Uncommitted changes are kept; the reset is refused if they would be overwritten.\n` +
        `• The current tip is saved as a "devgit-backup/..." branch so you can undo this.`
    );
    if (!ok) return null;
    const data = await _reflogRestore({ repoPath, hash, mode: 'reset' });
    if (data.success && repoPath === _reflogRepo && document.getElementById('reflogEntriesContainer')) {
        loadReflog(_reflogRepo);
    }
    return data;
}

window.openReflogModal = openReflogModal;
window.devgitResetToCommit = devgitResetToCommit;

devgitRegisterTool({
    key: 'reflog',
    icon: '⏪',
    title: 'Undo / Reflog',
    desc: 'Restore lost commits, undo resets and merges, recover deleted branches.',
    open: openReflogModal
});
