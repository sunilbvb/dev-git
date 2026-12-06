// ==========================================
// DevGit — Pubspec dependency checker across repos
// ==========================================

const _deps = {
    packages: [],
    expanded: new Set(),
    alignFor: null,      // package name with the align panel open
    preview: null,       // last dry-run result for alignFor
};

async function openDependenciesModal() {
    devgitModal({
        id: 'devgitDepsModal',
        icon: '📦',
        title: 'Pubspec Dependencies Across Repos',
        width: 960,
        body: `
            <div style="display:flex; gap:10px; align-items:center; flex-wrap:wrap; margin-bottom:10px;">
                <input type="text" id="depsFilterInput" class="ui-input" placeholder="Filter packages..." style="flex:1; min-width:200px;" oninput="renderDependencies()" />
                <label style="display:flex; gap:6px; align-items:center; font-size:12px; color:#cbd5e1;">
                    <input type="checkbox" id="depsOnlyMismatched" checked onchange="loadDependencies()" /> Only mismatched / outdated
                </label>
            </div>
            <div id="depsSummary" style="font-size:12px; color:#94a3b8; margin-bottom:8px;"></div>
            <div id="depsContainer"></div>
        `,
        footer: `<button class="ui-button" data-variant="secondary" data-size="sm" type="button" onclick="loadDependencies()">Re-scan</button>`
    });
    devgitShowModal('devgitDepsModal');
    await loadDependencies();
}

async function loadDependencies() {
    const container = document.getElementById('depsContainer');
    if (!container) return;
    container.innerHTML = devgitMessage('Scanning pubspec.yaml files...');
    const only = document.getElementById('depsOnlyMismatched');
    try {
        const data = await devgitGet('/api/git/deps', { onlyMismatched: only && !only.checked ? 'false' : 'true' });
        if (!data.success) {
            container.innerHTML = devgitMessage(data.error || 'Scan failed', 'error');
            return;
        }
        _deps.packages = data.packages || [];
        _deps.preview = null;
        const mismatched = _deps.packages.filter(p => p.mismatched).length;
        const outdated = _deps.packages.filter(p => p.outdatedInternal).length;
        const errs = (data.errors || []).length;
        document.getElementById('depsSummary').textContent =
            `${data.pubspecCount} pubspec.yaml file(s) in ${data.repoCount} repo(s) · ${mismatched} mismatched · ${outdated} behind an internal package` +
            (errs ? ` · ${errs} unreadable` : '');
        renderDependencies();
    } catch (err) {
        container.innerHTML = devgitMessage('Error: ' + err.message, 'error');
    }
}

function _depsBadge(text, bg, fg) {
    return `<span style="font-size:10px; font-weight:700; padding:2px 6px; border-radius:4px; background:${bg}; color:${fg};">${escapeHtml(text)}</span>`;
}

function renderDependencies() {
    const container = document.getElementById('depsContainer');
    if (!container) return;
    const q = ((document.getElementById('depsFilterInput') || {}).value || '').trim().toLowerCase();
    const rows = _deps.packages
        .map((p, i) => ({ p, i }))
        .filter(({ p }) => !q || p.name.toLowerCase().includes(q));

    if (!rows.length) {
        container.innerHTML = devgitMessage(_deps.packages.length ? 'No packages match the filter.' : 'All shared dependencies use the same constraint. 🎉', 'success');
        return;
    }

    container.innerHTML = rows.map(({ p, i }) => {
        const border = p.mismatched ? 'rgba(245,158,11,0.45)' : (p.outdatedInternal ? 'rgba(239,68,68,0.45)' : 'rgba(255,255,255,0.08)');
        const badges = [
            p.mismatched ? _depsBadge('MISMATCH', '#f59e0b', '#000') : '',
            p.outdatedInternal ? _depsBadge('BEHIND INTERNAL', '#ef4444', '#fff') : '',
            p.internal ? _depsBadge(`INTERNAL v${p.internalVersion || '?'}`, '#3b82f6', '#fff') : '',
        ].join(' ');
        const constraints = (p.constraints || []).map(c => `<code style="font-size:11px; background:rgba(255,255,255,0.06); padding:1px 5px; border-radius:3px;">${escapeHtml(c)}</code>`).join(' ');
        const expanded = _deps.expanded.has(p.name);
        const hostedCount = p.usages.filter(u => u.kind === 'hosted').length;

        return `
            <div style="border:1px solid ${border}; border-radius:6px; padding:10px 12px; margin-bottom:8px; background:rgba(255,255,255,0.02);">
                <div style="display:flex; align-items:center; gap:8px; flex-wrap:wrap;">
                    <span style="font-size:13px; font-weight:700; color:#e2e8f0;">${escapeHtml(p.name)}</span>
                    ${badges}
                    <span style="flex:1;"></span>
                    <button class="ui-button" data-variant="ghost" data-size="xs" type="button" onclick="toggleDependencyUsages(${i})">${expanded ? '▾' : '▸'} ${p.usages.length} usage(s)</button>
                    <button class="ui-button" data-variant="secondary" data-size="xs" type="button" ${hostedCount ? '' : 'disabled title="Only git/path/sdk usages"'} onclick="openDependencyAlign(${i})">Align to…</button>
                </div>
                <div style="margin-top:6px; display:flex; gap:4px; flex-wrap:wrap;">${constraints || '<span style="font-size:11px; color:#64748b;">no hosted constraints</span>'}</div>
                ${expanded ? _renderDependencyUsages(p) : ''}
                ${_deps.alignFor === p.name ? _renderDependencyAlign(p, i) : ''}
            </div>
        `;
    }).join('');
}

