# 🔄 DevGit — Standalone Multi-Repo Git Dashboard

A lightweight, zero-dependency, local web-based dashboard designed for managing Git repositories across monorepos, multi-repo projects (`apps/`, `packages/`, `tools/`), and standalone workspaces.

<p align="center">
  <img src="docs/assets/demo.gif" alt="DevGit Multi-Repo Dashboard Showcase Demo" width="920" style="max-width: 100%; border-radius: 8px; box-shadow: 0 4px 20px rgba(0,0,0,0.3);">
</p>

<p align="center">
  <em>⭐ If DevGit saves you time managing multi-repo workspaces, please consider giving it a star on GitHub!</em>
</p>

---

## ✨ Features

- **Automatic Repository Discovery:**
  - Scans single Git repos, multi-repo structures (`apps/`, `packages/`, `tools/`, `services/`, `libs/`), and custom configurations via `.devgit.json`.
  - Supports Flutter/Dart Melos multi-package workspaces and custom folder layouts.
- **Multi-Repo Status at a Glance:**
  - Visual grid overview of dirty working trees, untracked changes, and diverged branches.
  - Ahead/behind commit tracking against remote branches.
- **On-the-Fly Workspace Switching:**
  - Switch target projects directly from the web UI top bar without restarting the server.
- **Batch Git Operations:**
  - One-click **Fetch All** across all repositories in the workspace.
  - Sync, branch creation, fast-forward pulls, pushes, and stashes.
