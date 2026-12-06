# DevGit — AI Agent Guide

How an AI agent uses DevGit to do **Git handling only** (branches, sync, status, tags) across a multi-repo workspace such as TYRIOS. Read this before calling any DevGit endpoint.

> Verified against the source in `devgit/` (server.py, router.py, modules/*). Items marked **(unverified)** were not exercised end-to-end.

---

## 1. Scope and ground rules

- DevGit is for **Git handling**. Do **not** read, analyse, or change application code unless the user asks separately.
- **Never commit, push, tag, merge, delete branches, or force anything without explicit user approval.** Branch creation, checkout, fetch and pull are the default safe set once the user has approved the task.
- On any error: **stop, report the exact error to the user, and wait.** Do not improvise a workaround that changes more than the user approved.
- Never print or store the session token in replies, logs, or files.
- Keep replies short. Report per-repo results as a compact table.

---

## 2. Connecting

**Prefer the MCP server.** If the `devgit` MCP tools are available (`list_repos`, `create_branch`, ...), use them instead of HTTP: same handlers, same rules, no server or token needed. See the README's "MCP Server" section. The rest of this section and §3 describe direct HTTP use.

- Server: `http://localhost:8086` (default; `./start.sh --port N` changes it). Only `localhost` Host/Origin headers are accepted.
- Auth: every `/api/*` call needs the session token, as header `X-DevGit-Token: <token>` (or `?token=` query).
- The token is random per server start and is printed in the terminal (`Session Token:` / dashboard URL `?token=...`). **An agent cannot discover it.** Ask the user for it, or have the user start the server with a fixed token:
  ```bash
  DEVGIT_TOKEN=<chosen-token> ./start.sh
  ```
- Verify the connection and active workspace first:
  ```bash
  curl -s -H "X-DevGit-Token: $T" localhost:8086/api/workspace
  ```
  Expect `{"success": true, "workspace": "<path>", "name": "<name>"}`. If the workspace is wrong, stop and tell the user (switching is `POST /api/workspace/switch` with `{"workspace": "<abs path>"}`, only on user request).

All responses are JSON with `success: true|false` and, on failure, `error`.

---

## 3. API reference (Git subset)

Every repo operation takes `repoPath`, an **absolute path of a repo discovered in the active workspace**. Unknown paths return `Unknown repoPath`. Branch names are validated (no spaces, `;&|` backtick `$`, leading `-`, `..`).

### Read (GET)

| Endpoint | Query | Returns |
| :--- | :--- | :--- |
| `/api/git/repos` | — | All discovered repos: `name`, `branch`, `path`, dirty/ahead/behind info |
| `/api/git/branches` | `repoPath`, `quick=true` (optional) | Current branch, local/remote branches |
| `/api/git/status` | `repoPath` | Working tree status |
| `/api/git/commits` | `repoPath` | Recent commits |
| `/api/git/diff`, `/api/git/changes` | `repoPath` | Diffs / changed files |
| `/api/git/stashes` | `repoPath` | Stash list |
| `/api/git/conflicts` | `repoPath` | Conflicted files |
| `/api/git/conflicts/file` | `repoPath`, `file` | Conflict markers and hunks (ours vs theirs) |
| `/api/git/files` | `repoPath` | Categorized file status (staged, unstaged, untracked) |
| `/api/git/graph` | `repoPath`, `limit` | Topological commit DAG graph and branch references |
| `/api/git/doctor` | `repoPath` | Health audit (stale branches, unpushed tags, large files) |
| `/api/git/tags` (POST) | `repoPath` | Tag list (note: POST) |
| `/api/git/pr/preview` | `repoPath`, `head`, `base` | Suggested PR title/body from `base..head` commits, origin owner/repo, push state |
| `/api/git/reflog` | `repoPath`, `ref`, `limit` | Reflog entries plus recently deleted branches with their last hash |
| `/api/git/rebase/plan` | `repoPath`, `base` | Branch commits since the merge-base, oldest first; `pushed` flag |
| `/api/git/tracked-files` | `repoPath`, `query` | Tracked files (`git ls-files`, filtered) |
| `/api/git/file-history` | `repoPath`, `file`, `limit` | Commits touching a file (follows renames) |
| `/api/git/blame` | `repoPath`, `file`, `rev` | Line-by-line blame |
| `/api/git/search` | `q`, `repoPath` (optional), `regex`, `ignoreCase`, `pathGlob` | `git grep` across repos, grouped by repo |
| `/api/git/submodules` | `repoPath` | Submodule list with state (`ok`, `uninitialized`, `modified`, `conflict`) |
| `/api/git/autofetch/status` | — | Auto-fetch settings, last run, per-repo ahead/behind and `newlyBehind` |
| `/api/git/policy` | — | Branch policy config and current violations |
| `/api/git/deps` | `package`, `onlyMismatched` | `pubspec.yaml` dependency constraints across repos and Melos packages |

### Write (POST, JSON body)

| Endpoint | Body | Behaviour |
| :--- | :--- | :--- |
| `/api/git/fetch` | `scope` (`all`\|`one`), `repoPath` (if `one`) | `git fetch` |
| `/api/git/pull` | `repoPath` | Pull current branch |
| `/api/git/stage` | `repoPath`, `action`, `files` | Stage, unstage, or discard file changes |
| `/api/git/branch/create` | `repoPath`, `branchName`, `checkout` (default `true`) | `git checkout -b <name>` — **from the current HEAD, not from a chosen base** (see §5) |
| `/api/git/hotfix/create` | `repoPath`, `name`, `baseBranch` | Create hotfix branch off `main` |
| `/api/git/hotfix/finish` | `repoPath`, `branchName`, `tagVersion`, `push` | Merge to `main`, tag, merge to `develop`, delete hotfix |
| `/api/git/branch/action` | `repoPath`, `branch`, `action`, extras | Actions below. **Refuses if the working tree is dirty.** |
| `/api/git/branch/delete` | `repoPath`, `branchName`, `force` | Delete branch. **Needs user approval.** |
| `/api/git/branch/finish` | `repoPath`, `branchName`, `baseBranch`, `deleteBranch` | Merge into base and push. **Needs user approval.** |
| `/api/git/conflict/resolve` | `repoPath`, `file`, `strategy`, `content` | Resolve conflict with ours, theirs, or custom content |
| `/api/git/conflict/abort` | `repoPath` | Abort the active merge, rebase, cherry-pick or revert |
| `/api/git/conflict/continue` | `repoPath` | Continue it once every conflict is resolved and staged |
| `/api/git/doctor/fix` | `repoPath`, `action`, `item` | Run automated fixes (delete stale branch, prune remote) |
| `/api/git/commit` | `repoPath`, `message`, `stageAll` | **Needs user approval.** |
| `/api/git/push` | `repoPath`, `force` | **Needs user approval.** |
| `/api/git/stash/create` | `repoPath`, `message`, `includeUntracked` | Stash |
| `/api/git/stash/apply\|pop\|drop` | `repoPath`, `stashRef` | Stash ops |
| `/api/git/tag/create` | `repoPath`, `tagName`, `message`, `pushToRemote` | **Needs user approval.** |
| `/api/git/pr/create` | `repoPath`, `head`, `base`, `title`, `body`, `draft`, `push`, `githubToken` | Push branch and open a GitHub PR (github.com remotes only). **Needs user approval.** |
| `/api/git/changelog/preview` | `repoPath`, `fromRef`, `toRef`, `version` | Grouped conventional-commit Markdown |
| `/api/git/changelog/write` | same + `file` | Prepend section to `CHANGELOG.md` (no commit) |
| `/api/git/reflog/restore` | `repoPath`, `hash`, `mode` (`branch`\|`reset`), `name` | New branch at hash, or `reset --keep` after saving a `devgit-backup/...` branch. **Needs user approval for `reset`.** |
| `/api/git/cherry-pick` | `repoPath`, `hashes`, `targetBranch` | Cherry-pick with `-x`; stops on conflict (`conflict: true`) |
| `/api/git/revert` | `repoPath`, `hash` | Revert (`-m 1` for merges); stops on conflict |
| `/api/git/rebase/apply` | `repoPath`, `base`, `steps` | Non-interactive rebase plan (pick/fixup/squash/reword/drop, reorder). Saves a backup branch. **Needs user approval.** |
| `/api/git/rebase/squash` | `repoPath`, `base`, `message` | Squash the whole branch into one commit. Saves a backup branch. **Needs user approval.** |
| `/api/git/submodules/update` | `repoPath`, `init`, `recursive`, `remote`, `path` | `git submodule update` |
| `/api/git/submodules/sync` | `repoPath`, `recursive` | `git submodule sync` |
| `/api/git/autofetch/config` | `enabled`, `intervalMinutes`, `githubToken` | Turn background fetch on/off (token kept in memory only) |
| `/api/git/autofetch/run` | `githubToken` | Fetch all repos now (background) |
| `/api/git/policy/save` | `mode` (`off`\|`warn`\|`block`), `branchPattern`, `protectedBranches`, `blockDirectCommits` | Save branch policy (`~/.devgit/policy.json`) |
| `/api/git/policy/check` | `name`, `branchPattern` (optional) | Test a branch name against the policy |
| `/api/git/deps/align` | `package`, `constraint`, `targets`, `dryRun` | Rewrite that constraint in each `pubspec.yaml` (no commit, no `pub get`) |
| `/api/git/checks/detect` | `repoPaths` | Analyze/test/lint commands DevGit would run per repo |
| `/api/git/checks/run` | `repoPaths`, `kinds`, `stopOnFailure` | Run them as a job; poll `/api/job?id=` |

`/api/git/branch/action` `action` values: `pull`, `push`, `fetch`, `checkout`, `rename` (`newBranch`, `remote`), `merge`, `merge-current-into-this`, `merge-this-into-current`, `rebase`.

- `pull`: checks out `branch`, then pulls it.
- `checkout`: if `branch` does not exist it returns `{"success": true, "prompt": true, ...}` (nothing changed) unless `createMissingMap` is sent. Treat `prompt: true` as "branch missing" — do not assume it was created.
- `push`, `merge*`, `rename` with `remote: true`, `rebase` change history or the remote. **Ask first.**

`githubToken` (optional body field) is a GitHub token for remote operations. Do not invent or request one unless the user supplies it.

---

## 4. Branch conventions

From [GIT_WORKFLOW.md](GIT_WORKFLOW.md) and the TYRIOS repos:

| Prefix | Use | Base |
| :--- | :--- | :--- |
| `hotfix/` | Urgent production fix | `main` |
| `bugfix/` | Non-urgent fix | `develop` |
| `feature(s)/` | New feature | `develop` |
| `release(s)/` | Release stabilisation | `develop` |

Naming seen in TYRIOS: `<prefix>/v<version>/<ticket-name>`, e.g. `bugfix/v1.1.3/tablet-login-keyboard-issue`, `releases/v1.0.5/coach-mark-integrations`, `hotfix/v1.0.8/<ticket-name>`.

Always ask the user for the **prefix, version and ticket name** if any is missing. Never guess a version.

---

## 5. Multi-repo (Melos) behaviour

TYRIOS is a Melos workspace. The app (`apps/gyo_business`) and each package (`packages/*`) are **separate Git repos**. A change to an app usually needs the same branch in its dependent packages.

How the tool does it (from `frontend/gitflow_panel.js` and the TYRIOS `Makefile`/`pubspec.yaml`):

```bash
make git-gyo-business CMD="checkout -b <branch> <base>"
# -> melos run git:gyo_business -- <CMD>
# -> melos exec --scope=gyo_business --include-dependencies -- bash tool/scripts/smart_git.sh
```

- App scope target: `apps/<app_name>` -> `make git-<app-name-kebab>`; workspace-wide: `make git-all`.
- Dependency list for an app: `melos list --scope=<app> --include-dependencies` (read-only). Melos package names do not always equal repo folder names (e.g. `login_logic` lives inside the `social_logins` repo) — map packages to repos by path before acting.
- **Naming rule (matches the Start Branch UI):** the **app** repo gets `<prefix>/<version>/<ticket>`; every **package** repo gets `<prefix>/<app-kebab>/<version>/<ticket>`. Example: app `hotfix/v1.0.8/x`, packages `hotfix/gyo-business/v1.0.8/x`.

### DevGit does the fan-out itself

DevGit must not depend on scripts in the workspace (the TYRIOS `smart_git.sh` is gone and is not DevGit's concern). Use the built-in endpoint:

`POST /api/git/branch/create-scoped` (or `/api/git/branch/create` with `"useMelos": true`) with `{"repoPath": "<app repo>", "branchName": "<app branch name>", "baseBranch": "main", "dryRun": true|false, "skipExisting": false}`

- Resolves the app's dependent packages with `melos list --scope=<app> --include-dependencies --json`, maps them to their own repos. `branchName` is the **app** name; package repos get the app name nested in (see naming rule).
- Packages with no repo of their own (they live in the workspace root repo) are **skipped** and listed in `skippedPackages`. The workspace root repo is never branched.
- Pre-checks every repo first (clean tree, base exists). If any fails, **nothing is changed**.
- If the branch already exists somewhere it returns `alreadyExists`, `existingRepos`, `missingRepos` and changes nothing; re-send with `skipExisting: true` to create it only in the missing repos (ask the user first).
- Then per repo: checkout base, `pull --ff-only`, `checkout -b <branch>`. Stops at the first failure and says which repos already changed.
- `"carryChanges": true` (UI: *Carry uncommitted changes to the new branch*) lets dirty repos pass the pre-check: they are listed in `carriedRepos`, stashed (`-u`, labelled `devgit-carry <branch> <time>`) before any branch is created, and popped by that label onto the new branch. If the run stops partway, every stash is restored on the repo's current branch. A pop that conflicts keeps the stash and lists the repo in `conflictRepos` (`success: false`, `changed: true`). Other stashes are never touched.
- **Always run `dryRun: true` first.** `/api/git/branch/create-scoped` only exists in the `devgit/` package (`python3 -m devgit`); the old `backend/` server would match `/api/git/branch/create` by prefix and create one unscoped branch from HEAD.

---

## 6. Runbook: start a hotfix (app + dependent packages)

Inputs needed from the user: app, version, ticket name, and which repos to include. Branch name: `hotfix/v<version>/<ticket-name>`.

1. `GET /api/workspace` -> correct workspace; `GET /api/git/repos` -> note each repo's branch.
2. `POST /api/git/branch/create-scoped` with `dryRun: true`. Show the repo table to the user. If any repo is dirty or the branch exists, stop and report.
3. After the user approves: same call with `dryRun: false`.
4. `GET /api/git/repos` -> confirm every listed repo is on the new branch.

**Report**: table of repo | previous branch | result | error. Do not commit or push. Pushing and PRs go to the user.

**After the hotfix is released (user-driven)**: merge back into `develop` so the fix is not lost.

---

## 7. Other runbooks (same pattern)

- **Feature / bugfix**: as §6 but base is `develop` (pull `develop`, then create `feature(s)/...` or `bugfix/...`).
- **Sync all**: `POST /api/git/fetch {"scope":"all"}`, then report ahead/behind from `/api/git/repos`. Pull only repos that are clean and behind.
- **Status report**: `GET /api/git/repos`, summarise dirty / ahead / behind / branch per repo.

---

## 8. Errors and what to do

| Error / signal | Meaning | Agent action |
| :--- | :--- | :--- |
| HTTP 401 `Unauthorized` | Missing/wrong token | Ask user for token. Do not retry in a loop. |
| HTTP 403 `Invalid Host or Origin` | Not calling localhost | Use `localhost:8086`. |
| `Unknown repoPath` | Path is not a discovered repo | Re-read `/api/git/repos`; use exact paths. |
| `Working tree has uncommitted changes` / `dirty: true` | Dirty repo | Skip repo, report. Never stash/discard unasked. |
| `Invalid branchName: ...` | Fails ref validation | Fix the name with the user. |
| `prompt: true` on checkout | Branch missing | Nothing was changed. Report. |
| `Failed to create branch ...` | Often: already exists | Report; do not delete or force. |
| `make: ... smart_git.sh: No such file` | Known issue §5 | Stop and report. |
| Push/merge/pull conflict or auth failure | Remote or merge problem | Stop and report the exact text. |

Default for anything not listed: **stop and tell the user.**

---

## 9. Improvements worth making to the tool

- Add a way for HTTP agents to get the token (e.g. `--print-token`, or a token file with `0600` permissions). MCP clients don't need one: `./mcp.sh` calls the handlers in-process.
- Add a base-branch option to `branch/create` so it can branch from `main` in one call.
- Consolidate `backend/` and `devgit/`: two diverged copies exist, and `start.sh` runs the older `backend/` one.
