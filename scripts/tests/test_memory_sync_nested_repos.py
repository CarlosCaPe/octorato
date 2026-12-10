#!/usr/bin/env python3
"""memory_sync push never commits a nested repo found inside the memory store.

A subagent worktree created inside the store used to be swept in by `add -A`
as a gitlink. While that worktree held a loose file, the store stayed dirty,
`add -A` staged nothing and the commit failed, so every later push died. Each
case builds a throwaway store with its own git, so no real memory is touched.
"""
from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import memory_sync  # noqa: E402


def sh(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], check=True,
                          capture_output=True, text=True).stdout.strip()


class NestedRepoStaging(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = Path(self.tmp.name)
        sh(self.repo, "init", "-q", "-b", "main")
        sh(self.repo, "config", "user.email", "t@local")
        sh(self.repo, "config", "user.name", "t")
        (self.repo / "MEMORY.md").write_text("- [a](a.md)\n")
        sh(self.repo, "add", "MEMORY.md")
        sh(self.repo, "commit", "-q", "-m", "init")

    def tearDown(self):
        self.tmp.cleanup()

    def _worktree_with_loose_file(self):
        wt = self.repo / ".claude" / "worktrees" / "agent-x"
        sh(self.repo, "worktree", "add", "-q", "-b", "wt-x", str(wt))
        (wt / "loose.html").write_text("x")
        return wt

    def test_nested_worktree_is_found(self):
        self._worktree_with_loose_file()
        self.assertEqual(memory_sync.nested_repos(self.repo), [".claude/worktrees/agent-x"])

    def test_nested_worktree_is_not_staged_but_memory_is(self):
        self._worktree_with_loose_file()
        (self.repo / "b.md").write_text("b")
        self.assertTrue(memory_sync.stage_store(self.repo))
        staged = sh(self.repo, "diff", "--cached", "--name-only").splitlines()
        self.assertEqual(staged, ["b.md"])
        self.assertNotIn("160000", sh(self.repo, "ls-files", "-s"))

    def test_only_nested_changes_stage_nothing(self):
        # The old failure: dirty store, nothing staged, commit would die.
        self._worktree_with_loose_file()
        self.assertTrue(sh(self.repo, "status", "--short"))
        self.assertFalse(memory_sync.stage_store(self.repo))

    def test_plain_change_without_nested_repos(self):
        (self.repo / "MEMORY.md").write_text("- [a](a.md)\n- [b](b.md)\n")
        self.assertEqual(memory_sync.nested_repos(self.repo), [])
        self.assertTrue(memory_sync.stage_store(self.repo))


    def test_ignored_nested_repo_does_not_break_staging(self):
        # An exclude naming an ignored path makes `git add` exit 1.
        self._worktree_with_loose_file()
        (self.repo / ".gitignore").write_text(".claude/worktrees/\n")
        self.assertTrue(memory_sync.stage_store(self.repo))
        staged = sh(self.repo, "diff", "--cached", "--name-only").splitlines()
        self.assertEqual(staged, [".gitignore"])

    @unittest.skipIf(sys.platform == "win32", "'*' is not a legal Windows filename")
    def test_glob_named_nested_repo_hides_no_sibling(self):
        nested = self.repo / "a*"
        nested.mkdir()
        sh(nested, "init", "-q")
        (self.repo / "abc").mkdir()
        (self.repo / "abc" / "note.md").write_text("n")
        self.assertTrue(memory_sync.stage_store(self.repo))
        staged = sh(self.repo, "diff", "--cached", "--name-only").splitlines()
        self.assertEqual(staged, ["abc/note.md"])

    def test_tracked_gitlink_is_untracked_files_kept(self):
        wt = self._worktree_with_loose_file()
        sh(self.repo, "add", "-A")  # the old behaviour records the gitlink
        sh(self.repo, "commit", "-q", "-m", "old sync")
        self.assertIn("160000", sh(self.repo, "ls-files", "-s"))
        self.assertTrue(memory_sync.stage_store(self.repo))
        sh(self.repo, "commit", "-q", "-m", "fix")
        self.assertNotIn("160000", sh(self.repo, "ls-files", "-s"))
        self.assertTrue((wt / "loose.html").exists())

if __name__ == "__main__":
    unittest.main()
