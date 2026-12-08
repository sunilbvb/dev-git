// ==========================================
// DevGit — Multi-Repo GitHub PR Inbox & Viewer
// ==========================================

const PR_INBOX_MODAL_ID = 'devgitPrInboxModal';
let _prInboxCache = [];
let _prInboxViewer = '';

function createPrInboxModalDom() {
    devgitModal({
        id: PR_INBOX_MODAL_ID,
        icon: '📥',
        title: 'Pull Request Inbox & Viewer',
        width: 920,
        body: `
            <div style="display:flex; flex-direction:column; gap:10px;">
                <div style="display:flex; gap:8px; flex-wrap:wrap; align-items:flex-end;">
                    <label style="flex:1; min-width:200px; font-size:12px; color:#94a3b8;">Scope
                        <select id="prInboxRepoSelect" class="ui-input" style="width:100%; margin-top:4px;" onchange="loadPrInbox()"></select>
                    </label>
                    <label style="width:120px; font-size:12px; color:#94a3b8;">State
                        <select id="prInboxStateSelect" class="ui-input" style="width:100%; margin-top:4px;" onchange="loadPrInbox()">
                            <option value="open" selected>Open</option>
                            <option value="closed">Closed</option>
                            <option value="all">All</option>
                        </select>
                    </label>
                    <label style="width:175px; font-size:12px; color:#94a3b8;">Filter by User Role
                        <select id="prInboxRoleSelect" class="ui-input" style="width:100%; margin-top:4px;" onchange="loadPrInbox()">
                            <option value="all" selected>All PRs</option>
                            <option value="authored">Created by Me</option>
                            <option value="review_requested">Needs My Review</option>
                            <option value="involved">Involved</option>
                        </select>
                    </label>
                    <label style="flex:1; min-width:180px; font-size:12px; color:#94a3b8;">Quick Search
                        <input id="prInboxSearchInput" class="ui-input" style="width:100%; margin-top:4px;" placeholder="Title, #number, branch, author..." oninput="renderPrInboxList()" />
                    </label>
                    <button class="ui-button" data-variant="secondary" data-size="sm" type="button" onclick="loadPrInbox()">🔄 Refresh</button>
                </div>
                <div id="prInboxSummary" style="font-size:12px; color:#94a3b8;"></div>
                <div id="prInboxErrors"></div>
                <div id="prInboxList" style="display:flex; flex-direction:column; gap:8px;"></div>
            </div>
        `,
        footer: `<button class="ui-button" data-variant="secondary" data-size="sm" type="button" onclick="devgitCloseModal('${PR_INBOX_MODAL_ID}'); if(typeof openPullRequestModal==='function') openPullRequestModal();">🔀 New Pull Request</button>`
    });
}

async function openPrInboxModal(repoPath) {
    createPrInboxModalDom();
    devgitShowModal(PR_INBOX_MODAL_ID);
    const select = document.getElementById('prInboxRepoSelect');
    const repos = await devgitListRepos();
    const want = repoPath || 'all';
    select.innerHTML = `<option value="all" ${want === 'all' ? 'selected' : ''}>All Workspace Repos (${repos.length})</option>` +
        repos.map(r => `<option value="${escapeHtml(r.path)}" ${r.path === want ? 'selected' : ''}>${escapeHtml(r.name)} (${escapeHtml(r.branch || '?')})</option>`).join('');
    await loadPrInbox();
}

async function loadPrInbox() {
    const repoPath = document.getElementById('prInboxRepoSelect').value || 'all';
    const state = document.getElementById('prInboxStateSelect').value || 'open';
    const role = document.getElementById('prInboxRoleSelect').value || 'all';
    const summary = document.getElementById('prInboxSummary');
    const errsEl = document.getElementById('prInboxErrors');
    const listEl = document.getElementById('prInboxList');

    summary.textContent = 'Fetching pull requests from GitHub…';
    errsEl.innerHTML = '';
    listEl.innerHTML = '';

    try {
        const data = await devgitPost('/api/git/pr/list', {
            repoPath,
            state,
            role,
            limit: 30,
            githubToken: devgitGithubToken()
        });
        if (!data.success) {
            summary.innerHTML = `<span style="color:#ef4444;">❌ ${escapeHtml(data.error || 'Failed to load PRs')}</span>`;
            return;
        }
        _prInboxCache = Array.isArray(data.prs) ? data.prs : [];
        _prInboxViewer = data.viewer || '';
        const c = data.counts || {};
        const who = _prInboxViewer ? `Signed in as <strong>@${escapeHtml(_prInboxViewer)}</strong>` : 'Public view (add GitHub PAT in Settings for private repos & "My PRs" filters)';
        summary.innerHTML = `${who} · Total: <strong>${c.total || 0}</strong> · Created by me: <strong>${c.authored || 0}</strong> · Needs my review: <strong>${c.reviewRequested || 0}</strong> · Repos scanned: ${data.repoCount || 0}`;

        if (Array.isArray(data.repoErrors) && data.repoErrors.length) {
            errsEl.innerHTML = data.repoErrors.map(e =>
                `<div style="font-size:11.5px; color:#f59e0b; padding:4px 8px; background:rgba(245,158,11,0.08); border-radius:4px; margin-bottom:4px;">⚠️ ${escapeHtml(e.repo)}: ${escapeHtml(e.error)}</div>`
            ).join('');
        }
        renderPrInboxList();
    } catch (err) {
        summary.innerHTML = `<span style="color:#ef4444;">❌ Network error: ${escapeHtml(err.message)}</span>`;
    }
}

