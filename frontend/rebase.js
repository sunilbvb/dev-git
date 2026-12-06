// ==========================================
// DevGit — Interactive Rebase & Squash Panel
// ==========================================

const REBASE_MODAL_ID = 'devgitRebaseModal';
const REBASE_ACTIONS = ['pick', 'reword', 'squash', 'fixup', 'drop'];

let _rebaseState = { repo: '', base: '', branch: '', pushed: false, upstream: '', steps: [] };

async function openRebaseModal(repoPath) {
    devgitModal({
        id: REBASE_MODAL_ID,
        icon: '🪄',
        title: 'Rebase & Squash',
        width: 900,
        body: `
            <div style="display:flex; gap:8px; flex-wrap:wrap; align-items:center; margin-bottom:12px;">
                <select id="rebaseRepoSelect" class="ui-input" style="flex:1; min-width:220px;" onchange="loadRebasePlan()"></select>
                <input id="rebaseBaseInput" class="ui-input" type="text" placeholder="Base (auto: develop/main)" style="width:200px;" />
                <button class="ui-button" data-variant="secondary" data-size="sm" type="button" onclick="loadRebasePlan()">Load commits</button>
            </div>
            <div id="rebaseSummary" style="font-size:12px; color:#94a3b8; margin-bottom:8px;"></div>
            <div id="rebaseWarning"></div>
            <div id="rebaseCommitList"></div>
            <div style="margin-top:16px; border-top:1px solid rgba(148,163,184,0.15); padding-top:12px;">
                <div style="font-size:13px; font-weight:700; color:#e2e8f0; margin-bottom:6px;">Squash all into one commit</div>
                <textarea id="rebaseSquashMessage" class="ui-input" rows="3" style="width:100%; font-family:monospace; font-size:12px;" placeholder="Commit message for the single squashed commit"></textarea>
            </div>
            <div id="rebaseResult" style="margin-top:12px;"></div>
        `,
        footer: `
            <button class="ui-button" data-variant="primary" data-size="sm" type="button" onclick="applyRebasePlan()">Apply plan</button>
            <button class="ui-button" data-variant="secondary" data-size="sm" type="button" onclick="squashAllRebase()">Squash all</button>
        `
    });
    devgitShowModal(REBASE_MODAL_ID);
    document.getElementById('rebaseResult').innerHTML = '';
    await devgitFillRepoSelect(document.getElementById('rebaseRepoSelect'), repoPath);
    await loadRebasePlan();
}

async function loadRebasePlan() {
    const list = document.getElementById('rebaseCommitList');
    const summary = document.getElementById('rebaseSummary');
    const warning = document.getElementById('rebaseWarning');
    const repo = document.getElementById('rebaseRepoSelect').value;
    const base = document.getElementById('rebaseBaseInput').value.trim();
    _rebaseState = { repo, base: '', branch: '', pushed: false, upstream: '', steps: [] };
    summary.textContent = '';
    warning.innerHTML = '';
    if (!repo) {
        list.innerHTML = devgitMessage('No repository selected.');
        return;
    }
    list.innerHTML = devgitMessage('Loading branch commits…');
    try {
        const data = await devgitGet('/api/git/rebase/plan', { repoPath: repo, base });
        if (!data.success) {
            list.innerHTML = devgitMessage(data.error || 'Failed to load commits', 'error');
            return;
        }
        _rebaseState.base = data.base;
        _rebaseState.branch = data.branch;
        _rebaseState.pushed = !!data.pushed;
        _rebaseState.upstream = data.upstream || '';
        _rebaseState.steps = (data.commits || []).map(c => ({ ...c, action: 'pick', message: c.subject }));
        summary.innerHTML = `Branch <b style="color:#e2e8f0;">${escapeHtml(data.branch)}</b> — ${_rebaseState.steps.length} commit(s) since <b style="color:#e2e8f0;">${escapeHtml(data.base)}</b> (oldest first, top is applied first)`;

        const notes = [];
        if (data.pushed) {
            notes.push(`These commits are already on the remote${data.upstream ? ` (${escapeHtml(data.upstream)})` : ''}. Rewriting them will need a force push.`);
        }
        if (data.hasMerges) {
            notes.push('This branch contains merge commits; only "Squash all" is supported.');
        }
        warning.innerHTML = notes.map(n => `
            <div style="background:rgba(245,158,11,0.1); border:1px solid rgba(245,158,11,0.35); color:#fbbf24; border-radius:6px; padding:8px 12px; font-size:12px; margin-bottom:8px;">⚠️ ${n}</div>
        `).join('');

        const squashBox = document.getElementById('rebaseSquashMessage');
        if (squashBox && !squashBox.value.trim() && _rebaseState.steps.length) {
            squashBox.value = _rebaseState.steps[0].subject;
        }
        renderRebaseSteps();
    } catch (err) {
        list.innerHTML = devgitMessage('Error: ' + err.message, 'error');
    }
}

