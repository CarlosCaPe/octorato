# Plan: Video Lesson Capture

> **Status:** draft
> **Spec-Format:** ears-1
> **Feature:** feature.md

Worktree `~/.octorato/dim/<session>`; the live `~/.claude` copy is never edited. The gate mirrors `scripts/g__stop__defer-today.py` (blocks once, stop_block, kernel journal, gate_selftest) and the turn walk of `scripts/g__stop__unsourced-absence.py`.

## Tasks

- [x] T01 [AC-10] registry/video-lesson.yaml: `video_url` and `store_path` lists in the two-level YAML subset of registry/no-menu-question.yaml.
- [x] T02 [AC-01, AC-02, AC-03, AC-05, AC-06] scripts/g__stop__video-lesson.py: Operator_Prompt walk keeping `<command-args>`, Video_Id extraction, Lesson_Store detection over Write, Edit, MultiEdit and Bash in the Turn only.
- [x] T03 [AC-04, AC-07, AC-08, AC-09, AC-11] scripts/g__stop__video-lesson.py: None_Line, Hatch, stop_hook_active, block via stop_block, kernel journal, fail open.
- [x] T04 [AC-12] registry/fixtures/FLOW.video-lesson-capture: 6 violation and 8 benign fixtures, each benign one edit from a violation.
- [x] T05 [AC-13] registry/rules.yaml, hooks.json, registry/friction-signatures.json, scripts/tests/test_stop_block.py: rule entry, Stop wiring next to defer-today, friction signature, one-line split pin.
- [x] T06 [AC-14] CLAUDE.md, connectome/lineage.yaml: anchor paragraph within the token ceiling (reply-panel and kernel-quota prose shortened, detail already in their architecture docs) and the lineage edge.