function renderPrInboxList() {
    const listEl = document.getElementById('prInboxList');
    const q = (document.getElementById('prInboxSearchInput').value || '').trim().toLowerCase();
    const items = _prInboxCache.filter(pr => {
        if (!q) return true;
        return (`${pr.repo} #${pr.number} ${pr.title} ${pr.headRef} ${pr.baseRef} ${pr.author}`).toLowerCase().includes(q);
    });

    if (!items.length) {
        listEl.innerHTML = devgitMessage('No pull requests match the current filter.');
        return;
    }

    listEl.innerHTML = items.map((pr, idx) => {
        const badges = [];
        if (pr.draft) badges.push('<span style="font-size:10px; padding:1px 6px; border-radius:999px; background:rgba(148,163,184,0.2); color:#cbd5e1;">Draft</span>');
        if (pr.isMine) badges.push('<span style="font-size:10px; padding:1px 6px; border-radius:999px; background:rgba(59,130,246,0.2); color:#93c5fd;">Mine</span>');
        if (pr.needsMyReview) badges.push('<span style="font-size:10px; padding:1px 6px; border-radius:999px; background:rgba(245,158,11,0.2); color:#fbbf24;">Review Requested</span>');
        (pr.labels || []).slice(0, 4).forEach(lb => {
            badges.push(`<span style="font-size:10px; padding:1px 6px; border-radius:999px; background:rgba(255,255,255,0.08); color:#cbd5e1;">${escapeHtml(lb.name)}</span>`);
        });
        const stateColor = pr.state === 'open' ? '#10b981' : '#94a3b8';
        return `
            <div style="border:1px solid rgba(255,255,255,0.08); border-radius:8px; padding:10px 12px; background:rgba(255,255,255,0.02);">
                <div style="display:flex; justify-content:space-between; gap:10px; align-items:flex-start; flex-wrap:wrap;">
                    <div style="flex:1; min-width:260px;">
                        <div style="display:flex; align-items:center; gap:6px; flex-wrap:wrap;">
                            <span style="font-size:11px; font-weight:700; color:#93c5fd; background:rgba(59,130,246,0.12); padding:1px 6px; border-radius:4px;">${escapeHtml(pr.repo)}</span>
                            <span style="font-size:11px; color:${stateColor}; font-weight:600;">${escapeHtml(pr.state.toUpperCase())}</span>
                            <a href="${escapeHtml(pr.htmlUrl)}" target="_blank" rel="noopener noreferrer" style="font-size:13px; font-weight:600; color:#f8fafc; text-decoration:none;">#${escapeHtml(String(pr.number))} ${escapeHtml(pr.title)}</a>
                            ${badges.join('')}
                        </div>
                        <div style="font-size:11.5px; color:#94a3b8; margin-top:4px;">
                            <code>${escapeHtml(pr.headRef)}</code> → <code>${escapeHtml(pr.baseRef)}</code> · by @${escapeHtml(pr.author || 'unknown')} · updated ${escapeHtml((pr.updatedAt || '').slice(0, 10))}
                        </div>
                    </div>
                    <div style="display:flex; gap:6px; align-items:center;">
                        <button class="ui-button" data-variant="outline" data-size="xs" type="button" onclick="inspectPrItem(${idx})">🔍 Inspect</button>
                        <button class="ui-button" data-variant="secondary" data-size="xs" type="button" onclick="checkoutPrBranch(${idx})">Checkout</button>
                    </div>
                </div>
                <div id="prInboxDetail_${idx}" style="margin-top:8px; display:none;"></div>
            </div>
        `;
    }).join('');
}

