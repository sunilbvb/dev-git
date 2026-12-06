import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from urllib.parse import quote

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from devgit.core.git import set_workspace_root, get_workspace_root
from devgit.modules.code_search import serve_git_search


def git(path, *args):
    return subprocess.run(["git", "-C", str(path), *args], check=True, capture_output=True)


def make_repo(path: Path, files: dict):
    path.mkdir(parents=True)
    git(path, "init", "-b", "main")
    git(path, "config", "user.email", "test@example.com")
    git(path, "config", "user.name", "Tester")
    for name, content in files.items():
        f = path / name
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(content)
    git(path, "add", ".")
    git(path, "commit", "-m", "init")


def search(**params):
    qs = "&".join(f"{k}={quote(str(v))}" for k, v in params.items())
    return serve_git_search(f"/api/git/search?{qs}")


class TestCodeSearch(unittest.TestCase):
    def setUp(self):
        self.addCleanup(set_workspace_root, get_workspace_root())
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name).resolve()
        self.repo_a = root / "alpha"
        self.repo_b = root / "beta"
        make_repo(self.repo_a, {
            "lib/main.dart": "void main() {\n  print('Hello DevGit');\n}\n",
            "README.md": "hello world\n",
        })
        make_repo(self.repo_b, {
            "src/app.py": "def run():\n    return 'Hello DevGit'\n",
            "notes.txt": "--version flag\n",
        })
        set_workspace_root(root)

    def test_matches_grouped_by_repo(self):
        res = search(q="Hello DevGit")
        self.assertTrue(res["success"], res)
        self.assertEqual(res["totalMatches"], 2)
        by_repo = {r["repoName"]: r for r in res["results"]}
        self.assertEqual(set(by_repo), {"alpha", "beta"})
        m = by_repo["alpha"]["matches"][0]
        self.assertEqual(m["file"], "lib/main.dart")
        self.assertEqual(m["line"], 2)
        self.assertIn("Hello DevGit", m["text"])

    def test_ignore_case_and_regex(self):
        self.assertEqual(search(q="hello devgit")["totalMatches"], 0)
        self.assertEqual(search(q="hello devgit", ignoreCase="true")["totalMatches"], 2)
        res = search(q="def +run", regex="true")
        self.assertEqual(res["totalMatches"], 1)
        self.assertEqual(res["results"][0]["repoName"], "beta")
        # Without regex the pattern is literal
        self.assertEqual(search(q="def +run")["totalMatches"], 0)

    def test_path_glob_and_repo_scope(self):
        res = search(q="Hello", pathGlob="*.dart")
        self.assertEqual(res["totalMatches"], 1)
        self.assertEqual(res["results"][0]["matches"][0]["file"], "lib/main.dart")

        res = search(q="Hello", repoPath=str(self.repo_b))
        self.assertEqual(res["searchedRepos"], 1)
        self.assertEqual([r["repoName"] for r in res["results"]], ["beta"])

    def test_option_like_query_is_a_pattern(self):
        res = search(q="--version")
        self.assertTrue(res["success"], res)
        self.assertEqual(res["totalMatches"], 1)
        self.assertEqual(res["results"][0]["matches"][0]["file"], "notes.txt")

    def test_no_matches_and_limits(self):
        res = search(q="definitely-not-present")
        self.assertTrue(res["success"], res)
        self.assertEqual(res["results"], [])

        res = search(q="Hello", maxPerRepo=1, ignoreCase="true")
        alpha = next(r for r in res["results"] if r["repoName"] == "alpha")
        self.assertEqual(len(alpha["matches"]), 1)
        self.assertTrue(alpha["truncated"])

    def test_validation(self):
        self.assertFalse(search(q="a")["success"])
        self.assertFalse(search(q="x" * 201)["success"])
        self.assertFalse(search(q="Hello", repoPath="/tmp/not-a-repo")["success"])
        self.assertFalse(search(q="Hello", pathGlob="--output=x")["success"])


if __name__ == "__main__":
    unittest.main()
