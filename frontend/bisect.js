// ==========================================
// DevGit — Guided & Automated Git Bisect Wizard
// ==========================================

const BISECT_MODAL_ID = 'devgitBisectModal';

function createBisectModalDom() {
    devgitModal({
        id: BISECT_MODAL_ID,
        icon: '🔎',
        title: 'Git Bisect Wizard',
        width: 820,
        body: `
            <div style="display:flex; flex-direction:column; gap:10px;">
                <label style="font-size:12px; color:#94a3b8;">Repository
                    <select id="bisectRepoSelect" class="ui-input" style="width:100%; margin-top:4px;" onchange="loadBisectStatus()"></select>
                </label>
                <div id="bisectStatusBox" style="font-size:12px; color:#cbd5e1; background:rgba(255,255,255,0.03); border:1px solid rgba(255,255,255,0.08); border-radius:6px; padding:10px;"></div>
                <div id="bisectStartControls" style="display:flex; gap:8px; flex-wrap:wrap; align-items:flex-end;">
                    <label style="flex:1; min-width:180px; font-size:12px; color:#94a3b8;">Known Good Commit / Tag
                        <input id="bisectGoodInput" class="ui-input" style="width:100%; margin-top:4px; font-family:monospace;" placeholder="e.g. v1.0.0 or abc1234" />
                    </label>
                    <label style="flex:1; min-width:180px; font-size:12px; color:#94a3b8;">Bad Commit (default HEAD)
                        <input id="bisectBadInput" class="ui-input" style="width:100%; margin-top:4px; font-family:monospace;" value="HEAD" />
                    </label>
                    <button class="ui-button" data-variant="primary" data-size="sm" type="button" onclick="startBisectSession()">Start Interactive</button>
                </div>
                <div id="bisectAutoControls" style="display:flex; gap:8px; flex-wrap:wrap; align-items:flex-end;">
                    <label style="flex:1; min-width:220px; font-size:12px; color:#94a3b8;">Automated Check (optional — runs allowlisted repo check)
                        <select id="bisectCheckSelect" class="ui-input" style="width:100%; margin-top:4px;"></select>
                    </label>
                    <button class="ui-button" data-variant="secondary" data-size="sm" type="button" id="bisectAutoBtn" onclick="runAutoBisect()">⚡ Run Auto-Bisect</button>
                </div>
                <div id="bisectStepControls" style="display:none; gap:8px; flex-wrap:wrap;">
                    <button class="ui-button" data-variant="primary" data-size="sm" type="button" onclick="stepBisect('good')">✅ Mark Good</button>
                    <button class="ui-button" data-variant="secondary" data-size="sm" type="button" onclick="stepBisect('bad')">❌ Mark Bad</button>
                    <button class="ui-button" data-variant="outline" data-size="sm" type="button" onclick="stepBisect('skip')">⏭️ Skip</button>
                    <button class="ui-button" data-variant="outline" data-size="sm" type="button" onclick="stepBisect('reset')">🛑 Reset Bisect</button>
                </div>
                <pre id="bisectOutputBox" style="margin:0; font-size:11.5px; color:#cbd5e1; background:rgba(0,0,0,0.25); padding:10px; border-radius:6px; max-height:220px; overflow:auto; display:none;"></pre>
            </div>
        `
    });
}

async function openBisectModal(repoPath) {
    createBisectModalDom();
    devgitShowModal(BISECT_MODAL_ID);
    await devgitFillRepoSelect(document.getElementById('bisectRepoSelect'), repoPath || devgitCurrentRepo());
    await loadBisectStatus();
}

