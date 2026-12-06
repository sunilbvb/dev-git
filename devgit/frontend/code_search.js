// ==========================================
// DevGit — Code Search across repositories
// ==========================================

let _codeSearchTimer = null;
let _codeSearchSeq = 0;

window.openCodeSearchModal = async function openCodeSearchModal(repoPath) {
    devgitModal({
        id: 'devgitCodeSearchModal',
        icon: '🔎',
        title: 'Code Search',
        width: 900,
        body: `
            <div style="display:flex; flex-direction:column; gap:10px;">
                <div style="display:flex; gap:8px; flex-wrap:wrap; align-items:center;">
                    <input type="text" id="codeSearchQuery" class="ui-input" placeholder="Search tracked files (min 2 chars)…" autocomplete="off" style="flex:1; min-width:240px;" />
                    <input type="text" id="codeSearchGlob" class="ui-input" placeholder="Path glob, e.g. *.dart" autocomplete="off" style="width:160px;" />
                </div>
                <div style="display:flex; gap:12px; flex-wrap:wrap; align-items:center; font-size:12px; color:#cbd5e1;">
                    <label style="display:flex; align-items:center; gap:6px;">
                        Scope
                        <select id="codeSearchScope" class="ui-input" style="width:auto;">
                            <option value="all">All repositories</option>
                            <option value="one">One repository</option>
                        </select>
                    </label>
                    <select id="codeSearchRepo" class="ui-input" style="width:auto; max-width:260px; display:none;"></select>
                    <label style="display:flex; align-items:center; gap:4px;"><input type="checkbox" id="codeSearchRegex" /> Regex</label>
                    <label style="display:flex; align-items:center; gap:4px;"><input type="checkbox" id="codeSearchIgnoreCase" checked /> Ignore case</label>
                    <span id="codeSearchSummary" style="margin-left:auto; color:#94a3b8;"></span>
                </div>
                <div id="codeSearchResults">${devgitMessage('Type a search term and press Enter.')}</div>
            </div>
        `,
        footer: `<button class="ui-button" data-variant="primary" data-size="sm" type="button" onclick="runCodeSearch()">Search</button>`
    });

    const input = document.getElementById('codeSearchQuery');
    if (!input.dataset.bound) {
        input.dataset.bound = '1';
        input.addEventListener('keydown', (e) => {
            if (e.key === 'Enter') {
                e.preventDefault();
                clearTimeout(_codeSearchTimer);
                runCodeSearch();
            }
        });
        input.addEventListener('input', () => {
            clearTimeout(_codeSearchTimer);
            _codeSearchTimer = setTimeout(runCodeSearch, 450);
        });
        document.getElementById('codeSearchGlob').addEventListener('keydown', (e) => {
            if (e.key === 'Enter') { e.preventDefault(); runCodeSearch(); }
        });
        document.getElementById('codeSearchScope').addEventListener('change', (e) => {
            document.getElementById('codeSearchRepo').style.display = e.target.value === 'one' ? '' : 'none';
            runCodeSearch();
        });
        ['codeSearchRepo', 'codeSearchRegex', 'codeSearchIgnoreCase'].forEach(id => {
            document.getElementById(id).addEventListener('change', () => runCodeSearch());
        });
    }

    await devgitFillRepoSelect(document.getElementById('codeSearchRepo'), repoPath);
    if (repoPath) {
        document.getElementById('codeSearchScope').value = 'one';
        document.getElementById('codeSearchRepo').style.display = '';
    }
    devgitShowModal('devgitCodeSearchModal');
    input.focus();
    input.select();
};

function _codeSearchHighlight(text, query, regex, ignoreCase) {
    if (!query) return escapeHtml(text);
    let re;
    try {
        const source = regex ? query : query.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
        re = new RegExp(source, ignoreCase ? 'gi' : 'g');
    } catch (_) {
        return escapeHtml(text);
    }
    let html = '';
    let last = 0;
    let m;
    while ((m = re.exec(text)) !== null) {
        if (m[0] === '') { re.lastIndex++; continue; }
        html += escapeHtml(text.slice(last, m.index));
        html += `<mark style="background:rgba(250,204,21,0.35); color:#fde68a; border-radius:2px;">${escapeHtml(m[0])}</mark>`;
        last = m.index + m[0].length;
    }
    return html + escapeHtml(text.slice(last));
}

