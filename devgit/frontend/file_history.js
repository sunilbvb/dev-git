// ==========================================
// DevGit — File History & Blame Panel
// ==========================================

const FILE_HISTORY_MODAL_ID = 'devgitFileHistoryModal';

let _fileHistoryState = { repo: '', file: '', rev: '', revPath: '', tab: 'history', commits: [] };
let _fileSearchTimer = null;

async function openFileHistoryModal(repoPath, file) {
    devgitModal({
        id: FILE_HISTORY_MODAL_ID,
        icon: '🕰️',
        title: 'File History & Blame',
        width: 1100,
        body: `
            <div style="display:flex; gap:8px; flex-wrap:wrap; align-items:center; margin-bottom:10px;">
                <select id="fileHistoryRepoSelect" class="ui-input" style="width:260px;" onchange="onFileHistoryRepoChange()"></select>
                <div style="position:relative; flex:1; min-width:260px;">
                    <input id="fileHistorySearch" class="ui-input" type="text" autocomplete="off" style="width:100%;"
                        placeholder="Search tracked files…" oninput="onFileHistorySearchInput()" onfocus="onFileHistorySearchInput()" />
                    <div id="fileHistoryResults" class="hidden" style="position:absolute; left:0; right:0; top:100%; z-index:5; max-height:280px; overflow-y:auto; background:#0f172a; border:1px solid #1e293b; border-radius:6px; box-shadow:0 10px 25px rgba(0,0,0,0.5);"></div>
                </div>
            </div>
            <div id="fileHistoryCurrent" style="font-size:12px; color:#94a3b8; margin-bottom:8px;"></div>
            <div style="display:flex; gap:4px; border-bottom:1px solid rgba(148,163,184,0.15); margin-bottom:10px;">
                <button id="fileHistoryTabHistory" class="ui-button" data-variant="ghost" data-size="sm" type="button" onclick="switchFileHistoryTab('history')">History</button>
                <button id="fileHistoryTabBlame" class="ui-button" data-variant="ghost" data-size="sm" type="button" onclick="switchFileHistoryTab('blame')">Blame</button>
            </div>
            <div id="fileHistoryPane"></div>
            <div id="fileBlamePane" class="hidden"></div>
        `
    });
    devgitShowModal(FILE_HISTORY_MODAL_ID);
    await devgitFillRepoSelect(document.getElementById('fileHistoryRepoSelect'), repoPath);
    _fileHistoryState = { repo: document.getElementById('fileHistoryRepoSelect').value, file: '', rev: '', revPath: '', tab: 'history', commits: [] };
    document.getElementById('fileHistorySearch').value = '';
    document.getElementById('fileHistoryPane').innerHTML = devgitMessage('Pick a file to see its history.');
    document.getElementById('fileBlamePane').innerHTML = '';
    updateFileHistoryHeader();
    switchFileHistoryTab('history');
    if (file) selectFileHistoryFile(file);
}

function onFileHistoryRepoChange() {
    _fileHistoryState.repo = document.getElementById('fileHistoryRepoSelect').value;
    _fileHistoryState.file = '';
    document.getElementById('fileHistorySearch').value = '';
    document.getElementById('fileHistoryPane').innerHTML = devgitMessage('Pick a file to see its history.');
    document.getElementById('fileBlamePane').innerHTML = '';
    updateFileHistoryHeader();
}

function onFileHistorySearchInput() {
    clearTimeout(_fileSearchTimer);
    _fileSearchTimer = setTimeout(runFileHistorySearch, 220);
}

async function runFileHistorySearch() {
    const box = document.getElementById('fileHistoryResults');
    const query = document.getElementById('fileHistorySearch').value.trim();
    if (!_fileHistoryState.repo) return;
    try {
        const data = await devgitGet('/api/git/tracked-files', { repoPath: _fileHistoryState.repo, query, limit: 200 });
        if (!data.success) {
            box.innerHTML = devgitMessage(data.error || 'Failed to list files', 'error');
        } else if (!data.files.length) {
            box.innerHTML = devgitMessage('No matching tracked files.');
        } else {
            box.innerHTML = data.files.map(f => `
                <div class="file-history-result" data-file="${escapeHtml(f)}" style="padding:6px 10px; font-size:12px; font-family:monospace; color:#cbd5e1; cursor:pointer; border-bottom:1px solid rgba(148,163,184,0.08);"
                    onmousedown="selectFileHistoryFile(this.getAttribute('data-file'))"
                    onmouseover="this.style.background='rgba(59,130,246,0.15)'" onmouseout="this.style.background='transparent'">${escapeHtml(f)}</div>
            `).join('') + (data.truncated ? `<div style="padding:6px 10px; font-size:11px; color:#64748b;">Showing ${data.files.length} of ${data.total}. Type to narrow.</div>` : '');
        }
        box.classList.remove('hidden');
    } catch (err) {
        box.innerHTML = devgitMessage('Error: ' + err.message, 'error');
        box.classList.remove('hidden');
    }
}

