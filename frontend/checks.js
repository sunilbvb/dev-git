// ==========================================
// DevGit — Pre-commit / pre-release check runner (analyze, lint, test)
// ==========================================

const _checks = {
    jobId: null,
    timer: null,
};

const CHECK_KIND_LABELS = { analyze: 'Analyze', lint: 'Lint', test: 'Test' };

function _ensureChecksModal() {
    devgitModal({
        id: 'devgitChecksModal',
        icon: '🧪',
        title: 'Run Checks (analyze · lint · test)',
        width: 900,
        body: `
            <div style="display:flex; gap:16px; flex-wrap:wrap;">
                <div style="flex:1; min-width:260px;">
                    <div style="display:flex; align-items:center; gap:6px; margin-bottom:6px;">
                        <span style="font-size:12px; font-weight:700; color:#cbd5e1;">Repos</span>
                        <span style="flex:1;"></span>
                        <button class="ui-button" data-variant="ghost" data-size="xs" type="button" onclick="selectChecksRepos('all')">All</button>
                        <button class="ui-button" data-variant="ghost" data-size="xs" type="button" onclick="selectChecksRepos('dirty')">Dirty</button>
                        <button class="ui-button" data-variant="ghost" data-size="xs" type="button" onclick="selectChecksRepos('none')">None</button>
                    </div>
                    <div id="checksRepoList" style="display:flex; flex-direction:column; gap:3px; max-height:200px; overflow-y:auto; padding:6px; border:1px solid rgba(255,255,255,0.08); border-radius:6px;"></div>
                </div>
                <div style="min-width:200px;">
                    <div style="font-size:12px; font-weight:700; color:#cbd5e1; margin-bottom:6px;">Checks</div>
                    ${Object.entries(CHECK_KIND_LABELS).map(([k, label]) => `
                        <label style="display:flex; gap:6px; align-items:center; font-size:12px; color:#cbd5e1;">
                            <input type="checkbox" class="checks-kind" value="${k}" ${k !== 'lint' ? 'checked' : ''} /> ${label}
                        </label>`).join('')}
                    <label style="display:flex; gap:6px; align-items:center; font-size:12px; color:#cbd5e1; margin-top:8px;">
                        <input type="checkbox" id="checksStopOnFailure" /> Stop on first failure
                    </label>
                </div>
            </div>
            <div id="checksPlan" style="margin-top:12px;"></div>
            <div id="checksChips" style="display:flex; flex-wrap:wrap; gap:6px; margin-top:10px;"></div>
            <pre id="checksLog" style="display:none; margin-top:10px; max-height:280px; overflow:auto; background:#0b1220; color:#cbd5e1; padding:8px; border-radius:6px; font-size:11px; white-space:pre-wrap;"></pre>
        `,
        footer: `
            <button class="ui-button" data-variant="secondary" data-size="sm" type="button" onclick="detectChecks()">Detect</button>
            <button class="ui-button" data-variant="primary" data-size="sm" type="button" id="checksRunBtn" onclick="runChecksFromModal()">Run</button>
            <button class="ui-button" data-variant="outline" data-size="sm" type="button" id="checksStopBtn" style="display:none;" onclick="stopChecksRun()">Stop</button>
        `
    });
}

async function openChecksModal(preselect) {
    _ensureChecksModal();
    devgitShowModal('devgitChecksModal');
    await _renderChecksRepoList(preselect);
}