async function runCodeSearch() {
    const container = document.getElementById('codeSearchResults');
    const summary = document.getElementById('codeSearchSummary');
    if (!container) return;

    const q = document.getElementById('codeSearchQuery').value;
    if (q.trim().length < 2) {
        container.innerHTML = devgitMessage('Type at least 2 characters.');
        summary.textContent = '';
        return;
    }
    const regex = document.getElementById('codeSearchRegex').checked;
    const ignoreCase = document.getElementById('codeSearchIgnoreCase').checked;
    const scopeOne = document.getElementById('codeSearchScope').value === 'one';
    const params = {
        q,
        regex: regex ? 'true' : '',
        ignoreCase: ignoreCase ? 'true' : '',
        pathGlob: document.getElementById('codeSearchGlob').value.trim(),
        repoPath: scopeOne ? document.getElementById('codeSearchRepo').value : ''
    };

    const seq = ++_codeSearchSeq;
    container.innerHTML = devgitMessage('Searching…');
    try {
        const data = await devgitGet('/api/git/search', params);
        if (seq !== _codeSearchSeq) return; // a newer search started
        if (!data.success) {
            container.innerHTML = devgitMessage(data.error || 'Search failed', 'error');
            summary.textContent = '';
            return;
        }
        summary.textContent = `${data.totalMatches} match(es) in ${data.repoCount} of ${data.searchedRepos} repo(s) · ${data.elapsedMs} ms${data.truncated ? ' · truncated' : ''}`;
        if (!data.results.length) {
            container.innerHTML = devgitMessage('No matches.');
            return;
        }
        container.innerHTML = data.results.map(r => `
            <div style="border:1px solid rgba(148,163,184,0.2); border-radius:6px; margin-bottom:10px; overflow:hidden;">
                <div style="display:flex; justify-content:space-between; padding:8px 12px; background:rgba(255,255,255,0.03); font-size:12px;">
                    <span style="font-weight:700; color:#93c5fd;">📁 ${escapeHtml(r.repoName)}</span>
                    <span style="color:#94a3b8;">${r.matches.length}${r.truncated ? '+' : ''} match(es)</span>
                </div>
                ${r.error ? `<div style="color:#ef4444; font-size:12px; padding:8px 12px;">${escapeHtml(r.error)}</div>` : ''}
                ${r.matches.map(m => `
                    <div class="code-search-hit" data-repo="${encodeURIComponent(r.repo)}" data-file="${encodeURIComponent(m.file)}" data-line="${m.line}"
                        style="display:flex; gap:10px; padding:4px 12px; font-family:monospace; font-size:12px; cursor:pointer; border-top:1px solid rgba(148,163,184,0.08);"
                        title="Open file history">
                        <span style="color:#a5b4fc; white-space:nowrap;">${escapeHtml(m.file)}:${m.line}</span>
                        <span style="color:#cbd5e1; white-space:pre; overflow:hidden; text-overflow:ellipsis;">${_codeSearchHighlight(m.text, q, regex, ignoreCase)}</span>
                    </div>
                `).join('')}
            </div>
        `).join('');
        container.querySelectorAll('.code-search-hit').forEach(el => {
            el.addEventListener('click', () => _openCodeSearchHit(
                decodeURIComponent(el.dataset.repo), decodeURIComponent(el.dataset.file), Number(el.dataset.line)
            ));
        });
    } catch (err) {
        if (seq !== _codeSearchSeq) return;
        container.innerHTML = devgitMessage('Error: ' + err.message, 'error');
    }
}

function _openCodeSearchHit(repoPath, file, line) {
    if (typeof window.openFileHistoryModal === 'function') {
        window.openFileHistoryModal(repoPath, file, line);
        return;
    }
    const text = `${repoPath}/${file}:${line}`;
    try {
        navigator.clipboard.writeText(text);
        showToast(`Copied ${text}`, 'success');
    } catch (_) {
        showToast(text, 'info');
    }
}

window.runCodeSearch = runCodeSearch;

devgitRegisterTool({
    key: 'code-search',
    icon: '🔎',
    title: 'Code Search',
    desc: 'Search tracked files in every repo at once (git grep).',
    // Default to searching all repos; the scope dropdown still preselects the current repo.
    open: () => openCodeSearchModal()
});