document.addEventListener('click', (e) => {
    const box = document.getElementById('fileHistoryResults');
    if (box && !box.contains(e.target) && e.target.id !== 'fileHistorySearch') box.classList.add('hidden');
});

function selectFileHistoryFile(file) {
    _fileHistoryState.file = file;
    _fileHistoryState.rev = '';
    _fileHistoryState.revPath = '';
    document.getElementById('fileHistorySearch').value = file;
    document.getElementById('fileHistoryResults').classList.add('hidden');
    updateFileHistoryHeader();
    loadFileHistory();
    if (_fileHistoryState.tab === 'blame') loadFileBlame();
    else document.getElementById('fileBlamePane').innerHTML = '';
}

function updateFileHistoryHeader() {
    const el = document.getElementById('fileHistoryCurrent');
    if (!el) return;
    const s = _fileHistoryState;
    if (!s.file) {
        el.textContent = '';
        return;
    }
    el.innerHTML = `File: <code style="color:#e2e8f0;">${escapeHtml(s.file)}</code>` + (s.rev
        ? ` · Blame at <code style="color:#93c5fd;">${escapeHtml(s.rev.slice(0, 8))}</code>${s.revPath && s.revPath !== s.file ? ` (as <code>${escapeHtml(s.revPath)}</code>)` : ''} · <a href="#" style="color:#60a5fa;" onclick="resetFileBlameToHead(); return false;">back to HEAD</a>`
        : '');
}

function switchFileHistoryTab(tab) {
    _fileHistoryState.tab = tab;
    const active = 'background: rgba(59,130,246,0.2); color: #93c5fd;';
    document.getElementById('fileHistoryTabHistory').style.cssText = tab === 'history' ? active : '';
    document.getElementById('fileHistoryTabBlame').style.cssText = tab === 'blame' ? active : '';
    document.getElementById('fileHistoryPane').classList.toggle('hidden', tab !== 'history');
    document.getElementById('fileBlamePane').classList.toggle('hidden', tab !== 'blame');
    if (tab === 'blame' && _fileHistoryState.file && !document.getElementById('fileBlamePane').innerHTML) loadFileBlame();
}

async function loadFileHistory() {
    const pane = document.getElementById('fileHistoryPane');
    const s = _fileHistoryState;
    pane.innerHTML = devgitMessage('Loading history…');
    try {
        const data = await devgitGet('/api/git/file-history', { repoPath: s.repo, file: s.file, limit: 200 });
        if (!data.success) {
            pane.innerHTML = devgitMessage(data.error || 'Failed to load history', 'error');
            return;
        }
        s.commits = data.commits || [];
        if (!s.commits.length) {
            pane.innerHTML = devgitMessage('No commits touch this file.');
            return;
        }
        pane.innerHTML = '<div style="display:flex; flex-direction:column; gap:4px;">' + s.commits.map((c, i) => `
            <div style="display:flex; align-items:center; gap:10px; padding:7px 10px; border:1px solid rgba(148,163,184,0.12); border-radius:6px; cursor:pointer; background:rgba(255,255,255,0.02);"
                title="Show blame at this commit" onclick="openFileBlameAtCommit(${i})"
                onmouseover="this.style.borderColor='rgba(59,130,246,0.5)'" onmouseout="this.style.borderColor='rgba(148,163,184,0.12)'">
                <code style="color:#93c5fd; font-size:12px;">${escapeHtml(c.shortHash)}</code>
                <span style="flex:1; font-size:13px; color:#e2e8f0;">${escapeHtml(c.subject)}
                    ${c.renamedFrom ? `<span style="font-size:11px; color:#fbbf24; margin-left:6px;">renamed from ${escapeHtml(c.renamedFrom)}</span>` : ''}
                </span>
                <span style="font-size:11px; font-family:monospace; white-space:nowrap;">
                    <span style="color:#10b981;">+${c.additions == null ? '?' : c.additions}</span>
                    <span style="color:#ef4444;">-${c.deletions == null ? '?' : c.deletions}</span>
                </span>
                <span style="font-size:11px; color:#64748b; white-space:nowrap;">${escapeHtml(c.author)} · ${escapeHtml((c.date || '').slice(0, 10))}</span>
            </div>
        `).join('') + '</div>';
    } catch (err) {
        pane.innerHTML = devgitMessage('Error: ' + err.message, 'error');
    }
}