- **AI-Powered Commit Messages:**
  - Generate semantic, conventional commit messages using local AI models via [Ollama](https://ollama.com/) (e.g. `llama3`, `deepseek-r1`).
  - Completely local and private — no third-party cloud API keys required.
- **Branch & Release Management:**
  - Visual Gitflow branch creation, finish/merge, checkout, and deletion.
  - Automated Hotfix workflow: branch off `main`, tag, and simultaneously merge into `main` and `develop`.
  - In-browser Conflict Resolver with visual hunk inspector and one-click resolution.
  - Interactive file-level staging tray: stage, unstage, or discard individual files.
  - Interactive Git DAG commit graph with lane and branch topology rendering.
  - Repository Health Doctor: audit stale merged branches, unpushed tags, and oversized files.
  - Visual Worktree Manager: inspect, add, remove, and prune linked Git worktrees.
  - Create GitHub pull requests from the dashboard, for one repo or every repo on the same branch.
  - Undo / reflog safety net: restore lost commits, undo resets and merges, recover deleted branches.
  - Cherry-pick and revert commits, from a list or the commit graph's ⋯ menu.
  - Rebase & Squash: reorder, reword, squash or drop a branch's commits (backup branch saved first).
  - Conflict Resolver can now continue a merge, rebase, cherry-pick or revert after you resolve it.
  - Changelog generator: group conventional commits and prepend them to `CHANGELOG.md`.
- **Workspace Tools** (🧰 Tools button or `M`):
  - Code search across every repo (`git grep`), with plain or regex matching.
  - File history and line-by-line blame, following renames.
  - Submodule status, init, update and sync.
  - Auto-fetch in the background, with a browser notification when a repo falls behind.
  - Branch naming and protected-branch rules, in warn or block mode.
  - Pubspec dependency checker: spot packages pinned to different versions across repos and Melos packages, then align them.
  - Check runner: run `dart`/`flutter analyze` and tests (or npm/pytest) across repos, with an optional gate before Release All.
  - Tag creation, version bumping (SemVer), and GitHub-ready release summaries.
- **Embedded Interactive Terminal:**
  - Run Git commands directly within specific repositories from the web UI.
- **Zero Heavy Dependencies:**
  - Backend runs entirely on Python standard library (`http.server`).
  - No Node.js runtime, build steps, or heavyweight database required.

---

> 💡 **Looking for step-by-step examples?** Check out the practical [User Guide & Walkthrough](docs/HOW_TO_USE.md) covering Flutter Melos, Turborepo, microservices, and full UI workflows.

---

## 🚀 Quick Start

### 1. Requirements

- **Python 3.8+**
- **Git 2.20+**
- *(Optional)* [Ollama](https://ollama.com/) installed and running locally for AI commit generation.

### 2. Launching DevGit

Start DevGit pointing to your current directory:

```bash
./start.sh
```

To restart or stop the running server:

```bash
./restart.sh
./stop.sh
```

Or target any workspace directly via CLI flag:

```bash
./start.sh --workspace /path/to/my-monorepo
```

Or open browser automatically:

```bash
./start.sh --open
```

Open your browser at **`http://localhost:8086`**.

### 3. Installation as CLI Tool

You can also install DevGit into your Python environment:

```bash
pip install .
devgit --open
```

---

## 🛠️ CLI Options

You can pass standard flags directly to `./start.sh` or `backend/server.py`:

```bash
python3 backend/server.py --help

Options:
  -w, --workspace PATH   Path to target workspace root (default: current directory)
  -p, --port PORT        HTTP server port (default: 8086)
  --host HOST            HTTP host binding (default: 127.0.0.1)
  -o, --open             Automatically open DevGit in default web browser
```

---

## 🤖 MCP Server (Claude Code and other agents)

`./mcp.sh` runs DevGit as an [MCP](https://modelcontextprotocol.io) server on stdio. It calls the same handlers as the dashboard, in-process, so no dashboard server or session token is needed. It needs [uv](https://docs.astral.sh/uv/), which supplies Python 3.10+ and the `mcp` package on first run.

```bash
claude mcp add devgit --scope user -- /path/to/dev-git/mcp.sh --workspace /path/to/workspace
```

`--mode` picks which tools are exposed (default `safe`):

| Mode | Tools |
| :--- | :--- |
| `read` | 17 read-only tools: `list_repos`, `repo_info`, `diff`, `search_code`, `file_info`, `doctor`, `dependencies`, `conflicts`, previews (PR, changelog, rebase plan, version bump) |
| `safe` | adds 14 local, undoable actions: `fetch`, `pull`, `create_branch` (scoped Melos fan-out), `checkout`, `stage`, `stash`, `resolve_conflict`, `run_checks`, ... |
| `full` | adds 21 actions that commit, push, tag, merge, delete or rewrite history: `commit`, `push`, `tag`, `create_pr`, `rewrite_history`, `release_all_run`, ... |

- `create_branch`, `align_dependency` and `release_all_run` are refused until a dry run or preview with the same arguments has run.
- Every `repo` argument takes a repo name (`gyo_business`), a workspace-relative path, or an absolute path.
- Remote operations use `GITHUB_TOKEN` (or `GH_TOKEN`) from the server's environment; tools never take a token as input.
- Prompts: `start_branch`, `status_report`, `sync_all`, `release_prep`. Resources: the agent guide, the Git workflow, the app list.

---

## 📁 Repository Discovery Strategy

DevGit scans the target `WORKSPACE_ROOT` using the following hierarchy:
1. **Custom Configuration (`.devgit.json`):** If present in the target workspace, uses custom `include`, `groups`, and `exclude` paths.
2. **Single Repository:** Checks if `WORKSPACE_ROOT/.git` exists.
3. **Multi-Repo Folders:** Scans for nested Git repos in standard monorepo folders:
   - `apps/`
   - `packages/`
   - `tools/` / `tool/`
   - `services/`
   - `libs/`
4. **Fallback Scan:** Recursively traverses the workspace directory while ignoring build caches, dependencies, and temporary folders (`node_modules`, `.dart_tool`, `Pods`, `build`, etc.).

---

## ⚙️ Configuration & Customization

### Custom Workspace Layout (`.devgit.json`)

To customize which directories are scanned in your monorepo, place a `.devgit.json` file in your workspace root:

```json
{
  "name": "My Monorepo",
  "groups": {
    "Apps": ["apps/*"],
    "Shared": ["packages/*"],
    "Services": ["services/*"]
  },
  "include": ["apps", "packages", "libs"],
  "exclude": ["dist", "experimental"]
}
```

### Local AI Commit Generator (Ollama)

DevGit connects to a local Ollama instance for AI commit messages. You can customize the model and endpoint via environment variables:

```bash
export OLLAMA_URL="http://localhost:11434"
export OLLAMA_MODEL="llama3"      # or "deepseek-r1:latest", "mistral", etc.
./start.sh
```

### App Metadata Configuration

You can customize app display names, icons, and colors by adding a configuration file at `workspace_assets/apps_config.json`:

```json
[
  {
    "id": "my_app",
    "name": "My App",
    "color": "#3b82f6",
    "icon": "package",
    "version": "1.0.0"
  }
]
```

### UI Design System Integration

DevGit is styled with the [`developer-dashboard-ui`](https://github.com/sunilbvb/developer-dashboard-ui) design system. It is delivered via CDN for instant global updates with an offline fallback. To manually sync or update the local fallback stylesheet:

```bash
./scripts/sync-ui.sh
```

---

## 🌿 Git Workflows & Contributing

DevGit is an open-source project welcoming community contributions!

- 🤖 **[AI Agent Guide (docs/AI_AGENT_GUIDE.md)](docs/AI_AGENT_GUIDE.md)**: Guidelines and REST endpoint reference for AI coding agents operating DevGit across multi-repo workspaces.
- 📖 **[Standard Git Workflow Practices](docs/GIT_WORKFLOW.md)**: Detailed guide on supported branching models (Trunk-Based and classical Gitflow), Conventional Commits specification, release tagging, and multi-repo synchronization.
- 🤝 **[Contributing Guidelines (CONTRIBUTING.md)](CONTRIBUTING.md)**: Setup guide, architectural principles (strict zero-dependency standard), branch naming conventions, coding standards, and PR lifecycle.
- 📜 **[Code of Conduct](.github/CODE_OF_CONDUCT.md)**: Contributor standards and community pledge.
- 🐛 **[Issue Templates](.github/ISSUE_TEMPLATE/)**: Standardized forms for bug reports and feature requests.
- 📋 **[Pull Request Template](.github/pull_request_template.md)**: Structured checklist for review and verification.

---

## 📄 License

This project is licensed under the [MIT License](LICENSE).