async function _renderChecksRepoList(preselect) {
    const list = document.getElementById('checksRepoList');
    if (!list) return;
    const repos = await devgitListRepos(true);
    let chosen;
    if (Array.isArray(preselect) && preselect.length) {
        chosen = new Set(preselect);
    } else {
        const dirty = repos.filter(r => r.dirty).map(r => r.path);
        const current = devgitCurrentRepo();
        chosen = new Set(dirty.length ? dirty : (current ? [current] : []));
    }
    list.innerHTML = repos.map(r => `
        <label style="display:flex; gap:6px; align-items:center; font-size:12px; color:#cbd5e1;">
            <input type="checkbox" class="checks-repo" value="${escapeHtml(r.path)}" data-dirty="${r.dirty ? '1' : ''}" ${chosen.has(r.path) ? 'checked' : ''} />
            ${escapeHtml(r.name)} <span style="color:#64748b;">(${escapeHtml(r.branch || '?')})</span>
            ${r.dirty ? '<span style="font-size:10px; color:#f59e0b;">● dirty</span>' : ''}
        </label>`).join('') || devgitMessage('No repos in workspace.');
}

function selectChecksRepos(mode) {
    document.querySelectorAll('.checks-repo').forEach(cb => {
        cb.checked = mode === 'all' || (mode === 'dirty' && cb.dataset.dirty === '1');
    });
}

function _selectedChecksRepos() {
    return Array.from(document.querySelectorAll('.checks-repo')).filter(cb => cb.checked).map(cb => cb.value);
}

function _selectedChecksKinds() {
    return Array.from(document.querySelectorAll('.checks-kind')).filter(cb => cb.checked).map(cb => cb.value);
}

async function detectChecks() {
    const plan = document.getElementById('checksPlan');
    const repoPaths = _selectedChecksRepos();
    if (!repoPaths.length) {
        showToast('Select at least one repo', 'error');
        return;
    }
    const kinds = new Set(_selectedChecksKinds());
    plan.innerHTML = devgitMessage('Detecting checks...');
    try {
        const data = await devgitPost('/api/git/checks/detect', { repoPaths });
        if (!data.success) {
            plan.innerHTML = devgitMessage(data.error || 'Detect failed', 'error');
            return;
        }
        plan.innerHTML = data.repos.map(r => {
            const checks = r.checks.filter(c => kinds.has(c.kind));
            const rows = checks.map(c => `
                <div style="font-size:12px; color:${c.available ? '#cbd5e1' : '#f59e0b'}; font-family:monospace;">
                    ${c.available ? '•' : '⚠️'} ${escapeHtml(c.command.join(' '))} <span style="color:#64748b;">in ${escapeHtml(c.cwd)}</span>
                    ${c.available ? '' : ' — tool not found, will be skipped'}
                </div>`).join('') || '<div style="font-size:12px; color:#64748b;">No matching checks detected.</div>';
            return `<div style="margin-bottom:8px;"><div style="font-size:12px; font-weight:700; color:#e2e8f0;">${escapeHtml(r.repoName)}</div>${rows}</div>`;
        }).join('');
    } catch (err) {
        plan.innerHTML = devgitMessage('Error: ' + err.message, 'error');
    }
}

function _renderChecksChips(results) {
    const chips = document.getElementById('checksChips');
    if (!chips) return;
    const style = {
        passed: ['#10b981', '#fff', '✅'],
        failed: ['#ef4444', '#fff', '❌'],
        timeout: ['#ef4444', '#fff', '⏱'],
        stopped: ['#64748b', '#fff', '⏹'],
        skipped: ['#f59e0b', '#000', '⚠️'],
    };
    chips.innerHTML = (results || []).map(r => {
        const [bg, fg, icon] = style[r.status] || style.skipped;
        const secs = r.durationMs ? ` ${(r.durationMs / 1000).toFixed(1)}s` : '';
        return `<span title="${escapeHtml(r.command.join(' '))} in ${escapeHtml(r.cwd)}" style="font-size:11px; padding:3px 8px; border-radius:12px; background:${bg}; color:${fg};">${icon} ${escapeHtml(r.repoName)} · ${escapeHtml(r.label)}${secs}</span>`;
    }).join('');
}

function _setChecksRunning(running) {
    const runBtn = document.getElementById('checksRunBtn');
    const stopBtn = document.getElementById('checksStopBtn');
    if (runBtn) runBtn.disabled = running;
    if (stopBtn) stopBtn.style.display = running ? '' : 'none';
}