async function inspectPrItem(idx) {
    const pr = _prInboxCache[idx];
    const box = document.getElementById(`prInboxDetail_${idx}`);
    if (!pr || !box) return;
    if (box.style.display === 'block' && box.dataset.loaded === '1') {
        box.style.display = 'none';
        return;
    }
    box.style.display = 'block';
    box.innerHTML = '<div style="font-size:11.5px; color:#94a3b8;">Loading PR checks & reviews…</div>';
    try {
        const d = await devgitPost('/api/git/pr/detail', {
            repoPath: pr.repoPath,
            number: pr.number,
            githubToken: devgitGithubToken()
        });
        if (!d.success) {
            box.innerHTML = `<div style="font-size:11.5px; color:#ef4444;">❌ ${escapeHtml(d.error || 'Failed to load PR details')}</div>`;
            return;
        }
        box.dataset.loaded = '1';
        const checks = d.checks || {};
        const checkBadge = checks.state === 'success'
            ? `<span style="color:#10b981;">✅ ${checks.passed}/${checks.total} checks passing</span>`
            : (checks.state === 'failure'
                ? `<span style="color:#ef4444;">❌ ${checks.failed} failing, ${checks.passed}/${checks.total} passing</span>`
                : (checks.state === 'pending'
                    ? `<span style="color:#f59e0b;">⏳ ${checks.pending} pending (${checks.passed}/${checks.total} passed)</span>`
                    : '<span style="color:#94a3b8;">No CI check runs</span>'));
        const reviews = (d.reviews || []).length
            ? d.reviews.map(r => `<span style="margin-right:8px;">@${escapeHtml(r.reviewer)}: <strong>${escapeHtml(r.state)}</strong></span>`).join('')
            : '<span style="color:#94a3b8;">No reviews yet</span>';
        const mergeText = d.merged ? 'merged' : (d.mergeableState || (d.mergeable === false ? 'conflicts' : 'unknown'));
        const bodyPreview = (d.body || '').trim() ? `<pre style="margin:6px 0 0; white-space:pre-wrap; font-size:11px; color:#cbd5e1; background:rgba(0,0,0,0.2); padding:8px; border-radius:4px; max-height:140px; overflow:auto;">${escapeHtml(d.body.slice(0, 1200))}</pre>` : '';
        box.innerHTML = `
            <div style="border-top:1px solid rgba(255,255,255,0.08); padding-top:8px; font-size:11.5px; color:#cbd5e1; display:flex; flex-direction:column; gap:4px;">
                <div><strong>Diff:</strong> ${d.changedFiles} file(s), <span style="color:#10b981;">+${d.additions}</span> / <span style="color:#ef4444;">-${d.deletions}</span> · ${d.commits} commit(s) · Merge state: <code>${escapeHtml(mergeText)}</code></div>
                <div><strong>CI Checks:</strong> ${checkBadge}</div>
                <div><strong>Reviews:</strong> ${reviews}</div>
                ${bodyPreview}
            </div>
        `;
    } catch (err) {
        box.innerHTML = `<div style="font-size:11.5px; color:#ef4444;">❌ Error: ${escapeHtml(err.message)}</div>`;
    }
}

async function checkoutPrBranch(idx) {
    const pr = _prInboxCache[idx];
    if (!pr) return;
    try {
        const data = await devgitPost('/api/git/pr/checkout', {
            repoPath: pr.repoPath,
            headRef: pr.headRef,
            githubToken: devgitGithubToken()
        });
        if (!data.success) {
            showToast(data.error || 'Checkout failed', 'error');
            return;
        }
        showToast(data.message || `Checked out ${pr.headRef}`, 'success');
        if (typeof loadGitRepos === 'function') loadGitRepos(true);
    } catch (err) {
        showToast(err.message, 'error');
    }
}

window.openPrInboxModal = openPrInboxModal;
window.loadPrInbox = loadPrInbox;
window.renderPrInboxList = renderPrInboxList;
window.inspectPrItem = inspectPrItem;
window.checkoutPrBranch = checkoutPrBranch;

devgitRegisterTool({
    key: 'pr-inbox',
    icon: '📥',
    title: 'PR Inbox & Viewer',
    desc: 'List open/closed GitHub PRs, filter yours or review requests, inspect CI & checkout.',
    open: openPrInboxModal
});
