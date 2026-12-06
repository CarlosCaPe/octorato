# Feature: Video Lesson Capture

> **Status:** draft
> **Spec-Format:** ears-1
> **Date:** 2026-12-06
> **Classification:** LARGE (score 6: 10+ files counting fixtures, new feature)

The operator sends short-video links (TikTok, Reels, Shorts) as lessons or improvement ideas. Measured 2026-12-06 across past sessions: of 6 TikTok links he sent, 3 left no trace in memory, knowledge, docs or skills. Each was handled as a one-off task and the lesson ended with the session. No mechanism turned a video into a stored lesson, and a rule that depends on the model remembering it gets skipped under load (`skills/reflexes-over-discipline/SKILL.md`).

## Summary

A Stop gate, `scripts/g__stop__video-lesson.py`, reads the operator's own prompt for the turn, slash-command arguments included. When it holds a short-video URL that matches a pattern in `registry/video-lesson.yaml`, the turn may end only when the same turn wrote a memory or knowledge file naming the video, or the final reply carries `video-lesson: none: <reason>`. Otherwise it blocks once, naming the video ids and both ways out. The hatch is `video-lesson-ok` in the operator's prompt. The gate is registered as `FLOW.video-lesson-capture`, wired next to the defer-today gate in `hooks.json`, and proven by fixtures under `registry/fixtures/FLOW.video-lesson-capture/`.

## Glossary

- **Video_Gate**: `scripts/g__stop__video-lesson.py`, a Stop hook, plus its `--selftest <dir>` branch.
- **Video_Config**: `registry/video-lesson.yaml`, keys `video_url` (regexes, group 1 is the video id) and `store_path` (regexes over a file path).
- **Turn_Boundary**: the most recent user transcript entry that is not a tool result, a skill expansion (`isMeta`) or a compaction summary and carries anything besides system reminders: text, an image, or a slash-command tag with empty arguments.
- **Operator_Prompt**: the text of the Turn_Boundary with every tagged block removed except `<command-args>`, `<bash-input>` and `<pasted_content>`, whose content is kept; it may be empty.
- **Video_Id**: group 1 of a `video_url` match in the Operator_Prompt, for example `ZSs7FJ4Yt` for `https://vt.tiktok.com/ZSs7FJ4Yt/`.
- **Turn**: the assistant entries and tool results after the Turn_Boundary.
- **Store_Path**: a path matching a `store_path` pattern, each anchored at a home directory (`~`, `$HOME`, `/home/<user>`, `/Users/<user>`): the harness memory dir, an arm memory dir under a `github/` directory, or `.claude/knowledge/`.
- **Lesson_Store**: a tool call of the Turn whose tool_result is present and not `is_error`, and that is either a Write, Edit or MultiEdit whose `file_path` is a Store_Path and whose written text holds the Video_Id or its URL, or a Bash call whose stdout redirect or `tee` target is a Store_Path (stderr redirects and `/dev/null` are never targets) and whose command holds the Video_Id or its URL.
- **None_Line**: a line of the last assistant text of the Turn that reads `video-lesson: none: <reason>` with a non-empty reason.
- **Hatch**: the token `video-lesson-ok` in the Operator_Prompt.
- **Video_Rule**: the `FLOW.video-lesson-capture` entry of `registry/rules.yaml`.
- **Constitution_Anchor**: the CLAUDE.md section `### Video lesson capture (a video sent is a lesson to store)`.

## Functional Requirements

### FR-01: Detect a video the operator sent

The Video_Gate reads Video_Ids only from the Operator_Prompt. A URL that appears only in a tool result, a skill expansion, a task notification or a reminder is not the operator's and is not read.

### FR-02: Require a store or a decision

For each Video_Id the Turn holds a Lesson_Store, or the final reply holds a None_Line. A store in an earlier turn does not count.

### FR-03: Block once, fail open

The Video_Gate blocks with one short line naming the Video_Ids and both ways out, via `scripts/stop_block.py`, journals the refusal under the Video_Rule id, does nothing when `stop_hook_active` is true, and exits 0 silently on any error.

### FR-04: Config first

URL patterns and store paths live in the Video_Config; code keeps built-in defaults used only when a key is missing or empty.

### FR-05: Wired

