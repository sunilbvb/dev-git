import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from devgit.core.git import get_workspace_root, set_workspace_root
from devgit.modules.bisect import (
    _parse_bisect_output,
    handle_git_bisect_auto,
    handle_git_bisect_start,
    handle_git_bisect_step,
    serve_git_bisect_status,
)


def git(path, *args):
    return subprocess.run(["git", "-C", str(path), *args], check=True, capture_output=True, text=True)


class TestBisectWizard(unittest.TestCase):
    def setUp(self):
        self.addCleanup(set_workspace_root, get_workspace_root())
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name).resolve()
        ws = root / "ws"
        self.repo = ws / "app"
        self.repo.mkdir(parents=True)
        (self.repo / "tests").mkdir()
        git(self.repo, "init", "-b", "main")
        git(self.repo, "config", "user.name", "Tester")
        git(self.repo, "config", "user.email", "test@example.com")

        (self.repo / "pyproject.toml").write_text("[project]\nname='x'\n", encoding="utf-8")
        (self.repo / "status.txt").write_text("good\n", encoding="utf-8")
        (self.repo / "tests" / "__init__.py").write_text("", encoding="utf-8")
        (self.repo / "tests" / "test_val.py").write_text(
            "import unittest\nfrom pathlib import Path\nclass T(unittest.TestCase):\n    def test_ok(self):\n        txt = (Path(__file__).resolve().parent.parent / 'status.txt').read_text(encoding='utf-8').strip()\n        self.assertEqual(txt, 'good')\n",
            encoding="utf-8",
        )
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-m", "c1: good")
        self.c1 = git(self.repo, "rev-parse", "HEAD").stdout.strip()

        (self.repo / "notes.txt").write_text("c2\n", encoding="utf-8")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-m", "c2: still good")

        (self.repo / "status.txt").write_text("bad\n", encoding="utf-8")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-m", "c3: breaks test")
        self.c3 = git(self.repo, "rev-parse", "HEAD").stdout.strip()

        (self.repo / "notes.txt").write_text("c4\n", encoding="utf-8")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-m", "c4: later")

        set_workspace_root(ws)

    def test_interactive_bisect_finds_culprit_and_resets(self):
        st = serve_git_bisect_status(f"/api/git/bisect/status?repoPath={self.repo}")
        self.assertTrue(st["success"], st)
        self.assertFalse(st["inProgress"])
        self.assertTrue(st["availableChecks"])

        res = handle_git_bisect_start({"repoPath": str(self.repo), "goodRef": self.c1, "badRef": "HEAD"})
        self.assertTrue(res["success"], res)
        self.assertTrue(res["inProgress"])

        for _ in range(5):
            if res.get("culprit"):
                break
            cur = res["currentHead"]["hash"]
            verdict = "good" if "good" in (self.repo / "status.txt").read_text(encoding="utf-8") else "bad"
            res = handle_git_bisect_step({"repoPath": str(self.repo), "verdict": verdict})
            self.assertTrue(res["success"], res)

        self.assertIsNotNone(res.get("culprit"), res)
        self.assertTrue(self.c3.startswith(res["culprit"]["hash"]))

        rst = handle_git_bisect_step({"repoPath": str(self.repo), "verdict": "reset"})
        self.assertTrue(rst["success"], rst)
        self.assertFalse(rst["inProgress"])

    def test_auto_bisect_with_allowlisted_check(self):
        st = serve_git_bisect_status(f"/api/git/bisect/status?repoPath={self.repo}")
        label = st["availableChecks"][0]["label"]
        res = handle_git_bisect_auto({
            "repoPath": str(self.repo),
            "goodRef": self.c1,
            "badRef": "HEAD",
            "checkLabel": label,
        })
        self.assertTrue(res["success"], res)
        self.assertIsNotNone(res.get("culprit"), res)
        self.assertTrue(self.c3.startswith(res["culprit"]["hash"]))
        self.assertFalse(serve_git_bisect_status(f"/api/git/bisect/status?repoPath={self.repo}")["inProgress"])

    def test_validation_rejects_bad_check_and_dirty_tree(self):
        bad_chk = handle_git_bisect_auto({
            "repoPath": str(self.repo),
            "goodRef": self.c1,
            "badRef": "HEAD",
            "checkLabel": "rm -rf /",
        })
        self.assertFalse(bad_chk["success"])

        (self.repo / "dirty.txt").write_text("dirty\n", encoding="utf-8")
        dirty = handle_git_bisect_start({"repoPath": str(self.repo), "goodRef": self.c1})
        self.assertFalse(dirty["success"])

    def test_parses_quoted_and_unquoted_first_bad_commit(self):
        quoted = _parse_bisect_output(self.repo, f"{self.c3} is the first 'bad' commit\n", "")
        unquoted = _parse_bisect_output(self.repo, f"{self.c3} is the first bad commit\n", "")
        self.assertEqual(quoted["culprit"]["hash"], self.c3)
        self.assertEqual(unquoted["culprit"]["hash"], self.c3)


if __name__ == "__main__":
    unittest.main()