function _renderDependencyUsages(p) {
    return `
        <table style="width:100%; margin-top:8px; font-size:12px; border-collapse:collapse;">
            <thead><tr style="color:#64748b; text-align:left;">
                <th style="padding:4px;">Repo</th><th style="padding:4px;">pubspec</th><th style="padding:4px;">Section</th><th style="padding:4px;">Constraint</th><th style="padding:4px;">Kind</th>
            </tr></thead>
            <tbody>
                ${p.usages.map(u => `
                    <tr style="border-top:1px solid rgba(255,255,255,0.05); color:#cbd5e1;">
                        <td style="padding:4px;">${escapeHtml(u.repoName)}</td>
                        <td style="padding:4px; font-family:monospace; font-size:11px;">${escapeHtml(u.pubspec)}</td>
                        <td style="padding:4px;">${escapeHtml(u.section)}</td>
                        <td style="padding:4px; font-family:monospace; ${u.allowsInternal === false ? 'color:#f87171;' : ''}">${escapeHtml(u.constraint || '')}</td>
                        <td style="padding:4px;">${escapeHtml(u.kind)}</td>
                    </tr>
                `).join('')}
            </tbody>
        </table>
    `;
}

function _renderDependencyAlign(p, i) {
    const hosted = p.usages.map((u, ui) => ({ u, ui })).filter(({ u }) => u.kind === 'hosted');
    const preview = _deps.preview;
    let previewHtml = '';
    if (preview) {
        const changed = (preview.changed || []).map(c => `
            <div style="font-family:monospace; font-size:11px; margin-top:4px;">
                <div style="color:#94a3b8;">${escapeHtml(c.repoName)}/${escapeHtml(c.pubspec)}:${c.line}</div>
                <div style="color:#f87171;">- ${escapeHtml(c.before)}</div>
                <div style="color:#4ade80;">+ ${escapeHtml(c.after)}</div>
            </div>`).join('');
        const skipped = (preview.skipped || []).map(s => `<div style="font-size:11px; color:#f59e0b;">Skipped ${escapeHtml(s.repoName)}/${escapeHtml(s.pubspec)}: ${escapeHtml(s.reason)}</div>`).join('');
        previewHtml = `
            <div style="margin-top:8px; padding:8px; background:#0b1220; border-radius:6px;">
                <div style="font-size:12px; color:#cbd5e1;">${escapeHtml(preview.message || '')}</div>
                ${changed}${skipped}
            </div>`;
    }
    return `
        <div style="margin-top:10px; padding:10px; border-top:1px dashed rgba(255,255,255,0.1);">
            <div style="display:flex; gap:8px; align-items:center; flex-wrap:wrap;">
                <span style="font-size:12px; color:#94a3b8;">Set constraint</span>
                <input type="text" id="depsAlignConstraint" class="ui-input" style="width:200px;" value="${escapeHtml(p.suggestedConstraint || '')}" oninput="_deps.preview=null; document.getElementById('depsAlignApplyBtn').disabled=true;" />
                <button class="ui-button" data-variant="secondary" data-size="xs" type="button" onclick="runDependencyAlign(${i}, true)">Preview</button>
                <button class="ui-button" data-variant="primary" data-size="xs" type="button" id="depsAlignApplyBtn" ${preview && (preview.changed || []).length ? '' : 'disabled'} onclick="runDependencyAlign(${i}, false)">Apply</button>
                <button class="ui-button" data-variant="ghost" data-size="xs" type="button" onclick="openDependencyAlign(${i})">Cancel</button>
            </div>
            <div style="display:flex; flex-direction:column; gap:3px; margin-top:8px;">
                ${hosted.map(({ u, ui }) => `
                    <label style="display:flex; gap:6px; align-items:center; font-size:12px; color:#cbd5e1;">
                        <input type="checkbox" class="deps-align-target" data-ui="${ui}" checked onchange="_deps.preview=null; document.getElementById('depsAlignApplyBtn').disabled=true;" />
                        ${escapeHtml(u.repoName)} · <span style="font-family:monospace; font-size:11px;">${escapeHtml(u.pubspec)}</span> · ${escapeHtml(u.section)} · <code>${escapeHtml(u.constraint)}</code>
                    </label>`).join('')}
            </div>
            <div style="font-size:11px; color:#64748b; margin-top:6px;">Only pubspec.yaml is edited. Nothing is committed and pub get is not run.</div>
            ${previewHtml}
        </div>
    `;
}