The Video_Rule carries `IN_HOOKS_JSON` and `EXIT_CODE --selftest` proofs, the Constitution_Anchor exists, and `brain_doctor` counts the rule as wired.

## Acceptance Criteria

- [ ] AC-01: WHEN the Operator_Prompt holds a short-video URL and the Turn holds no Lesson_Store for its Video_Id and the final reply holds no None_Line, THE Video_Gate SHALL emit a Stop block naming that Video_Id.
- [ ] AC-02: WHEN the short-video URL arrives only inside `<command-args>` of a slash command, THE Video_Gate SHALL read it as part of the Operator_Prompt.
- [ ] AC-03: IF the URL appears only in a tool result and not in the Operator_Prompt, THEN THE Video_Gate SHALL not block.
- [ ] AC-04: WHEN the Turn holds a Lesson_Store for every Video_Id, THE Video_Gate SHALL not block.
- [ ] AC-05: IF a Write targets a path outside every `store_path` pattern, or a store write omits the Video_Id and its URL, THEN THE Video_Gate SHALL not count it as a Lesson_Store.
- [ ] AC-06: IF the only Lesson_Store for a Video_Id sits in an earlier turn, THEN THE Video_Gate SHALL block.
- [ ] AC-07: WHEN the final reply holds a None_Line, THE Video_Gate SHALL not block.
- [ ] AC-08: WHEN the Operator_Prompt holds the Hatch, THE Video_Gate SHALL not block.
- [ ] AC-09: WHILE `stop_hook_active` is true, THE Video_Gate SHALL not block.
- [ ] AC-10: THE Video_Config SHALL hold patterns for tiktok.com (www, vm, vt), youtube.com/shorts, youtube.com/watch?v=, youtu.be, instagram.com reel and reels, facebook.com/reel and x.com status video URLs, each with the Video_Id as group 1.
- [ ] AC-11: WHEN the Video_Gate blocks, THE Video_Gate SHALL print a reason of one line within the `stop_block.WORD_CAP` word cap and write the full text to the stop-block detail ledger.
- [ ] AC-12: WHEN `--selftest registry/fixtures/FLOW.video-lesson-capture` runs, THE Video_Gate SHALL block every `violation*.json` fixture, allow every `benign*.json` fixture and exit 0.
- [ ] AC-13: THE Video_Rule SHALL be registered with a Stop `IN_HOOKS_JSON` proof and an `EXIT_CODE` selftest proof, and `hooks.json` SHALL list the Video_Gate in the Stop group next to the defer-today gate.
- [ ] AC-15: IF the Turn_Boundary carries no Operator_Prompt text (a bare slash command, an image, a wrapper message), THEN THE Video_Gate SHALL not block and SHALL not read an older prompt.
- [ ] AC-16: IF a Bash call only reads a Store_Path (no stdout redirect or `tee` target is a Store_Path), THEN THE Video_Gate SHALL not count it as a Lesson_Store.
- [ ] AC-17: IF a write targets a `.claude/knowledge/` or memory path not anchored at a home directory, or its tool_result is `is_error`, THEN THE Video_Gate SHALL not count it as a Lesson_Store.
- [ ] AC-18: IF a URL appears only inside a tagged block other than `<command-args>`, `<bash-input>` or `<pasted_content>`, THEN THE Video_Gate SHALL not read it as part of the Operator_Prompt.
- [ ] AC-19: THE Video_Gate SHALL hold built-in `video_url` and `store_path` defaults equal to the Video_Config lists.
- [ ] AC-14: THE Constitution_Anchor SHALL exist in CLAUDE.md as one paragraph naming the mechanism, the Hatch and the fixtures, and CLAUDE.md SHALL stay within the `claude-md-budget` ceiling.

## Residuals

- A tripwire, not a fence: the gate reads the shape of the call (target path, id in the text, a non-error result), not the file on disk; a redirect target built at runtime (a variable, a command substitution) is not resolved and does not count.
- A lesson written by a subagent lives in that subagent's transcript and is not seen by this gate; the main loop writes it, or says `video-lesson: none:`.
- A URL outside the configured platforms is not read; add its pattern and fixture twin to widen it.
- The transcript is read from its last 1 MiB; a turn longer than that, with its prompt out of the tail, is not checked (fail open).
