// ==========================================
// DevGit — Remote & Identity Consistency Audit
// ==========================================

const IDENTITY_AUDIT_MODAL_ID = 'devgitIdentityAuditModal';

function createIdentityAuditModalDom() {
    devgitModal({
        id: IDENTITY_AUDIT_MODAL_ID,
        icon: '🪪',
        title: 'Remote & Identity Consistency Audit',
        width: 900,
        body: `
            <div style="display:flex; flex-direction:column; gap:10px;">
                <div style="display:flex; gap:8px; flex-wrap:wrap; align-items:flex-end;">
                    <label style="flex:1; min-width:160px; font-size:12px; color:#94a3b8;">User Name (for alignment)
                        <input id="auditUserNameInput" class="ui-input" style="width:100%; margin-top:4px;" placeholder="e.g. Jane Doe" />
                    </label>
                    <label style="flex:1; min-width:200px; font-size:12px; color:#94a3b8;">User Email (for alignment)
                        <input id="auditUserEmailInput" class="ui-input" style="width:100%; margin-top:4px;" placeholder="jane@example.com" />
                    </label>
                    <button class="ui-button" data-variant="secondary" data-size="sm" type="button" onclick="fixAuditIdentityAll()">Apply Identity to All</button>
                </div>
                <div style="display:flex; gap:8px; flex-wrap:wrap;">
                    <button class="ui-button" data-variant="outline" data-size="xs" type="button" onclick="runAuditFix('all', 'set_upstream')">🔗 Fix Missing Upstreams</button>
                    <button class="ui-button" data-variant="outline" data-size="xs" type="button" onclick="runAuditFix('all', 'switch_protocol', {protocol:'https'})">🌐 Switch All Remotes → HTTPS</button>
                    <button class="ui-button" data-variant="outline" data-size="xs" type="button" onclick="runAuditFix('all', 'switch_protocol', {protocol:'ssh'})">🔑 Switch All Remotes → SSH</button>
                    <button class="ui-button" data-variant="secondary" data-size="xs" type="button" onclick="loadIdentityAudit()">🔄 Refresh Audit</button>
                </div>
                <div id="auditSummary" style="font-size:12px; color:#94a3b8;"></div>
                <div id="auditRepoList" style="display:flex; flex-direction:column; gap:6px;"></div>
            </div>
        `
    });
}

async function openIdentityAuditModal() {
    createIdentityAuditModalDom();
    devgitShowModal(IDENTITY_AUDIT_MODAL_ID);
    await loadIdentityAudit();
}

async function loadIdentityAudit() {
    const summary = document.getElementById('auditSummary');
    const listEl = document.getElementById('auditRepoList');
    summary.textContent = 'Auditing repositories…';
    listEl.innerHTML = '';

    try {
        const data = await devgitGet('/api/git/audit/remotes', { repoPath: 'all' });
        if (!data.success) {
            summary.innerHTML = `<span style="color:#ef4444;">❌ ${escapeHtml(data.error || 'Audit failed')}</span>`;
            return;
        }
        const s = data.summary || {};
        const flags = [];
        if (s.identityMismatch) flags.push('<span style="color:#f59e0b;">Identity mismatch across repos</span>');
        if (s.protocolMismatch) flags.push('<span style="color:#f59e0b;">Mixed HTTPS & SSH remotes</span>');
        summary.innerHTML = `Audited <strong>${s.repoCount || 0}</strong> repo(s) · Issues: <strong>${s.issueCount || 0}</strong>${flags.length ? ' · ' + flags.join(' · ') : ' · <span style="color:#10b981;">Consistent</span>'}`;

        const firstId = (s.uniqueIdentities || [])[0];
        if (firstId) {
            const nameEl = document.getElementById('auditUserNameInput');
            const emailEl = document.getElementById('auditUserEmailInput');
            if (!nameEl.value) nameEl.value = firstId.name || '';
            if (!emailEl.value) emailEl.value = firstId.email || '';
        }

        listEl.innerHTML = (data.repos || []).map(r => {
            const hasIssues = Array.isArray(r.issues) && r.issues.length > 0;
            const badgeColor = hasIssues ? '#f59e0b' : '#10b981';
            const issuePills = (r.issues || []).map(i => `<span style="font-size:10px; padding:1px 6px; border-radius:4px; background:rgba(245,158,11,0.18); color:#fbbf24;">${escapeHtml(i)}</span>`).join(' ');
            return `
                <div style="border:1px solid rgba(255,255,255,0.08); border-left:3px solid ${badgeColor}; border-radius:6px; padding:8px 12px; background:rgba(255,255,255,0.02); font-size:12px;">
                    <div style="display:flex; justify-content:space-between; gap:8px; flex-wrap:wrap; align-items:center;">
                        <div><strong>${escapeHtml(r.repo)}</strong> · branch <code>${escapeHtml(r.branch || 'detached')}</code> · upstream: <code>${escapeHtml(r.upstream || 'none')}</code></div>
                        <div style="display:flex; gap:4px; flex-wrap:wrap;">${issuePills || '<span style="color:#10b981; font-size:11px;">✅ OK</span>'}</div>
                    </div>
                    <div style="color:#94a3b8; font-size:11.5px; margin-top:4px;">
                        Identity: <code>${escapeHtml(r.userName || '?')} &lt;${escapeHtml(r.userEmail || '?')}&gt;</code> · Remote (${escapeHtml(r.protocol)}): <code>${escapeHtml(r.originUrl || 'none')}</code>
                    </div>
                </div>
            `;
        }).join('') || devgitMessage('No repositories found.');
    } catch (err) {
        summary.innerHTML = `<span style="color:#ef4444;">❌ Error: ${escapeHtml(err.message)}</span>`;
    }
}

async function fixAuditIdentityAll() {
    const userName = document.getElementById('auditUserNameInput').value.trim();
    const userEmail = document.getElementById('auditUserEmailInput').value.trim();
    if (!userName || !userEmail) {
        showToast('Enter both user name and user email.', 'error');
        return;
    }
    await runAuditFix('all', 'set_identity', { userName, userEmail });
}

async function runAuditFix(repoPath, action, extra) {
    try {
        const data = await devgitPost('/api/git/audit/fix', { repoPath, action, ...(extra || {}) });
        if (!data.success) {
            showToast(data.error || 'Fix failed', 'error');
            return;
        }
        showToast(data.message || 'Updated', 'success');
        await loadIdentityAudit();
    } catch (err) {
        showToast(err.message, 'error');
    }
}

window.openIdentityAuditModal = openIdentityAuditModal;
window.loadIdentityAudit = loadIdentityAudit;
window.fixAuditIdentityAll = fixAuditIdentityAll;
window.runAuditFix = runAuditFix;

devgitRegisterTool({
    key: 'identity-audit',
    icon: '🪪',
    title: 'Remote & Identity Audit',
    desc: 'Audit git user identity, SSH/HTTPS remotes, and missing upstreams across repos.',
    open: openIdentityAuditModal
});