function renderRebaseSteps() {
    const list = document.getElementById('rebaseCommitList');
    const steps = _rebaseState.steps;
    if (!steps.length) {
        list.innerHTML = devgitMessage('No commits on this branch since the base.');
        return;
    }
    list.innerHTML = '<div style="display:flex; flex-direction:column; gap:6px;">' + steps.map((s, i) => {
        const dropped = s.action === 'drop';
        const folds = s.action === 'fixup' || s.action === 'squash';
        const needsMessage = s.action === 'reword' || s.action === 'squash';
        return `
            <div style="background:rgba(255,255,255,0.02); border:1px solid rgba(148,163,184,0.18); border-radius:6px; padding:8px 10px; ${folds ? 'margin-left:24px;' : ''} ${dropped ? 'opacity:0.45;' : ''}">
                <div style="display:flex; align-items:center; gap:8px;">
                    <div style="display:flex; flex-direction:column;">
                        <button class="ui-button" data-variant="ghost" data-size="xs" type="button" title="Move up" ${i === 0 ? 'disabled' : ''} onclick="moveRebaseStep(${i}, -1)">▲</button>
                        <button class="ui-button" data-variant="ghost" data-size="xs" type="button" title="Move down" ${i === steps.length - 1 ? 'disabled' : ''} onclick="moveRebaseStep(${i}, 1)">▼</button>
                    </div>
                    <select class="ui-input" style="width:100px; font-size:12px;" onchange="setRebaseAction(${i}, this.value)">
                        ${REBASE_ACTIONS.map(a => `<option value="${a}" ${a === s.action ? 'selected' : ''}>${a}</option>`).join('')}
                    </select>
                    <code style="color:#93c5fd; font-size:12px;">${escapeHtml(s.shortHash)}</code>
                    <span style="flex:1; font-size:13px; color:#e2e8f0; ${dropped ? 'text-decoration:line-through;' : ''}">${escapeHtml(s.subject)}</span>
                    <span style="font-size:11px; color:#64748b; white-space:nowrap;">${escapeHtml(s.author)} · ${escapeHtml((s.date || '').slice(0, 10))}</span>
                </div>
                ${needsMessage ? `
                    <textarea class="ui-input" rows="2" style="width:100%; margin-top:6px; font-family:monospace; font-size:12px;"
                        placeholder="${s.action === 'squash' ? 'Message for the combined commit (empty keeps both messages)' : 'New commit message'}"
                        oninput="setRebaseMessage(${i}, this.value)">${escapeHtml(s.message || '')}</textarea>
                ` : ''}
            </div>
        `;
    }).join('') + '</div>';
}

function moveRebaseStep(index, delta) {
    const steps = _rebaseState.steps;
    const to = index + delta;
    if (to < 0 || to >= steps.length) return;
    [steps[index], steps[to]] = [steps[to], steps[index]];
    renderRebaseSteps();
}

function setRebaseAction(index, action) {
    const step = _rebaseState.steps[index];
    if (!step) return;
    step.action = action;
    if (action === 'squash' && step.message === step.subject) step.message = '';
    if (action === 'reword' && !step.message) step.message = step.subject;
    renderRebaseSteps();
}

function setRebaseMessage(index, value) {
    const step = _rebaseState.steps[index];
    if (step) step.message = value;
}