async function loadBisectStatus() {
    const repoPath = document.getElementById('bisectRepoSelect').value;
    const statusBox = document.getElementById('bisectStatusBox');
    const stepControls = document.getElementById('bisectStepControls');
    const checkSelect = document.getElementById('bisectCheckSelect');
    const autoBtn = document.getElementById('bisectAutoBtn');
    if (!repoPath) {
        statusBox.innerHTML = devgitMessage('No repositories found.', 'error');
        return;
    }
    const data = await devgitGet('/api/git/bisect/status', { repoPath });
    if (!data.success) {
        statusBox.innerHTML = `<span style="color:#ef4444;">❌ ${escapeHtml(data.error || 'Status failed')}</span>`;
        return;
    }
    const head = data.currentHead || {};
    statusBox.innerHTML = `<strong>State:</strong> ${data.inProgress ? '<span style="color:#f59e0b;">Bisect in progress</span>' : 'Idle'} · <strong>HEAD:</strong> <code>${escapeHtml(head.short || '?')}</code> ${escapeHtml(head.subject || '')}`;
    stepControls.style.display = data.inProgress ? 'flex' : 'none';

    const checks = data.availableChecks || [];
    checkSelect.innerHTML = checks.length
        ? checks.map(c => `<option value="${escapeHtml(c.label)}">${escapeHtml(c.label)} (${escapeHtml(c.kind)})</option>`).join('')
        : '<option value="">No allowlisted checks detected</option>';
    autoBtn.disabled = !checks.length || data.inProgress;
}

function _renderBisectResponse(data) {
    const outBox = document.getElementById('bisectOutputBox');
    outBox.style.display = 'block';
    if (data.culprit) {
        outBox.textContent = `🎯 FIRST BAD COMMIT: ${data.culprit.hash} — ${data.culprit.subject}\n\n${data.output || ''}`;
    } else {
        outBox.textContent = data.output || data.message || '';
    }
}

async function startBisectSession() {
    const repoPath = document.getElementById('bisectRepoSelect').value;
    const goodRef = document.getElementById('bisectGoodInput').value.trim();
    const badRef = document.getElementById('bisectBadInput').value.trim() || 'HEAD';
    if (!goodRef) {
        showToast('Enter a known good commit or tag.', 'error');
        return;
    }
    const data = await devgitPost('/api/git/bisect/start', { repoPath, goodRef, badRef });
    if (!data.success) {
        showToast(data.error || 'Failed to start bisect', 'error');
        return;
    }
    _renderBisectResponse(data);
    await loadBisectStatus();
}

async function stepBisect(verdict) {
    const repoPath = document.getElementById('bisectRepoSelect').value;
    const data = await devgitPost('/api/git/bisect/step', { repoPath, verdict });
    if (!data.success) {
        showToast(data.error || 'Bisect step failed', 'error');
        return;
    }
    _renderBisectResponse(data);
    showToast(data.message || 'Bisect updated', 'success');
    await loadBisectStatus();
}

async function runAutoBisect() {
    const repoPath = document.getElementById('bisectRepoSelect').value;
    const goodRef = document.getElementById('bisectGoodInput').value.trim();
    const badRef = document.getElementById('bisectBadInput').value.trim() || 'HEAD';
    const checkLabel = document.getElementById('bisectCheckSelect').value;
    if (!goodRef || !checkLabel) {
        showToast('Enter a good commit and select a check.', 'error');
        return;
    }
    const outBox = document.getElementById('bisectOutputBox');
    outBox.style.display = 'block';
    outBox.textContent = `Running git bisect run with "${checkLabel}"…`;
    const data = await devgitPost('/api/git/bisect/auto', { repoPath, goodRef, badRef, checkLabel });
    if (!data.success) {
        outBox.textContent = `❌ ${data.error || 'Auto-bisect failed'}\n\n${data.output || ''}`;
        showToast(data.error || 'Auto-bisect failed', 'error');
        return;
    }
    _renderBisectResponse(data);
    showToast(data.message || 'Auto-bisect finished', 'success');
    await loadBisectStatus();
}

window.openBisectModal = openBisectModal;
window.loadBisectStatus = loadBisectStatus;
window.startBisectSession = startBisectSession;
window.stepBisect = stepBisect;
window.runAutoBisect = runAutoBisect;

devgitRegisterTool({
    key: 'bisect-wizard',
    icon: '🔎',
    title: 'Git Bisect Wizard',
    desc: 'Interactively or automatically bisect commits to locate the first bad commit.',
    open: openBisectModal
});
