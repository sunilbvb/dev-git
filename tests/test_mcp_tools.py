import asyncio
import http.server
import importlib.util
import json
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.request
from pathlib import Path
from unittest import mock

ROOT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT_DIR))

from devgit import mcp_tools, router
from devgit.core.git import set_workspace_root, get_workspace_root
from devgit.modules import conflicts as conflicts_module
from devgit.modules import scoped_branch

HAS_MCP = importlib.util.find_spec("mcp") is not None


def git(path, *args):
    return subprocess.run(["git", "-C", str(path), *args], check=True, capture_output=True, text=True).stdout.strip()


def make_repo(path: Path, origin_root: Path):
    path.mkdir(parents=True)
    bare = origin_root / f"{path.parent.name}-{path.name}.git"
    subprocess.run(["git", "init", "--bare", "-b", "main", str(bare)], check=True, capture_output=True)
    subprocess.run(["git", "init", "-b", "main", str(path)], check=True, capture_output=True)
    git(path, "config", "user.email", "t@t")
    git(path, "config", "user.name", "t")
    (path / "f.txt").write_text("1\n")
    git(path, "add", ".")
    git(path, "commit", "-m", "init")
    git(path, "remote", "add", "origin", str(bare))
    git(path, "push", "-u", "origin", "main")


class McpTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        (self.root / "origins").mkdir()
        self.app = self.root / "apps" / "app1"
        self.pkg = self.root / "packages" / "pkg1"
        for p in (self.app, self.pkg):
            make_repo(p, self.root / "origins")
        self.addCleanup(set_workspace_root, get_workspace_root())
        set_workspace_root(self.root)
        self.addCleanup(mcp_tools._DRY_RUNS.clear)


class TestRegistry(unittest.TestCase):
    def test_tiers_nest_and_names_are_unique(self):
        read, safe, full = (set(t.name for t in mcp_tools.tools_for_mode(m)) for m in mcp_tools.TIERS)
        self.assertTrue(read < safe < full)
        self.assertEqual(len(mcp_tools.TOOLS), len(full))

    def test_every_tool_is_documented(self):
        for t in mcp_tools.TOOLS:
            self.assertTrue((t.fn.__doc__ or "").strip(), t.name)

    def test_destructive_tools_only_in_full_mode(self):
        safe = {t.name for t in mcp_tools.tools_for_mode("safe")}
        for name in ("commit", "push", "discard_changes", "delete_branch", "tag", "create_pr",
                     "rewrite_history", "release_all_run", "align_dependency", "save_branch_policy"):
            self.assertNotIn(name, safe)
        self.assertTrue(all(t.read_only for t in mcp_tools.tools_for_mode("read")))

    def test_set_mode_rejects_unknown(self):
        with self.assertRaises(ValueError):
            mcp_tools.set_mode("admin")

    def test_router_uses_conflicts_resolver(self):
        # commits.py once shadowed it with a version that had no 'custom' strategy
        self.assertIs(router.handle_git_conflict_resolve, conflicts_module.handle_git_conflict_resolve)


class TestRepoResolution(McpTestCase):
    def test_name_relative_and_absolute(self):
        self.assertEqual(mcp_tools.resolve_repo("app1"), self.app)
        self.assertEqual(mcp_tools.resolve_repo("packages/pkg1"), self.pkg)
        self.assertEqual(mcp_tools.resolve_repo(str(self.pkg)), self.pkg)

    def test_unknown_repo(self):
        with self.assertRaisesRegex(mcp_tools.DevGitError, "Unknown repo"):
            mcp_tools.resolve_repo("nope")

    def test_ambiguous_name(self):
        make_repo(self.root / "packages" / "app1", self.root / "origins")
        with self.assertRaisesRegex(mcp_tools.DevGitError, "ambiguous"):
            mcp_tools.resolve_repo("app1")
        self.assertEqual(mcp_tools.resolve_repo("apps/app1"), self.app)

    def test_list_repos_compact_rows(self):
        rows = json.loads(mcp_tools.list_repos())["repos"]
        by_name = {r["repo"]: r for r in rows}
        self.assertEqual(by_name["app1"]["path"], "apps/app1")
        self.assertEqual(by_name["pkg1"]["branch"], "main")
        self.assertFalse(by_name["pkg1"]["dirty"])


class TestReadTools(McpTestCase):
    def test_diff_is_truncated(self):
        (self.app / "f.txt").write_text("x" * 5000 + "\n")
        res = json.loads(mcp_tools.diff("app1", max_chars=100))
        self.assertTrue(res["truncated"])
        self.assertEqual(len(res["diff"]), 100)

    def test_handler_failure_raises(self):
        with self.assertRaises(mcp_tools.DevGitError):
            mcp_tools.rebase_plan("app1", base="no-such-branch")

    def test_repo_info_sections(self):
        commits = json.loads(mcp_tools.repo_info("app1", "commits"))
        self.assertTrue(commits["success"])
        with self.assertRaisesRegex(mcp_tools.DevGitError, "Unknown section"):
            mcp_tools.repo_info("app1", "bogus")