function openFileBlameAtCommit(index) {
    const c = _fileHistoryState.commits[index];
    if (!c) return;
    _fileHistoryState.rev = c.hash;
    _fileHistoryState.revPath = c.path || _fileHistoryState.file;
    updateFileHistoryHeader();
    switchFileHistoryTab('blame');
    loadFileBlame();
}

function resetFileBlameToHead() {
    _fileHistoryState.rev = '';
    _fileHistoryState.revPath = '';
    updateFileHistoryHeader();
    loadFileBlame();
}

async function loadFileBlame() {
    const pane = document.getElementById('fileBlamePane');
    const s = _fileHistoryState;
    if (!s.file) {
        pane.innerHTML = devgitMessage('Pick a file first.');
        return;
    }
    pane.innerHTML = devgitMessage('Running blame…');
    try {
        const data = await devgitGet('/api/git/blame', { repoPath: s.repo, file: s.revPath || s.file, rev: s.rev });
        if (!data.success) {
            pane.innerHTML = devgitMessage(data.error || 'Blame failed', 'error');
            return;
        }
        pane.innerHTML = renderFileBlame(data);
    } catch (err) {
        pane.innerHTML = devgitMessage('Error: ' + err.message, 'error');
    }
}

function renderFileBlame(data) {
    const lines = data.lines || [];
    if (!lines.length) return devgitMessage('File is empty.');
    // Build with an array join: big files (up to 5000 lines) stay fast.
    const parts = [];
    let prevHash = null;
    let group = 0;
    for (const l of lines) {
        const first = l.hash !== prevHash;
        if (first) group++;
        prevHash = l.hash;
        const date = l.time ? new Date(l.time * 1000).toISOString().slice(0, 10) : '';
        const bg = group % 2 ? 'rgba(255,255,255,0.025)' : 'transparent';
        const gutter = first
            ? `<code style="color:#93c5fd;">${escapeHtml(l.shortHash)}</code> <span style="color:#cbd5e1;">${escapeHtml(l.author)}</span> <span style="color:#64748b;">${date}</span>`
            : '';
        parts.push(
            `<div style="display:flex; background:${bg};${first ? ' border-top:1px solid rgba(148,163,184,0.1);' : ''}">` +
            `<div title="${escapeHtml(l.summary)}" style="width:300px; flex-shrink:0; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; padding:0 8px; font-size:11px;">${gutter}</div>` +
            `<div style="width:48px; flex-shrink:0; text-align:right; padding-right:8px; color:#475569; user-select:none;">${l.lineNo}</div>` +
            `<div style="white-space:pre; color:#e2e8f0;">${escapeHtml(l.content) || ' '}</div>` +
            `</div>`
        );
    }
    const note = data.truncated
        ? `<div style="font-size:11px; color:#fbbf24; margin-bottom:6px;">Showing the first ${lines.length} of ${data.totalLines} lines.</div>`
        : '';
    return note + `<div style="font-family:monospace; font-size:12px; line-height:1.6; overflow:auto; max-height:58vh; border:1px solid rgba(148,163,184,0.15); border-radius:6px;">${parts.join('')}</div>`;
}

window.openFileHistoryModal = openFileHistoryModal;

devgitRegisterTool({
    key: 'file-history',
    icon: '🕰️',
    title: 'File History & Blame',
    desc: 'See every commit that touched a file (across renames) and who last changed each line.',
    open: (repoPath) => openFileHistoryModal(repoPath)
});