function toggleDependencyUsages(i) {
    const p = _deps.packages[i];
    if (!p) return;
    if (_deps.expanded.has(p.name)) _deps.expanded.delete(p.name); else _deps.expanded.add(p.name);
    renderDependencies();
}

function openDependencyAlign(i) {
    const p = _deps.packages[i];
    if (!p) return;
    _deps.alignFor = _deps.alignFor === p.name ? null : p.name;
    _deps.preview = null;
    renderDependencies();
}

async function runDependencyAlign(i, dryRun) {
    const p = _deps.packages[i];
    if (!p) return;
    const input = document.getElementById('depsAlignConstraint');
    const constraint = (input && input.value || '').trim();
    if (!constraint) {
        showToast('Enter a constraint, e.g. ^1.2.0', 'error');
        return;
    }
    // Checkbox state is lost on re-render, so remember it before rendering again.
    const checked = new Set();
    document.querySelectorAll('.deps-align-target').forEach(cb => { if (cb.checked) checked.add(Number(cb.dataset.ui)); });
    const targets = p.usages
        .map((u, ui) => ({ u, ui }))
        .filter(({ u, ui }) => u.kind === 'hosted' && checked.has(ui))
        .map(({ u }) => ({ repo: u.repo, pubspec: u.pubspec, section: u.section }));
    if (!targets.length) {
        showToast('Select at least one usage', 'error');
        return;
    }
    if (!dryRun && !confirm(`Set ${p.name} to ${constraint} in ${targets.length} place(s)?`)) return;

    try {
        const data = await devgitPost('/api/git/deps/align', { package: p.name, constraint, targets, dryRun });
        if (!data.success) {
            showToast(data.error || 'Align failed', 'error');
            return;
        }
        if (dryRun) {
            _deps.preview = data;
            renderDependencies();
            const restore = document.getElementById('depsAlignConstraint');
            if (restore) restore.value = constraint;
            document.querySelectorAll('.deps-align-target').forEach(cb => { cb.checked = checked.has(Number(cb.dataset.ui)); });
        } else {
            showToast(data.message || 'Updated', 'success');
            _deps.alignFor = null;
            await loadDependencies();
            if (typeof loadGitRepos === 'function') loadGitRepos(false);
        }
    } catch (err) {
        showToast('Network error: ' + err.message, 'error');
    }
}

window.openDependenciesModal = openDependenciesModal;

devgitRegisterTool({
    key: 'dependencies',
    icon: '📦',
    title: 'Dependency Checker',
    desc: 'Find pubspec packages pinned to different versions across repos and align them.',
    open: () => openDependenciesModal()
});
