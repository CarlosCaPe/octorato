#!/usr/bin/env python3
"""g__stop__video-lesson.py: Stop gate: a video the operator sends is a lesson to store.

THE FAILURE THIS EXISTS FOR
The operator sends short-video links (TikTok, Reels, Shorts) as lessons or
improvement ideas. Measured 2026-12-06: of 6 such links sent across sessions,
3 left no trace in memory, knowledge, docs or skills. Each was handled as a
one-off task and the lesson died with the session. Nothing turned a video into
a stored lesson, so this is the `reflexes-over-discipline` rule applied to it.

WHAT FIRES (all required)
  1. The operator's OWN prompt for the turn holds a short-video URL
     (registry/video-lesson.yaml `video_url`). Slash-command arguments count:
     a link sent as `/next-continue <url>` or `/deep-research <url>` arrives
     inside `<command-args>`, and that text is the operator's. A URL that only
     shows up in a tool result, a skill expansion (isMeta), a task
     notification or a system reminder is not his prompt and never counts.
  2. No store in the same turn: no Write, Edit or MultiEdit whose file_path is
     a memory or knowledge path (`store_path`, anchored at a home directory)
     and whose written text holds the video id or URL, and no Bash command
     whose stdout redirect or tee target is such a path and which holds the id
     or URL. A call whose tool_result is an error stores nothing. A store in an
     EARLIER turn does not count: the walk stops at the turn's first user
     entry, and a turn opened by a bare slash command, an image or a wrapper
     message holds no video.
  3. No explicit decision: the final reply carries no line
     `video-lesson: none: <reason>`.

Hatch: `video-lesson-ok` in the operator's own prompt (never in the reply).

Blocks ONCE (stop_hook_active), like its siblings: the second pass goes
through. FAILS OPEN: any error exits 0 silently.

Stdin:  {"transcript_path": str, "stop_hook_active": bool, ...}
Stdout: {"decision": "block", "reason": "..."} on a hit, else nothing.
Exit:   always 0.
"""
from __future__ import annotations

import json
import os
import re
import sys