// Start a run and resolve with the finished job (or null on failure to start).
async function _startChecksRun(repoPaths, kinds, stopOnFailure) {
    const log = document.getElementById('checksLog');
    log.style.display = 'block';
    log.textContent = 'Starting...\n';
    _renderChecksChips([]);
    _setChecksRunning(true);

    const data = await devgitPost('/api/git/checks/run', { repoPaths, kinds, stopOnFailure });
    if (!data.success) {
        log.textContent = '❌ ' + (data.error || 'Could not start checks');
        _setChecksRunning(false);
        return null;
    }
    _checks.jobId = data.jobId;

    return new Promise(resolve => {
        clearInterval(_checks.timer);
        _checks.timer = setInterval(async () => {
            try {
                const res = await fetch(apiUrl(`/api/job?id=${encodeURIComponent(data.jobId)}`));
                const j = await res.json();
                if (!j.success || !j.job) return;
                const atBottom = log.scrollTop + log.clientHeight >= log.scrollHeight - 20;
                log.textContent = (j.job.output || '') + (j.job.status === 'error' && j.job.error ? '\n❌ ' + j.job.error : '');
                if (atBottom) log.scrollTop = log.scrollHeight;
                _renderChecksChips(j.job.results);
                if (j.job.status === 'success' || j.job.status === 'error') {
                    clearInterval(_checks.timer);
                    _checks.jobId = null;
                    _setChecksRunning(false);
                    resolve(j.job);
                }
            } catch (_) { /* keep polling */ }
        }, 1000);
    });
}

async function runChecksFromModal() {
    const repoPaths = _selectedChecksRepos();
    const kinds = _selectedChecksKinds();
    if (!repoPaths.length || !kinds.length) {
        showToast('Select at least one repo and one check', 'error');
        return;
    }
    const stopOnFailure = !!(document.getElementById('checksStopOnFailure') || {}).checked;
    try {
        const job = await _startChecksRun(repoPaths, kinds, stopOnFailure);
        if (!job) return;
        const s = job.summary || {};
        const failed = (s.failed || 0) + (s.timeout || 0);
        showToast(`Checks finished: ${s.passed || 0} passed, ${failed} failed, ${s.skipped || 0} skipped`, failed ? 'error' : 'success');
    } catch (err) {
        _setChecksRunning(false);
        showToast('Network error: ' + err.message, 'error');
    }
}

async function stopChecksRun() {
    if (!_checks.jobId) return;
    try {
        await devgitPost('/api/job/stop', { jobId: _checks.jobId });
        showToast('Stop requested', 'info');
    } catch (err) {
        showToast('Network error: ' + err.message, 'error');
    }
}

// Used by release flows: run analyze + test on the given repos; true only if nothing failed.
async function devgitRunChecksGate(repoPaths) {
    if (!Array.isArray(repoPaths) || !repoPaths.length) return true;
    await openChecksModal(repoPaths);
    document.querySelectorAll('.checks-kind').forEach(cb => { cb.checked = cb.value === 'analyze' || cb.value === 'test'; });
    try {
        const job = await _startChecksRun(repoPaths, ['analyze', 'test'], false);
        const ok = !!job && job.status === 'success';
        const skipped = (job && job.summary && job.summary.skipped) || 0;
        if (ok && skipped) showToast(`${skipped} check(s) skipped because a tool was missing`, 'info');
        return ok;
    } catch (err) {
        _setChecksRunning(false);
        showToast('Checks failed to run: ' + err.message, 'error');
        return false;
    }
}

window.openChecksModal = openChecksModal;
window.devgitRunChecksGate = devgitRunChecksGate;

devgitRegisterTool({
    key: 'checks',
    icon: '🧪',
    title: 'Run Checks',
    desc: 'Run dart/flutter analyze, lint and tests across repos before committing or releasing.',
    open: () => openChecksModal()
});
