import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from devgit.core.git import set_workspace_root, get_workspace_root
from devgit.modules.submodules import (
    serve_git_submodules,
    handle_git_submodules_update,
    handle_git_submodules_sync,
)

# Local file:// submodules need protocol.file.allow=always; set it only for the test process.
_ALLOW_FILE_ENV = {
    "GIT_CONFIG_COUNT": "1",
    "GIT_CONFIG_KEY_0": "protocol.file.allow",
    "GIT_CONFIG_VALUE_0": "always",
}


def git(path, *args):
    return subprocess.run(["git", "-C", str(path), *args], check=True, capture_output=True)


def init_repo(path: Path):
    path.mkdir(parents=True)
    git(path, "init", "-b", "main")
    git(path, "config", "user.email", "test@example.com")
    git(path, "config", "user.name", "Tester")


class TestSubmodules(unittest.TestCase):
    def setUp(self):
        self.addCleanup(set_workspace_root, get_workspace_root())
        saved = {k: os.environ.get(k) for k in _ALLOW_FILE_ENV}

        def restore_env():
            for k, v in saved.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
        self.addCleanup(restore_env)
        os.environ.update(_ALLOW_FILE_ENV)

        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name).resolve()

        # Submodule source lives outside the workspace
        self.lib = root / "sources" / "shared_lib"
        init_repo(self.lib)
        (self.lib / "lib.txt").write_text("v1")
        git(self.lib, "add", ".")
        git(self.lib, "commit", "-m", "lib v1")

        self.workspace = root / "workspace"
        self.parent = self.workspace / "parent_app"
        init_repo(self.parent)
        (self.parent / "app.txt").write_text("app")
        git(self.parent, "add", ".")
        git(self.parent, "commit", "-m", "init")
        git(self.parent, "submodule", "add", str(self.lib), "packages/shared_lib")
        git(self.parent, "commit", "-m", "add submodule")

        # A fresh clone has the submodule registered but not initialized
        self.clone = self.workspace / "clone_app"
        subprocess.run(["git", "clone", "-q", str(self.parent), str(self.clone)], check=True, capture_output=True)

        set_workspace_root(self.workspace)

    def _list(self, repo):
        res = serve_git_submodules(f"/api/git/submodules?repoPath={repo}")
        self.assertTrue(res["success"], res)
        return res["submodules"]

    def test_lists_initialized_submodule(self):
        subs = self._list(self.parent)
        self.assertEqual(len(subs), 1)
        s = subs[0]
        self.assertEqual(s["path"], "packages/shared_lib")
        self.assertEqual(s["name"], "packages/shared_lib")
        self.assertEqual(s["url"], str(self.lib))
        self.assertEqual(s["state"], "ok")
        self.assertEqual(len(s["sha"]), 40)

    def test_repo_without_submodules(self):
        plain = self.workspace / "plain"
        init_repo(plain)
        (plain / "a.txt").write_text("a")
        git(plain, "add", ".")
        git(plain, "commit", "-m", "init")
        self.assertEqual(self._list(plain), [])

    def test_update_initializes_clone(self):
        self.assertEqual(self._list(self.clone)[0]["state"], "uninitialized")

        res = handle_git_submodules_update({"repoPath": str(self.clone)})
        self.assertTrue(res["success"], res)
        self.assertEqual(res["submodules"][0]["state"], "ok")
        self.assertEqual((self.clone / "packages" / "shared_lib" / "lib.txt").read_text(), "v1")

    def test_update_remote_detects_new_commit(self):
        handle_git_submodules_update({"repoPath": str(self.clone)})
        (self.lib / "lib.txt").write_text("v2")
        git(self.lib, "commit", "-am", "lib v2")

        res = handle_git_submodules_update({
            "repoPath": str(self.clone),
            "remote": True,
            "path": "packages/shared_lib",
        })
        self.assertTrue(res["success"], res)
        self.assertEqual((self.clone / "packages" / "shared_lib" / "lib.txt").read_text(), "v2")
        # Checked-out commit now differs from the one recorded in the parent
        self.assertEqual(res["submodules"][0]["state"], "modified")

    def test_update_rejects_unknown_path(self):
        res = handle_git_submodules_update({"repoPath": str(self.clone), "path": "--recursive"})
        self.assertFalse(res["success"])
        self.assertIn("Unknown submodule path", res["error"])

    def test_sync(self):
        handle_git_submodules_update({"repoPath": str(self.clone)})
        res = handle_git_submodules_sync({"repoPath": str(self.clone)})
        self.assertTrue(res["success"], res)

    def test_unknown_repo(self):
        self.assertFalse(serve_git_submodules("/api/git/submodules?repoPath=/tmp/nope")["success"])
        self.assertFalse(handle_git_submodules_update({"repoPath": ""})["success"])
        self.assertFalse(handle_git_submodules_sync({"repoPath": "/tmp/nope"})["success"])


if __name__ == "__main__":
    unittest.main()
