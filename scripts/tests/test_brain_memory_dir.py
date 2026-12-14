#!/usr/bin/env python3
"""brain_doctor._brain_memory_dir honours the memory_sync config.

The canonical brain memory store is whatever `brain_memory.path` in
company/config/memory.json names. When the doctor derived the dir from the home
path instead, it read a near-empty folder and reported every reflex-triage
decision as naming a memory that no longer exists. A config that is present but
wrong must say so: a quiet fallback turned corpus-coverage green on a typo.
"""
from __future__ import annotations

import json
import re
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import brain_doctor  # noqa: E402


def _home_slug_dir(d: Path) -> Path:
    slug = re.sub(r"[^A-Za-z0-9]", "-", str(Path.home()))
    return d / "projects" / slug / "memory"


class BrainMemoryDirTest(unittest.TestCase):
    def _with_config(self, d: Path, payload) -> None:
        cfg = d / "company" / "config"
        cfg.mkdir(parents=True)
        text = payload if isinstance(payload, str) else json.dumps(payload)
        (cfg / "memory.json").write_text(text, encoding="utf-8")

    def test_configured_relative_path_wins(self):
        with tempfile.TemporaryDirectory() as t:
            d = Path(t)
            self._with_config(d, {"brain_memory": {"path": "projects/store-x/memory", "remote": "r"}})
            with mock.patch.object(brain_doctor, "CLAUDE_DIR", d):
                self.assertEqual(brain_doctor._brain_memory_dir(),
                                 (d / "projects" / "store-x" / "memory").resolve())

    def test_configured_absolute_path_is_kept(self):
        with tempfile.TemporaryDirectory() as t:
            d = Path(t)
            target = d / "elsewhere" / "memory"
            self._with_config(d, {"brain_memory": {"path": str(target)}})
            with mock.patch.object(brain_doctor, "CLAUDE_DIR", d):
                self.assertEqual(brain_doctor._brain_memory_dir(), target.resolve())

    def test_no_config_falls_back_to_home_slug(self):
        with tempfile.TemporaryDirectory() as t:
            d = Path(t)
            with mock.patch.object(brain_doctor, "CLAUDE_DIR", d):
                self.assertEqual(brain_doctor._brain_memory_store(), (_home_slug_dir(d), ""))

    def test_unset_path_falls_back_quietly(self):
        for payload in ({}, {"brain_memory": None}, {"brain_memory": {}}, {"brain_memory": {"path": "  "}}):
            with tempfile.TemporaryDirectory() as t:
                d = Path(t)
                self._with_config(d, payload)
                with mock.patch.object(brain_doctor, "CLAUDE_DIR", d):
                    self.assertEqual(brain_doctor._brain_memory_store(), (_home_slug_dir(d), ""), payload)

    def test_unusable_config_is_reported(self):
        bom = chr(0xFEFF) + json.dumps({"brain_memory": {"path": "projects/s/memory"}})
        for payload in ("{not json", "", bom, [], {"brain_memory": "x"}, {"brain_memory": {"path": 7}}):
            with tempfile.TemporaryDirectory() as t:
                d = Path(t)
                self._with_config(d, payload)
                with mock.patch.object(brain_doctor, "CLAUDE_DIR", d):
                    store, problem = brain_doctor._brain_memory_store()
                    self.assertEqual(store, _home_slug_dir(d), payload)
                    self.assertIn("memory.json", problem, payload)
                    for r in self._memory_checks():
                        self.assertNotEqual(r.status, brain_doctor.PASS, (payload, r.key))
                        self.assertIn("memory.json", r.message, (payload, r.key))

    def _memory_checks(self):
        return [brain_doctor.check_reflex_triage(False),
                brain_doctor.check_incident_fixture_coverage(False),
                self._corpus()]

    def _corpus(self):
        return brain_doctor.check_corpus_coverage(False)

    def _brain(self, t: str, path: str) -> Path:
        """A temp brain with the real registry and CLAUDE.md, so only the
        memory corpus can turn corpus-coverage red."""
        d = Path(t) / "brain"
        (d / "registry").mkdir(parents=True)
        self._with_config(d, {"brain_memory": {"path": path}})
        return d

    @staticmethod
    def _store(mem: Path, *, indexed: bool) -> None:
        mem.mkdir(parents=True)
        (mem / "feedback_one.md").write_text("description: lesson one\n", encoding="utf-8")
        if indexed:
            (mem / "MEMORY.md").write_text("- [One](feedback_one.md)\n", encoding="utf-8")

    def test_missing_store_fails_corpus_coverage_and_names_the_path(self):
        """The false green: a typo in the path classed every directive as
        arm-scoped, and corpus-coverage passed on nothing."""
        with tempfile.TemporaryDirectory() as t:
            d = self._brain(t, "projects/typo/memory")
            self._store(_home_slug_dir(d), indexed=False)
            with mock.patch.object(brain_doctor, "CLAUDE_DIR", d):
                results = self._memory_checks()
            self.assertEqual(results[-1].status, brain_doctor.FAIL, results[-1].message)
            for r in results:
                self.assertNotEqual(r.status, brain_doctor.PASS, r.key)
                self.assertIn("typo", r.message, r.key)

    def test_corpus_coverage_measures_the_store_wherever_it_lives(self):
        """Plain, `..` and outside-the-brain paths all gate the same files."""
        with tempfile.TemporaryDirectory() as t:
            outside = Path(t) / "outside" / "memory"
            layouts = {
                "plain": ("projects/s/memory", None),
                "dotdot": ("projects/x/../s/memory", None),
                "absolute": (str(outside), outside),
            }
            for indexed in (False, True):
                for name, (path, where) in layouts.items():
                    with self.subTest(layout=name, indexed=indexed), tempfile.TemporaryDirectory() as t2:
                        d = self._brain(t2, path)
                        (d / "projects" / "x").mkdir(parents=True)
                        store = where or d / "projects" / "s" / "memory"
                        self._store(store, indexed=indexed)
                        try:
                            with mock.patch.object(brain_doctor, "CLAUDE_DIR", d):
                                r = self._corpus()
                        finally:
                            shutil.rmtree(store)
                        self.assertIn(f"memory directives (brain) {int(indexed)}/1", r.message)
                        if not indexed:
                            self.assertEqual(r.status, brain_doctor.FAIL, r.message)

    def test_reflex_triage_reads_configured_store(self):
        """The regression: a decision whose memory lives in the configured
        store is not reported as dead."""
        with tempfile.TemporaryDirectory() as t:
            d = Path(t)
            self._with_config(d, {"brain_memory": {"path": "projects/store-x/memory"}})
            mem = d / "projects" / "store-x" / "memory"
            mem.mkdir(parents=True)
            (mem / "feedback_kept.md").write_text("a second time this happened\n", encoding="utf-8")
            reg = d / "registry"
            reg.mkdir()
            (reg / "reflex-triage.yaml").write_text(
                "decisions:\n  - slug: feedback_kept\n    decision: demote\n    reason: x\n    decided: 2026-01-01\n",
                encoding="utf-8")
            with mock.patch.object(brain_doctor, "CLAUDE_DIR", d):
                r = brain_doctor.check_reflex_triage(False)
            self.assertEqual(r.status, brain_doctor.PASS, r)


if __name__ == "__main__":
    unittest.main()