function confirmRebaseRewrite(summaryLine) {
    let msg = `${summaryLine}\n\nA backup branch is created first, so you can restore the old history.`;
    if (_rebaseState.pushed) {
        msg += `\n\n⚠️ These commits are already pushed. After this you must force push "${_rebaseState.branch}".`;
    }
    return confirm(msg);
}

function showRebaseResult(data) {
    const box = document.getElementById('rebaseResult');
    if (!box) return;
    if (!data.success) {
        box.innerHTML = `
            <div style="background:rgba(239,68,68,0.1); border:1px solid rgba(239,68,68,0.35); border-radius:6px; padding:10px 12px; font-size:12px; color:#fca5a5; white-space:pre-wrap;">${escapeHtml(data.error || 'Rebase failed')}${data.backupBranch ? `\n\nBackup branch: ${escapeHtml(data.backupBranch)}` : ''}</div>
        `;
        return;
    }
    box.innerHTML = `
        <div style="background:rgba(16,185,129,0.1); border:1px solid rgba(16,185,129,0.35); border-radius:6px; padding:10px 12px; font-size:12px; color:#6ee7b7;">
            ✅ ${escapeHtml(data.message || 'Done')}<br>
            Backup branch: <code>${escapeHtml(data.backupBranch || '')}</code>
            ${data.needsForcePush ? `<div style="color:#fbbf24; margin-top:6px;">⚠️ History changed on a pushed branch. Force push "${escapeHtml(data.branch || '')}" (e.g. <code>git push --force-with-lease</code>) when ready.</div>` : ''}
        </div>
    `;
}

async function applyRebasePlan() {
    const steps = _rebaseState.steps;
    if (!steps.length) {
        showToast('Nothing to rebase', 'info');
        return;
    }
    const counts = REBASE_ACTIONS.map(a => [a, steps.filter(s => s.action === a).length]).filter(([, n]) => n);
    if (!confirmRebaseRewrite(`Rebase "${_rebaseState.branch}" onto its fork point with: ${counts.map(([a, n]) => `${n} ${a}`).join(', ')}?`)) return;

    const box = document.getElementById('rebaseResult');
    box.innerHTML = devgitMessage('Rebasing…');
    try {
        const data = await devgitPost('/api/git/rebase/apply', {
            repoPath: _rebaseState.repo,
            base: _rebaseState.base,
            steps: steps.map(s => ({ hash: s.hash, action: s.action, message: s.message }))
        });
        showRebaseResult(data);
        showToast(data.success ? 'Rebase complete' : (data.error || 'Rebase failed'), data.success ? 'success' : 'error');
        if (data.success) {
            await loadRebasePlan();
            if (typeof loadGitRepos === 'function') loadGitRepos(false);
        }
    } catch (err) {
        showRebaseResult({ success: false, error: err.message });
    }
}

async function squashAllRebase() {
    const message = (document.getElementById('rebaseSquashMessage').value || '').trim();
    if (!_rebaseState.steps.length) {
        showToast('Nothing to squash', 'info');
        return;
    }
    if (!message) {
        showToast('Enter a commit message for the squashed commit', 'error');
        return;
    }
    if (!confirmRebaseRewrite(`Squash all ${_rebaseState.steps.length} commit(s) on "${_rebaseState.branch}" into one?`)) return;

    const box = document.getElementById('rebaseResult');
    box.innerHTML = devgitMessage('Squashing…');
    try {
        const data = await devgitPost('/api/git/rebase/squash', {
            repoPath: _rebaseState.repo,
            base: _rebaseState.base,
            message
        });
        showRebaseResult(data);
        showToast(data.success ? 'Squash complete' : (data.error || 'Squash failed'), data.success ? 'success' : 'error');
        if (data.success) {
            await loadRebasePlan();
            if (typeof loadGitRepos === 'function') loadGitRepos(false);
        }
    } catch (err) {
        showRebaseResult({ success: false, error: err.message });
    }
}

window.openRebaseModal = openRebaseModal;

devgitRegisterTool({
    key: 'rebase',
    icon: '🪄',
    title: 'Rebase & Squash',
    desc: 'Reorder, reword, squash or drop commits on a feature branch before finishing it.',
    open: openRebaseModal
});