for _stream in (sys.stdin, sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass


_HERE = os.path.dirname(os.path.abspath(__file__))
_CONFIG_FILE = os.path.join(_HERE, "..", "registry", "video-lesson.yaml")
HATCH = "video-lesson-ok"

# Built-in defaults; registry/video-lesson.yaml replaces a key that lists items.
_KEYS = {
    "video_url": [
        r"(?:https?://)?(?:vm|vt)\.tiktok\.com/([A-Za-z0-9_-]+)",
        r"(?:https?://)?(?:www\.|m\.)?tiktok\.com/@[\w.-]+/(?:video|photo)/(\d+)",
        r"(?:https?://)?(?:www\.|m\.)?tiktok\.com/t/([A-Za-z0-9_-]+)",
        r"(?:https?://)?(?:www\.|m\.)?youtube\.com/shorts/([A-Za-z0-9_-]{6,})",
        r"(?:https?://)?(?:www\.|m\.)?youtube\.com/watch\?(?:[^\s#]*&)?v=([A-Za-z0-9_-]{6,})",
        r"(?:https?://)?youtu\.be/([A-Za-z0-9_-]{6,})",
        r"(?:https?://)?(?:www\.)?instagram\.com/(?:[\w.]+/)?reels?/([A-Za-z0-9_-]+)",
        r"(?:https?://)?(?:www\.|m\.|web\.)?facebook\.com/reel/(\d+)",
        r"(?:https?://)?(?:www\.)?(?:x|twitter)\.com/\w+/status/(\d+)/video",
    ],
    "store_path": [
        r"^(?:~|\$HOME|\$\{HOME\}|/home/[^/]+|/Users/[^/]+)/\.claude/projects/[^/]+/memory/[^/]+\.md$",
        r"^(?:~|\$HOME|\$\{HOME\}|/home/[^/]+|/Users/[^/]+)/(?:[^/]+/)*github/[^/]+/\.claude/memory/[^/]+\.md$",
        r"^(?:~|\$HOME|\$\{HOME\}|/home/[^/]+|/Users/[^/]+)/\.claude/knowledge/\S+$",
    ],
}

# A user entry wraps text the operator did not type in tagged blocks (system
# reminders, task notifications, teammate messages, command output, and tags
# not invented yet). Allow-list: every tagged block is dropped except the ones
# whose content he typed or pasted: slash-command arguments, a `!` command and
# a collapsed paste. A closed deny-list would read an unknown wrapper as his.
_TAGGED = re.compile(r"<([A-Za-z][\w-]*)(?:\s[^<>]*)?>(.*?)</\1\s*>", re.DOTALL)
_OPERATOR_TAGS = {"command-args", "bash-input", "pasted_content"}
_REMINDER = re.compile(r"<system-reminder>.*?</system-reminder>", re.DOTALL)
_COMMAND_NAME = re.compile(r"<command-name>", re.IGNORECASE)
# The explicit "nothing worth storing" decision, one line of the final reply.
_NONE_LINE = re.compile(r"^[\s>*_`-]*video-lesson:\s*none:\s*\S", re.IGNORECASE | re.MULTILINE)
# The file a Bash command writes into: a stdout redirect (`>`, `>>`, `1>`,
# `&>`) or a `tee` argument. A stderr redirect (`2>`) and /dev/null are not
# writes of the lesson, and a path that is only READ (grep, cat) is no target.
_BASH_REDIRECT = re.compile(r"(?:^|[^0-9>])(?:[1&])?>{1,2}\|?\s*(['\"]?)([^\s'\";|&<>()]+)\1")
_BASH_TEE = re.compile(r"\btee\b((?:\s+-{1,2}[\w-]+)*)((?:\s+(['\"]?)[^\s'\";|&<>()]+\3)+)")
_WRITE_TOOLS = {"Write", "Edit", "MultiEdit"}


def _load_config(path: str = _CONFIG_FILE) -> dict:
    """Two-level YAML subset (`key:` then `  - item`), no third-party parser.
    Unreadable file: built-in defaults. A key replaces its default only when it
    lists at least one item. Invalid regex items are skipped."""
    cfg = {k: list(v) for k, v in _KEYS.items()}
    try:
        with open(path, encoding="utf-8") as fh:
            lines = fh.read().splitlines()
    except OSError:
        lines = []
    parsed: dict = {}
    key = None
    for raw in lines:
        line = raw.split("#", 1)[0].rstrip() if not raw.lstrip().startswith("- ") else raw.rstrip()
        if not line.strip():
            continue
        if not line.startswith((" ", "\t")) and line.endswith(":"):
            key = line[:-1].strip()
            parsed.setdefault(key, [])
            continue
        if key and line.lstrip().startswith("- "):
            item = line.lstrip()[2:].strip()
            if item:
                parsed[key].append(item)
    for k, items in parsed.items():
        if items:
            cfg[k] = items
    out = {}
    for k, items in cfg.items():
        rx = []
        for item in items:
            try:
                rx.append(re.compile(item, re.IGNORECASE))
            except re.error:
                continue
        out[k] = rx
    return out


def _tail_lines(path: str, max_bytes: int = 1048576) -> list:
    with open(path, "rb") as fh:
        fh.seek(0, os.SEEK_END)
        size = fh.tell()
        fh.seek(max(0, size - max_bytes))
        return fh.read().decode("utf-8", errors="replace").splitlines()


def _raw_text(entry: dict) -> str:
    content = (entry.get("message") or {}).get("content")
    parts = []
    if isinstance(content, str):
        parts.append(content)
    elif isinstance(content, list):
        for block in content:
            if isinstance(block, dict) and block.get("type") == "text":
                parts.append(block.get("text", ""))
    return "\n".join(parts)


def _user_text(entry: dict) -> str:
    """The operator-typed text of a user entry: text blocks only (a tool_result
    is never his), every tagged block dropped except _OPERATOR_TAGS, whose
    content is kept."""
    def keep(m):
        return " " + m.group(2) + " " if m.group(1) in _OPERATOR_TAGS else " "
    return _TAGGED.sub(keep, _raw_text(entry)).strip()


def _is_boundary(entry: dict) -> bool:
    """Does this user entry open a new turn? It does when it carries anything
    besides system reminders: text (his or a wrapper's), an image, or a
    slash-command tag even with empty arguments. A reminder-only entry does not."""
    content = (entry.get("message") or {}).get("content")
    if isinstance(content, list) and any(
            isinstance(b, dict) and b.get("type") == "image" for b in content):
        return True
    raw = _raw_text(entry)
    if _COMMAND_NAME.search(raw):
        return True
    return bool(_REMINDER.sub(" ", raw).strip())


def _is_tool_result(entry: dict) -> bool:
    content = (entry.get("message") or {}).get("content")
    return isinstance(content, list) and any(
        isinstance(b, dict) and b.get("type") == "tool_result" for b in content)


def collect_turn(lines: list):
    """(prompt, entries) of the current turn. The walk stops at the most recent
    user entry that opens a turn (_is_boundary); tool results, skill expansions
    (isMeta), compaction summaries and reminder-only entries are skipped, so a
    slash command's own entry (with its <command-args>) is found. The prompt is
    that entry's operator text, possibly empty (a bare `/next`, an image, a
    teammate message): then this turn holds no video, and the walk never falls
    back to an older prompt. `entries` holds the assistant entries and tool
    results of the turn, in order. None when no boundary is in the tail."""
    entries = []
    for line in reversed(lines):
        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            continue
        kind = entry.get("type")
        if kind == "assistant":
            entries.append(entry)
            continue
        if kind != "user":
            continue
        if _is_tool_result(entry):
            entries.append(entry)
            continue
        if entry.get("isMeta") or entry.get("isCompactSummary") \
                or entry.get("isVisibleInTranscriptOnly"):
            continue
        if _is_boundary(entry):
            entries.reverse()
            return _user_text(entry), entries
    return None, []


def video_ids(prompt: str, patterns: list) -> list:
    """[(id, url)] of every short-video URL in the prompt, in order, unique by id."""
    found, seen = [], set()
    for rx in patterns:
        for m in rx.finditer(prompt):
            vid = m.group(1) if m.groups() else m.group(0)
            if vid and vid not in seen:
                seen.add(vid)
                found.append((m.start(), vid, m.group(0)))
    found.sort()
    return [(vid, url) for _, vid, url in found]


def _names(text: str, vid: str, url: str) -> bool:
    return bool(text) and (vid in text or url in text)


def _is_store_path(path: str, store_rx: list) -> bool:
    path = path.strip().strip("'\"")
    return bool(path) and path != "/dev/null" and any(rx.search(path) for rx in store_rx)


def bash_targets(command: str) -> list:
    """Files a Bash command writes to: stdout redirect targets and tee args."""
    targets = [m.group(2) for m in _BASH_REDIRECT.finditer(command)]
    for m in _BASH_TEE.finditer(command):
        targets.extend(t.strip("'\"") for t in m.group(2).split())
    return targets


def _ok_results(entries: list) -> set:
    """tool_use ids whose tool_result came back without is_error."""
    ok = set()
    for entry in entries:
        content = (entry.get("message") or {}).get("content")
        if entry.get("type") != "user" or not isinstance(content, list):
            continue
        for b in content:
            if isinstance(b, dict) and b.get("type") == "tool_result" \
                    and not b.get("is_error"):
                ok.add(b.get("tool_use_id"))
    return ok


def stored_ids(entries: list, videos: list, store_rx: list) -> set:
    """Ids a store tool call of this turn wrote into a memory/knowledge path.
    The call counts only when its tool_result is present and not an error, so a
    denied or failed write stores nothing."""
    done = set()
    ok = _ok_results(entries)
    for entry in entries:
        if entry.get("type") != "assistant":
            continue
        content = (entry.get("message") or {}).get("content") or []
        if not isinstance(content, list):
            continue
        for block in content:
            if not isinstance(block, dict) or block.get("type") != "tool_use":
                continue
            name = str(block.get("name", ""))
            inp = block.get("input") or {}
            if not isinstance(inp, dict) or block.get("id") not in ok:
                continue
            if name in _WRITE_TOOLS:
                if not _is_store_path(str(inp.get("file_path", "")), store_rx):
                    continue
                written = [str(inp.get("content", "")), str(inp.get("new_string", ""))]
                for ed in inp.get("edits") or []:
                    if isinstance(ed, dict):
                        written.append(str(ed.get("new_string", "")))
                body = "\n".join(written)
            elif name == "Bash":
                body = str(inp.get("command", ""))
                if not any(_is_store_path(t, store_rx) for t in bash_targets(body)):
                    continue
            else:
                continue
            for vid, url in videos:
                if _names(body, vid, url):
                    done.add(vid)
    return done


def final_reply(entries: list) -> str:
    """Text of the last assistant entry of the turn that has text."""
    for entry in reversed(entries):
        if entry.get("type") != "assistant":
            continue
        content = (entry.get("message") or {}).get("content") or []
        if isinstance(content, str):
            if content.strip():
                return content
            continue
        texts = [b.get("text", "") for b in content
                 if isinstance(b, dict) and b.get("type") == "text"]
        if any(t.strip() for t in texts):
            return "\n".join(texts)
    return ""


def find_unstored(lines: list, cfg: dict) -> list:
    """Video ids of the operator's prompt left with neither a store nor a
    `video-lesson: none:` line. Empty when the gate has nothing to say."""
    prompt, entries = collect_turn(lines)
    if not prompt or HATCH in prompt:
        return []
    videos = video_ids(prompt, cfg.get("video_url", []))
    if not videos:
        return []
    if _NONE_LINE.search(final_reply(entries)):
        return []
    done = stored_ids(entries, videos, cfg.get("store_path", []))
    return [vid for vid, _ in videos if vid not in done]


def _quiet(short: str, full: str, payload=None) -> str:
    """The block reason to print: one short line naming the detail file the
    full text was written to (scripts/stop_block.py), or the FULL reason when
    that write fails, so the instructions always reach the model."""
    try:
        import stop_block
        return stop_block.shown(__file__, short, full, payload, 'FLOW.video-lesson-capture')
    except Exception:
        return full


def main() -> int:
    try:
        data = json.loads(sys.stdin.read())
    except Exception:
        return 0
    if data.get("stop_hook_active"):
        return 0
    transcript = data.get("transcript_path") or ""
    if not transcript:
        return 0
    try:
        missing = find_unstored(_tail_lines(transcript), _load_config())
    except Exception:
        return 0
    if not missing:
        return 0

    listing = ", ".join(missing[:6])
    extra = f" (+{len(missing) - 6} more)" if len(missing) > 6 else ""
    full = (
        f"🎬 VIDEO-LESSON: the operator sent short video(s) {listing}{extra} and this "
        f"turn stored no lesson that names them. A video he sends is a lesson or an "
        f"improvement idea; handled as a one-off it dies with the session. Before "
        f"ending, do one of two things. (a) Write the lesson, with the video id or "
        f"URL in its text, to a memory file (~/.claude/projects/<project>/memory/"
        f"<name>.md, or the arm's .claude/memory/<name>.md, plus its index line) or "
        f"under ~/.claude/knowledge/. (b) If nothing in it is worth keeping, say so "
        f"on its own line of the final reply: `video-lesson: none: <reason>`. "
        f"The operator's hatch is `video-lesson-ok` in his own prompt. See CLAUDE.md "
        f"'Video lesson capture'."
    )
    short = (f"🎬 VIDEO-LESSON: video {missing[0]}"
             f"{f' (+{len(missing) - 1})' if len(missing) > 1 else ''} not stored; "
             f"write a memory lesson or `video-lesson: none: <reason>`")
    try:
        print(json.dumps({"decision": "block", "reason": _quiet(short, full, data)}))
        _journal_deny(f"operator video(s) {listing} left with no stored lesson", data)
    except Exception:
        pass
    return 0


# -- v8 kernel journal (Phase 4, v8-kernel.md) --------------------------------
_KERNEL_RULE = "FLOW.video-lesson-capture"


def _journal_deny(reason, payload=None, tool_use_id=None) -> None:
    """Mirror this refusal into the refusing process's journal.

    FAIL-OPEN by contract: every error is swallowed and the verdict this gate
    just reached is unchanged. A journal that cannot be written must never turn
    a deny into an allow. kernel_proc is loaded by PATH through importlib, not
    by name, so nothing on sys.path can shadow it.
    """
    try:
        import importlib.util
        import os as _os
        _path = _os.path.join(_os.path.dirname(_os.path.abspath(__file__)), "kernel_proc.py")
        _spec = importlib.util.spec_from_file_location("_kernel_proc_journal", _path)
        _kp = importlib.util.module_from_spec(_spec)
        _spec.loader.exec_module(_kp)
        _payload = payload if isinstance(payload, dict) else {}
        _kp.journal_deny(_KERNEL_RULE, reason,
                         tool_use_id if tool_use_id is not None else _payload.get("tool_use_id"),
                         _kp.resolve_pid(_payload))
    except Exception:
        pass


def _selftest() -> int:
    import gate_selftest
    argv = sys.argv
    fixture = argv[argv.index("--selftest") + 1] if len(argv) > argv.index("--selftest") + 1 \
        else "registry/fixtures/FLOW.video-lesson-capture"
    return gate_selftest.run_gate_selftest(__file__, fixture)


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        sys.exit(_selftest())
    try:
        sys.exit(main())
    except Exception:
        sys.exit(0)
