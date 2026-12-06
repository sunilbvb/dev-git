// ==========================================
// DevGit — Branch Naming & Protected Branch Policy
// ==========================================

let _policyDefaultPattern = '';
let _policyTestTimer = null;

function openPolicyModal() {
    devgitModal({
        id: 'devgitPolicyModal',
        icon: '🛡️',
        title: 'Branch Policy',
        width: 780,
        body: `
            <div style="display:flex; flex-direction:column; gap:12px;">
                <label style="display:flex; flex-direction:column; gap:4px; font-size:12px; color:#94a3b8;">
                    Mode
                    <select id="policyMode" class="ui-input" style="max-width:320px;">
                        <option value="off">Off — no checks</option>
                        <option value="warn">Warn — allow, but show a warning</option>
                        <option value="block">Block — refuse the action</option>
                    </select>
                </label>
                <label style="display:flex; flex-direction:column; gap:4px; font-size:12px; color:#94a3b8;">
                    Branch name pattern (regular expression, full match)
                    <div style="display:flex; gap:6px;">
                        <input type="text" id="policyPattern" class="ui-input" style="flex:1; font-family:monospace; font-size:12px;" oninput="schedulePolicyTest()">
                        <button class="ui-button" data-variant="ghost" data-size="sm" type="button" onclick="resetPolicyPattern()">Default</button>
                    </div>
                </label>
                <label style="display:flex; flex-direction:column; gap:4px; font-size:12px; color:#94a3b8;">
                    Try a branch name
                    <div style="display:flex; gap:8px; align-items:center;">
                        <input type="text" id="policyTestName" class="ui-input" style="flex:1; font-family:monospace; font-size:12px;" placeholder="feature/login-screen" oninput="schedulePolicyTest()">
                        <span id="policyTestResult" style="font-size:12px; min-width:160px;"></span>
                    </div>
                </label>
                <label style="display:flex; flex-direction:column; gap:4px; font-size:12px; color:#94a3b8;">
                    Protected branches (comma separated)
                    <input type="text" id="policyProtected" class="ui-input" style="font-family:monospace; font-size:12px;" placeholder="main, master">
                </label>
                <label style="display:flex; align-items:center; gap:6px; font-size:13px; color:#e2e8f0;">
                    <input type="checkbox" id="policyBlockDirect"> Flag direct commits to protected branches
                </label>
                <div>
                    <div style="font-size:13px; font-weight:700; color:#e2e8f0; margin:6px 0;">Current violations</div>
                    <div id="policyViolations"></div>
                </div>
            </div>
        `,
        footer: `
            <button class="ui-button" data-variant="primary" data-size="sm" type="button" onclick="savePolicy()">Save policy</button>
            <button class="ui-button" data-variant="secondary" data-size="sm" type="button" onclick="loadPolicy()">Re-check</button>
        `
    });
    devgitShowModal('devgitPolicyModal');
    loadPolicy();
}

function _policyFillForm(policy) {
    _policyDefaultPattern = policy.defaultBranchPattern || '';
    document.getElementById('policyMode').value = policy.mode;
    document.getElementById('policyPattern').value = policy.branchPattern;
    document.getElementById('policyProtected').value = (policy.protectedBranches || []).join(', ');
    document.getElementById('policyBlockDirect').checked = !!policy.blockDirectCommits;
}

async function loadPolicy() {
    const box = document.getElementById('policyViolations');
    if (box) box.innerHTML = devgitMessage('Checking repositories…');
    try {
        const data = await devgitGet('/api/git/policy');
        if (!data.success) {
            box.innerHTML = devgitMessage(data.error || 'Could not load policy', 'error');
            return;
        }
        _policyFillForm(data.policy);
        _policyRenderViolations(data.violations || [], data.repoCount || 0);
        schedulePolicyTest();
    } catch (err) {
        box.innerHTML = devgitMessage('Error: ' + err.message, 'error');
    }
}

function _policyRenderViolations(violations, repoCount) {
    const box = document.getElementById('policyViolations');
    if (!box) return;
    if (!violations.length) {
        box.innerHTML = devgitMessage(`No violations across ${repoCount} repo(s).`, 'success');
        return;
    }
    box.innerHTML = `<div style="display:flex; flex-direction:column; gap:6px;">${violations.map(v => {
        const color = v.type === 'direct_commits' ? '#ef4444' : '#f59e0b';
        const label = v.type === 'direct_commits' ? 'Direct commits' : 'Branch name';
        return `
            <div style="background:rgba(255,255,255,0.02); border:1px solid ${color}55; border-radius:6px; padding:8px 12px; font-size:12px; color:#cbd5e1;">
                <span style="color:${color}; font-weight:700;">${label}</span>
                · <span style="font-weight:600;">${escapeHtml(v.repo)}</span>
                · <span style="font-family:monospace;">${escapeHtml(v.branch)}</span>
                <div style="margin-top:2px; color:#94a3b8;">${escapeHtml(v.message)}</div>
            </div>`;
    }).join('')}</div>`;
}

function schedulePolicyTest() {
    clearTimeout(_policyTestTimer);
    _policyTestTimer = setTimeout(runPolicyTest, 250);
}

async function runPolicyTest() {
    const out = document.getElementById('policyTestResult');
    const name = (document.getElementById('policyTestName').value || '').trim();
    const pattern = (document.getElementById('policyPattern').value || '').trim();
    if (!out) return;
    if (!name) {
        out.textContent = '';
        return;
    }
    try {
        const data = await devgitPost('/api/git/policy/check', { name, branchPattern: pattern });
        if (!data.success) {
            out.innerHTML = `<span style="color:#ef4444;">${escapeHtml(data.error || 'Invalid pattern')}</span>`;
        } else if (data.ok) {
            out.innerHTML = '<span style="color:#10b981;">✅ Allowed</span>';
        } else {
            out.innerHTML = `<span style="color:#f59e0b;" title="${escapeHtml(data.reason)}">⚠️ Not allowed</span>`;
        }
    } catch (err) {
        out.innerHTML = `<span style="color:#ef4444;">${escapeHtml(err.message)}</span>`;
    }
}

function resetPolicyPattern() {
    if (!_policyDefaultPattern) return;
    document.getElementById('policyPattern').value = _policyDefaultPattern;
    schedulePolicyTest();
}

async function savePolicy() {
    try {
        const data = await devgitPost('/api/git/policy/save', {
            mode: document.getElementById('policyMode').value,
            branchPattern: document.getElementById('policyPattern').value.trim(),
            protectedBranches: document.getElementById('policyProtected').value,
            blockDirectCommits: document.getElementById('policyBlockDirect').checked
        });
        if (!data.success) {
            showToast(data.error || 'Could not save policy', 'error');
            return;
        }
        showToast('Branch policy saved', 'success');
        loadPolicy();
    } catch (err) {
        showToast('Network error: ' + err.message, 'error');
    }
}

window.openPolicyModal = openPolicyModal;
window.loadPolicy = loadPolicy;
window.savePolicy = savePolicy;
window.schedulePolicyTest = schedulePolicyTest;
window.resetPolicyPattern = resetPolicyPattern;

devgitRegisterTool({
    key: 'policy',
    icon: '🛡️',
    title: 'Branch Policy',
    desc: 'Branch naming rules and protected-branch checks, in warn or block mode.',
    open: () => openPolicyModal()
});
