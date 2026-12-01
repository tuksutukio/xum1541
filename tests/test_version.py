"""program_version(): VERSION, the minutes since 1970 at the last commit that changed the
program files, that commit's id, and +changes when they differ from it (ivt's scheme)."""
import os
import shutil
import subprocess
import tempfile
import unittest

from _common import d


@unittest.skipUnless(shutil.which("git"), "git not installed")
class Version(unittest.TestCase):
    def setUp(self):
        self.repo = tempfile.mkdtemp(prefix="dmver-")
        self.git("init", "-q")
        self.git("config", "user.email", "test@example.invalid")
        self.git("config", "user.name", "test")

    def tearDown(self):
        shutil.rmtree(self.repo, ignore_errors=True)

    def git(self, *args, when=None):
        env = dict(os.environ)
        if when:
            env["GIT_COMMITTER_DATE"] = env["GIT_AUTHOR_DATE"] = f"{when} +0000"
        return subprocess.run(["git", "-C", self.repo, *args], check=True, env=env,
                              capture_output=True, text=True).stdout.strip()

    def commit(self, path, text, when):
        full = os.path.join(self.repo, path)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "w") as f:
            f.write(text)
        self.git("add", path)
        self.git("commit", "-q", "-m", path, when=when)
        return self.git("rev-parse", "--short", "HEAD")

    def test_program_commits_count_docs_dont(self):
        first = self.commit("diskmasher.py", "a", "1700000000")
        v = d.program_version(self.repo)
        self.assertEqual(v["version"], f"{d.VERSION}.{1700000000 // 60}")
        self.assertEqual(v["text"], f"{d.VERSION}.{1700000000 // 60} ({first})")
        self.assertFalse(v["changes"])
        self.commit("README.md", "docs", "1700009000")              # docs: no new version
        self.assertEqual(d.program_version(self.repo)["commit"], first)
        later = self.commit("drive/erase.s", "code", "1700012000")  # drive code: new version
        self.assertEqual(d.program_version(self.repo)["text"], f"{d.VERSION}.{1700012000 // 60} ({later})")

    def test_uncommitted_changes(self):
        c = self.commit("diskmasher.py", "a", "1700000000")
        with open(os.path.join(self.repo, "diskmasher.py"), "w") as f:
            f.write("b")
        self.assertEqual(d.program_version(self.repo)["text"], f"{d.VERSION}.{1700000000 // 60} ({c}+changes)")

    def test_no_git_checkout(self):
        self.assertEqual(d.program_version(tempfile.gettempdir())["text"], "unknown")


if __name__ == "__main__":
    unittest.main()