class TestCreateBranch(McpTestCase):
    def setUp(self):
        super().setUp()
        patcher = mock.patch.object(
            scoped_branch, "resolve_scope_repos",
            return_value=(True, {"package": "app1", "repos": [self.app, self.pkg]}))
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_real_run_refused_without_dry_run(self):
        with self.assertRaisesRegex(mcp_tools.DevGitError, "Refused"):
            mcp_tools.create_branch("app1", "hotfix/v1.0.8/x", dry_run=False)
        self.assertEqual(git(self.app, "rev-parse", "--abbrev-ref", "HEAD"), "main")

    def test_dry_run_then_scoped_run(self):
        plan = json.loads(mcp_tools.create_branch("app1", "hotfix/v1.0.8/x"))
        self.assertFalse(plan["changed"])
        mcp_tools.create_branch("app1", "hotfix/v1.0.8/x", dry_run=False)
        self.assertEqual(git(self.app, "rev-parse", "--abbrev-ref", "HEAD"), "hotfix/v1.0.8/x")
        self.assertEqual(git(self.pkg, "rev-parse", "--abbrev-ref", "HEAD"), "hotfix/app1/v1.0.8/x")

    def test_dry_run_must_match_arguments(self):
        mcp_tools.create_branch("app1", "hotfix/v1.0.8/x")
        with self.assertRaisesRegex(mcp_tools.DevGitError, "Refused"):
            mcp_tools.create_branch("app1", "hotfix/v1.0.8/y", dry_run=False)

    def test_unscoped_branch(self):
        with self.assertRaisesRegex(mcp_tools.DevGitError, "base_branch needs scoped"):
            mcp_tools.create_branch("pkg1", "feat", base_branch="main", scoped=False)
        mcp_tools.create_branch("pkg1", "feat", scoped=False)
        mcp_tools.create_branch("pkg1", "feat", scoped=False, dry_run=False)
        self.assertEqual(git(self.pkg, "rev-parse", "--abbrev-ref", "HEAD"), "feat")


class TestJobsAndConflicts(McpTestCase):
    def test_fetch_waits_for_job(self):
        res = json.loads(mcp_tools.fetch("app1", wait_seconds=30))
        self.assertEqual(res["job"]["status"], "success")

    def test_resolve_conflict_custom_content(self):
        git(self.app, "checkout", "-b", "feature")
        (self.app / "f.txt").write_text("feature\n")
        git(self.app, "commit", "-am", "feature")
        git(self.app, "checkout", "main")
        (self.app / "f.txt").write_text("main\n")
        git(self.app, "commit", "-am", "main")
        subprocess.run(["git", "-C", str(self.app), "merge", "feature"], capture_output=True)

        listed = json.loads(mcp_tools.conflicts("app1"))
        self.assertIn("f.txt", listed["conflicts"])
        blocks = json.loads(mcp_tools.conflicts("app1", file="f.txt"))
        self.assertEqual(blocks["conflictCount"], 1)

        mcp_tools.resolve_conflict("app1", "f.txt", "custom", content="merged\n")
        self.assertEqual((self.app / "f.txt").read_text(), "merged\n")
        self.assertEqual(git(self.app, "diff", "--name-only", "--diff-filter=U"), "")


class TestConflictFileRoute(McpTestCase):
    def test_get_conflicts_file_reaches_file_handler(self):
        from devgit import server
        httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), server.GitHandler)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        url = f"http://127.0.0.1:{httpd.server_address[1]}/api/git/conflicts/file?repoPath={self.app}&file=f.txt"
        req = urllib.request.Request(url, headers={"X-DevGit-Token": router.get_session_token()})
        with urllib.request.urlopen(req, timeout=10) as resp:
            body = json.loads(resp.read())
        # The list handler answers with "conflicts"; the file handler with "hasConflictMarkers"
        self.assertIn("hasConflictMarkers", body)


class TestPromptsAndResources(unittest.TestCase):
    def test_start_branch_prompt(self):
        text = mcp_tools.start_branch("hotfix", "gyo_business", "v1.0.8", "login-fix")
        self.assertIn("hotfix/v1.0.8/login-fix", text)
        self.assertIn('base_branch="main"', text)
        self.assertIn('base_branch="develop"', mcp_tools.start_branch("feature", "gyo", "1.2.0", "x"))

    def test_resources_read(self):
        for r in mcp_tools.RESOURCES:
            self.assertTrue(r.fn(), r.uri)


@unittest.skipUnless(HAS_MCP, "mcp package not installed (needs Python 3.10+)")
class TestMcpServer(McpTestCase):
    def test_modes_register_matching_tools(self):
        from devgit import mcp_server
        for mode in mcp_tools.TIERS:
            tools = asyncio.run(mcp_server.build_server(mode).list_tools())
            self.assertEqual({t.name for t in tools}, {t.name for t in mcp_tools.tools_for_mode(mode)})

    def test_annotations_and_calls(self):
        from devgit import mcp_server
        server = mcp_server.build_server("full")
        tools = {t.name: t for t in asyncio.run(server.list_tools())}
        self.assertTrue(tools["list_repos"].annotations.readOnlyHint)
        self.assertTrue(tools["push"].annotations.destructiveHint)
        self.assertNotIn("githubToken", json.dumps(tools["create_pr"].inputSchema))

        content = asyncio.run(server.call_tool("list_repos", {}))
        self.assertIn("apps/app1", content[0].text)
        with self.assertRaises(Exception):
            asyncio.run(server.call_tool("repo_info", {"repo": "nope", "section": "status"}))


if __name__ == "__main__":
    unittest.main()
