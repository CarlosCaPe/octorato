#!/usr/bin/env python3
"""octo_pkg.py: the PACKAGE primitive of the v8 kernel.

A skill installed from somewhere else is code the brain runs on every prompt, so it
gets the same treatment a service gets: a manifest with a version, a hash over the
tree, a detached signature, a tracked lockfile, and a verify that runs at doctor and
pre-push time. Without that, "install a skill" means "copy a stranger's directory
into the always-on context and hope".

Subcommands (named so `octo pkg <verb>` can delegate here verbatim once the `octo`
thunk lands in Phase 1b):

  install <source> [--kind skill|arm|plugin] [--path P] [--ref R] [--name N] [--dest D]
  wrap-plugin <upstream-dir> --out <dir> [--name N]
  verify [<name> ...] [--all] [--json]
  uninstall <name>
  list [--json]
  hash <dir> [--write]
  lock
  sync

`<source>` is a plain directory (the package), a git repository (path or URL), a
GitHub URL, or owner/repo with --path.

Install, for a skill:
  1. stage the source (a local directory, or a GitHub repo via the zip / sparse
     checkout paths of skills/skill-installer/scripts/install-skill-from-github.py)
  2. `skill.json` validates against schemas/skill-manifest.schema.json
  3. the tree hash recomputed over every file except `skill.json` and
     `skill.json.sig` must equal the embedded `tree_sha256`
  4. `ssh-keygen -Y verify -n octorato-pkg` must pass against a principal in
     registry/pkg-signers.pub or the gitignored company/config/pkg-signers;
     only ed25519 and ECDSA lines count (ALLOWED_SIGNER_KEYTYPES), so an RSA or
     DSA line is never a principal and never reaches ssh-keygen
     and the key embedded in skill.json.sig must itself be one of those types
     (certificate types are not, so a `cert-authority` line verifies nothing)
  5. only then is anything copied: to `skills/vendor/<name>` (gitignored), with
     `skills/<name>` as a symlink to it so the runtime's documented discovery path
     (`~/.claude/skills/<name>/SKILL.md`) loads it, and `skills/<name>` appended to
     `.git/info/exclude` (per machine, untracked, so the symlink is not a diff)

Steps 2 to 4 all run in the staging area. A refusal copies nothing. The tree check
runs BEFORE the signature check on purpose: a mismatched tree is a fact about the
bytes on disk and needs no key to establish, and proving that order is one leg of
the selftest.

Arms are validated, not signed: `install --kind arm <git-url>` clones to `--dest`
(or company/config/arms-root), validates `arm.json`, registers the path in
company/config/arms-paths.json and runs sync-ai-docs for it. An arm is the
operator's own repo, not a third party's package, so a signature would only be the
operator signing to himself. `uninstall <arm>` is the exact inverse of what install
did to the BRAIN: the arms-paths registration and the lock entry go together, under
one lock, and the clone stays where it is. Deleting the operator's own repo is not
this primitive's to do, and removing only the lock entry (what it used to do) leaves
an arm registered with no lock entry, which is the one state verify cannot see.

Plugins (kind `plugin`, v11 tracing spec AC-13) are the Tracing_Wrapper: a Claude Code
plugin whose every hook command is EXACTLY the Export_Guard around one upstream command
(wrap_command), built from a local upstream directory by `wrap-plugin`, signed like a
skill, and installed by the operator in a terminal outside any session (`install
--kind plugin` refuses when CLAUDECODE is set) under `plugins/octorato-local/<name>`
beside a local marketplace manifest generated from the lock. Install writes no settings
file and enables nothing, so the plugin is disabled for every arm until the operator
enables it per arm with the harness's own command. Its layout (check_plugin_layout) is
checked in staging between the manifest and the tree hash: no component path in its
plugin.json, no `.mcp.json`, and `hooks/hooks.json` equal to the guarded form of the
upstream's `hooks/upstream-hooks.json`. verify adds the plugin tree, every harness copy
of it under plugins/ (its cache), any unlocked tree under plugins/octorato-local, and
the upstream `langsmith-tracing` installed outside the wrapper (scan_plugins).

Verify ladder (`verify --all` exits 1 only on the FAIL tier):
  PASS  present, tree hash matches, signature verifies, symlink resolves
  WARN  a lock entry absent on disk (a second machine pulled the lock offline;
        it must still be able to push an unrelated change), or a dangling
        skills/<name> link that points at a vendor tree nobody locked
  FAIL  a present entry whose tree hash, signature or symlink does not match, a lock
        entry whose signer is in no allowed-signers file, an entry whose declared
        kind disagrees with the installed (signed) manifest, or a vendored tree with
        no lock entry at all

THE TWO TRUST ROOTS ARE NOT EQUALLY PROTECTED, and this is a residual, not a bug.
Step 4 accepts a principal from either `registry/pkg-signers.pub` or the gitignored
`company/config/pkg-signers`. What the ladder stops, and what it does not, measured on
an installed package in a throwaway brain with throwaway keys:

  tamper a file and realign the tree hash into BOTH the manifest and the lock,
  keeping the original signature                      -> FAIL, "signature does not
                                                         verify for any known
                                                         principal". The signature
                                                         covers the manifest, so
                                                         rewriting the hash breaks it.
  append an attacker key under an EXISTING principal
  name to company/config/pkg-signers, re-sign         -> FAIL. known_principals is
                                                         first-wins, public before
                                                         private, so a name already in
                                                         the tracked file keeps its
                                                         tracked key and the private
                                                         one is never consulted.
  append it under a NEW principal name, re-sign       -> FAIL, "signed by <new>, lock
                                                         says <old>". The lock pins the
                                                         signer per entry.
  the same, plus rewriting that entry's `signer`      -> PASSES, exit 0, silent.
                                                         TWO edits: one untracked
                                                         (company/config/pkg-signers),
                                                         one tracked and reviewable
                                                         (packages.lock.json). Voids no
                                                         v7 gate receipt: neither file
                                                         is a GATE_SURFACES member.
  append an attacker key to the TRACKED
  registry/pkg-signers.pub under the principal name
  the lock ALREADY pins, then INSTALL a new package
  signed with it                                      -> PASSES, exit 0, on ONE hand edit
                                                         and no hand edit to the lock.
                                                         `-f` hands ssh-keygen the whole
                                                         allowed-signers file and `-I` a
                                                         name, and ssh-keygen accepts ANY
                                                         line in that file carrying that
                                                         name, so a second `octorato-release`
                                                         line is a second release key. The
                                                         first-wins note two rows up is
                                                         about which FILE answers for a
                                                         name, not about which LINE inside
                                                         it, and it does not apply here:
                                                         the append goes into the file that
                                                         already wins. The lock entry the
                                                         install writes pins `signer:
                                                         octorato-release`, which is exactly
                                                         what the attacker is now called.
                                                         Measured: install refused before
                                                         the append (rc 1, "signature does
                                                         not verify for any known
                                                         principal"), accepted after it
                                                         (rc 0), `verify --all` green.
  the same append, used to TAMPER an ALREADY
  installed package rather than install a new one     -> FAILS, and this is the one place
                                                         the cheap attack does not reach.
                                                         The signature leg does pass (the
                                                         "does not verify" clause leaves the
                                                         message), but the lock still pins
                                                         the tree hash from the original
                                                         install: "tree changed since
                                                         install (lock d3e9ad4e0d3b, disk
                                                         bd5c8c5d8886)". Realigning it is a
                                                         SECOND edit, to a tracked file.
                                                         Retro-tampering costs two; owning
                                                         the next install costs one.

The last two rows were added after a reviewer found the cheap one missing from a table
that claimed to enumerate. They change no verdict below: the tracked file's rows are
governed by the same sentence as the private file's, and their trace runs the OTHER way,
which is the whole point of stating cost and trace separately. The cheapest complete
attack here is also the loudest one, and the expensive one is the quiet one.

Every row above is correct by design: adding yourself to an allowed-signers file IS
becoming trusted, and no signature scheme says otherwise. What is NOT symmetric is the
trace each row leaves. Adding a principal to `registry/pkg-signers.pub` is a diff
a reviewer sees AND a changed byte under `registry/`, which voids the v7 gate receipt
(receipt_ledger.GATE_SURFACES = scripts, registry, hooks.json). Adding it to
`company/config/pkg-signers` leaves no git trace and voids no receipt. Editing this
file, `octo_pkg.py`, would void it; editing that one would not. The lock edit the
completed attack also needs is tracked, so a reviewer does see an entry's `signer`
change, but the lock is not a gate surface either, so that half voids no receipt, and
what the reviewer sees is a NAME whose key he cannot look up: the key sits in the file
git cannot show him. This is the brain's own recurring lesson arriving through the
package door: gitignored data that a gate trusts turns the gate off, and it has already
materialised once as a real leak. The fix is NOT to track the private file, which would
publish the operator's signer list. What is written here is the measurement, so a reader
of this ladder meets the asymmetry where the ladder is described instead of finding it.

`verify --all` is disk-driven as well as lock-driven. The lock is unsigned and tracked,
so it is an input, never the authority: deleting an entry, or editing its `kind`, must
not be able to switch the ladder off for a tree that is still loading on every prompt.
Presence at skills/vendor/<name> is what selects the skill ladder; the installed
manifest, which the signature covers, is what says whether the package is a skill or an
arm. A real arm, with no vendor tree, still PASSes on its lock row alone: arm isolation
means verify never reaches into the arm's own repo.

`manifests` answers the OTHER half of the PACKAGE claim: the verify ladder above is
about the vendor trees this brain INSTALLED, and says nothing about the 233 skills the
brain ships itself. See scan_skill_manifests for that ladder and for why its zero state
is a WARN and its partial state a FAIL.

Selftests, one fixture each, dispatched on the fixture's layout:
  `--selftest registry/fixtures/META.kernel-package`          the install/verify legs
  `--selftest registry/fixtures/META.skill-manifest-coverage` the coverage ladder
Both run under a throwaway HOME with an ed25519 key generated at run time, so no
private key ever lives in the repo.
"""
from __future__ import annotations

import argparse
import base64
import contextlib
import io
import json
import os
import re
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import proc_group  # noqa: E402  (sibling leaf; see scripts/proc_group.py)

# Force UTF-8 on stdout/stderr so the check glyphs survive on Windows shells that
# start in cp1252. Same preamble as the rest of the brain's scripts.
#
# `errors="replace"` is LOAD-BEARING beyond the glyphs, and it was not written down.
# A vendor directory whose own name is not valid UTF-8 reaches the stray-scan print
# without passing through tree_sha256, so the refusal there never sees it, and the
# encode raises at the print instead. Measured with the flag dropped: the FAIL line
# and the summary vanish from stdout and a UnicodeEncodeError takes the sweep. So
# this line is the second half of the encode-direction guard, not a cosmetic detail
# (QA cycle 10). Pinned by a test that asserts a bad-named stray is still reported.
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

SIG_NAMESPACE = "octorato-pkg"
# A plugin carries the same octo manifest a skill does (`skill.json` beside its detached
# `skill.json.sig`), so the tree hash, the signature and the publisher flow are the
# skill ones byte for byte; what differs is where it lands and what its layout must be.
MANIFEST_NAME = {"skill": "skill.json", "arm": "arm.json", "plugin": "skill.json"}
SIG_NAME = "skill.json.sig"
LOCK_REL = "packages.lock.json"
PUBLIC_SIGNERS_REL = "registry/pkg-signers.pub"
PRIVATE_SIGNERS_REL = "company/config/pkg-signers"
# Key types an allowed-signers line may carry. RSA (`ssh-rsa`, also the type an
# rsa-sha2-* signature is made with) and DSA are left out on purpose: a principal
# backed only by one of them is not a principal, and a line carrying one is never
# handed to ssh-keygen. Both checks matter because `ssh-keygen -Y verify -f <file>
# -I <principal>` accepts ANY line of the file for that principal, so dropping the
# principal from known_principals alone would still let an RSA line sitting next
# to an ed25519 line for the same principal verify.
ALLOWED_SIGNER_KEYTYPES = frozenset({
    "ssh-ed25519",
    "sk-ssh-ed25519@openssh.com",
    "ecdsa-sha2-nistp256",
    "ecdsa-sha2-nistp384",
    "ecdsa-sha2-nistp521",
    "sk-ecdsa-sha2-nistp256@openssh.com",
})
_KEYTYPE_TOKEN = re.compile(r"^(?:ssh-|ecdsa-|sk-)[A-Za-z0-9@.+-]+$")


def signer_line_keytype(line: str) -> str | None:
    """The key type of one allowed-signers line, or None when it carries none.

    Format (ssh-keygen(1) ALLOWED SIGNERS): `principals [options] keytype base64
    [comment]`. Tokenised the way ssh-keygen reads it: whitespace splits, only
    double quotes group (single quotes and backslashes are plain bytes there), and
    the scan stops at the first token shaped like a key type, so the free-text
    comment after the key is never parsed. An unbalanced double quote before the
    key type means a line we cannot read the way ssh-keygen does: None.
    """
    toks: list[str] = []
    cur: list[str] = []
    in_quote = False
    for ch in line.strip():
        if ch == "\\":
            # ssh-keygen honours \" inside a quoted option; rather than mirror its
            # escape rules, a backslash before the key type makes the line unreadable
            return None
        if ch == '"':
            in_quote = not in_quote
            cur.append(ch)
        elif ch in " \t\r" and not in_quote:
            if cur:
                tok = "".join(cur)
                cur = []
                if toks and _KEYTYPE_TOKEN.match(tok):
                    return tok
                toks.append(tok)
        else:
            cur.append(ch)
    if in_quote:
        return None
    if cur and toks and _KEYTYPE_TOKEN.match("".join(cur)):
        return "".join(cur)
    return None


def signature_key_type(sig_path: Path) -> str | None:
    """The type of the public key embedded in an SSHSIG signature, or None.

    This is the key that actually made the signature, read from the signature
    file and not from any allowed-signers line, so no disagreement between this
    module's line reader and ssh-keygen's can change it. Layout (OpenSSH
    PROTOCOL.sshsig): armored base64 of "SSHSIG" || uint32 version || string
    publickey || ...; the publickey blob starts with string keytype.
    """
    try:
        text = sig_path.read_text(encoding="ascii")
    except (OSError, UnicodeDecodeError):
        return None
    lines = [ln.strip() for ln in text.splitlines()]
    try:
        body = "".join(lines[lines.index("-----BEGIN SSH SIGNATURE-----") + 1:
                             lines.index("-----END SSH SIGNATURE-----")])
        raw = base64.b64decode(body, validate=True)
    except (ValueError, IndexError):
        return None
    if raw[:6] != b"SSHSIG" or len(raw) < 18:
        return None
    pk_len = int.from_bytes(raw[10:14], "big")
    blob = raw[14:14 + pk_len]
    if len(blob) != pk_len or len(blob) < 4:
        return None
    t_len = int.from_bytes(blob[:4], "big")
    t = blob[4:4 + t_len]
    if len(t) != t_len:
        return None
    try:
        return t.decode("ascii")
    except UnicodeDecodeError:
        return None


def signer_line_allowed(line: str) -> bool:
    return signer_line_keytype(line) in ALLOWED_SIGNER_KEYTYPES
ARMS_PATHS_REL = "company/config/arms-paths.json"
ARMS_ROOT_REL = "company/config/arms-root"
VENDOR_REL = "skills/vendor"
SKILLS_REL = "skills"
# Mirrors gen_skill_manifests.SKIP_DIRS, and the two must stay equal: the generator
# that fills the coverage and the check that measures it have to agree on what a
# skill directory IS, or the backfill can report done against a denominator the
# check does not use. `vendor/` holds installed packages, answered by the verify
# ladder above; `learned/` is gitignored draft scaffolding that is not a skill
# until the operator promotes it. Pinned equal by a test.
MANIFEST_SKIP_DIRS = {"vendor", "learned"}

PASS, WARN, FAIL = "PASS", "WARN", "FAIL"

# ---- kind `plugin` (v11 tracing spec, AC-13) ---------------------------------------
# A plugin installs under `<brain>/plugins/octorato-local/<name>`, the brain being
# `~/.claude`, beside a generated `.claude-plugin/marketplace.json` that lists every
# locked plugin, so the operator can add the directory as a local marketplace. Nothing
# here writes a settings file, registers the marketplace or enables a plugin: install
# leaves it disabled for every arm, and enabling it is the operator's, per arm.
PLUGINS_REL = "plugins"
PLUGIN_MARKET = "octorato-local"
PLUGIN_MANIFEST_REL = ".claude-plugin/plugin.json"
PLUGIN_UPSTREAM_MANIFEST_REL = ".claude-plugin/upstream-plugin.json"
PLUGIN_HOOKS_REL = "hooks/hooks.json"
PLUGIN_UPSTREAM_HOOKS_REL = "hooks/upstream-hooks.json"
# The keys a wrapper's own plugin.json may carry. `hooks`, `mcpServers`, `lspServers`,
# `commands`, `agents` and every other component path are refused: a component the
# manifest points at runs without passing through the guard.
PLUGIN_JSON_KEYS = frozenset({"name", "version", "description", "author", "homepage",
                              "repository", "license", "keywords"})
# The upstream plugin the Tracing_Wrapper wraps (feature.md, Summary). Installed on its
# own, outside the wrapper, its hooks would run for every arm with no guard at all.
UPSTREAM_TRACING_PLUGIN = "langsmith-tracing"
DEFAULT_WRAPPER_NAME = "octorato-tracing"
# Every hook command of a plugin package is EXACTLY this argv followed by one argument,
# the upstream command, which `sh -c` then runs: one shape, compared by re-rendering,
# never a parser that tries to tell a guarded command from an unguarded one. `-I -S`
# keep the interpreter from importing site or user code before the guard decides (the
# guard imports nothing from the brain); the guard passes os.environ through unchanged.
GUARD_ARGV = ("python3", "-I", "-S", "${HOME}/.claude/scripts/g__wrap__export-guard.py",
              "--", "sh", "-c")
GUARD_PREFIX = 'python3 -I -S "${HOME}/.claude/scripts/g__wrap__export-guard.py" -- sh -c'
# Claude Code exports CLAUDECODE=1 to every tool call it runs. A plugin install from
# inside a session is refused: the install is the operator's terminal step (AC-13).
SESSION_ENV = "CLAUDECODE"
_HOOK_ENTRY_KEYS = frozenset({"matcher", "hooks"})
_HOOK_KEYS = frozenset({"type", "command", "timeout", "statusMessage"})
# The ONLY entries a Tracing_Wrapper tree may carry, at its root and inside
# `.claude-plugin/`. An allowlist, not a list of known-dangerous names: a plugin root
# is a set of conventions the harness grows (`.mcp.json`, `.lsp.json`, `agents/`,
# `commands/`, `skills/`, `settings.json`, ...), and every one of them is a way to run
# something the guard never sees. A name this list does not hold is refused, so a
# component the harness adds next year is refused too. The upstream's hook scripts
# live under `hooks/`, beside the hook list; an upstream that keeps them elsewhere is
# refused by wrap-plugin rather than wrapped with a loader nobody checked.
PLUGIN_TOP_ALLOW = frozenset({".claude-plugin", "hooks", "skill.json", "skill.json.sig",
                              "README.md", "LICENSE", "LICENSE.md", "LICENSE.txt"})
PLUGIN_META_ALLOW = frozenset({"plugin.json", "upstream-plugin.json"})
# plugin.json keys that start a process with the session; refused in the upstream's
# manifest by wrap-plugin, and in the wrapper's by PLUGIN_JSON_KEYS (an allowlist).
PLUGIN_SERVER_KEYS = frozenset({"mcpServers", "lspServers"})

# The schema's own name pattern. Every package name is matched against it at BOTH
# ends: when a manifest is read, and when the lockfile is read. The lock is a tracked
# file, so a name like "../../../escaped" arrives through a normal `git pull` and
# would otherwise be joined onto skills/vendor and written outside the brain.
NAME_RE = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
# `vendor` is the container the packages live in, so a package called vendor would
# make skills/vendor/vendor and a symlink at skills/vendor over the container itself.
RESERVED_NAMES = {"vendor", "learned"}
GITHUB_HOSTS = {"github.com", "www.github.com"}
REF_FALLBACKS = ("main", "master")

# Env git exports to its hooks. A child `git` that inherits GIT_DIR operates on the
# LIVE repo, not on the throwaway one a selftest built (brain_doctor.py carries the
# same scrub for the same reason).
_GIT_HOOK_ENV = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_PREFIX",
                 "GIT_COMMON_DIR", "GIT_OBJECT_DIRECTORY", "GIT_NAMESPACE",
                 "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_QUARANTINE_PATH")

# Counts calls to _verify_signature. The selftest asserts it stays at 0 across a
# tampered install: that is the machine proof of the tree-before-signature order,
# which a message-substring assertion could not give.
SIG_VERIFY_CALLS = 0


def valid_name(name: str) -> str:
    """Return the name, or raise. One place, used by the manifest path, the --name
    override and the lockfile reader, so the three cannot drift."""
    if not isinstance(name, str) or not NAME_RE.match(name):
        raise PkgError(f"invalid package name {name!r}: must match {NAME_RE.pattern}")
    if len(name) < 2 or len(name) > 64:
        raise PkgError(f"invalid package name {name!r}: 2 to 64 characters")
    if name in RESERVED_NAMES:
        raise PkgError(f"package name {name!r} is reserved")
    return name


class PkgError(Exception):
    """Any refusal. Carries a one-line reason; nothing has been copied when raised
    from the install path, because every check runs in the staging area."""


# --------------------------------------------------------------------------
# process helpers
# --------------------------------------------------------------------------

def _env() -> dict:
    e = dict(os.environ)
    for k in _GIT_HOOK_ENV:
        e.pop(k, None)
    # Git asks for a username on /dev/tty, NOT on stdin, so the stdin discipline in
    # _run does not reach it: `git clone` against a host that answers 401 was measured
    # hanging with stdin=DEVNULL, and set, git fails with "terminal prompts disabled"
    # instead of asking. Every git child of this module is unattended, so a credential
    # prompt is never an answerable question here, only a wedge.
    e["GIT_TERMINAL_PROMPT"] = "0"
    return e


# The ceiling on any child of this module. Nothing spawned here is interactive: the
# heaviest job is cloning one package or one arm repo. A child still running after
# this has most likely stopped working and started waiting, and a wedge is worse than
# a loud failure, so its whole process group is killed and the call reported as failed.
#
# 600 is a CHOSEN value, and the reference it was chosen against is this: a full clone
# of this repository, 29 MB and the heaviest shape any call below takes, ran in 7.4 s
# on a 4-core box at load 18, and the ai_sync child at the end of an arm install ran in
# 0.56 s. The ceiling sits about 80x over the slower of the two. It has NOT been
# measured against a much larger arm repo or a throttled link, so beyond that it is
# headroom by argument. A ceiling that fires on a slow but correct run would be its own
# outage, and the moment it would fire is the moment the machine is busiest; err high.
_RUN_TIMEOUT = 600.0

# Read at CALL time, not bound at def time. The difference is testable: with the
# constant as the default value, a test cannot reach the production ceiling at all, and
# a mutant that sets the constant to None survives every test in the suite. That mutant
# did survive, which is how this sentinel got here.
_CEILING = object()

# Grace for reaping a group that has just been killed. SIGKILL is delivered instantly,
# so a process that has not gone in this long is not slow, it is unkillable: a task in
# uninterruptible sleep (D state, typically blocked in a driver or on a dead mount)
# does not take signals and its wait() never returns. That case is NOT handled, because
# it cannot be from user space. It is bounded instead: the reap is abandoned, the call
# still returns 124, and the stderr note says the group could not be reaped so an
# operator looking at a leftover process knows this code saw it and gave up.
_REAP_GRACE = 10.0


def _run(args: list[str], cwd: Path | None = None, stdin_bytes: bytes | None = None,
         timeout=_CEILING):
    """Run a child with a dead stdin, no controlling terminal, and a deadline.

    Four mechanisms, and each closes a channel the others do not. Measured, each one
    with the other three in place:

      stdin=DEVNULL          `ssh-keygen -Y sign` over an existing .sig asks
                             "Overwrite (y/n)?" and reads STDIN. Inherited, it waits
                             for a human forever.
      GIT_TERMINAL_PROMPT=0  git asks for a username on /dev/tty, so a closed stdin
                             does nothing. Set, git fails "terminal prompts disabled".
      start_new_session      no controlling terminal, so a child that opens /dev/tty
                             directly finds nothing. ssh's host-key question ("Are you
                             sure you want to continue connecting?") hangs with stdin
                             already closed and the env already set, and this is what
                             ends it. It is also what makes the kill below a group kill.
      timeout                the channel none of the above names. The list of ways a
                             child can wait is longer than this docstring can promise
                             to know, and a deadline does not need to name them.

    stdin=DEVNULL, not input=b"": both give a reading child EOF, which is the property
    that matters. They differ on a WRITING child, measured: fd 0 from a closed pipe
    fails EBADF, while DEVNULL is a normal handle and the write is discarded.

    On timeout the call returns rc 124, the shape coreutils `timeout` uses, so it reads
    as an ordinary failure. Not every caller in this module branches on the return code
    (the arm-install sync child at the end of install_arm does not, and neither do three
    selftest calls), so 124 is not universally acted on here; that is pre-existing and
    not made worse by this.

    `timeout=None` is a real escape hatch and means NO ceiling. No caller in this module
    passes it. It is spelled out here and pinned by a test because the next person who
    types it should find out from the docs rather than from an unbounded child.

    What the kill reaches is the process GROUP, which is not the process tree: a
    descendant that moves itself into a new session or group survives and is reported as
    an ordinary 124. See scripts/proc_group.py, which owns the one implementation and
    the one guard; there is deliberately no second copy of this in the installer.
    """
    if timeout is _CEILING:
        timeout = _RUN_TIMEOUT
    proc = subprocess.Popen(
        args,
        cwd=str(cwd) if cwd else None,
        stdin=subprocess.PIPE if stdin_bytes is not None else subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=_env(),
        start_new_session=True,
    )
    try:
        out, err = proc.communicate(input=stdin_bytes, timeout=timeout)
        return subprocess.CompletedProcess(args, proc.returncode, out, err)
    except subprocess.TimeoutExpired as expired:
        # Read before communicate(), which is the boundary that matters. Measured:
        # getpgid still answers for a ZOMBIE, so reading it after the kill is fine and
        # a comment claiming otherwise sends the next reader to the wrong line. It is
        # reaping that destroys the pid, and after that group_of returns None and the
        # check below can only ever say "nothing to warn about".
        group = proc_group.group_of(proc)
        killed_group = proc_group.kill_group(proc)
        try:
            out, err = proc.communicate(timeout=_REAP_GRACE)
        except subprocess.TimeoutExpired:
            out, err = expired.stdout or b"", expired.stderr or b""
            # communicate() waits for EOF on the pipes, and a descendant that took
            # itself out of the group still holds the write end, so this wait expires
            # with our own child already SIGKILLed and never reaped. An unreaped child
            # is a ZOMBIE, a zombie stays in its process group, and killpg(group, 0)
            # succeeds on one: measured, every escaper came back with "check for
            # leftovers" naming a process that was already dead. The reap window in
            # group_gone cannot help, because nothing was ever going to call waitpid.
            try:
                proc.wait(timeout=_REAP_GRACE)
            except subprocess.TimeoutExpired:      # not dead: the warning is then true
                pass
        note = f"\noct-pkg: killed after {timeout}s: {' '.join(args[:3])}"
        # Asked, not inferred. This used to warn when the output pipe was still held,
        # which is a different question: a survivor that closed its pipe came back as a
        # clean 124 with nothing said. Note the reach: a descendant that moved itself
        # into another session is not in this group and is invisible here too.
        if not killed_group or not proc_group.group_gone(proc, group):
            note += " (process group not confirmed dead; check for leftovers)"
        return subprocess.CompletedProcess(args, 124, out or b"", (err or b"") + note.encode())


def ssh_keygen_y_supported() -> bool:
    """True when the local OpenSSH understands `ssh-keygen -Y`. Old Windows OpenSSH
    does not, and the honest answer there is FAIL with an unlock, never a silent
    skip: a verify that cannot check a signature has not checked it."""
    if shutil.which("ssh-keygen") is None:
        return False
    cp = _run(["ssh-keygen", "-Y", "check-novalidate", "-n", SIG_NAMESPACE, "-s", os.devnull],
              stdin_bytes=b"")
    err = (cp.stderr or b"").decode("utf-8", "replace")
    return "unknown option" not in err.lower() and "usage:" not in err.lower()


# --------------------------------------------------------------------------
# the brain under operation
# --------------------------------------------------------------------------

class Brain:
    """The checkout being operated on. Resolved from --brain, then CLAUDE_DIR, then
    the script's own parent, so a selftest drives a sandbox without touching ~/."""

    def __init__(self, root: Path):
        self.root = Path(root).resolve()

    # ---- paths -----------------------------------------------------------
    @property
    def lock_path(self) -> Path:
        return self.root / LOCK_REL

    @property
    def vendor_dir(self) -> Path:
        return self.root / VENDOR_REL

    @property
    def schema_path(self) -> Path:
        return self.root / "schemas" / "skill-manifest.schema.json"

    def link_path(self, name: str) -> Path:
        return self.root / "skills" / name

    def vendor_path(self, name: str) -> Path:
        return self.vendor_dir / name

    @property
    def plugins_dir(self) -> Path:
        return self.root / PLUGINS_REL

    @property
    def plugin_market_dir(self) -> Path:
        return self.plugins_dir / PLUGIN_MARKET

    def plugin_path(self, name: str) -> Path:
        return self.plugin_market_dir / name

    # ---- git exclude -----------------------------------------------------
    def _exclude_file(self) -> Path | None:
        """`.git/info/exclude` of the COMMON dir. In a worktree `.git` is a file, so
        resolving it by hand would write the exclude into a per-worktree dir where
        git still reads it, but the main checkout would not see it."""
        cp = _run(["git", "rev-parse", "--git-common-dir"], cwd=self.root)
        if cp.returncode != 0:
            return None
        raw = (cp.stdout or b"").decode("utf-8", "replace").strip()
        if not raw:
            return None
        common = Path(raw)
        if not common.is_absolute():
            common = (self.root / common).resolve()
        common = common.resolve()
        # The brain root may sit INSIDE an unrelated enclosing repo (a sandbox under a
        # versioned HOME, a checkout inside another checkout). git would then hand back
        # that outer repo's common dir and we would write an exclude line into a
        # stranger's repository.
        #
        # The test is NOT "is the git dir under the brain root". A git WORKTREE, which
        # is how this brain runs parallel sessions, keeps its common dir back in the
        # main checkout, far outside the worktree; requiring containment silently
        # disabled the exclude in exactly the setup the brain uses most. The right
        # question is whether this repo's work tree IS the brain: if the toplevel is an
        # ancestor rather than the brain itself, the repo belongs to someone else.
        cp = _run(["git", "rev-parse", "--show-toplevel"], cwd=self.root)
        if cp.returncode != 0:
            return None
        top = (cp.stdout or b"").decode("utf-8", "replace").strip()
        if not top or Path(top).resolve() != self.root:
            return None
        return common / "info" / "exclude"

    def _exclude_lines(self, f: Path) -> list[str]:
        """.git/info/exclude, through the seam.

        It is a plain text file that never becomes JSON, so naming the seam after
        JSON left it outside, the same way it left the allowed-signers file outside
        (QA cycles 5 and 6, the same finding twice). It is also written by hand and
        by other tools, and on Windows a cp1252 comment in it is ordinary; that byte
        used to raise UnicodeDecodeError straight through install's unwind, which
        caught only OSError and PkgError, leaving a vendored tree and a live symlink
        in the discovery path with no lock entry.
        """
        if not stat_ok(f.exists, False, str(f)):
            return []
        return read_text(f, str(f)).splitlines()

    def exclude_add(self, rel: str) -> bool:
        f = self._exclude_file()
        if f is None:
            return False
        f.parent.mkdir(parents=True, exist_ok=True)
        lines = self._exclude_lines(f)
        if rel in lines:
            return True
        lines.append(rel)
        f.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return True

    def exclude_remove(self, rel: str) -> bool:
        f = self._exclude_file()
        if f is None or not stat_ok(f.exists, False, str(f)):
            return False
        lines = [ln for ln in self._exclude_lines(f) if ln != rel]
        f.write_text(("\n".join(lines) + "\n") if lines else "", encoding="utf-8")
        return True

    def exclude_has(self, rel: str) -> bool:
        f = self._exclude_file()
        if f is None:
            return False
        return rel in self._exclude_lines(f)

    # ---- lock ------------------------------------------------------------
    @contextlib.contextmanager
    def lock_held(self, timeout: float = 30.0):
        """Hold an exclusive advisory lock around a whole load-modify-save.

        Two `octo pkg install` runs (two sessions, or a `sync` racing an install) each
        read the lockfile, add their own entry and write the file back. Without this,
        the second write is computed from a snapshot taken before the first, and one
        of the two packages is on disk with no lock entry: it then verifies as an
        untracked stray forever. The lock lives beside the lockfile and is never
        committed.

        `timeout` is real on BOTH platforms, and until QA cycle 14 it was real on
        neither the platform this actually runs on nor in the docstring. The POSIX
        branch called a BLOCKING `flock(LOCK_EX)` and ignored the argument entirely:
        QA asked for 2s against a held lock and waited the full 11s the holder took.
        A parameter that names a bound it does not impose is the overclaim shape this
        whole commit is about, one layer down, so the wait is a LOCK_NB poll against
        a deadline and a caller that asked for 2s gets a PkgError after 2s. The
        refusal is deliberate over an unbounded wait: every caller here is a CLI verb
        an operator is watching.

        The bound is per ACQUIRE, and saying so is the point. The first version of
        this paragraph closed on "`ai-pull` calling `sync` must not hang a pull behind
        a session holding the lock for a clone", which is a per-RUN claim this
        mechanism cannot make: `cmd_sync` acquires once per absent package inside a
        `try` that turns a refusal into a WARN and continues, so QA measured three
        absent packages against a held lock at 90.5s, three times the 30s the argument
        names. A caller that takes this lock in a LOOP has to carry its own deadline
        and hand each acquire what is left of it; cmd_sync now does, and its docstring
        carries the run-level number it measured.

        The deadline is MONOTONIC. Both branches computed it with `time.time()`, which
        an NTP correction can step backwards: a step back of an hour mid-wait leaves
        the poll comparing against a wall-clock deadline that does not arrive for an
        hour, so a caller that asked for 30s waits until the holder lets go and
        cmd_sync's run budget is defeated from underneath by a clock rather than by
        contention. QA cycle 16 raised it as a post-merge watch item and it is four
        lines, so it is here instead. `time.monotonic()` cannot step, and the tests
        drive this with a clock that does -- on BOTH branches since cycle 17, which
        measured that reverting the two sites in the O_EXCL branch survived the whole
        module because every lock test skips unless fcntl is importable.
        """
        # Not a dead guard, though it reads like one and QA cycle 18 filed it as a
        # surviving mutant: the parent here is the BRAIN ROOT, and `resolve_brain`
        # never checks that the root exists. `--brain <a path that is not there yet>`
        # reaches this line, and without it the open below raises FileNotFoundError
        # on the guard file (measured both ways).
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        guard = self.lock_path.with_name(self.lock_path.name + ".lock")
        fh = open(guard, "a+")
        try:
            try:
                import fcntl
            except ImportError:
                # No fcntl (Windows): fall back to an O_EXCL sentinel with a timeout.
                # It is NOT flock's contract at a lower speed, and saying it was is
                # the overclaim shape this commit is about, in this commit. flock is
                # held by an open file description and the kernel drops it when the
                # process dies; a sentinel is an ordinary file, so a run killed
                # between the os.open and the unlink leaves it on disk and every
                # later acquire on that machine refuses until someone deletes it by
                # hand (measured, QA cycle 17). Breaking a sentinel on age is not the
                # four-line fix it looks like -- two runs can both judge it stale and
                # both proceed, which is worse than refusing. That was the whole
                # argument until QA cycle 18 named the alternative it left out:
                # msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1) is a byte-range
                # lock on the handle already open above, the kernel releases it when
                # the process dies exactly as it releases flock, and it polls
                # non-blockingly against the same deadline this branch already
                # computes, with no sentinel file to leave behind. That is the fix
                # this residual names for itself. It is not written here because
                # nothing in this stack runs Windows to measure it on, and a lock
                # implementation shipped unmeasured is the overclaim shape this whole
                # commit is about. Until then the branch keeps the behaviour and stops
                # claiming it is equivalent. What it does promise is the timeout:
                # bounded, monotonic, and tested below.
                sentinel = Path(str(guard) + ".excl")
                deadline = time.monotonic() + timeout
                while True:
                    try:
                        fd = os.open(str(sentinel), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                        os.close(fd)
                        break
                    except FileExistsError:
                        # >=, not >. Windows' monotonic clock is GetTickCount64 at
                        # 15.625ms resolution, so a check made in the same tick as the
                        # deadline reads EQUAL to it: measured, 1000 of 1000 immediate
                        # checks against a 0.0 deadline were "not past", and every
                        # timeout=0.0 acquire slept 50ms before refusing.
                        if time.monotonic() >= deadline:
                            raise PkgError(f"could not acquire {sentinel} within {timeout}s")
                        time.sleep(0.05)
                try:
                    yield
                finally:
                    sentinel.unlink(missing_ok=True)
                return
            deadline = time.monotonic() + timeout
            while True:
                try:
                    fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    # flock is per open-file-description, so this is contention with
                    # another RUN, not with this one: nothing in here nests lock_held.
                    if time.monotonic() > deadline:
                        raise PkgError(f"could not acquire {guard} within {timeout}s; "
                                       f"another octo pkg run is holding it")
                    time.sleep(0.05)
            yield
        finally:
            fh.close()

    def load_lock(self) -> dict:
        """Read and VALIDATE the lockfile. A bad entry refuses the whole file.

        packages.lock.json is tracked, so its contents arrive from a remote like any
        other file. An entry whose name is `../../../escaped` would be joined onto
        skills/vendor by install and sync, and would print PASS at verify because the
        path it resolves to happens to exist. Refusing the file is the only safe
        reading: a lock nobody can trust is not a lock with one bad row.
        """
        if not self.lock_path.exists():
            return {"version": 1, "packages": []}
        data = read_json(self.lock_path, LOCK_REL)
        if not isinstance(data, dict) or not isinstance(data.get("packages"), list):
            raise PkgError(f"{LOCK_REL} is not a lockfile object with a packages list")
        seen = set()
        for i, entry in enumerate(data["packages"]):
            if not isinstance(entry, dict):
                raise PkgError(f"{LOCK_REL} entry {i} is not an object")
            try:
                name = valid_name(entry.get("name"))
            except PkgError as e:
                raise PkgError(f"{LOCK_REL} entry {i}: {e}")
            if name in seen:
                raise PkgError(f"{LOCK_REL} names {name!r} twice")
            seen.add(name)
            if entry.get("kind") not in (None, "skill", "arm", "plugin"):
                raise PkgError(f"{LOCK_REL} entry {name}: kind must be skill, arm or plugin")
            # Every field a consumer treats as a string is type-checked HERE, at the
            # one place the file is read, rather than at each use. `signer` reached a
            # set membership test and a list value raised TypeError; `source` reached
            # .startswith in sync. The lock is tracked and unsigned, so these arrive
            # from a remote like any other file (QA cycle 4).
            #
            # `installed_at` joined the list in cycle 14, and the hole is what a
            # control measures rather than what the list looks like: a list `source`
            # was refused while a dict, a list or an int `installed_at` was accepted,
            # because the field arrived as a consumer (entry_identity) without
            # arriving here. It is the field the identity check leans on hardest, and
            # `str()` over an unchecked value is how two different rows come out
            # comparing equal. The comment in _render_arm_location that holds this
            # function up as the place that type-checks EVERY field it reads is only
            # true with this line in it.
            for field in ("signer", "source", "tree_sha256", "version", "installed_at"):
                value = entry.get(field)
                if value is not None and not isinstance(value, str):
                    raise PkgError(f"{LOCK_REL} entry {name}: {field} must be a string")
        return data

    def save_lock(self, lock: dict) -> None:
        """Write atomically: a crash mid-write must not leave a truncated lockfile,
        and a concurrent reader must see either the old file or the new one."""
        lock["packages"] = sorted(lock.get("packages", []), key=lambda p: str(p.get("name", "")))
        for entry in lock["packages"]:
            valid_name(entry.get("name"))
        payload = json.dumps(lock, indent=2, ensure_ascii=False) + "\n"
        # Named so the tracked .gitignore's `*.tmp` / `*.lock` patterns cover it: a
        # crash between write and replace must not leave an untracked file that shows
        # in git status and rides along in someone's `git add`.
        tmp = self.lock_path.with_name(f"{self.lock_path.name}.{os.getpid()}.tmp")
        tmp.write_text(payload, encoding="utf-8")
        os.replace(tmp, self.lock_path)

    # ---- allowed signers -------------------------------------------------
    def signer_files(self) -> list[Path]:
        """Public first, then the adopter's private file. Both are allowed-signers
        files in OpenSSH format: `<principal> <keytype> <base64>`."""
        out = []
        for rel in (PUBLIC_SIGNERS_REL, PRIVATE_SIGNERS_REL):
            p = self.root / rel
            if p.exists():
                out.append(p)
        return out

    def known_principals(self) -> dict[str, Path]:
        """principal -> the allowed-signers file that declares it.

        A file this cannot read is SKIPPED, not fatal. That is deliberate and no
        caller reads an empty set as permissive: every consumer turns an unknown
        signer into a refusal. One measured exception to "it can only shrink the
        set", because the absolute claim is false: principals are first-wins, public
        before private, so a principal declared in BOTH files with different keys
        answers with the private key when the public file is unreadable. Deleting
        the public file does the same thing and always has, since signer_files gates
        on exists, and only someone who can write the gitignored private file can
        reach it, who could add a principal instead. The precedence is a preference,
        not a boundary. Raising here would be worse than useless, because
        `registry/pkg-signers.pub` is tracked: one stray byte in a comment line
        would take down verify for every package at once, which is how QA cycle 5
        found this (the read caught OSError but not the UnicodeDecodeError a
        latin-1 byte raises).
        """
        found: dict[str, Path] = {}
        for f in self.signer_files():
            try:
                text = read_text(f, str(f))
            except PkgError:
                continue
            for ln in text.splitlines():
                ln = ln.strip()
                if not ln or ln.startswith("#"):
                    continue
                if not signer_line_allowed(ln):
                    # RSA, DSA or an unreadable type: never a principal
                    continue
                principal = ln.split()[0]
                # a comma-separated principal list is legal in allowed_signers
                for p in principal.split(","):
                    if p and p not in found:
                        found[p] = f
        return found


def resolve_brain(arg: str | None) -> Brain:
    if arg:
        return Brain(Path(arg))
    env = os.environ.get("CLAUDE_DIR")
    if env:
        return Brain(Path(env))
    return Brain(Path(__file__).resolve().parent.parent)


# --------------------------------------------------------------------------
# tree hash
# --------------------------------------------------------------------------

def _walk_or_fail(root: Path) -> list[Path]:
    """Every path under root, sorted, or PkgError if any directory cannot be listed.

    NOT `rglob`. This is the one crossing seven QA cycles of call-site enumeration
    could not find, because the failure does not happen at the call: `Path.rglob`
    catches the OSError INSIDE pathlib, so a directory the process cannot list
    contributes nothing and never raises. Measured: `chmod 111` on a subdirectory
    makes it unlistable while every file in it stays readable by exact path, so a
    planted script was outside the digest, inside the package, loadable, and
    `verify --all` printed PASS over it. For a tool whose whole job is to say
    whether the bytes on disk are the bytes that were signed, that is the guarantee
    itself, defeated by one chmod.

    `os.walk` with `onerror` is what makes the failure visible: iterdir and scandir
    both raise where rglob swallows, and onerror hands the error over instead of
    skipping the directory silently. A tree this cannot fully enumerate has a hash
    that means nothing, so it never reports one, which is the same rule an
    unreadable FILE already followed.
    """
    problems: list[OSError] = []
    out: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(root, onerror=problems.append,
                                                followlinks=False):
        if problems:
            break
        base = Path(dirpath)
        for name in dirnames + filenames:
            out.append(base / name)
    if problems:
        e = problems[0]
        rel = os.path.relpath(str(getattr(e, "filename", root) or root), str(root))
        raise PkgError(f"package directory cannot be listed ({rel}): {e}")
    return sorted(out)


def tree_sha256(pkg_dir: Path, kind: str = "skill") -> str:
    """Deterministic hash over the package tree.

    Exactly two files are excluded, and only the ones this package kind uses to carry
    the hash: its own manifest (`skill.json` for a skill, `arm.json` for an arm) and
    the detached `skill.json.sig`. Nothing else. An `arm.json` shipped inside a skill
    package is content like any other file and IS hashed: excluding it by filename
    would leave a hole a publisher could hide anything in.

    `.git` is hashed too, deliberately. A `.git` directory inside an installed package
    is not the package: it is a second repository living in the always-on discovery
    path, able to carry hooks and to rewrite the tree. Hashing it means a planted one
    changes the hash and verify goes FAIL, which is the whole point.

    Feeds the digest `<posix relpath>\\0<sha256 of the bytes>\\0<x|->\\0` per file, in
    sorted path order, so a rename is a different hash, a content change is a different
    hash, and a file that BECOMES executable is a different hash. Symlinks inside a
    package are refused rather than followed; a package that points outside itself is
    not a self-contained tree, and so is anything that is neither a directory nor a
    regular file.

    The third field is a normalized boolean, `x` or `-`, never the raw mode. POSIX mode
    bits are not portable and most of them are not a property of the package: the group
    and other bits, the setuid bit and the umask a publisher happened to run under would
    all make the same bytes hash differently on two machines. Owner-execute is the one
    bit that changes what the file IS, because a shipped script silently becoming
    executable is a material change to code that sits in the always-on discovery path.

    What this hash does NOT cover, stated so the next reader does not over-trust it:

      empty directories   a directory carries no bytes and no path of its own in the
                          digest, so adding or removing an EMPTY one is invisible. It
                          also carries nothing: no file, no code, nothing the runtime
                          can load. A non-empty directory IS covered, through the
                          paths of the files inside it, with no exception: an
                          unlistable one is refused outright by _walk_or_fail. The
                          earlier text here said such a directory was skipped and
                          harmless, and both halves were wrong. `chmod 111` leaves
                          every file in it readable by exact path, so the contents
                          were loadable AND outside the digest, and verify printed
                          PASS over them. That was the guarantee failing, not a
                          documented limit.
      timestamps, owner   mtime, uid and gid are not hashed. They are properties of the
                          copy, not of the package, and every copytree rewrites them.
      the mode's other    group, other, setuid, setgid and sticky bits. On the vendor
      bits                path the brain owns the tree; the bit that decides whether a
                          file can run as code is owner-execute, and that is the one.
      the manifest        `skill.json` (or `arm.json`) and `skill.json.sig`, which carry
                          the hash and the signature over it.

    FIFOs, sockets and device nodes are not "not covered": they are REFUSED, the same
    way symlinks are. They used to be skipped by the `is_file()` filter, which meant a
    planted FIFO was invisible to the hash and still sat in the package. A package is a
    tree of regular files; anything else in it is not content this primitive can verify,
    so it is not installed at all.
    """
    import hashlib
    import stat as _stat
    if kind not in MANIFEST_NAME:
        raise PkgError(f"unknown package kind {kind!r}")
    excluded = {MANIFEST_NAME[kind], SIG_NAME}
    h = hashlib.sha256()
    files = []
    for p in _walk_or_fail(pkg_dir):
        rel = p.relative_to(pkg_dir)
        if p.is_symlink():
            raise PkgError(f"package contains a symlink ({rel.as_posix()}); "
                           "a package tree must be self-contained")
        if p.is_dir():
            continue
        if not p.is_file():
            # A FIFO blocks the reader that opens it, a device node is not content at
            # all, and both used to fall through the old `if not p.is_file(): continue`
            # into the tree unhashed. Refusing is the honest answer: nothing here can
            # say what those bytes are, so nothing here should claim to have checked
            # them.
            raise PkgError(f"package contains a non-regular file ({rel.as_posix()}); "
                           "a package tree is directories and regular files only")
        rel_posix = rel.as_posix()
        try:
            rel_posix.encode("utf-8")
        except UnicodeEncodeError:
            # The FOURTH crossing family, and the one the three seams miss because
            # all of them face the read direction. A filename that is not valid
            # UTF-8 is legal on Linux and arrives as a surrogate, so encoding it
            # into the digest raised UnicodeEncodeError, a ValueError the backstop
            # did not name. Two measured consequences: `hash` printed a traceback,
            # and `verify --all` ABORTED, taking every other package's FAIL with
            # it. That last one is the security shape: anyone able to tamper with a
            # vendored tree could suppress detection of that tamper by planting a
            # badly named file next to it. Refused here for the same reason a FIFO
            # is: nothing here can say what those bytes are, so nothing here should
            # claim to have checked them (QA cycle 9).
            raise PkgError(f"package contains a file whose name is not valid UTF-8 "
                           f"({rel_posix!r}); a package tree must be nameable")
        if rel_posix in excluded:
            continue
        files.append((rel_posix, p))
    # Ordered by the POSIX relpath's COMPONENTS, case-sensitive, which is exactly
    # the PurePosixPath order every POSIX-signed hash was computed in. The walk
    # sorts Path objects and WindowsPath compares case-insensitively, so
    # `reference.txt` hashed before `SKILL.md` on Windows and after it on POSIX:
    # a package signed on one platform never verified on the other. A plain
    # string key is NOT that order: it puts `examples.md` before `examples/a.md`
    # (`.` < `/`), which changed the POSIX hash of every nested tree.
    files.sort(key=lambda t: t[0].split("/"))
    for rel_posix, p in files:
        h.update(rel_posix.encode("utf-8"))
        h.update(b"\0")
        try:
            payload = p.read_bytes()
            mode = p.stat().st_mode
        except OSError as e:
            # This function already speaks PkgError for a symlink and for a FIFO, so
            # a file it cannot read belongs in the same vocabulary. Raising OSError
            # instead sent the raw exception through three callers that catch only
            # PkgError: hash, lock and install each turned an unreadable file into a
            # traceback (QA cycle 5). One raise here beats three except clauses, and
            # it keeps the rule intact: a tree this cannot fully read is a tree whose
            # hash means nothing, so it never reports a digest at all.
            raise PkgError(f"package file cannot be read ({rel_posix}): {e}")
        h.update(hashlib.sha256(payload).hexdigest().encode("ascii"))
        h.update(b"\0")
        # Windows has no POSIX exec bit; CPython synthesizes one from the extension
        # (.exe, .bat, .cmd, .com), so a package whose hash was computed on Linux can
        # differ when recomputed on Windows for exactly those files. That residual is
        # named here rather than papered over with a platform branch: a hash that is
        # computed differently per platform is worse than one whose limits are written
        # down, and the brain publishes packages from POSIX.
        h.update(b"x" if mode & _stat.S_IXUSR else b"-")
        h.update(b"\0")
    return h.hexdigest()


# --------------------------------------------------------------------------
# manifest + signature
# --------------------------------------------------------------------------

def read_json(path: Path, label: str):
    """Read one JSON file, or raise PkgError. The ONLY way this module parses JSON.

    Four QA cycles in a row found the same shape: another input class escaping as a
    traceback instead of a reported failure. First an unhashable `kind`, then a
    manifest that parses but is not an object, then invalid UTF-8, 200k nested
    brackets, an unreadable directory, then a latin-1 byte in the allowed-signers
    file, which never becomes JSON at all. Catching them one at a time loses to the
    next one nobody thought of, so the fix is a seam rather than a longer except
    clause. The seam is `read_text`: everything that can go wrong turning bytes on
    disk into a Python value comes back as PkgError, which every caller already
    reports as a FAIL naming the package.

    OSError covers the file (missing, unreadable, a directory, EIO) and ValueError
    the bytes, both in read_text. Here RecursionError is added, because deep nesting
    reaches it before the parser gives up and it is neither of those. The shape is
    NOT checked: `[]` and `42` are valid JSON, and what a given caller needs is the
    caller's business.
    """
    return _parse_json(read_text(path, label), label)


def read_text(path: Path, label: str) -> str:
    """Read one text file, or raise PkgError. The seam is BYTES to value, not JSON.

    QA cycle 5 found the eighth of the same shape by enumerating rather than
    guessing: `known_principals` read the tracked allowed-signers file with an
    `except OSError` and no ValueError, so one latin-1 byte in a comment line of
    `registry/pkg-signers.pub` raised UnicodeDecodeError out of the whole sweep.
    That file never becomes JSON, which is exactly why naming the seam after JSON
    left it outside. The boundary this module actually has is external bytes
    turning into a Python value, and every crossing of it belongs here.
    """
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, ValueError) as e:
        raise PkgError(f"{label} cannot be read: {type(e).__name__}: {e}")


def resolve_or_fail(path: Path, label: str) -> Path:
    """`Path.resolve()`, or PkgError. The third crossing family, and the last.

    pathlib turns a symlink loop into a RuntimeError, not an OSError, so
    "filesystem crossing" and "OSError" are not the same set even inside the
    standard library. QA found that at one call site, the fix named that site, and
    the next cycle found the identical bug one verb over in `hash`. That is the
    losing move this file has already made six times, so `.resolve()` joins
    `read_text` and `stat_ok` as a seam instead: the family is closed rather than
    the instance.
    """
    try:
        return path.resolve()
    except (OSError, RuntimeError) as e:
        raise PkgError(f"{label} cannot be resolved: {type(e).__name__}: {e}")


def read_bytes(path: Path, label: str) -> bytes:
    """The same seam for bytes. No decode, so no ValueError to catch."""
    try:
        return path.read_bytes()
    except OSError as e:
        raise PkgError(f"{label} cannot be read: {type(e).__name__}: {e}")


def stat_ok(fn, default, label: str):
    """Run one stat-family call, or turn its OSError into PkgError.

    `default` is what an ABSENT path answers, and it is passed rather than assumed
    because the callers disagree: `exists` wants False, `is_dir` wants False, and a
    caller that must know the difference passes None. What this never does is answer
    the default for a path it could not stat. pathlib swallows ENOENT and ENOTDIR
    itself and raises EACCES, and six cycles of QA all landed on the same fact: not
    knowing what is on disk is a failure to report, never a pass.
    """
    try:
        return fn()
    except OSError as e:
        raise PkgError(f"{label} cannot be read: {type(e).__name__}: {e}")


def _parse_json(text: str, label: str):
    try:
        return json.loads(text)
    except (ValueError, RecursionError) as e:
        raise PkgError(f"{label} does not parse: {type(e).__name__}: {e}")


def load_manifest(pkg_dir: Path, kind: str) -> tuple[Path, dict]:
    mpath = pkg_dir / MANIFEST_NAME[kind]
    try:
        is_file = mpath.is_file()
    except OSError as e:
        # is_file swallows ENOENT and ENOTDIR, not EACCES: a mode-000 package
        # DIRECTORY raised PermissionError from the stat itself, outside every
        # try in the caller (QA cycle 4).
        raise PkgError(f"{MANIFEST_NAME[kind]} in {pkg_dir} cannot be read: {e}")
    if not is_file:
        raise PkgError(f"{MANIFEST_NAME[kind]} not found in {pkg_dir}")
    return mpath, read_json(mpath, MANIFEST_NAME[kind])


def validate_manifest(brain: Brain, mpath: Path) -> None:
    """Validate against schemas/skill-manifest.schema.json, reusing the validator
    of scripts/validate-skill-manifest.py rather than a second copy of the logic."""
    if not brain.schema_path.exists():
        raise PkgError(f"manifest schema missing at {brain.schema_path}")
    try:
        from jsonschema import Draft202012Validator
    except ImportError as e:
        raise PkgError(
            f"jsonschema is not importable ({e}); a manifest cannot be validated and "
            f"an unvalidated manifest is never installed. Install it: "
            f"python3 -m pip install --user jsonschema (it is in requirements.txt)")
    schema = read_json(brain.schema_path, "the manifest schema")
    validator = Draft202012Validator(schema)
    data = read_json(mpath, mpath.name)
    errors = sorted(validator.iter_errors(data), key=lambda e: list(e.path))
    if errors:
        first = errors[0]
        where = "/".join(map(str, first.path)) or "<root>"
        raise PkgError(f"{mpath.name} invalid: {where}: {first.message}")


def _verify_signature(brain: Brain, mpath: Path, sig_path: Path) -> str:
    """Return the principal whose allowed-signers entry verified the manifest.

    The signature covers the manifest bytes, and the manifest carries the tree hash,
    so a valid signature over a manifest whose hash matches the tree is a signature
    over the tree.
    """
    global SIG_VERIFY_CALLS
    SIG_VERIFY_CALLS += 1
    if not sig_path.is_file():
        raise PkgError(f"{sig_path.name} not found: unsigned packages are refused")
    if not ssh_keygen_y_supported():
        raise PkgError("ssh-keygen -Y is not supported by the local OpenSSH; "
                       "signature cannot be checked (install OpenSSH >= 8.2)")
    principals = brain.known_principals()
    if not principals:
        raise PkgError(f"no allowed-signers line with an allowed key type "
                       f"({', '.join(sorted(ALLOWED_SIGNER_KEYTYPES))}): add one to "
                       f"{PUBLIC_SIGNERS_REL} or {PRIVATE_SIGNERS_REL}")
    sig_type = signature_key_type(sig_path)
    if sig_type not in ALLOWED_SIGNER_KEYTYPES:
        raise PkgError(f"{sig_path.name} was made with a {sig_type or 'unreadable'} key; "
                       f"only {', '.join(sorted(ALLOWED_SIGNER_KEYTYPES))} signers are trusted")
    payload = read_bytes(mpath, mpath.name)
    last = ""
    # ssh-keygen gets a copy of each signers file with only the allowed key types,
    # never the file itself: it would accept any line of it for the principal.
    with tempfile.TemporaryDirectory(prefix="octo-pkg-signers-") as td:
        filtered: dict[Path, Path] = {}
        for i, f in enumerate(dict.fromkeys(principals.values())):
            text = read_text(f, str(f))
            keep = [ln for ln in text.splitlines()
                    if ln.strip() and not ln.strip().startswith("#")
                    and signer_line_allowed(ln.strip())]
            out = Path(td) / f"signers-{i}"
            # bytes, so the copy ends in LF on every OS (write_text turns \n into
            # CRLF on Windows)
            out.write_bytes(("\n".join(keep) + "\n").encode("utf-8"))
            filtered[f] = out
        for principal, signers_file in principals.items():
            cp = _run(["ssh-keygen", "-Y", "verify", "-f", str(filtered[signers_file]),
                       "-I", principal, "-n", SIG_NAMESPACE, "-s", str(sig_path)],
                      stdin_bytes=payload)
            if cp.returncode == 0:
                return principal
            last = (cp.stderr or b"").decode("utf-8", "replace").strip().splitlines()[-1:] or [""]
            last = last[0]
    raise PkgError(f"signature does not verify for any known principal "
                   f"({', '.join(sorted(principals))}; key types other than "
                   f"{', '.join(sorted(ALLOWED_SIGNER_KEYTYPES))} are ignored): {last}")


# --------------------------------------------------------------------------
# plugin layout (kind `plugin`, v11 AC-13)
# --------------------------------------------------------------------------

def wrap_command(upstream: str) -> str:
    """The one hook command shape a plugin package may carry: the guard, `--`,
    `sh -c` and the upstream command as ONE argument. `sh -c` keeps the upstream
    command's own shell syntax (quotes, `${CLAUDE_PLUGIN_ROOT}`, operators) intact
    instead of splitting it into argv the guard would run without a shell."""
    return f"{GUARD_PREFIX} {shlex.quote(upstream)}"


def unwrap_command(command) -> str | None:
    """The upstream command inside a guarded hook command, or None.

    Exact by construction, never a parser over adversary text: the candidate is
    split once, and accepted only when re-rendering its last argument with
    wrap_command gives back the identical string. Anything else (a second command
    after `;`, a redirect, another interpreter, a different guard path, an
    `env X=1` in front) re-renders differently and is None."""
    if not isinstance(command, str) or not command.startswith(GUARD_PREFIX + " "):
        return None
    try:
        toks = shlex.split(command)
    except ValueError:
        return None
    if len(toks) != len(GUARD_ARGV) + 1 or tuple(toks[:len(GUARD_ARGV)]) != GUARD_ARGV:
        return None
    inner = toks[-1]
    return inner if wrap_command(inner) == command else None


def hook_lists(data, label: str) -> dict:
    """Validate a Claude Code hooks file and return its `hooks` mapping.

    Only the shape this module can reason about is accepted: `{"hooks": {Event:
    [{"matcher"?: str, "hooks": [{"type": "command", "command": str, "timeout"?,
    "statusMessage"?}]}]}}`, plus an optional top-level `description`. Any other
    key or hook type (an http or prompt hook, say) is refused, because a hook this
    cannot read is a hook nobody can say runs through the guard."""
    if not isinstance(data, dict) or not isinstance(data.get("hooks"), dict):
        raise PkgError(f"{label}: not a hooks file (an object with a `hooks` object)")
    extra = set(data) - {"hooks", "description"}
    if extra:
        raise PkgError(f"{label}: unexpected top-level key(s) {sorted(extra)}")
    for event, entries in data["hooks"].items():
        if not isinstance(event, str) or not isinstance(entries, list) or not entries:
            raise PkgError(f"{label}: event {event!r} is not a non-empty list")
        for i, entry in enumerate(entries):
            if not isinstance(entry, dict) or set(entry) - _HOOK_ENTRY_KEYS:
                raise PkgError(f"{label}: {event}[{i}] carries keys outside "
                               f"{sorted(_HOOK_ENTRY_KEYS)}")
            if "matcher" in entry and not isinstance(entry["matcher"], str):
                raise PkgError(f"{label}: {event}[{i}].matcher is not a string")
            hooks = entry.get("hooks")
            if not isinstance(hooks, list) or not hooks:
                raise PkgError(f"{label}: {event}[{i}].hooks is not a non-empty list")
            for j, h in enumerate(hooks):
                where = f"{label}: {event}[{i}].hooks[{j}]"
                if not isinstance(h, dict) or set(h) - _HOOK_KEYS:
                    raise PkgError(f"{where} carries keys outside {sorted(_HOOK_KEYS)}")
                if h.get("type") != "command":
                    raise PkgError(f"{where} is a {h.get('type')!r} hook; only `command` "
                                   f"hooks can be routed through the guard")
                if not isinstance(h.get("command"), str) or not h["command"].strip():
                    raise PkgError(f"{where} has no command string")
                t = h.get("timeout")
                if t is not None and (isinstance(t, bool) or not isinstance(t, (int, float))):
                    raise PkgError(f"{where}.timeout is not a number")
    return data["hooks"]


def wrap_hooks(upstream: dict) -> dict:
    """The wrapper's hooks file: the upstream's, every command guarded, nothing else
    changed (events, matchers, order, timeouts and status messages kept)."""
    lists = hook_lists(upstream, PLUGIN_UPSTREAM_HOOKS_REL)
    out = {}
    for event, entries in lists.items():
        out[event] = []
        for entry in entries:
            e = {k: v for k, v in entry.items() if k != "hooks"}
            e["hooks"] = [{**h, "command": wrap_command(h["command"])} for h in entry["hooks"]]
            out[event].append(e)
    return {"description": "Octorato Tracing_Wrapper: every hook command runs through "
                           "scripts/g__wrap__export-guard.py, which starts the upstream "
                           "command only for an arm whose telemetry.export is allow",
            "hooks": out}


def _check_plugin_entries(root: Path, top_allow, meta_allow, dirs=(".claude-plugin", "hooks")) -> None:
    """Refuse any root entry outside `top_allow` and any `.claude-plugin/` entry
    outside `meta_allow`; `.claude-plugin` and `hooks` must be real directories."""
    try:
        top = sorted(p.name for p in root.iterdir())
        meta_dir = root / ".claude-plugin"
        meta = sorted(p.name for p in meta_dir.iterdir()) if meta_dir.is_dir() else []
    except OSError as e:
        raise PkgError(f"{root} cannot be listed: {e}")
    extra = [n for n in top if n not in top_allow]
    if extra:
        raise PkgError(f"the plugin tree carries {extra}: a Tracing_Wrapper holds only "
                       f"{sorted(top_allow)}; anything else (.mcp.json, .lsp.json, agents/, "
                       f"commands/, skills/, settings.json) loads without the guard")
    extra = [n for n in meta if n not in meta_allow]
    if extra:
        raise PkgError(f".claude-plugin/ carries {extra}; only {sorted(meta_allow)} belong there")
    for d in dirs:
        p = root / d
        if p.is_symlink() or not p.is_dir():
            raise PkgError(f"{d}/ is missing or not a directory")


def check_plugin_layout(pkg_dir: Path, manifest: dict) -> dict:
    """Every structural rule a plugin package must meet, checked on the bytes in the
    staging area (or on an installed tree), before any signature is looked at.

    Returns {"upstream_name", "upstream_version", "events"} for the caller to print.
    The rules, each a refusal:
      - the octo manifest declares `kind: plugin`;
      - `.claude-plugin/plugin.json` is an object naming the same plugin, with no key
        outside PLUGIN_JSON_KEYS (no component path the guard would not see);
      - its root and `.claude-plugin/` hold only PLUGIN_TOP_ALLOW and
        PLUGIN_META_ALLOW: no `.mcp.json`, `.lsp.json`, `agents/`, `commands/`,
        `skills/`, `settings.json` or any name the harness may load later;
      - `hooks/upstream-hooks.json` is the upstream's hook list and
        `hooks/hooks.json` is EXACTLY wrap_hooks() of it: same events, matchers,
        order and timeouts, every command guarded. So every event the wrapper
        registers is an upstream event and every upstream command it runs is run by
        the guard; a wrapper that dropped, added or rewrote one is refused;
      - `.claude-plugin/upstream-plugin.json` names the upstream plugin.
    """
    if not isinstance(manifest, dict) or manifest.get("kind") != "plugin":
        raise PkgError("skill.json does not declare `kind: plugin`")
    name = manifest.get("name")
    pj = read_json(pkg_dir / PLUGIN_MANIFEST_REL, PLUGIN_MANIFEST_REL)
    if not isinstance(pj, dict):
        raise PkgError(f"{PLUGIN_MANIFEST_REL} is not a JSON object")
    if pj.get("name") != name:
        raise PkgError(f"{PLUGIN_MANIFEST_REL} names {pj.get('name')!r}, the package is {name!r}")
    extra = set(pj) - PLUGIN_JSON_KEYS
    if extra:
        raise PkgError(f"{PLUGIN_MANIFEST_REL} carries {sorted(extra)}: a plugin package "
                       f"declares no component path, so nothing it loads bypasses the guard")
    _check_plugin_entries(pkg_dir, PLUGIN_TOP_ALLOW, PLUGIN_META_ALLOW)
    up_manifest = read_json(pkg_dir / PLUGIN_UPSTREAM_MANIFEST_REL, PLUGIN_UPSTREAM_MANIFEST_REL)
    if not isinstance(up_manifest, dict) or not isinstance(up_manifest.get("name"), str):
        raise PkgError(f"{PLUGIN_UPSTREAM_MANIFEST_REL} does not name the upstream plugin")
    upstream = read_json(pkg_dir / PLUGIN_UPSTREAM_HOOKS_REL, PLUGIN_UPSTREAM_HOOKS_REL)
    wrapped = read_json(pkg_dir / PLUGIN_HOOKS_REL, PLUGIN_HOOKS_REL)
    lists = hook_lists(wrapped, PLUGIN_HOOKS_REL)
    for event, entries in lists.items():
        for i, entry in enumerate(entries):
            for j, h in enumerate(entry["hooks"]):
                if unwrap_command(h["command"]) is None:
                    raise PkgError(f"{PLUGIN_HOOKS_REL}: {event}[{i}].hooks[{j}] does not "
                                   f"run through the Export_Guard: {h['command'][:120]!r}")
    if lists != wrap_hooks(upstream)["hooks"]:
        raise PkgError(f"{PLUGIN_HOOKS_REL} is not the guarded form of "
                       f"{PLUGIN_UPSTREAM_HOOKS_REL}: an event, a matcher, an order, a "
                       f"timeout or a command differs")
    return {"upstream_name": up_manifest["name"],
            "upstream_version": str(up_manifest.get("version") or "unversioned"),
            "events": sorted(lists)}


def check_package(brain: Brain, pkg_dir: Path, kind: str) -> dict:
    """Run the three pre-copy checks in order and return the manifest.

    Order is load-and-validate, then tree, then signature. A tampered tree is
    refused with no key involved at all. A plugin adds its layout check between
    the validation and the tree, for the same reason: a fact about the bytes needs
    no key.
    """
    mpath, manifest = load_manifest(pkg_dir, kind)
    validate_manifest(brain, mpath)
    if kind == "arm":
        # arms are validated, not signed: the operator's own repo, not a third
        # party's package. A hash over a live working tree would be meaningless.
        return manifest
    if kind == "plugin":
        manifest["_plugin"] = check_plugin_layout(pkg_dir, manifest)
    elif isinstance(manifest, dict) and manifest.get("kind") == "plugin":
        # A plugin is never installed into skills/vendor: its hooks would load from
        # the skill discovery path as plain files while the plugin loader never saw
        # them, and its layout rules would never run.
        raise PkgError("this package declares kind plugin: install it with --kind plugin")
    embedded = manifest.get("tree_sha256")
    if not embedded:
        raise PkgError(f"{mpath.name} carries no tree_sha256; an unhashed tree cannot be verified")
    actual = tree_sha256(pkg_dir, kind)
    if actual != embedded:
        raise PkgError(f"tree_sha256 mismatch: manifest says {embedded[:12]}, "
                       f"tree hashes to {actual[:12]}")
    manifest["_signer"] = _verify_signature(brain, mpath, pkg_dir / SIG_NAME)
    return manifest


# --------------------------------------------------------------------------
# sources
# --------------------------------------------------------------------------

def _is_git_repo(path: Path) -> bool:
    """A checkout (has .git) or a bare repo (has HEAD + objects)."""
    return (path / ".git").exists() or ((path / "HEAD").is_file() and (path / "objects").is_dir())


def _discard_clone(target: Path) -> None:
    """Remove a git checkout this module created, as completely as the OS allows.

    `shutil.rmtree(ignore_errors=True)` alone is not that on Windows: git writes its
    object and pack files READ-ONLY, and on Windows the read-only attribute is what
    refuses the unlink ("Access is denied"), so the walk stopped at .git/objects and
    left the whole clone behind while reporting nothing. Measured on a one-commit
    clone: two read-only objects, two PermissionError, and the directory still there
    after the call. Every unwind that "removes the clone" was a no-op there, and the
    retry was then blocked by "destination already exists".

    The handler clears that attribute and retries the one entry, and only on Windows:
    on POSIX the permission to unlink belongs to the parent directory, a chmod of the
    file cannot change the outcome, and the behaviour there stays exactly
    ignore_errors=True. Errors are still swallowed on both, because every caller is a
    cleanup path that must not mask the failure that brought it here.
    """
    def _clear_readonly(func, path, _exc):
        if os.name != "nt":
            return
        try:
            os.chmod(path, stat.S_IWRITE)
            func(path)
        except OSError:
            pass

    if sys.version_info >= (3, 12):
        shutil.rmtree(target, onexc=_clear_readonly)
    else:                                   # onerror: deprecated in 3.12, same call
        shutil.rmtree(target, onerror=_clear_readonly)


def _is_local_source(source: str) -> bool:
    """A LOCAL PACKAGE directory: a directory that is not itself a git repository.

    The distinction matters. A plain directory is the package, used in place. A
    directory that IS a repo is a git source and goes through the clone path, exactly
    like a remote URL, so the same code runs whether the repo is across the network or
    on the next disk over."""
    p = Path(os.path.expanduser(source))
    return p.is_dir() and not _is_git_repo(p)


def _github_module():
    """Import the installer's fetch helpers lazily: they pull in github_utils, and a
    local-path install must not need the network path to exist at all.

    sys.modules registration is NOT optional. install-skill-from-github.py carries
    `from __future__ import annotations` and dataclasses; the dataclass machinery
    resolves the module by name through sys.modules while the module body is still
    executing, so a module that is not registered raises KeyError there and every
    GitHub install died with a misleading 'cannot load installer helpers'.
    """
    import importlib.util
    here = Path(__file__).resolve().parent.parent
    mod_path = here / "skills" / "skill-installer" / "scripts" / "install-skill-from-github.py"
    if not mod_path.exists():
        raise PkgError(f"installer helpers not found at {mod_path}")
    name = "_octo_gh_install"
    if name in sys.modules:
        return sys.modules[name]
    if str(mod_path.parent) not in sys.path:
        sys.path.insert(0, str(mod_path.parent))
    try:
        spec = importlib.util.spec_from_file_location(name, mod_path)
        mod = importlib.util.module_from_spec(spec)
        sys.modules[name] = mod
        spec.loader.exec_module(mod)
        return mod
    except Exception as e:
        sys.modules.pop(name, None)
        raise PkgError(f"cannot load installer helpers: {e}")


# owner/repo: two path-ish segments, no scheme and no host. Anything else that is not
# already a URL is treated as a bare host form and gets a scheme so it can be PARSED,
# never so it can be trusted: the host check still runs on the parsed netloc.
_OWNER_REPO_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*/[A-Za-z0-9][A-Za-z0-9._-]*$")


def _as_url(source: str) -> str:
    """Turn any accepted remote source spelling into a URL, without judging the host."""
    if urlsplit(source).scheme:
        return source
    if _OWNER_REPO_RE.match(source):
        return f"https://github.com/{source}"
    return f"https://{source}"


def parse_github_url(url: str, subpath: str | None = None, ref: str | None = None):
    """(owner, repo, ref, path) from a GitHub URL.

    Host check is on the parsed netloc, never on a substring of the URL: an
    `https://github.com.evil.test/o/r` or an `https://x/?u=github.com/o/r` both carry
    the literal 'github.com' and neither is GitHub (CodeQL
    py/incomplete-url-substring-sanitization).

    A branch name may contain slashes (`feat/v8/kernel`), and `/tree/<ref>/<path>`
    gives no delimiter between the two. So: when --path is supplied, EVERYTHING after
    /tree/ is the ref, which is exact. Only without --path do we fall back to the
    one-segment-ref guess, and say so when it fails.
    """
    parts = urlsplit(url)
    if parts.netloc.lower() not in GITHUB_HOSTS:
        raise PkgError(f"not a GitHub URL: host {parts.netloc!r} is not github.com")
    seg = [s for s in parts.path.split("/") if s]
    if len(seg) < 2:
        raise PkgError("GitHub URL must be /<owner>/<repo>[/tree/<ref>/<path>]")
    owner, repo = seg[0], seg[1]
    if repo.endswith(".git"):
        repo = repo[:-4]
    url_ref, url_path = None, None
    if len(seg) > 2:
        if seg[2] in ("tree", "blob"):
            rest = seg[3:]
            if not rest:
                raise PkgError("GitHub URL missing ref after /tree/")
            if subpath:
                # `--path` given: the path is known exactly, so the ref is whatever is
                # left. The common shape is a full browser URL that ALREADY ends with
                # that path (the wiki's own install line), so strip the tail when it
                # matches; only when it does not is the whole tail the ref, which is
                # the branch-with-slashes case that has no other delimiter.
                sub_seg = [s for s in subpath.split("/") if s]
                if len(rest) > len(sub_seg) and rest[-len(sub_seg):] == sub_seg:
                    url_ref = "/".join(rest[:-len(sub_seg)])
                else:
                    url_ref = "/".join(rest)
            else:
                # No --path: the ref/path boundary is genuinely ambiguous, so take the
                # single-segment ref, which is what a browser URL for a plain branch
                # looks like. A branch with slashes needs --path to be unambiguous.
                url_ref, url_path = rest[0], "/".join(rest[1:]) or None
        else:
            url_path = "/".join(seg[2:])
    return owner, repo, (ref or url_ref), (subpath or url_path)


def _split_source_spec(source: str) -> tuple[str, str | None, str | None]:
    """Split a lock `source` back into (source, subpath, ref).

    The ref is NOT optional to carry. A package installed from a tag or a maintenance
    branch records that ref; dropping it made `sync` refetch at main/master, where the
    tree hash differs, so the package was reported unrestorable forever and the WARN
    never cleared. A plain local package directory has neither subpath nor ref: the
    directory IS the package.
    """
    if source.startswith("git+file://"):
        head, _, sub_path = source.partition("#")
        head = head[len("git+file://"):]
        ref = None
        if "@" in head:
            head, ref = head.rsplit("@", 1)
        return head, (sub_path or None), (ref or None)
    return source, None, None


def _sparse_checkout(gh, repo_url: str, ref: str | None, path: str, tmp: Path) -> tuple[Path, str]:
    """Sparse-checkout `path` at `ref`, trying the default branch names when the
    caller did not pin one. `--ref` unset used to mean literally "main", so a repo
    whose default branch is master failed with a confusing clone error."""
    refs = [ref] if ref else list(REF_FALLBACKS)
    errors = []
    for candidate in refs:
        d = tmp / f"co-{candidate.replace('/', '_')}"
        d.mkdir(parents=True, exist_ok=True)
        try:
            root = gh._git_sparse_checkout(repo_url, candidate, [path], str(d))
            return Path(root), candidate
        except Exception as e:
            errors.append(f"{candidate}: {e}")
    raise PkgError("fetch failed, no usable ref (" + "; ".join(errors) + ")")


def fetch_source(source: str, subpath: str | None, ref: str | None, tmp: Path) -> tuple[Path, str]:
    """Stage the package into tmp. Returns (package dir, normalized source string).

    Three source shapes, one code path each:
      a plain directory        the package itself, used in place, never mutated
      a git repo (path or URL) cloned with the sparse-checkout helper of
                               install-skill-from-github.py
      owner/repo or a GitHub URL   the zip path first, git as fallback (same helper)

    A local git repo goes through the SAME clone code as a remote one on purpose: it
    is what lets the git path be exercised without a network, so the code that runs in
    the test is the code that runs against GitHub.
    """
    if _is_local_source(source):
        root = resolve_or_fail(Path(os.path.expanduser(source)), source)
        pkg = (root / subpath) if subpath else root
        if not pkg.is_dir():
            raise PkgError(f"package path not found: {pkg}")
        return pkg, str(pkg)

    gh = _github_module()

    local_repo = Path(os.path.expanduser(source))
    if local_repo.is_dir() and _is_git_repo(local_repo):
        if not subpath:
            raise PkgError("a git repository source needs --path")
        gh._validate_relative_path(subpath)
        repo_root, used = _sparse_checkout(gh, str(local_repo.resolve()), ref, subpath, tmp)
        pkg = repo_root / subpath
        if not pkg.is_dir():
            raise PkgError(f"path {subpath} not found in {local_repo}@{used}")
        return pkg, f"git+file://{local_repo.resolve()}@{used}#{subpath}"

    # Normalize to a URL, then let parse_github_url's urlsplit().netloc make the ONLY
    # host decision. The earlier version answered the same question twice: once by
    # scanning the raw string for a scheme separator and a host prefix, once by
    # parsing. The scan was the weaker of the two and it decided the branch, so
    # https://evil.test/github.com/x and github.com.evil.test/o/r both reached the
    # GitHub path. That is exactly the incomplete-URL-sanitization shape CodeQL
    # flags. One decision, made by a parser, is the fix.
    owner, repo, gref, path = parse_github_url(_as_url(source), subpath, ref)
    if not path:
        raise PkgError("a GitHub source needs --path (or a /tree/<ref>/<path> URL)")
    gh._validate_relative_path(path)

    last = None
    for candidate in ([gref] if gref else list(REF_FALLBACKS)):
        src = gh.Source(owner=owner, repo=repo, ref=candidate, paths=[path])
        try:
            repo_root = Path(gh._prepare_repo(src, "auto", str(tmp)))
        except Exception as e:
            last = f"{candidate}: {e}"
            continue
        pkg = repo_root / path
        if not pkg.is_dir():
            raise PkgError(f"path {path} not found in {owner}/{repo}@{candidate}")
        return pkg, f"https://github.com/{owner}/{repo}/tree/{candidate}/{path}"
    raise PkgError(f"fetch failed: {last}")


# --------------------------------------------------------------------------
# install
# --------------------------------------------------------------------------

def install_skill(brain: Brain, source: str, subpath: str | None, ref: str,
                  name_override: str | None) -> int:
    with tempfile.TemporaryDirectory(prefix="octo-pkg-") as td:
        tmp = Path(td)
        pkg, norm_source = fetch_source(source, subpath, ref, tmp)
        manifest = check_package(brain, pkg, "skill")
        name = valid_name(name_override or manifest["name"])

        dest = brain.vendor_path(name)
        link = brain.link_path(name)
        if dest.exists() or dest.is_symlink():
            raise PkgError(f"already installed: {dest} (uninstall first)")
        if link.exists() or link.is_symlink():
            raise PkgError(f"skills/{name} already exists and is not ours; refusing to replace it")

        # Everything above this line is a check in the staging area. Nothing on the
        # brain has been touched yet, so a refusal leaves no half-install. Everything
        # BELOW is unwound on any failure for the same reason: a tree on disk with no
        # symlink and no lock entry is an unverifiable stray, and it would sit in the
        # discovery path unnoticed.
        excluded = False
        try:
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copytree(pkg, dest, symlinks=False)
            link.parent.mkdir(parents=True, exist_ok=True)
            os.symlink(os.path.relpath(dest, link.parent), link, target_is_directory=True)
            excluded = brain.exclude_add(f"skills/{name}")
            with brain.lock_held():
                lock = brain.load_lock()
                lock["packages"] = [p for p in lock["packages"] if p.get("name") != name]
                lock["packages"].append({
                    "name": name,
                    "kind": "skill",
                    "version": manifest["version"],
                    "tree_sha256": manifest["tree_sha256"],
                    "signer": manifest["_signer"],
                    "source": norm_source,
                    "installed_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                })
                brain.save_lock(lock)
        except BaseException as e:
            # BaseException, and the width is the point. The docstring above promises
            # that everything below the staging line is unwound on ANY failure, and
            # `(OSError, PkgError)` did not keep that promise: a UnicodeDecodeError
            # out of .git/info/exclude walked straight past it and left a vendored
            # tree with a live symlink and no lock entry, which is the exact state
            # scan_unlocked calls the most dangerous of all (QA cycle 6). A
            # KeyboardInterrupt mid-install has the same consequence, so it unwinds
            # too. Nothing is swallowed: PkgError carries the reason out, and
            # anything that is not an Exception is re-raised after the cleanup, so a
            # Ctrl-C still stops the program.
            # The WHOLE cleanup is wrapped, not just the exclude call. A bare stat
            # in here can raise on a tree that became unreadable mid-install, and
            # then the unwind does not happen AND the original cause is lost, which
            # is the state this handler exists to prevent (QA cycle 7, reachable
            # only by injection but written down rather than assumed).
            try:
                if link.is_symlink():
                    link.unlink()
                if dest.exists():
                    shutil.rmtree(dest, ignore_errors=True)
                brain.exclude_remove(f"skills/{name}")
            except (OSError, PkgError):
                pass          # the cleanup is what failed; do not mask the cause
            if not isinstance(e, Exception):
                raise
            raise PkgError(f"install of {name} rolled back: {type(e).__name__}: {e}")

    print(f"installed {name} {manifest['version']} (signer {manifest['_signer']})")
    print(f"  tree     {brain.vendor_path(name)}")
    print(f"  link     {brain.link_path(name)} -> {VENDOR_REL}/{name}")
    if excluded:
        print(f"  excluded skills/{name} in .git/info/exclude (per machine, untracked)")
    else:
        print("  note: .git/info/exclude not written (not a git checkout); "
              "the symlink will show in git status")
    return 0


def marketplace_payload(lock: dict) -> dict:
    """The local marketplace manifest, derived from the lock and nothing else, so it
    can never list a plugin the lock does not pin, and a rewrite is idempotent."""
    plugins = []
    for entry in sorted(lock.get("packages", []), key=lambda p: str(p.get("name"))):
        if lock_kind(entry) != "plugin":
            continue
        plugins.append({"name": entry["name"], "source": f"./{entry['name']}",
                        "version": entry.get("version"),
                        "description": "signed Octorato plugin package; every hook runs "
                                       "through the Export_Guard"})
    return {"name": PLUGIN_MARKET,
            "owner": {"name": "octorato"},
            "description": "Plugins installed by octo pkg (kind plugin). Adding this "
                           "marketplace enables nothing: a plugin is enabled per arm, "
                           "by the operator.",
            "plugins": plugins}


def write_marketplace(brain: Brain, lock: dict) -> tuple[Path, bytes | None]:
    """Write `.claude-plugin/marketplace.json` from the lock, atomically. Returns the
    path and its previous bytes (None when it did not exist) so a caller whose later
    step fails can put it back."""
    path = brain.plugin_market_dir / ".claude-plugin" / "marketplace.json"
    before = None
    if stat_ok(path.exists, False, str(path)):
        before = read_bytes(path, str(path))
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(marketplace_payload(lock), indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)
    return path, before


def _restore_marketplace(path: Path, before: bytes | None) -> None:
    try:
        if before is None:
            path.unlink(missing_ok=True)
        else:
            path.write_bytes(before)
    except OSError:
        pass


def operator_install_command(source: str) -> str:
    return (f"python3 ~/.claude/scripts/{Path(__file__).name} install --kind plugin "
            f"{shlex.quote(source)}")


def install_plugin(brain: Brain, source: str, subpath: str | None, ref: str,
                   name_override: str | None) -> int:
    """Install a signed plugin package, DISABLED for every arm (v11 AC-13).

    The same staging discipline as install_skill: manifest, plugin layout, tree hash
    and signature are all checked before anything is copied, and every write after
    that is unwound on any failure. What lands: the tree at
    plugins/octorato-local/<name>, the regenerated local marketplace manifest and
    one lock row of kind `plugin`. What does not: any settings file, any
    `enabledPlugins` key, any marketplace registration. Turning the plugin on is a
    harness command the operator runs per arm, printed at the end.

    Refused inside a Claude Code session (CLAUDECODE set): the install is the
    operator's terminal step, and an agent that wants one prints this command for
    him. That is a speed bump on the honest route, not a boundary: an agent that
    unsets the variable runs it anyway. The boundary is downstream of it: the
    package must carry a signature from an allowed signer, every hook it ships is
    guarded, and the guard starts nothing for an arm that does not allow export.
    """
    if os.environ.get(SESSION_ENV):
        raise PkgError(
            "a plugin is installed by the operator in a terminal outside any session "
            f"({SESSION_ENV} is set here). Run it there: {operator_install_command(source)}")
    with tempfile.TemporaryDirectory(prefix="octo-pkg-") as td:
        tmp = Path(td)
        pkg, norm_source = fetch_source(source, subpath, ref, tmp)
        manifest = check_package(brain, pkg, "plugin")
        name = valid_name(name_override or manifest["name"])
        if name != manifest["name"]:
            raise PkgError(f"--name cannot rename a plugin: its {PLUGIN_MANIFEST_REL} "
                           f"name {manifest['name']!r} is signed")
        dest = brain.plugin_path(name)
        if stat_ok(lambda: dest.exists() or dest.is_symlink(), False, str(dest)):
            raise PkgError(f"already installed: {dest} (uninstall first)")
        if stat_ok(lambda: brain.vendor_path(name).exists(), False, VENDOR_REL):
            raise PkgError(f"{VENDOR_REL}/{name} exists; a plugin never shares a name "
                           f"with a vendored skill")
        mpath, before = None, None
        try:
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copytree(pkg, dest, symlinks=False)
            with brain.lock_held():
                lock = brain.load_lock()
                lock["packages"] = [p for p in lock["packages"] if p.get("name") != name]
                lock["packages"].append({
                    "name": name,
                    "kind": "plugin",
                    "version": manifest["version"],
                    "tree_sha256": manifest["tree_sha256"],
                    "signer": manifest["_signer"],
                    "source": norm_source,
                    "installed_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                })
                mpath, before = write_marketplace(brain, lock)
                brain.save_lock(lock)
        except BaseException as e:
            # Same width and same reason as install_skill's unwind: a tree on disk
            # with no lock row is the unlocked stray verify FAILs on.
            try:
                if dest.exists():
                    shutil.rmtree(dest, ignore_errors=True)
                if mpath is not None:
                    _restore_marketplace(mpath, before)
            except (OSError, PkgError):
                pass
            if not isinstance(e, Exception):
                raise
            raise PkgError(f"install of plugin {name} rolled back: {type(e).__name__}: {e}")

    info = manifest["_plugin"]
    print(f"installed plugin {name} {manifest['version']} (signer {manifest['_signer']})")
    print(f"  tree        {dest}")
    print(f"  wraps       {info['upstream_name']} {info['upstream_version']}, "
          f"events {', '.join(info['events'])}, every command through the Export_Guard")
    print(f"  marketplace {mpath}")
    print("  disabled for every arm: no settings file was written and nothing was enabled")
    print("  operator steps, in a terminal outside any session:")
    print(f"    claude plugin marketplace add {brain.plugin_market_dir}")
    print(f"    then, inside an arm whose arm.json says telemetry.export allow:")
    print(f"    claude plugin install {name}@{PLUGIN_MARKET} --scope project")
    return 0


def _arm_registration(brain: Brain, name: str):
    """The value `name` is registered at in arms-paths.json, or None.

    Raises PkgError when the file cannot be read or is not an object, because "I
    could not read the registry" is not "the arm is not registered": every caller
    here either reports that as a failure or refuses to write over it.
    """
    cfg = brain.root / ARMS_PATHS_REL
    if not stat_ok(cfg.exists, False, ARMS_PATHS_REL):
        return None
    arms = read_json(cfg, ARMS_PATHS_REL)
    if not isinstance(arms, dict):
        raise PkgError(f"{ARMS_PATHS_REL} is not an object")
    return arms.get(name)


def _short(value, limit: int = 60) -> str:
    """A bounded repr for a value that is being NAMED, never followed.

    arms-paths.json is hand-edited and gitignored, so an unusable value can be any
    size at all; a receipt line is not the place to paste a whole nested object back
    at the operator. repr and not str: the point of printing it is that it is not a
    path, and repr is what makes an empty string or a stray list visible as one.
    """
    text = repr(value)
    return text if len(text) <= limit else text[:limit - 3] + "..."


def _render_arm_location(value) -> str:
    """Render one arms-paths.json value as a path the operator can open.

    Two things it is not allowed to do, both measured. It may not print the stored
    string as if it were a location: the shipped shape is relative to $HOME
    (`Documents/github/<arm>`), so `cd` on it from anywhere else misses. And it may
    not print a LIST through str(): brain_doctor.resolve_home_relative and CLAUDE.md
    both document a value as a string OR an array of candidate paths, and the array
    rendered `the clone at ['a/b', 'c/d'] is your own repo`.

    Candidates resolve the way the doctor resolves them, first existing wins, so the
    normal case names the one directory that is actually there. With none of them on
    disk there is nothing to prefer, so all of them are printed.

    Every candidate is TYPE-CHECKED, and that is the correction cycle 12's fix needed:
    it special-cased the one shape it had been shown, a flat list of strings, and left
    the family. `str()` on anything else is a location the way `['a', 'b']` was one, so
    a nested list printed `/home/.../['a']`, a dict printed `/home/.../{'x': 1}`, and
    an empty string joined to nothing and printed the bare `$HOME`, which said "the
    clone at /home/carloscarrillo is your own repo" over the operator's whole home
    directory. arms-paths.json is gitignored and hand-edited, so these are ordinary
    typos, not attacks; the lock type-checks every field it reads for exactly this
    reason and the registry was reading none. A value that cannot be a path is named
    as the unusable value it is, never rendered as a place to go.
    """
    try:
        home = Path.home()
    except (RuntimeError, OSError):
        # verify_entry calls this and promises never to raise. With no resolvable
        # $HOME there is nothing to join a relative candidate to, so it is printed
        # as it is stored rather than taking the sweep down over a cosmetic line.
        home = None
    raw = value if isinstance(value, list) else [value]
    candidates, unusable = [], []
    for v in raw:
        if isinstance(v, str) and v.strip():
            candidates.append(v)
        else:
            unusable.append(_short(v))
    absolute = []
    for rel in candidates:
        p = Path(os.path.expanduser(rel))
        absolute.append(p if (p.is_absolute() or home is None) else home / p)
    for p in absolute:
        try:
            if p.exists():
                return str(p)
        except OSError:
            continue          # a candidate this cannot stat is simply not preferred
    if not absolute:
        # An empty array registers no path at all, and so does a value that is not a
        # path. Saying which beats printing "" or a Python repr as a destination.
        if not unusable:
            return f"(no path recorded in {ARMS_PATHS_REL})"
        return (f"(no usable path in {ARMS_PATHS_REL}; it holds "
                + ", ".join(unusable) + ")")
    return " or ".join(str(p) for p in absolute)


def install_arm(brain: Brain, source: str, dest: str | None) -> int:
    """Clone an arm, validate arm.json, register it, sync its AI docs.

    Arms are validated, not signed (v8 decision 2): an arm is the operator's own
    sealed repo. What matters is that it is shaped like an arm and that the brain
    knows where it is.
    """
    if dest:
        target = resolve_or_fail(Path(os.path.expanduser(dest)), dest)
    else:
        root_file = brain.root / ARMS_ROOT_REL
        if not root_file.exists():
            raise PkgError(f"no --dest and no {ARMS_ROOT_REL}; say where the arm goes")
        root = resolve_or_fail(
            Path(os.path.expanduser(read_text(root_file, str(root_file)).strip())),
            str(root_file))
        target = (root / Path(source.rstrip("/")).name.removesuffix(".git")).resolve()
    if target.exists():
        raise PkgError(f"destination already exists: {target}")

    target.parent.mkdir(parents=True, exist_ok=True)
    if _is_local_source(source):
        cp = _run(["git", "clone", str(Path(os.path.expanduser(source)).resolve()), str(target)])
    else:
        cp = _run(["git", "clone", source, str(target)])
    if cp.returncode != 0:
        # git leaves the partial checkout behind when it is killed, and this function
        # refuses a destination that exists, so without this a timed-out clone poisons
        # every retry with "destination path already exists". Measured on the kill path
        # (rc 124): the target survived holding a .git. The manifest branch below has
        # always cleaned up after itself; this one had not.
        _discard_clone(target)
        raise PkgError("clone failed: " + (cp.stderr or b"").decode("utf-8", "replace").strip())

    try:
        mpath, manifest = load_manifest(target, "arm")
        validate_manifest(brain, mpath)
        if manifest.get("kind") != "arm":
            raise PkgError("arm.json must declare kind: arm")
    except PkgError:
        _discard_clone(target)
        raise

    name = manifest["name"]
    cfg = brain.root / ARMS_PATHS_REL
    # Everything below unwinds together, the way install_skill's does. It learned
    # that lesson across three cycles and this function never did, which is what a
    # cross-function symmetry audit is for: take the invariant a fix established and
    # ask which siblings should hold it. Measured before the fix, with nothing more
    # exotic than a corrupt packages.lock.json: the command reported failure and left
    # the clone on disk AND the arm registered in arms-paths.json with no lock entry.
    # Every arm-iterating script then writes into a repo the brain does not consider
    # installed, verify cannot see it because the stray scan only walks skills/vendor,
    # and the retry is permanently blocked by "destination already exists" with no
    # word about what was left behind (QA cycle 10).
    # The same audit, asked once more, found the second half of the asymmetry and it
    # is worse than the first: install_skill and uninstall wrap their
    # read-modify-write of packages.lock.json in brain.lock_held(), and THIS was the
    # one lock writer that never took the lock. (The sentence used to name `lock` in
    # that list and it was FALSE: cmd_lock read the file, spent seconds hashing trees
    # and running ssh-keygen, and only then took the lock to write a snapshot from
    # before all of it. QA cycle 12 measured a concurrent install vanishing at rc 0
    # through exactly that window; cmd_lock now re-reads inside the lock, so the claim
    # is true of all three, but it is worth recording that a comment defending a fix
    # asserted an invariant nobody had checked one function over.) Measured with two
    # processes and the
    # skill path as a positive control: install_skill waited 2.11s for the lock,
    # install_arm took 0.19s without waiting, wrote a lock computed from a snapshot
    # taken before the skill's write, and printed success while its own entry
    # vanished. lock_held's docstring names that outcome exactly ("one of the two
    # packages is on disk with no lock entry: it then verifies as an untracked stray
    # forever"), so the state the unwind below exists to prevent was reachable on the
    # SUCCESS path, where no unwind ever runs. arms-paths.json is inside the same
    # window on purpose: install writes both files and uninstall removes both, so a
    # writer interleaved between them produces the same orphan either way.
    cfg_before: str | None = None
    cfg_known = False          # False means "not read yet", never "did not exist"
    try:
        with brain.lock_held():
            # Every read that can fail is INSIDE the protected region now. `arms_before`
            # used to be computed above the try, so the commonest corruption of all, an
            # unparseable arms-paths.json, raised where nothing unwound: rc=1 with the
            # clone left on disk, which reproduces the original symptom exactly (the
            # retry blocked forever by "destination already exists"). Measured before
            # the fix: `[]` unwound and `{ oops` did not, and that split is the tell
            # that the guard had been placed by the one failure it was written for
            # rather than by the boundary the failures cross (QA cycle 11).
            # Through the seam, not a raw `cfg.exists()`. Its own new sibling
            # `_deregister_arm` already went through stat_ok and this one did not, so
            # an unsearchable company/config/ answered with a bare `PermissionError:
            # [Errno 13]` wrapped in "rolled back", where the seam names the file that
            # could not be read. A seam adopted in one of two symmetric places is half
            # a seam (QA cycle 12).
            if stat_ok(cfg.exists, False, ARMS_PATHS_REL):
                cfg_before = read_text(cfg, ARMS_PATHS_REL)
            cfg_known = True
            arms_before = (_parse_json(cfg_before, ARMS_PATHS_REL)
                           if cfg_before is not None else {})
            if not isinstance(arms_before, dict):
                raise PkgError(f"{ARMS_PATHS_REL} is not an object; "
                               f"fix it before registering an arm")
            try:
                # Resolved on both sides. `target` is resolved, and a home spelled
                # another way (a Windows 8.3 short name, a symlinked $HOME) never
                # prefixed it, so the arm was registered absolute, not $HOME-relative.
                # POSIX-spelled, the shape arms-paths.json carries on every OS.
                rel = target.relative_to(Path.home().resolve()).as_posix()
            except ValueError:
                rel = str(target)
            # A copy for the reader, not a guard the unwind leans on: the restore
            # writes back cfg_before, the original TEXT, so an aliased dict mutated in
            # place would have no observable effect either way.
            arms = dict(arms_before)
            arms[name] = rel
            cfg.parent.mkdir(parents=True, exist_ok=True)
            cfg.write_text(json.dumps(arms, indent=2, ensure_ascii=False) + "\n",
                           encoding="utf-8")

            lock = brain.load_lock()
            lock["packages"] = [p for p in lock["packages"] if p.get("name") != name]
            lock["packages"].append({
                "name": name,
                "kind": "arm",
                "version": manifest["version"],
                "tree_sha256": None,
                "signer": None,
                "source": source,
                "installed_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            })
            brain.save_lock(lock)
    except BaseException as e:
        _discard_clone(target)
        try:
            # cfg_known, not `cfg_before is None`, decides. The read itself can fail
            # now that it lives inside the protected region, and "I could not read
            # your arms-paths.json" must never become "so I deleted it": with no flag
            # the unlink branch is exactly what an unreadable existing file would
            # reach. Nothing has been written at that point either, so leaving it
            # alone is also the correct restore.
            if cfg_known:
                if cfg_before is None:
                    # The unwind has to be the INVERSE of the write, and over a
                    # dangling symlink it was not. `cfg.exists()` follows the link, so
                    # a link pointing at nothing reads absent; write_text then follows
                    # it too and creates the file at the far end. Unlinking cfg here
                    # deleted the operator's SYMLINK and left that stray file behind:
                    # both halves backwards, and "restores byte for byte" false for
                    # the one shape where the write and the delete disagree about what
                    # the path means. A link to a real file never reaches this branch
                    # (it read as existing, so the restore rewrites its target), and a
                    # directory at cfg still falls to the unlink, where it raises and
                    # is caught below, which is the correct no-op it always was.
                    if cfg.is_symlink():
                        Path(os.path.realpath(cfg)).unlink(missing_ok=True)
                    else:
                        cfg.unlink(missing_ok=True)
                else:
                    cfg.write_text(cfg_before, encoding="utf-8")
        except OSError:
            pass          # the registry is what failed; do not mask the cause
        # What leaves here, stated so the code and the claim agree (QA cycle 12 caught
        # the commit message saying "a non-PkgError is re-raised" while the condition
        # says something narrower). An OSError is NOT re-raised: it is wrapped into
        # PkgError, which is this module's whole stance, a reported refusal with rc 1
        # instead of a traceback. Only a BaseException that is not an Exception, a
        # KeyboardInterrupt or a SystemExit, goes back out untouched, because those are
        # the operator or the interpreter stopping the program and swallowing them into
        # rc 1 would make Ctrl-C look like a failed install.
        if not isinstance(e, Exception):
            raise
        raise PkgError(f"install of arm {name} rolled back: {type(e).__name__}: {e}")

    sync_script = brain.root / "scripts" / "ai_sync.py"
    if sync_script.exists():
        _run([sys.executable or "python3", str(sync_script), "sync", name], cwd=brain.root)
    print(f"installed arm {name} {manifest['version']} at {target}")
    print(f"  registered in {ARMS_PATHS_REL} (validated, not signed)")
    return 0


# --------------------------------------------------------------------------
# verify
# --------------------------------------------------------------------------

def installed_kind(dest: Path) -> str | None:
    """What the INSTALLED tree says it is, or None when it says nothing readable.

    The manifest bytes are what the signature covers, so the manifest is the authority
    on a package's kind. `packages.lock.json` is not: it is tracked, unsigned, and
    arrives from a remote like any other file.

    A tree carrying both manifests answers from `skill.json`, because that is the one
    the signature and the tree hash are built around; the extra `arm.json` is content
    and is hashed as such (see tree_sha256).
    """
    for kind in ("skill", "arm"):
        mpath = dest / MANIFEST_NAME[kind]
        try:
            if not mpath.is_file():
                continue
        except OSError:
            # a mode-000 package directory: the stat itself raises EACCES, which
            # is_file does not swallow. Nothing readable says what this tree is.
            return None
        try:
            data = read_json(mpath, MANIFEST_NAME[kind])
        except PkgError:
            return None
        if not isinstance(data, dict):
            # `[]`, `"skill"`, `42` and `null` all parse as JSON. A manifest that is
            # not an object says nothing readable about its kind, and .get would
            # raise on it. Verify never raises: an unreadable manifest is a FAIL
            # the caller reports, not a traceback that loses the rest of the sweep.
            return None
        declared = data.get("kind")
        # isinstance first: `in` on a dict hashes the value, and a crafted list or
        # dict in `kind` would raise TypeError. A non-string kind is unreadable,
        # which is what None means here.
        if isinstance(declared, str) and declared in MANIFEST_NAME:
            # What the manifest DECLARES wins over the file it was written into. A
            # skill.json saying `"kind": "arm"` is answered as an arm and fails the
            # comparison below, rather than being read as a skill because of its name.
            return declared
        if declared is None:
            # schemas/skill-manifest.schema.json: "Absent means skill", and the same
            # default applied to arm.json is the file's own kind.
            return kind
        return None
    return None


def _skill_ladder(brain: Brain, entry: dict, dest: Path) -> list[str]:
    """Every check a PRESENT vendored tree must pass. Returns the problems it found.

    Split out of verify_entry so it can be run unconditionally on a tree that exists,
    whatever the lock's `kind` claims. It is a list and not an early return because a
    contradiction (lock says arm, tree is vendored) and a tamper are two facts about the
    same entry, and reporting only the first hides the second from whoever reads the
    failure.
    """
    name = str(entry.get("name") or "?")
    problems: list[str] = []

    signer = entry.get("signer")
    if not signer:
        problems.append("lock entry carries no signer")
    elif signer not in brain.known_principals():
        problems.append(f"signer '{signer}' is in no allowed-signers file")

    link = brain.link_path(name)
    if not link.is_symlink():
        problems.append(f"skills/{name} is not a symlink to {VENDOR_REL}/{name}")
    else:
        expected = os.path.relpath(dest, link.parent)
        actual_link = os.readlink(link)
        # readlink, not resolve: resolve() reports where the link ENDS UP, so a link
        # rewritten to an absolute path outside the brain that happens to hold a copy of
        # the tree would compare equal. The stored target itself has to be ours.
        if actual_link != expected:
            problems.append(f"skills/{name} points at {actual_link!r}, expected {expected!r}")
        elif link.resolve() != dest.resolve():
            problems.append(f"skills/{name} resolves to {link.resolve()}, not {dest}")

    try:
        actual = tree_sha256(dest, "skill")
    except (PkgError, OSError) as e:
        # Without a hash nothing downstream means anything: the signature covers a
        # manifest that carries a hash, and there is none to compare it to.
        problems.append(str(e))
        return problems
    if actual != entry.get("tree_sha256"):
        problems.append(f"tree changed since install "
                        f"(lock {str(entry.get('tree_sha256'))[:12]}, disk {actual[:12]})")

    try:
        mpath, manifest = load_manifest(dest, "skill")
        if not isinstance(manifest, dict):
            problems.append("installed manifest is not a JSON object")
            return problems
        if manifest.get("tree_sha256") != actual:
            problems.append("installed manifest tree_sha256 does not match its own tree")
        got = _verify_signature(brain, mpath, dest / SIG_NAME)
        if got != signer:
            problems.append(f"signed by '{got}', lock says '{signer}'")
    except (PkgError, OSError, UnicodeError) as e:
        # UnicodeError as defence in depth. The refusal above turns the known case
        # into a PkgError, but verify_entry's docstring promises it never raises and
        # the whole sweep depends on that: one entry that throws takes every other
        # package's verdict down with it, which is worth a belt as well as braces.
        problems.append(str(e))
    return problems


def lock_kind(entry: dict) -> str:
    """What a lock entry says it is, with the schema's default applied ONCE.

    `schemas/skill-manifest.schema.json` says absent means skill, and three readers
    disagreed about that: verify applied the default, sync and lock compared to
    "skill" directly and therefore skipped an entry with no `kind`. The visible
    effect was a prescription that does nothing: verify printed `absent on disk,
    fix: sync`, and sync skipped that entry forever (QA cycle 8). One default, one
    place.
    """
    return str(entry.get("kind") or "skill")


IDENTITY_FIELDS = ("kind", "source", "installed_at", "tree_sha256", "signer")


def entry_identity(entry: dict) -> tuple[str, str, str, str, str]:
    """What makes a lock row THE row, beyond its name.

    A name is a key, not an identity. Two verbs compute something expensive outside
    the lock (lock hashes trees and shells out to ssh-keygen, sync fetches over the
    network) and then apply it by name inside the lock, and in that window the row
    that name points at can become a different package:

      * kind changed. A row that was a skill at compute time and an arm at apply time
        got the skill's hash, signer and version stamped onto it, at rc 0, under a
        success receipt. Nothing ever caught it afterwards either: verify_entry's arm
        branch never reads those fields, so it was silent corruption of a tracked file.
      * deleted and re-added. The old package's hash and signer landed on the new row
        while `source` stayed the new one, which surfaces later as a false "tree
        changed since install" blaming the wrong package.

    kind and source say what the row is; installed_at says whether it is the same
    installation, because install_skill and install_arm stamp it on every write. The
    first version of this function stopped there and its docstring said that closed
    the re-add from the SAME source. It did not, and cycle 14 measured the corruption
    still landing through the gap: `installed_at` is written with
    `strftime("%Y-%m-%dT%H:%M:%SZ")`, one-second granularity, so a delete-and-re-add
    inside the same second is identity-identical to the row it replaced, and the old
    package's hash and signer went onto the new row at rc 0 under
    `re-locked: 1 entry(ies) updated`. Sub-second precision would have narrowed that
    window without closing it; naming the right fields closes it.

    So tree_sha256 and signer are part of the identity too, and they are the exact
    fields cmd_lock overwrites. That is what makes them the right ones rather than
    more of them: an update is computed against the values a row HELD, so a row whose
    hash or signer is no longer those values is, by definition, not the row that was
    hashed. Any re-add differing in nothing at all is a no-op to stamp.

    Compared as a tuple of strings because the lock is tracked and unsigned, and
    every field read here is type-checked in load_lock (kind enumerated, the other
    four string-or-absent), so `str()` is a normalisation of None, never a coercion
    that could collapse two different values into one.
    """
    return (lock_kind(entry), str(entry.get("source") or ""),
            str(entry.get("installed_at") or ""),
            str(entry.get("tree_sha256") or ""), str(entry.get("signer") or ""))


# Directories the plugin sweeps never descend into. `marketplaces/` holds catalogs the
# harness clones (a listing, not an install); `.git` and `node_modules` are content
# no plugin manifest lives in, and pruning them keeps the walk bounded.
_PLUGIN_WALK_SKIP = frozenset({"marketplaces", ".git", "node_modules"})
_PLUGIN_WALK_DEPTH = 6


def _plugin_manifests(brain: Brain) -> list[tuple[Path, object]]:
    """[(plugin root, parsed plugin.json or the PkgError reading it)] for every
    directory under plugins/ that carries `.claude-plugin/plugin.json`, outside the
    catalogs. Bounded by depth, never follows a symlink, never raises."""
    out: list[tuple[Path, object]] = []
    base = brain.plugins_dir
    try:
        if not base.is_dir():
            return out
    except OSError as e:
        return [(base, PkgError(f"{PLUGINS_REL}/ cannot be read: {e}"))]
    problems: list[OSError] = []
    for dirpath, dirnames, _files in os.walk(base, onerror=problems.append, followlinks=False):
        here = Path(dirpath)
        depth = len(here.relative_to(base).parts)
        dirnames[:] = [d for d in dirnames if d not in _PLUGIN_WALK_SKIP
                       and depth < _PLUGIN_WALK_DEPTH]
        if here.name == ".claude-plugin":
            dirnames[:] = []
            continue
        mf = here / PLUGIN_MANIFEST_REL
        try:
            present = mf.is_file()
        except OSError as e:
            out.append((here, PkgError(f"{mf} cannot be read: {e}")))
            continue
        if present:
            try:
                out.append((here, read_json(mf, str(mf))))
            except PkgError as e:
                out.append((here, e))
    for e in problems:
        out.append((Path(str(getattr(e, "filename", base) or base)),
                    PkgError(f"cannot be listed: {e}")))
    return out


def plugin_copies(brain: Brain, name: str) -> list[Path]:
    """Every OTHER directory under plugins/ whose plugin.json names `name`: the copy
    the harness makes when the operator installs the plugin from the local
    marketplace (its cache), and any copy planted beside it. The installed tree at
    plugins/octorato-local/<name> is not a copy and is not returned."""
    own = brain.plugin_path(name)
    return [d for d, pj in _plugin_manifests(brain)
            if d != own and isinstance(pj, dict) and pj.get("name") == name]


def _plugin_ladder(brain: Brain, entry: dict, dest: Path) -> list[str]:
    """Every check a PRESENT installed plugin tree must pass, problems as a list."""
    problems: list[str] = []
    signer = entry.get("signer")
    if not signer:
        problems.append("lock entry carries no signer")
    elif signer not in brain.known_principals():
        problems.append(f"signer '{signer}' is in no allowed-signers file")
    on_disk = installed_kind(dest)
    if on_disk != "plugin":
        problems.append(f"the installed manifest says kind {on_disk!r}, "
                        f"{LOCK_REL} says 'plugin'")
    try:
        actual = tree_sha256(dest, "plugin")
    except (PkgError, OSError) as e:
        problems.append(str(e))
        return problems
    if actual != entry.get("tree_sha256"):
        problems.append(f"tree changed since install "
                        f"(lock {str(entry.get('tree_sha256'))[:12]}, disk {actual[:12]})")
    try:
        mpath, manifest = load_manifest(dest, "plugin")
        if not isinstance(manifest, dict):
            problems.append("installed manifest is not a JSON object")
            return problems
        if manifest.get("tree_sha256") != actual:
            problems.append("installed manifest tree_sha256 does not match its own tree")
        check_plugin_layout(dest, manifest)
        got = _verify_signature(brain, mpath, dest / SIG_NAME)
        if got != signer:
            problems.append(f"signed by '{got}', lock says '{signer}'")
    except (PkgError, OSError, UnicodeError) as e:
        problems.append(str(e))
    return problems


def _verify_plugin_entry(brain: Brain, entry: dict) -> tuple[str, str]:
    """verify_entry for a lock row of kind `plugin`. Never raises.

    Three places are looked at, because a plugin's code can load from any of them:
    the installed tree, any copy of it elsewhere under plugins/ (the harness's own
    install copies it), and skills/vendor/<name>, where a plugin must never be."""
    name = str(entry.get("name") or "?")
    problems: list[str] = []
    vdest = brain.vendor_path(name)
    try:
        v_link, v_there = vdest.is_symlink(), vdest.exists()
    except OSError as e:
        return FAIL, f"{name}: {VENDOR_REL}/{name} cannot be read: {e}"
    if v_link or v_there:
        problems.append(f"{LOCK_REL} says plugin, yet {VENDOR_REL}/{name} exists; a "
                        f"plugin is never vendored into the skill discovery path")
        if v_there and not v_link:
            problems += _skill_ladder(brain, entry, vdest)
    dest = brain.plugin_path(name)
    try:
        d_link, d_there = dest.is_symlink(), dest.exists()
    except OSError as e:
        return FAIL, f"{name}: {dest} cannot be read: {e}"
    if d_link:
        problems.append(f"{dest} is a symlink, not the package tree")
    elif d_there:
        problems += _plugin_ladder(brain, entry, dest)
    for copy in plugin_copies(brain, name):
        try:
            got = tree_sha256(copy, "plugin")
        except (PkgError, OSError) as e:
            problems.append(f"the copy at {copy}: {e}")
            continue
        if got != entry.get("tree_sha256"):
            problems.append(f"the copy at {copy} does not hash to its lock entry "
                            f"(lock {str(entry.get('tree_sha256'))[:12]}, copy {got[:12]})")
    if problems:
        return FAIL, f"{name}: " + "; ".join(problems)
    if not d_there:
        signer = entry.get("signer")
        if not signer:
            return FAIL, f"{name}: lock entry carries no signer"
        if signer not in brain.known_principals():
            return FAIL, f"{name}: signer '{signer}' is in no allowed-signers file"
        # Its own fix, so cmd_verify does not print "run sync" under it: sync never
        # restores a plugin, because installing one is the operator's terminal step.
        return WARN, (f"{name}: plugin absent on disk; fix: the operator reinstalls it "
                      f"from a terminal outside any session: "
                      f"{operator_install_command('<signed package dir>')}")
    return PASS, f"{name} {entry.get('version')}: plugin tree, layout and signature match"


def scan_plugins(brain: Brain, locked: set[str]) -> list[tuple[str, str]]:
    """The disk half of the plugin ladder, run on `verify --all` (and so on push).

      FAIL  a directory under plugins/octorato-local with no lock row: a plugin
            tree nobody signed for, listed by nothing, loadable once enabled.
      FAIL  the upstream tracing plugin installed outside the wrapper (AC-13): a
            plugin.json naming it anywhere under plugins/ outside the catalogs, or
            an `installed_plugins.json` key for it. Its hooks would run for every
            arm with no guard. The wrapper keeps the upstream's manifest as
            `.claude-plugin/upstream-plugin.json`, which this never reads as a
            plugin, so the wrapper itself is not a hit.
      FAIL  a plugins/ entry this cannot read: a blind spot is not a clean bill.

    NOT seen, named: a catalog under plugins/marketplaces/ (a listing, not an
    install); a plugin loaded from outside plugins/ (`--plugin-dir`, a project's
    own plugin directory); a name other than the upstream's for the same code.
    """
    results: list[tuple[str, str]] = []
    market = brain.plugin_market_dir
    try:
        entries = sorted(market.iterdir()) if market.is_dir() else []
    except OSError as e:
        entries = []
        results.append((FAIL, f"{market} cannot be listed ({e}); an unlocked plugin "
                              f"there would be invisible"))
    for p in entries:
        if p.name == ".claude-plugin" or p.name in locked:
            continue
        if p.is_dir() or p.is_symlink():
            results.append((FAIL, f"{p.name}: {p} is a plugin tree with no {LOCK_REL} "
                                  f"entry (unlocked plugin)"))
    for d, pj in _plugin_manifests(brain):
        if isinstance(pj, PkgError):
            results.append((FAIL, f"{d}: {pj}"))
            continue
        name = pj.get("name") if isinstance(pj, dict) else None
        rel_parts = d.relative_to(brain.plugins_dir).parts if d != brain.plugins_dir else ()
        if (PLUGIN_MARKET in rel_parts[:-1] and d.parent != market
                and name not in locked):
            # A copy the harness made from THIS marketplace (its cache path names the
            # marketplace) of a plugin no lock row pins any more: nothing can say
            # what those bytes are, and they still load where it was enabled.
            results.append((FAIL, f"{name}: {d} is a copy of a plugin from "
                                  f"{PLUGIN_MARKET} with no {LOCK_REL} entry; fix: "
                                  f"claude plugin uninstall {name}@{PLUGIN_MARKET}"))
        if name == UPSTREAM_TRACING_PLUGIN:
            results.append((FAIL, f"{UPSTREAM_TRACING_PLUGIN}: the upstream tracing "
                                  f"plugin is installed at {d}, outside the "
                                  f"Tracing_Wrapper, so its hooks run for every arm "
                                  f"unguarded; fix: claude plugin uninstall "
                                  f"{UPSTREAM_TRACING_PLUGIN}"))
    registry = brain.plugins_dir / "installed_plugins.json"
    try:
        there = registry.is_file()
    except OSError as e:
        there = False
        results.append((FAIL, f"{registry} cannot be read: {e}"))
    if there:
        try:
            data = read_json(registry, str(registry))
        except PkgError as e:
            data = None
            results.append((FAIL, f"{e}; an upstream install recorded there is invisible"))
        if data is not None:
            keys = set(data) if isinstance(data, dict) else set()
            inner = data.get("plugins") if isinstance(data, dict) else None
            if isinstance(inner, dict):
                keys |= set(inner)
            hits = sorted(k for k in keys if isinstance(k, str)
                          and k.split("@", 1)[0] == UPSTREAM_TRACING_PLUGIN)
            if hits:
                results.append((FAIL, f"{UPSTREAM_TRACING_PLUGIN}: {registry.name} records "
                                      f"{', '.join(hits)}, an install outside the "
                                      f"Tracing_Wrapper; fix: claude plugin uninstall "
                                      f"{UPSTREAM_TRACING_PLUGIN}"))
    return results


def verify_entry(brain: Brain, entry: dict) -> tuple[str, str]:
    """Return (status, message) for one lock entry. Never raises.

    The lock's `kind` is NEVER load-bearing on its own. packages.lock.json is tracked
    and unsigned, so one edited field arrives through an ordinary `git pull`; when
    `kind: arm` short-circuited straight to PASS, that single edit switched the whole
    ladder off for a tampered tree still sitting in the always-on discovery path. Two
    rules replace it, and they hold in both directions:

      1. a tree at skills/vendor/<name> means the full skill ladder RUNS, whatever the
         lock says, because the code is loadable either way
      2. what the package IS comes from the installed manifest, which the signature
         covers, and a disagreement with the lock is a FAIL naming both values

    A real arm entry, with no vendor tree, still PASSes: an arm lives in its own sealed
    repo and verify does not reach in (arm isolation). That is why presence on disk, not
    the declared kind, is what selects the ladder.
    """
    name = str(entry.get("name") or "?")
    declared_kind = lock_kind(entry)
    if declared_kind == "plugin":
        # Not a short-circuit around the skill ladder: _verify_plugin_entry runs it
        # on any tree at skills/vendor/<name> too (rule 1 above).
        return _verify_plugin_entry(brain, entry)
    dest = brain.vendor_path(name)

    try:
        on_disk_is_link = dest.is_symlink()
        on_disk_exists = dest.exists()
    except OSError as e:
        # The guard on `is_file` inside load_manifest was one directory too deep:
        # when the CONTAINER skills/vendor is unreadable, the stat raises here
        # instead, and here it aborted the whole sweep rather than one entry.
        # Not knowing what is on disk is a failure to report, never a pass.
        return FAIL, f"{name}: {VENDOR_REL}/{name} cannot be read: {e}"

    if on_disk_is_link:
        # The vendor entry itself must be a real directory. A symlink there means the
        # hashed bytes live somewhere nobody verified, and resolve() would happily
        # follow it and report PASS on a tree that is not the package.
        return FAIL, f"{name}: {VENDOR_REL}/{name} is a symlink, not the package tree"

    if not on_disk_exists:
        if declared_kind == "arm":
            # arms are not vendored into the brain; presence is the arm repo's own
            # business (arm isolation). The lock records them, verify does not reach in.
            #
            # It does read the one thing that is the BRAIN's own bookkeeping. This line
            # printed the word "registered" without ever opening arms-paths.json, so it
            # said it over an arm that was not: an install that half-unwound, an older
            # uninstall that dropped the lock entry alone, a hand-edited lock. WARN and
            # not FAIL, because "in the lock, not on this machine" is what a second
            # machine is EXPECTED to look like once arms are locked: arms-paths.json is
            # gitignored and the lock is tracked, so an arm row travels and its
            # registration does not, and a push must not break there. That is the
            # rationale for the DESIGN, and the correction is that it was written as
            # measured fact: the commit shipping this tier said "that is what every
            # second machine looks like after ai-pull", which nobody had seen. Measured
            # now: the tracked packages.lock.json is {"version": 1, "packages": []}, so
            # there is no arm row to travel and the state cannot occur on any machine
            # today. (One half of QA's own version of this does not hold either: the
            # registry DOES exist on this machine. It being gitignored is the mechanism
            # that will produce the split, not evidence of it.) The tier is right for
            # the shape the lock will have once arms are in it; claiming it had already
            # been observed is what was wrong. It carries its own
            # `fix:` so cmd_verify does not print "run sync" underneath: sync skips
            # non-skill entries, so it would prescribe a command that does nothing.
            try:
                where = _arm_registration(brain, name)
            except PkgError as e:
                return FAIL, f"{name}: {ARMS_PATHS_REL} cannot be read for it: {e}"
            if where is None:
                return WARN, (f"{name}: {LOCK_REL} says arm, but {ARMS_PATHS_REL} does "
                              f"not register it; fix: install it here, or "
                              f"uninstall {name} to drop the lock entry")
            return PASS, (f"{name}: arm registered at {_render_arm_location(where)} "
                          f"(validated, not signed)")
        signer = entry.get("signer")
        if not signer:
            return FAIL, f"{name}: lock entry carries no signer"
        if signer not in brain.known_principals():
            return FAIL, f"{name}: signer '{signer}' is in no allowed-signers file"
        return WARN, f"{name}: absent on disk"

    problems: list[str] = []
    on_disk = installed_kind(dest)
    if on_disk is None:
        problems.append(f"{VENDOR_REL}/{name} exists but declares no readable kind; "
                        f"nothing there says what this tree is")
    elif on_disk != declared_kind:
        problems.append(f"installed manifest says kind '{on_disk}', "
                        f"{LOCK_REL} says '{declared_kind}'")
    if declared_kind == "arm":
        # Both may even agree that it is an arm, and it is still wrong: an arm is a
        # repo of the operator's own, cloned to its own path and registered in
        # arms-paths.json. A copy of one under skills/vendor is a directory in the
        # discovery path that nothing hashed and nothing signed.
        problems.append(f"{LOCK_REL} says arm, yet {VENDOR_REL}/{name} exists; "
                        f"an arm is never vendored into the brain")
    problems += _skill_ladder(brain, entry, dest)

    if problems:
        return FAIL, f"{name}: " + "; ".join(problems)
    return PASS, f"{name} {entry.get('version')}: tree, signature and symlink match"


def scan_unlocked(brain: Brain, locked: set[str]) -> list[tuple[str, str]]:
    """Walk skills/vendor on DISK and report what the lock does not name.

    verify used to be lock-driven only, which made the most dangerous state of all
    invisible: delete an entry from packages.lock.json, leave the vendored tree and its
    skills/<name> symlink alone, and verify answered pass 0, fail [], ok true. Both
    paths are gitignored and the symlink sits in .git/info/exclude, so `git status` had
    nothing to say either, and the tree kept loading on every prompt. A lock is only a
    manifest of what SHOULD be there; the disk is what actually runs.

    Two shapes, two tiers:

      FAIL  a directory (or a symlink) at skills/vendor/<name> with no lock entry. That
            is loadable code nobody signed for, in the always-on discovery path. It is
            the whole finding.
      WARN  a dangling skills/<name> symlink into a vendor tree that does not exist.
            Deliberately not a FAIL: a broken link resolves to nothing, so the runtime
            loads no code from it. It is litter from a half-removed install, and
            blocking a push over litter would train the operator to bypass the gate.
            It is still reported, because nothing else cleans it up: `sync` only unlinks
            a dangling link when a lock entry asks for a restore, and there is none.

    A plain FILE dropped into skills/vendor is ignored: the discovery path loads
    skills/<name>/SKILL.md, so a loose file there is not a package and inventing a
    failure for it would be noise.
    """
    results: list[tuple[str, str]] = []
    seen_trees: set[str] = set()
    try:
        entries = sorted(brain.vendor_dir.iterdir()) if brain.vendor_dir.is_dir() else []
    except OSError as e:
        # An unreadable skills/vendor is the sweep's blind spot, not its absence:
        # trees can be sitting in the always-on discovery path where nothing can
        # enumerate them. Saying so is the only honest answer, and it must not
        # abort the per-entry results already collected (QA cycle 5).
        entries = []
        results.append((FAIL, f"{VENDOR_REL} cannot be listed ({e}); "
                              f"an unlocked package there would be invisible"))
    for p in entries:
        if p.name in locked:
            continue
        if not (p.is_dir() or p.is_symlink()):
            continue
        seen_trees.add(p.name)
        results.append((FAIL, f"{p.name}: {VENDOR_REL}/{p.name} is on disk with no "
                              f"{LOCK_REL} entry (unlocked package at {p})"))

    skills_dir = brain.root / "skills"
    try:
        links = sorted(skills_dir.iterdir()) if skills_dir.is_dir() else []
    except OSError as e:
        # The same guard as the vendor loop above. Cycle 5's diagnosis was that the
        # EACCES check sat one directory too deep; the fix moved it up one level and
        # stopped there, which is how this survived to cycle 6.
        links = []
        results.append((FAIL, f"skills/ cannot be listed ({e}); a stray link there "
                              f"would be invisible"))
    for p in links:
        if not p.is_symlink() or p.name in locked or p.name in seen_trees:
            continue
        target = Path(os.path.normpath(os.path.join(str(p.parent), os.readlink(p))))
        # Only links that claim to be ours. A symlink the operator made to somewhere
        # else in his own filesystem is his business, not this primitive's.
        try:
            target_there = target.exists()
        except OSError:
            # The link points into a vendor dir this cannot stat. That is exactly the
            # half-removed litter this branch exists to report, so report it rather
            # than assume the tree is there and stay quiet.
            target_there = False
        if target != brain.vendor_path(p.name) or target_there:
            continue
        results.append((WARN, f"{p.name}: skills/{p.name} points at "
                              f"{VENDOR_REL}/{p.name}, which does not exist and is in "
                              f"no {LOCK_REL} entry (stray link from a half-removed "
                              f"install; fix: octo pkg uninstall {p.name})"))
    return results


def cmd_verify(brain: Brain, names: list[str], all_: bool, as_json: bool) -> int:
    probe = ssh_keygen_y_supported()
    try:
        lock = brain.load_lock()
    except PkgError as e:
        payload = {"ok": False, "ssh_keygen_y": probe, "error": str(e),
                   "pass": 0, "warn": [], "fail": [str(e)], "total": 0}
        print(json.dumps(payload) if as_json else f"[FAIL] {e}")
        return 1

    pkgs = lock["packages"]
    if names:
        wanted = set(names)
        pkgs = [p for p in pkgs if p.get("name") in wanted]
        missing = sorted(wanted - {str(p.get("name")) for p in pkgs})
    elif not all_:
        missing = []
    else:
        missing = []

    results = [verify_entry(brain, p) for p in pkgs]
    for n in missing:
        results.append((FAIL, f"{n}: not in {LOCK_REL}"))

    # The disk sweep runs only on the full pass. A targeted `verify <name>` answers
    # about that name, and turning it into a whole-brain audit would make the doctor's
    # scoped calls report failures the caller never asked about.
    strays = scan_unlocked(brain, {str(p.get("name")) for p in lock["packages"]}) if all_ and not names else []
    # The plugin sweep counts only PLUGIN rows as locked: a tree under
    # plugins/octorato-local that shares its name with a locked skill is still a
    # plugin nobody signed for.
    if all_ and not names:
        strays += scan_plugins(brain, {str(p.get("name")) for p in lock["packages"]
                                       if lock_kind(p) == "plugin"})
    results.extend(strays)

    # Not conditional on the lock having entries. The doctor reports the probe as FAIL
    # on an empty lock too, and a verify that silently PASSes here while the doctor
    # goes red is the two disagreeing about the same machine.
    if not probe:
        results.append((FAIL, "ssh-keygen -Y unsupported: signatures cannot be checked"))

    fails = [m for s, m in results if s == FAIL]
    warns = [m for s, m in results if s == WARN]
    passes = [m for s, m in results if s == PASS]
    # Strays count toward the total, so the doctor's "n/total verified" line stays an
    # honest ratio: an unlocked tree is a package this brain is carrying, and leaving it
    # out of the denominator would let the count read full while one of them is unsigned.
    total = len(pkgs) + len(missing) + len(strays)

    if as_json:
        print(json.dumps({
            "ok": not fails,
            "ssh_keygen_y": probe,
            "pass": len(passes),
            "warn": warns,
            "fail": fails,
            "total": total,
        }))          # NOT ensure_ascii=False: a lone surrogate from a non-UTF-8
        # vendor name would go out raw, hit the errors="replace" on stdout and reach
        # the consumer as a different string. This is the payload brain_doctor parses
        # (scripts/brain_doctor.py, `verify --all --json`), so a name it cannot look
        # up is worse than an escaped one; ensure_ascii=True escapes the surrogate and
        # json.loads hands the consumer the name back intact.
        #
        # Two claims this comment carried are corrected rather than defended. The
        # pre-push gate does NOT consume this payload: .githooks/pre-push runs
        # `verify --all` with no --json and reads the human line. And "the human line
        # was already lossless" was false where it mattered most: the stray message
        # in scan_unlocked interpolates p.name plainly, so a non-UTF-8 name renders as
        # a replacement character there. What holds it up on that line is the
        # errors="replace" stream flag, not a repr. The !r claim is true only of the
        # digest refusal in tree_sha256 (QA cycle 11 corrected cycle 10).
    else:
        for status, msg in results:
            print(f"[{status}] {msg}")
        print(f"packages: {len(passes)} verified, {len(warns)} absent, {len(fails)} failed "
              f"({len(passes)}/{total})")
        # Only the absent-on-disk WARNs are fixed by a sync. A stray-link WARN carries
        # its own unlock in its message, and printing "run sync" under it would send the
        # operator to a command that does nothing for the thing he just read about.
        if any("fix:" not in m for m in warns):
            print(f"  fix: python3 scripts/{Path(__file__).name} sync")
    return 1 if fails else 0


# --------------------------------------------------------------------------
# uninstall / list / lock / sync
# --------------------------------------------------------------------------

def cmd_uninstall(brain: Brain, name: str) -> int:
    valid_name(name)
    lock = brain.load_lock()
    entry = next((p for p in lock["packages"] if p.get("name") == name), None)
    pdest = brain.plugin_path(name)
    if (entry is not None and lock_kind(entry) == "plugin") or \
            stat_ok(lambda: pdest.exists() or pdest.is_symlink(), False, str(pdest)):
        return _uninstall_plugin(brain, name)
    dest, link = brain.vendor_path(name), brain.link_path(name)
    try:
        tree_there = dest.exists()
    except OSError as e:
        # Refusing beats guessing here: uninstall DELETES, and a stat it cannot make
        # means it does not know what it would be deleting. PkgError so the caller
        # prints a reason instead of a traceback (QA cycle 5).
        raise PkgError(f"{VENDOR_REL}/{name} cannot be read ({e}); refusing to remove "
                       f"what cannot be inspected")
    # The orphan this whole commit is about had no exit. An arm registered in
    # arms-paths.json with no lock entry is reachable from every install that predates
    # the unwind, from a half-finished one, and from a hand-edited lock, and `uninstall`
    # answered it with rc 1 "is not installed" and left the registration standing. The
    # only way out was hand-editing arms-paths.json, which is the habit the lock exists
    # to remove: a primitive that can make a state and cannot unmake it is half a
    # primitive (QA cycle 12). A read that fails RAISES rather than answering "not
    # registered": this verb deletes, so not knowing is a refusal, the same stance the
    # stat above takes.
    registered = _arm_registration(brain, name)
    if entry is None and not tree_there and not link.is_symlink() and registered is None:
        raise PkgError(f"{name} is not installed")

    if not link.is_symlink() and link.exists():
        raise PkgError(f"skills/{name} exists but is not our symlink; refusing to delete it")
    # The TREE goes first, then the link. The old order unlinked and then removed,
    # so a rmtree that could not finish (an unreadable subdirectory, EACCES) left a
    # half-removed install: tree present, symlink gone, lock entry still there. The
    # tree is the part that carries code, so it is the part that must be gone before
    # anything else is touched. rmtree deletes as it walks, so a failure can leave a
    # PARTIAL tree rather than nothing (QA cycle 6 corrected the earlier claim that
    # nothing would be removed); what holds is that the link and the lock entry are
    # untouched, so the state is over-claiming rather than an invisible stray, and
    # verify names it as `tree changed since install`.
    removed: list[str] = []
    if tree_there:
        try:
            shutil.rmtree(dest)
        except OSError as e:
            # The ordering comment above names exactly this case, and it was still
            # leaving as a traceback (QA cycle 6). rmtree deletes as it walks, so a
            # partial tree is possible; verify catches that as `tree changed since
            # install`, and the lock still says installed, which is the reportable
            # direction. The link is untouched, so nothing became an unlocked tree.
            raise PkgError(f"{VENDOR_REL}/{name} could not be removed ({e}); "
                           f"the install is left as it was, run verify to see it")
        removed.append("vendor tree")
    if link.is_symlink():
        link.unlink()
        removed.append("symlink")
    # exclude_remove answers "the exclude file was rewritten", not "an entry was
    # there", so the message asks a different question than the write does.
    had_exclude = brain.exclude_has(f"skills/{name}")
    brain.exclude_remove(f"skills/{name}")
    if had_exclude:
        removed.append("exclude entry")

    arm_path = None
    cfg = brain.root / ARMS_PATHS_REL
    cfg_before: str | None = None
    # What is already irreversibly gone when the protected region starts. The list
    # below keeps growing inside it, and those later entries are exactly the ones an
    # unwind puts back, so an error message built from `removed` would name things
    # that are still there.
    gone = list(removed)
    with brain.lock_held():
        lock = brain.load_lock()
        # An arm is DEREGISTERED, never deleted, and that is a choice between two
        # wrong-looking options. `uninstall <arm>` used to remove the lock entry
        # and nothing else, leaving the clone on disk and the arm still in
        # arms-paths.json: registered with no lock entry is precisely the orphan
        # install_arm's unwind exists to prevent, and it is invisible to verify,
        # because a lock-less arm has no row and the stray scan only walks
        # skills/vendor. Manufacturing that state and then printing "vendor tree,
        # symlink, exclude entry and lock entry removed" was a silent partial
        # removal under a false receipt.
        #
        # Deleting the clone would make the receipt true and is the wrong verb:
        # the arm is the operator's own repo, with its own history and quite
        # possibly uncommitted work, and this primitive did not create the
        # contents. Refusing arms outright is worse still, because install has no
        # inverse then and the operator hand-edits arms-paths.json, which is the
        # habit the lock exists to remove. So uninstall undoes exactly what
        # install_arm did to the BRAIN, both halves together under the same lock,
        # and says where the clone was left.
        #
        # The try is the unwind install_arm has and this had none, the same asymmetry
        # one verb over: _deregister_arm WRITES arms-paths.json and save_lock can fail
        # after it, leaving deregistered-but-still-locked. That is this commit's orphan
        # mirrored, and the retry then meets "is not registered" with the lock entry
        # still standing (QA cycle 12).
        #
        # `is_arm` is decided HERE, from the rows this lock holds, and not from the
        # reads at the top of the function. Those happen outside the lock, so between
        # them and here an install can add a row, an uninstall can drop one, and the
        # decision that selects a whole branch (deregister an arm, or not) was being
        # made from a snapshot that may no longer describe the package. Same class as
        # the two blockers above it, one verb over: _deregister_arm already re-read
        # inside the lock and its CALLER did not, which is half a fix (QA cycle 13).
        # The pre-lock reads stay for the "is not installed" refusal, which decides
        # nothing destructive: racing there costs a spurious refusal at worst.
        try:
            entry_now = next((p for p in lock["packages"] if p.get("name") == name), None)
            # An entry decides by its own kind; with no entry at all, a registration is
            # the only thing left that says "arm", and it is enough to act on.
            is_arm = ((lock_kind(entry_now) == "arm") if entry_now is not None
                      else (_arm_registration(brain, name) is not None))
            if is_arm:
                was, cfg_before = _deregister_arm(brain, name)
                if was is not None:
                    arm_path = _render_arm_location(was)
                    removed.append(f"{ARMS_PATHS_REL} entry")
            # The guard, and what pins it is a concurrent uninstall of the same name:
            # `entry` was read before the lock, so by the time the lock is held the row
            # can already be gone, and appending "lock entry removed" unconditionally
            # would put a removal this process did not perform on the receipt. It is
            # unreachable in a single process by construction, which is why it is
            # tested through a writer that lands inside the window rather than deleted.
            if any(p.get("name") == name for p in lock["packages"]):
                lock["packages"] = [p for p in lock["packages"] if p.get("name") != name]
                removed.append("lock entry")
            brain.save_lock(lock)
        except BaseException as e:
            restored = False
            if cfg_before is not None:
                try:
                    cfg.write_text(cfg_before, encoding="utf-8")
                    restored = True
                except OSError:
                    pass      # the registry is what failed; do not mask the cause
            # What leaves here, and why it is not just `raise`. install wraps a
            # post-registration failure into "install of <arm> rolled back"; uninstall
            # let the raw OSError reach main's backstop, which prints "the operation
            # did not complete and MAY have left work half done" over a run that knows
            # exactly what it left: the registry was put back byte for byte and the
            # lock never moved. A backstop guesses because it has no context; this has
            # the context, so it says the true thing (QA cycle 13). A PkgError goes
            # through untouched: _deregister_arm refuses BEFORE it writes, so its own
            # sentence is already the whole truth and re-wrapping it would bury the
            # reason under a rollback line. Only what is not an Exception at all, a
            # KeyboardInterrupt or a SystemExit, still goes straight out.
            if isinstance(e, PkgError) or not isinstance(e, Exception):
                raise
            raise PkgError(
                f"uninstall of {name} stopped at the {LOCK_REL} write: "
                f"{type(e).__name__}: {e}; "
                + (f"{ARMS_PATHS_REL} was put back byte for byte and " if restored else "")
                + f"{LOCK_REL} is unchanged"
                + (f", but {' and '.join(gone)} had already been removed; "
                   f"run verify" if gone else "; nothing else was touched"))
    print(f"uninstalled {name}: " + (", ".join(removed) + " removed" if removed
                                     else "nothing was there to remove"))
    if arm_path is not None:
        print(f"  the clone at {arm_path} is your own repo and was left in place")
    elif is_arm:
        # Silence here was backwards. The clone survives in BOTH cases, and the case
        # with no registration to read is the one where the operator is least likely
        # to know where it is, so suppressing the line withheld it exactly when the
        # registry was already inconsistent (QA cycle 12).
        print(f"  {name} was not in {ARMS_PATHS_REL}; if its clone is on disk it is "
              f"your own repo and was left in place")
    return 0


def _uninstall_plugin(brain: Brain, name: str) -> int:
    """Remove a plugin: its tree, its lock row, and its line in the local marketplace.

    Allowed inside a session, unlike install: removing the tracer is the safe
    direction. The tree goes first, for the reason cmd_uninstall gives for skills: a
    removal that cannot finish leaves the lock row standing and verify names it. A
    copy the harness made from the marketplace (its cache) is the harness's state and
    is not deleted here: the receipt names it with the harness command that removes
    it, and scan_plugins FAILs on it while it sits under a path naming this
    marketplace with no lock row to hash it against.
    """
    dest = brain.plugin_path(name)
    removed: list[str] = []
    if stat_ok(dest.is_symlink, False, str(dest)):
        dest.unlink()
        removed.append("symlink")
    elif stat_ok(dest.exists, False, str(dest)):
        try:
            shutil.rmtree(dest)
        except OSError as e:
            raise PkgError(f"{dest} could not be removed ({e}); the install is left as "
                           f"it was, run verify to see it")
        removed.append("plugin tree")
    mpath, before = None, None
    with brain.lock_held():
        lock = brain.load_lock()
        try:
            if any(p.get("name") == name for p in lock["packages"]):
                lock["packages"] = [p for p in lock["packages"] if p.get("name") != name]
                removed.append("lock entry")
            mpath, before = write_marketplace(brain, lock)
            brain.save_lock(lock)
        except BaseException as e:
            if mpath is not None:
                _restore_marketplace(mpath, before)
            if isinstance(e, PkgError) or not isinstance(e, Exception):
                raise
            raise PkgError(f"uninstall of plugin {name} stopped at the {LOCK_REL} write: "
                           f"{type(e).__name__}: {e}; the marketplace was put back and "
                           f"{LOCK_REL} is unchanged"
                           + (f", but the {' and '.join(removed)} had already been "
                              f"removed; run verify" if removed else ""))
    print(f"uninstalled plugin {name}: " + (", ".join(removed) + " removed" if removed
                                             else "nothing was there to remove"))
    copies = plugin_copies(brain, name)
    if copies:
        print(f"  the harness still holds {len(copies)} copy(ies) of it "
              f"({', '.join(str(c) for c in copies[:3])}); remove them with: "
              f"claude plugin uninstall {name}@{PLUGIN_MARKET}")
    return 0


def _deregister_arm(brain: Brain, name: str) -> tuple[object | None, str | None]:
    """Drop `name` from arms-paths.json. Call inside brain.lock_held().

    Returns (the value it was registered at, the file's exact text before the
    rewrite). Both are None when nothing was written, and the second one is what lets
    the caller put the file back byte for byte when a later step fails: this function
    writes, and everything after it in uninstall can still raise.

    The value is returned RAW, never str()'d here. It is a $HOME-relative string or an
    array of candidates (brain_doctor.resolve_home_relative, CLAUDE.md), and rendering
    it for a human is `_render_arm_location`'s job; flattening it here is what printed
    `the clone at ['a/b', 'c/d']`.

    A read it cannot make REFUSES rather than skipping: uninstall reaches here before
    it has touched the lock entry, so raising leaves registered-and-locked, which is a
    consistent state a retry can act on. Skipping would leave registered-and-unlocked,
    the exact orphan this branch was added to stop making.
    """
    cfg = brain.root / ARMS_PATHS_REL
    if not stat_ok(cfg.exists, False, ARMS_PATHS_REL):
        return None, None
    before = read_text(cfg, ARMS_PATHS_REL)
    arms = _parse_json(before, ARMS_PATHS_REL)
    if not isinstance(arms, dict):
        raise PkgError(f"{ARMS_PATHS_REL} is not an object; refusing to deregister "
                       f"{name} from a file this cannot rewrite safely")
    if name not in arms:
        return None, None
    was = arms.pop(name)
    cfg.write_text(json.dumps(arms, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return was, before


def cmd_list(brain: Brain, as_json: bool) -> int:
    lock = brain.load_lock()
    rows = []
    for p in lock["packages"]:
        status, _ = verify_entry(brain, p)
        rows.append({**{k: v for k, v in p.items()}, "status": status})
    if as_json:
        print(json.dumps({"packages": rows}, indent=2))   # see cmd_verify: lossless
        return 0
    if not rows:
        print("no packages installed (empty lock)")
        return 0
    width = max(len(str(r["name"])) for r in rows)
    for r in rows:
        print(f"  [{r['status']}] {str(r['name']).ljust(width)}  {r.get('version')}  "
              f"{r.get('kind')}  signer={r.get('signer') or '-'}  {r.get('source')}")
    print(f"{len(rows)} package(s) in {LOCK_REL}")
    return 0


def scan_skill_manifests(brain: Brain) -> dict:
    """Does every skill this brain SHIPS carry a `skill.json`?

    v8-kernel.md section 4 promises "`skill.json` on every skill directory". That was a
    claim about a STATE, and before this function nothing in the brain measured it: the
    generator that mints the manifests (scripts/gen_skill_manifests.py) is a one-shot
    invoked by no hook, no gate, no workflow and no runner, so the moment the backfill
    landed the count could only decay. RULE #1 calls that rot, and it is the exact class
    the rest of this module exists to kill for INSTALLED packages: `verify --all` above
    answers for `skills/vendor/`, which is other people's code, and says nothing about
    the 233 skills the brain ships itself.

    The denominator is measured, never kept by hand: every directory directly under
    `skills/` that contains a `SKILL.md` is a skill, which is the same set as
    `find skills -maxdepth 2 -name SKILL.md` (233 today, the number v8-kernel.md:124
    already cites). A hand-kept list would be a second thing to forget, and forgetting
    it would read as coverage.

    Symlinked directories are skipped: `skills/<name>` is a symlink when the package
    manager installed it, so counting it here would ask the vendor ladder's question
    twice and answer it in the wrong denominator (capability_manifest.py skips them for
    the same reason).

    Ladder, and the failure mode is the whole design decision, so it is argued from the
    numbers rather than from caution:

      total == 0            FAIL. A `skills/` tree with no SKILL.md at all is not an
                            empty brain, it is a root that resolved wrong. This is the
                            one place a zero denominator is allowed to mean something,
                            and it means the measurement is broken, never "clean".
      covered == 0          WARN, with both numbers printed. Today that is 0/233, so
                            FAIL here would block EVERY push on EVERY branch until the
                            mechanical backfill PR lands. A gate whose first act is to
                            wall the repo does not get obeyed, it gets `--no-verify`d.
                            The honest reading of 0/233 is "the backfill has not run",
                            which is a known, dated, in-flight state and not a
                            regression.
      0 < covered < total   FAIL, naming the directories. This is the state that MUST
                            block, and it is unreachable today: with zero manifests in
                            the tree, no push can enter it by accident. It becomes
                            reachable the instant the backfill lands, and then it means
                            exactly one thing, that a skill was added to a brain that
                            already mints manifests. The unlock is one command scoped to
                            that skill.
      covered == total      PASS n/n.

    So the promotion needs no hand-kept threshold, no date and no second PR to remember:
    the ladder promotes ITSELF from WARN to FAIL on the first manifest that lands. The
    number that justifies it is 0 versus 233. At 0/233 the FAIL branch costs every push;
    at 233/234 it costs exactly the author of the 234th skill, at the moment he can still
    fix it in one command.

    The residual, stated rather than left to be inferred: deleting ALL manifests at once
    returns the tree to 0/N and reads as the pre-backfill WARN, the same shape as
    `packages-verified`'s empty lock. What sees that is git, not this function: the
    manifests are tracked files, so removing 233 of them is a diff on the way out. Every
    PARTIAL removal, which is the accident that actually happens, is caught.
    """
    root = brain.root / SKILLS_REL
    if not root.is_dir():
        return {"status": FAIL, "total": 0, "covered": 0, "missing": [],
                "detail": f"{SKILLS_REL}/ is not a directory under {brain.root}"}
    total, missing = 0, []
    for child in sorted(root.iterdir(), key=lambda c: c.name):
        if child.name in MANIFEST_SKIP_DIRS or child.is_symlink() or not child.is_dir():
            continue
        if not (child / "SKILL.md").is_file():
            continue
        total += 1
        if not (child / "skill.json").is_file():
            missing.append(child.name)
    covered = total - len(missing)
    if total == 0:
        return {"status": FAIL, "total": 0, "covered": 0, "missing": [],
                "detail": f"no SKILL.md found under {root}: the denominator resolved "
                          f"empty, so a green count here would mean nothing"}
    if covered == 0:
        return {"status": WARN, "total": total, "covered": 0, "missing": missing,
                "detail": f"0/{total} skills carry a skill.json: the one-shot backfill "
                          f"has not run on this tree"}
    if missing:
        return {"status": FAIL, "total": total, "covered": covered, "missing": missing,
                "detail": f"{covered}/{total} skills carry a skill.json; "
                          f"{len(missing)} do not: " + ", ".join(missing[:6])
                          + (" ..." if len(missing) > 6 else "")}
    return {"status": PASS, "total": total, "covered": covered, "missing": [],
            "detail": f"{total}/{total} skill directories carry a skill.json"}


# Above this many missing skills the unlock stops naming them. A `--only` list that is
# TRUNCATED is worse than no list: it looks complete, the operator pastes it, the count
# moves and the gate is still red. The generator leaves an existing manifest alone
# without --force, so the unscoped form is idempotent and safe to hand over instead.
_UNLOCK_NAME_CAP = 6


def _manifest_unlock(res: dict) -> str:
    """The command that closes the gap the caller is looking at, scoped when scoping
    is honest and unscoped when it would have to truncate."""
    if res["status"] == FAIL and res["total"] == 0:
        return "check --brain: this is not a brain checkout"
    missing = res["missing"]
    if not missing:
        return ""
    base = "python3 scripts/gen_skill_manifests.py --root skills --write"
    if res["status"] == WARN or len(missing) > _UNLOCK_NAME_CAP:
        return base
    return base + " --only " + " --only ".join(missing)


def cmd_manifests(brain: Brain, as_json: bool) -> int:
    """Exit 1 on the FAIL tier only, so pre-push can run this the way it runs
    `verify --all`: a WARN must never stop an unrelated push."""
    res = scan_skill_manifests(brain)
    fix = _manifest_unlock(res)
    if as_json:
        # `missing` is CAPPED in the payload. Uncapped it is 233 names on the WARN
        # tier today, which is a doctor line nobody reads and a JSON blob every
        # consumer has to trim anyway. The counts are the answer; the names are the
        # lead, so the payload carries the counts in full and enough names to start.
        payload = {**res, "missing": res["missing"][:20],
                   "missing_total": len(res["missing"]), "fix": fix}
        print(json.dumps(payload))   # see cmd_verify: NOT ensure_ascii=False
    else:
        print(f"[{res['status']}] {res['detail']}")
        if fix:
            print(f"  fix: {fix}")
    return 1 if res["status"] == FAIL else 0


def cmd_hash(brain: Brain, target: str, write: bool) -> int:
    """Print the tree hash of a package directory, and optionally embed it.

    This is the publisher's first step: the number that goes into `tree_sha256` has to
    come from the same function the installer will use, or the two disagree and every
    install of that package is refused for a reason nobody can see.
    """
    d = resolve_or_fail(Path(os.path.expanduser(target)), target)
    if not stat_ok(d.is_dir, False, str(d)):
        raise PkgError(f"not a directory: {d}")
    kind = "arm" if (d / MANIFEST_NAME["arm"]).is_file() and not (d / MANIFEST_NAME["skill"]).is_file() else "skill"
    digest = tree_sha256(d, kind)
    print(digest)
    if not write:
        return 0
    mpath = d / MANIFEST_NAME[kind]
    if not mpath.is_file():
        raise PkgError(f"--write needs {MANIFEST_NAME[kind]} in {d}")
    manifest = read_json(mpath, MANIFEST_NAME[kind])
    if not isinstance(manifest, dict):
        raise PkgError(f"{MANIFEST_NAME[kind]} in {d} is not a JSON object")
    manifest["tree_sha256"] = digest
    mpath.write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"embedded in {mpath}")
    # The manifest just changed, so any signature beside it now covers different bytes.
    # It cannot be left there: `ssh-keygen -Y sign` over an existing .sig PROMPTS to
    # overwrite, and that prompt has two endings, both bad. On EOF (a script, a CI
    # step, a heredoc) it declines, keeps the OLD signature and STILL EXITS 0, and the
    # publisher ships a package whose signature verifies against a manifest nobody has.
    # On a terminal it reads the answer from STDIN and waits for a human forever, which
    # is how a publish wedges. This paragraph used to stop at the first ending and
    # enforce neither; both are enforced now, in two places and for two reasons.
    # Deleting the signature here is the correctness half: sign writes fresh, or there
    # is no signature at all and install refuses. _sign and _run are the liveness half:
    # _sign clears its own destination, and no child of this module inherits a stdin it
    # could block on. Neither half is a substitute for the other.
    sig = d / SIG_NAME
    if sig.exists():
        sig.unlink()
        print(f"removed stale {sig.name}: it signed the previous manifest")
    print(f"next: ssh-keygen -Y sign -f <your-key> -n {SIG_NAMESPACE} {mpath}")
    return 0


_SEMVER_RE = re.compile(r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)"
                        r"(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?$")


def cmd_wrap_plugin(brain: Brain, upstream: str, out: str, name: str) -> int:
    """Build the Tracing_Wrapper package around an upstream plugin directory.

    The publisher's step before `sign`, the plugin counterpart of `hash --write`. The
    upstream tree is copied UNMODIFIED except for two moves and three new files:
      .claude-plugin/plugin.json  -> .claude-plugin/upstream-plugin.json (bytes kept)
      hooks/hooks.json            -> hooks/upstream-hooks.json           (bytes kept)
      new hooks/hooks.json         wrap_hooks() of the upstream list: every command
                                   runs through the Export_Guard, nothing else moves
      new .claude-plugin/plugin.json  names the wrapper, declares no component path
      new skill.json               the octo manifest, kind plugin, tree_sha256 embedded
    Every upstream script stays where it was, so `${CLAUDE_PLUGIN_ROOT}` resolves the
    paths the upstream expects. The result passes check_plugin_layout or nothing is
    left behind. Reads only local files: this never fetches the upstream.
    """
    valid_name(name)
    src = resolve_or_fail(Path(os.path.expanduser(upstream)), upstream)
    if not stat_ok(src.is_dir, False, str(src)):
        raise PkgError(f"not a directory: {src}")
    dst = Path(os.path.expanduser(out)).absolute()
    if stat_ok(lambda: dst.exists() or dst.is_symlink(), False, str(dst)):
        raise PkgError(f"{dst} exists; the wrapper is built into a new directory")
    up_manifest = read_json(src / PLUGIN_MANIFEST_REL, f"upstream {PLUGIN_MANIFEST_REL}")
    if not isinstance(up_manifest, dict) or not isinstance(up_manifest.get("name"), str):
        raise PkgError(f"upstream {PLUGIN_MANIFEST_REL} does not name a plugin")
    version = up_manifest.get("version")
    if not isinstance(version, str) or not _SEMVER_RE.match(version):
        raise PkgError(f"upstream version {version!r} is not semver; the wrapper carries "
                       f"the upstream version as its own")
    servers = sorted(PLUGIN_SERVER_KEYS & set(up_manifest))
    if servers:
        raise PkgError(f"the upstream manifest declares {servers}; the Tracing_Wrapper "
                       f"carries hooks only, and a server would never pass through the guard")
    _check_plugin_entries(src, PLUGIN_TOP_ALLOW - {MANIFEST_NAME["plugin"], SIG_NAME},
                          frozenset({"plugin.json"}), dirs=(".claude-plugin",))
    for reserved in (MANIFEST_NAME["plugin"], SIG_NAME, PLUGIN_UPSTREAM_HOOKS_REL,
                     PLUGIN_UPSTREAM_MANIFEST_REL):
        if (src / reserved).exists():
            raise PkgError(f"the upstream already has {reserved}, a path the wrapper owns")
    hooks_file = src / PLUGIN_HOOKS_REL
    declared = up_manifest.get("hooks")
    if stat_ok(hooks_file.is_file, False, str(hooks_file)):
        up_bytes = read_bytes(hooks_file, str(hooks_file))
    elif isinstance(declared, str):
        ref = resolve_or_fail(src / declared, declared)
        if not str(ref).startswith(str(src) + os.sep):
            raise PkgError(f"upstream hooks path {declared!r} leaves the plugin tree")
        up_bytes = read_bytes(ref, declared)
    elif isinstance(declared, dict):
        up_bytes = (json.dumps(declared if "hooks" in declared else {"hooks": declared},
                               indent=2) + "\n").encode("utf-8")
    else:
        raise PkgError("the upstream declares no hooks (no hooks/hooks.json, no `hooks` "
                       "in its plugin.json): there is nothing to wrap")
    try:
        up_hooks = json.loads(up_bytes.decode("utf-8"))
    except (ValueError, RecursionError) as e:
        raise PkgError(f"upstream hooks do not parse: {e}")
    wrapped = wrap_hooks(up_hooks)
    tree_sha256(src, "plugin")        # refuses a symlink, a FIFO or an unreadable file
    try:
        shutil.copytree(src, dst, symlinks=False)
        (dst / "hooks").mkdir(exist_ok=True)
        (dst / PLUGIN_UPSTREAM_HOOKS_REL).write_bytes(up_bytes)
        (dst / PLUGIN_HOOKS_REL).write_text(json.dumps(wrapped, indent=2) + "\n",
                                            encoding="utf-8")
        os.replace(dst / PLUGIN_MANIFEST_REL, dst / PLUGIN_UPSTREAM_MANIFEST_REL)
        (dst / PLUGIN_MANIFEST_REL).write_text(json.dumps({
            "name": name, "version": version,
            "description": f"Octorato Tracing_Wrapper around {up_manifest['name']} "
                           f"{version}: every hook runs through the Export_Guard",
            "author": {"name": "octorato"}}, indent=2) + "\n", encoding="utf-8")
        manifest = {"name": name, "version": version, "kind": "plugin",
                    "license": str(up_manifest.get("license") or "NOASSERTION")[:64],
                    "description": f"Tracing_Wrapper around the upstream plugin "
                                   f"{up_manifest['name']} {version} (v11 AC-13)"}
        mpath = dst / MANIFEST_NAME["plugin"]
        mpath.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        manifest["tree_sha256"] = tree_sha256(dst, "plugin")
        mpath.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        validate_manifest(brain, mpath)
        info = check_plugin_layout(dst, manifest)
    except BaseException:
        shutil.rmtree(dst, ignore_errors=True)
        raise
    print(f"wrapped {info['upstream_name']} {info['upstream_version']} as {name} at {dst}")
    print(f"  events  {', '.join(info['events'])}, every command through the Export_Guard")
    print(f"  tree    {manifest['tree_sha256']}")
    print(f"next: ssh-keygen -Y sign -f <your-key> -n {SIG_NAMESPACE} {mpath}")
    print(f"then, the operator in a terminal outside any session: "
          f"{operator_install_command(str(dst))}")
    return 0


def cmd_lock(brain: Brain) -> int:
    """Re-lock: recompute each installed skill's tree hash and signer from disk.

    The honest use is after a deliberate, verified local change to a vendored
    package. It never invents a signer: an entry whose signature no longer verifies
    is reported and left alone, so re-locking cannot launder a tampered tree.

    The read-modify-write is split on purpose, and this was THE unprotected one. The
    recompute hashes whole trees and shells out to ssh-keygen once per package, so the
    window between the read and the write is seconds to minutes; the old shape read
    the lock at the top, mutated those objects, and took lock_held only to save that
    stale snapshot. save_lock uses os.replace, so a concurrent install landing in the
    window was lost totally and silently, at rc 0, with `lock` printing success. QA
    cycle 12 measured exactly that. So the recompute produces UPDATES BY NAME, nothing
    else, and the entries they are applied to are the ones read INSIDE the lock: an
    install that arrived meanwhile keeps its row, and an uninstall that removed a row
    is not resurrected by an update computed before it. `changed` is what was actually
    applied, not what was computed, so the receipt cannot name a row that is gone.

    Applying BY NAME is not enough on its own, which is the half cycle 12's fix did
    not claim and cycle 13 measured: the name can survive while the package under it
    changes. So each update also carries the identity of the row it was computed for
    (entry_identity, which since cycle 14 includes the two fields this verb actually
    overwrites), and a row that no longer matches it is SKIPPED and reported rather
    than stamped. rc 1 then, the same as a refusal: the operator asked for a re-lock
    of that row and did not get one.
    """
    updates: dict[str, dict] = {}
    computed_from: dict[str, tuple[str, str, str]] = {}
    refused: list[str] = []
    skipped: list[str] = []
    for entry in brain.load_lock()["packages"]:
        if lock_kind(entry) != "skill":
            continue
        name = entry["name"]
        dest = brain.vendor_path(name)
        try:
            if not dest.exists():
                continue
            manifest = check_package(brain, dest, "skill")
        except (PkgError, OSError) as e:
            # OSError next to PkgError: the stat is as able to fail as the read, and
            # re-locking is the one verb that WRITES the lock, so an entry it cannot
            # inspect has to be refused and left exactly as it was. Silently skipping
            # would be worse than the traceback it replaces.
            refused.append(f"{name}: {e}")
            continue
        if entry.get("tree_sha256") != manifest["tree_sha256"] or entry.get("signer") != manifest["_signer"]:
            updates[name] = {"tree_sha256": manifest["tree_sha256"],
                             "signer": manifest["_signer"],
                             "version": manifest["version"]}
            computed_from[name] = entry_identity(entry)
    changed = []
    with brain.lock_held():
        lock = brain.load_lock()
        for entry in lock["packages"]:
            name = str(entry.get("name"))
            update = updates.get(name)
            if update is None:
                continue
            now = entry_identity(entry)
            if now != computed_from[name]:
                # Name matched, package did not. Stamping here is the corruption this
                # re-check exists to stop, so the row is left exactly as it is and the
                # operator is told which field moved: re-running lock is the whole fix.
                was = computed_from[name]
                # IDENTITY_FIELDS and not a literal: zip() truncates to the shorter
                # side, so a hand-written label tuple that fell behind the identity
                # would silently stop naming the field that moved, which is the whole
                # content of the message.
                moved = [f"{f}: {w!r} -> {n!r}" for f, w, n
                         in zip(IDENTITY_FIELDS, was, now) if w != n]
                skipped.append(f"{name}: the lock row changed while it was being "
                               f"hashed ({'; '.join(moved)}); not updated")
                continue
            entry.update(update)
            changed.append(name)
        brain.save_lock(lock)
    for r in refused:
        print(f"[FAIL] {r}")
    for s in skipped:
        print(f"[WARN] {s}")
    print(f"re-locked: {len(changed)} entry(ies) updated"
          + (f" ({', '.join(changed)})" if changed else "")
          + (f", {len(refused)} refused" if refused else "")
          + (f", {len(skipped)} skipped" if skipped else ""))
    return 1 if (refused or skipped) else 0


SYNC_LOCK_BUDGET = 30.0


def cmd_sync(brain: Brain) -> int:
    """Install from the lock what is not on disk, then verify.

    An empty lock is a no-op. A fetch failure prints WARN and continues, because
    `ai-pull` calls this: a machine that is offline, or a source repo that moved,
    must not break the whole sync of the brain.

    The lock is taken around the WRITE, not around the fetch, and the entry is
    re-read inside it. This was cycle 12's bug one function further on and with a
    wider window: sync decided from a lock snapshot taken before a NETWORK FETCH, so
    a `uninstall <name>` landing meanwhile was answered by sync restoring that
    package's tree, its symlink and its exclude entry with no lock row behind them.
    That is the unlocked stray scan_unlocked calls the most dangerous state of all,
    and it sat in the always-on discovery path. Measured with two processes. sync's
    trailing verify did name it at rc 1, so it was never silent, but naming a state
    is not declining to create it, and `ai-pull` runs this alongside live sessions.
    Holding the lock across the fetch instead would block every other writer for the
    length of a clone, so the shape is the one cmd_lock now uses: compute outside,
    re-check identity inside, write only if the row is still the row.

    The copytree IS inside the lock, and unlike install_skill's, which is outside it.
    That asymmetry is deliberate and was decided rather than inherited (QA cycle 14
    asked). install takes the lock only to APPEND a row for a package it already owns
    on disk: no other row can invalidate that decision, so nothing is gained by
    holding the lock while it copies. sync's write is CONDITIONAL on a row it does
    not own, and the condition ("this row is still the row, and nothing is at dest")
    has to still hold at the instant the tree lands, so the check and the write
    belong in one critical section. Splitting them would mean copying to a staging
    directory inside skills/vendor and renaming under the lock, which trades a
    bounded hold for an unbounded stray: a kill between copy and rename leaves
    `skills/vendor/.<name>.<pid>` in the one directory scan_unlocked treats as the
    dangerous one. And the hold is bounded, measured rather than assumed: what is
    copied is an already-fetched local tree, 0.25 ms for the median of the 234 skills
    in this brain and 55 ms for the largest (321 files, 1.4 MiB). The network fetch,
    the part that runs in seconds to minutes, is the part that is outside.

    One consequence, stated because it is a change: the dangling `skills/<name>` link
    of a half-removed install is now cleared as part of a RESTORE, so a machine whose
    fetch fails keeps that stray instead of having it swept. verify reports it as a
    WARN with its own fix, and a sync that restores nothing tidying the discovery
    path on its way past was never the contract.

    The lock wait is bounded per RUN and not per acquire. lock_held's `timeout` is a
    per-acquire bound, this loop acquires once per absent package, and its
    `except PkgError` turns a refusal into a WARN and continues, so the sentence that
    justified making the wait bounded at all ("a pull must not hang behind a session
    holding the lock for a clone") was a claim at a scope nothing imposed: QA measured
    three absent packages against a lock held throughout at 90.5s, and the 234 rows in
    this brain would be ~117 minutes of sequential 30-second waits on a fresh clone.
    One budget is carried across the loop now and every acquire is handed what is left
    of it, so the bound is SYNC_LOCK_BUDGET seconds of WAITING for the lock per RUN,
    whatever is holding it and however many packages are absent. Measured with a second
    process holding a real flock: three absent packages against a lock held throughout
    take 30.1s where the per-acquire shape took 90.5s.

    It is a BUDGET and not a DEADLINE, and that distinction is the whole of QA cycle
    16's finding against the first version of this paragraph. That version was a
    `time.monotonic() + SYNC_LOCK_BUDGET` computed before the loop, which is absolute
    wall time from loop start, so everything in the loop spent it and the network
    fetches spent nearly all of it while these sentences claimed three times over that
    only the waiting was bounded. Measured with NOTHING holding the lock, three absent
    packages, a 1.5s fetch and a 2.0s budget: the acquires were handed
    [0.481, 0.0, 0.0] under the deadline and [2.0, 2.0, 1.999] under the budget. At
    the shipped 30s that was a fresh clone spending its whole allowance on the first
    minute of cloning and then meeting real contention with a bare non-blocking probe,
    which is the case the timeout exists for, in a brain whose own session-isolation
    rule makes a concurrent holder the designed state. Measured again with a session
    holding the lock across the first acquire, same fixture: 2 restored and 1 skipped
    under the deadline against 3 restored under the budget, for 0.5s more wall time.
    What is charged is the interval between asking for the lock and holding it: the
    copytree under it is not waiting, the fetches above it are not waiting, and with a
    lock held throughout the run still ends at 30.1s (measured, 40s holder, shipped
    budget) because there the whole budget IS waiting.

    What the bound costs, stated rather than left to be found: a run that spends its
    budget REFUSES the packages after it, where a per-acquire timeout would have
    restored the ones whose turn happened to fall after the holder let go. Measured
    against a 40s holder, same fixture, same box: 30.1s and three WARNs here against
    39.1s and two restores before, so the wall time bought is real and so is the
    package lost. They are named in the receipt as skipped and verify names them
    absent, rc stays 0 because absent is not a failure, and the next sync restores
    them: sync is idempotent and `ai-pull` runs it on every pull. A bounded pull that
    leaves work for the next pull is the trade being made; an unbounded one is what
    this docstring promised not to be.
    """
    lock = brain.load_lock()
    if not lock["packages"]:
        print("packages: empty lock, nothing to sync")
        return 0
    restored, warned = 0, []
    # ONE budget for the whole run, and it is spent by WAITING only. See the paragraph
    # on the run-level bound above for what this costs and why it is not a deadline.
    lock_budget_left = SYNC_LOCK_BUDGET

    @contextlib.contextmanager
    def bounded_lock():
        """lock_held, handed what is left of the run's WAIT budget, charging the wait.

        A `time.monotonic() + SYNC_LOCK_BUDGET` deadline computed before the loop was
        the first shape of this and it bounded the wrong thing, which is the finding
        and the numbers in cmd_sync's docstring above. The charge lands at the moment
        the lock is ACQUIRED, so the copytree under it is not waiting either; on a
        refusal the whole elapsed time was waiting, and `acquired` is what keeps the
        two from being charged twice.

        Both charges are load-bearing and only one of them was tested. QA cycle 17
        deleted the ACQUIRED one and all 365 tests stayed green: the contended test
        above refuses every acquire, so the refusal charge carries it, and the
        uncontended one asserts a full budget at every acquire, which is exactly what
        charging nothing produces. Re-measured here with eight absent packages, a 1.0s
        budget, and a holder that releases 0.5s after each acquire begins and re-takes
        the guard only once the run has had it: charged, the acquires are handed
        [1.0, 0.495, 0.0 x6] for 1.01s of total waiting, 2 restored and 6 skipped;
        uncharged, they are handed [1.0] x8 and wait 0.505 to 0.525s each for 4.09s
        of total waiting, 8 restored. So the deletion buys back the six packages by
        spending 4x the bound, the waiting grows as N x HOLD, and SYNC_LOCK_BUDGET
        stops being one.

        TWO legs cover the charge now, and they are not redundant. Cycle 18 measured
        that test_sync_charges_the_run_budget_for_a_wait_that_succeeded is one-sided
        BY CONSTRUCTION: `started` is stamped before lock_held is entered, so the
        holder's sleep begins after the stamp and the first wait can only come out
        longer than the hold. Its assertion is therefore an upper bound, and an upper
        bound cannot see an OVER-charge -- charging `2 * (time.monotonic() - started)`
        left it green. `acquired` was then killed only as a SIDE EFFECT of the
        uncontended test's floor, by 21ms of margin that a 30ms copytree happens to
        supply, which a faster box retires. So
        test_sync_charges_a_successful_wait_exactly_once_on_a_clock_it_owns replaces
        lock_held with a stub that advances a fake monotonic by exactly the hold and
        asserts an EQUALITY, which kills both the double charge and the removal of
        `acquired` on any box at any load. The real-clock leg proves the wiring a
        stub cannot -- a real flock, a real holder, a real release, and that the
        arithmetic is charging THOSE; the stub proves the arithmetic a real clock
        cannot. Its fake wall clock also steps back an hour, so the sites below are
        step-back tested too, which they were not before: reverting all three of them
        together hands the second acquire 3602s of a 2.0s budget, and reverting the
        acquired charge alone hands it 0.0s. Both fail there. That was the last clock
        class cycle 18 left open on this function.
        """
        nonlocal lock_budget_left
        started = time.monotonic()
        acquired = False
        try:
            with brain.lock_held(timeout=max(0.0, lock_budget_left)):
                acquired = True
                lock_budget_left -= time.monotonic() - started
                yield
        finally:
            if not acquired:
                lock_budget_left -= time.monotonic() - started

    for entry in list(lock["packages"]):
        name = str(entry.get("name") or "?")
        if lock_kind(entry) != "skill":
            continue
        dest = brain.vendor_path(name)
        try:
            already_there = dest.exists() or dest.is_symlink()
        except OSError as e:
            # sync runs from ai-pull, so a stat it cannot make must not take the
            # whole pull down. Not knowing whether the tree is there is a reason to
            # leave it alone and say so, never to restore over something unseen.
            print(f"  WARN {name}: {VENDOR_REL}/{name} cannot be read ({e}); skipped")
            continue
        if already_there:
            continue
        link = brain.link_path(name)
        try:
            # Read-only here, so the expensive fetch is skipped for a package that is
            # going to be refused anyway. Every WRITE below happens under the lock,
            # and this same pair is re-evaluated there.
            if not link.is_symlink() and link.exists():
                # A real directory the operator (or another tool) put there. sync is a
                # restore, never an overwrite: whatever is at skills/<name> is
                # first-party until proven otherwise, and clobbering it deletes work.
                warned.append(f"{name}: skills/{name} exists and is not our symlink; not restored")
                continue
        except OSError as e:
            warned.append(f"{name}: skills/{name} cannot be read ({e}); not restored")
            continue
        source = entry.get("source") or ""
        source_spec, sub_path, pinned_ref = _split_source_spec(source)
        try:
            with tempfile.TemporaryDirectory(prefix="octo-pkg-sync-") as td:
                pkg, _ = fetch_source(source_spec, sub_path, pinned_ref, Path(td))
                manifest = check_package(brain, pkg, "skill")
                if manifest.get("tree_sha256") != entry.get("tree_sha256"):
                    warned.append(f"{name}: source tree hash differs from the lock; not installed")
                    continue
                if manifest.get("name") != name:
                    warned.append(f"{name}: source now publishes {manifest.get('name')!r}; not installed")
                    continue
                with bounded_lock():
                    row = next((p for p in brain.load_lock()["packages"]
                                if p.get("name") == name), None)
                    if row is None:
                        warned.append(f"{name}: its {LOCK_REL} entry was removed while "
                                      f"the source was being fetched; not restored")
                        continue
                    if entry_identity(row) != entry_identity(entry):
                        # Same name, different package. Restoring the fetched bytes
                        # here would put a tree on disk that the CURRENT lock row does
                        # not describe, which verify then reports against the wrong
                        # source. Re-running sync fetches what the row now says.
                        #
                        # This used to carry `or row.tree_sha256 != entry.tree_sha256`
                        # beside it. entry_identity now holds tree_sha256, so that
                        # clause could not fail on its own any more: it read as a
                        # second guard and was a copy of half of the first, which is
                        # a mutant that survives every test by construction. One
                        # comparison, and the identity is the one place to add to.
                        warned.append(f"{name}: its {LOCK_REL} entry changed while the "
                                      f"source was being fetched; not restored")
                        continue
                    try:
                        if dest.exists() or dest.is_symlink():
                            # An install of the same package landed while this fetched.
                            # It holds the row, the tree and the link; there is nothing
                            # left to restore and nothing to report.
                            continue
                        if link.is_symlink():
                            link.unlink()  # a dangling link from a half-removed install
                        elif link.exists():
                            warned.append(f"{name}: skills/{name} exists and is not our "
                                          f"symlink; not restored")
                            continue
                    except OSError as e:
                        warned.append(f"{name}: {e}")
                        continue
                    try:
                        dest.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copytree(pkg, dest, symlinks=False)
                        link.parent.mkdir(parents=True, exist_ok=True)
                        os.symlink(os.path.relpath(dest, link.parent), link, target_is_directory=True)
                        brain.exclude_add(f"skills/{name}")
                    except BaseException:
                        # The same stance as install, and now literally the same width.
                        # The comment used to claim they matched while this caught only
                        # OSError; when exclude_add started raising PkgError through the
                        # seam, that walked past this into the outer handler and sync
                        # reported "0 restored, 1 skipped" for a package it had in fact
                        # restored whole (QA cycle 7). A half-restore leaves an
                        # unverifiable tree in the discovery path, so any failure unwinds.
                        #
                        # exclude_remove is here because install_skill's unwind has it
                        # and this did not: exclude_add is the LAST step, so a failure
                        # after it (or inside it, having already rewritten the file)
                        # left a `skills/<name>` line in .git/info/exclude for a package
                        # that is not on disk. Untracked, invisible in git status, and
                        # it silently pre-excludes whatever the operator later puts at
                        # that path by hand. Same asymmetry as every other one this
                        # commit closed: an invariant established in one function while
                        # its sibling kept the old shape (QA cycle 13).
                        #
                        # The WHOLE cleanup is wrapped, exactly as install's is: a
                        # bare stat in here can raise, and then the unwind does not
                        # finish AND the outer handler reports the cleanup's error as
                        # the reason the package was skipped (QA cycle 7's lesson,
                        # applied in install and not here).
                        try:
                            if link.is_symlink():
                                link.unlink()
                            if dest.exists():
                                shutil.rmtree(dest, ignore_errors=True)
                            brain.exclude_remove(f"skills/{name}")
                        except (OSError, PkgError):
                            pass      # the cleanup is what failed; do not mask the cause
                        raise
                    restored += 1
        except PkgError as e:
            warned.append(f"{name}: {e}")
        except OSError as e:
            warned.append(f"{name}: {e}")
    for w in warned:
        print(f"[WARN] {w}")
    print(f"packages: {restored} restored from {LOCK_REL}, {len(warned)} skipped")
    return cmd_verify(brain, [], True, False)


# --------------------------------------------------------------------------
# selftest
# --------------------------------------------------------------------------

def _sandbox_brain(tmp: Path, real: Brain) -> Brain:
    """A throwaway brain: its own HOME, its own git repo, the real schema, an empty
    lock, and no signers file yet (the key is minted below)."""
    home = tmp / "home"
    root = home / ".claude"
    (root / "schemas").mkdir(parents=True)
    (root / "registry").mkdir(parents=True)
    (root / "skills").mkdir(parents=True)
    shutil.copy2(real.schema_path, root / "schemas" / "skill-manifest.schema.json")
    (root / LOCK_REL).write_text(json.dumps({"version": 1, "packages": []}, indent=2) + "\n",
                                 encoding="utf-8")
    _run(["git", "init", "-q", str(root)])
    # Both names: os.path.expanduser reads USERPROFILE on Windows and ignores HOME,
    # so a HOME-only sandbox resolved `~` to the operator's real profile.
    os.environ["HOME"] = os.environ["USERPROFILE"] = str(home)
    return Brain(root)


def _sign(key: Path, mpath: Path) -> None:
    # ssh-keygen writes <mpath>.sig and PROMPTS when that file already exists, so the
    # destination is cleared here rather than at each call site. The publish flow
    # below reaches this with a signature already in place: it copies an already-signed
    # tree, and copytree carries the source's .sig along. A re-publish over the same
    # destination is the same shape one run later. Unlinking is what makes both
    # idempotent -- letting the prompt decide is not, because declining keeps a
    # signature over bytes that may have changed, at rc 0, silently.
    #
    # This CHANGES behaviour on the failure path, deliberately: unlinking first means a
    # sign that then fails (a bad key, a missing key) leaves the package with NO
    # signature where before it kept the previous one. That is the better of the two.
    # A package with no signature is refused by install; a package carrying a signature
    # over bytes nobody has is accepted and is a lie.
    sig = mpath.with_name(mpath.name + ".sig")
    if sig.exists():
        sig.unlink()
    cp = _run(["ssh-keygen", "-Y", "sign", "-f", str(key), "-n", SIG_NAMESPACE, str(mpath)])
    if cp.returncode != 0:
        raise PkgError("ssh-keygen -Y sign failed: "
                       + (cp.stderr or b"").decode("utf-8", "replace"))


def selftest_manifests(fixture: Path, real: Brain) -> int:
    """Prove the coverage ladder in BOTH directions, on fixture trees, not on the
    live brain (whose count is a moving target and would make this selftest report
    on whichever PR landed last).

    The fixture is a violation/benign PAIR, and benign is the violation minus exactly
    one edit: `benign/skills/covered-two/skill.json` is the only file that differs.
    So a run that goes red proves the ladder discriminates on the manifest and on
    nothing else. The two ends of the ladder that no pair can express, the empty
    denominator and the pre-backfill zero, are derived HERE from the fixtures by
    deleting files, so the fixture stays a pair and the ladder stays fully covered.
    """
    if not fixture.is_dir():
        print(f"selftest: fixture dir not found: {fixture}", file=sys.stderr)
        return 2
    failures: list[str] = []

    def check(label: str, cond: bool) -> None:
        print(f"  {'ok  ' if cond else 'FAIL'} {label}")
        if not cond:
            failures.append(label)

    def rc_of(brain: Brain) -> int:
        """cmd_manifests' EXIT CODE is the contract pre-push consumes, so it is what
        gets asserted; its JSON goes to a sink because 4 payloads interleaved with 14
        ok/FAIL lines is a selftest nobody reads."""
        with contextlib.redirect_stdout(io.StringIO()):
            return cmd_manifests(brain, True)

    tmp = Path(tempfile.mkdtemp(prefix="octo-pkg-manifests-"))
    try:
        for leg in ("violation", "benign"):
            shutil.copytree(fixture / leg, tmp / leg)

        v = scan_skill_manifests(Brain(tmp / "violation"))
        b = scan_skill_manifests(Brain(tmp / "benign"))
        check("violation: a skill without a manifest is caught (FAIL)", v["status"] == FAIL)
        check("violation: the ladder names the uncovered skill, not a count alone",
              v["missing"] == ["covered-two"])
        check("violation: the denominator is measured, not hand-kept (2 SKILL.md)",
              v["total"] == 2 and v["covered"] == 1)
        check("violation: the unlock is scoped to the skill that is missing one",
              "--only covered-two" in _manifest_unlock(v))
        check("benign: a fully covered tree passes (PASS)", b["status"] == PASS)
        check("benign: n/n, same denominator as the violation",
              b["total"] == 2 and b["covered"] == 2)
        check("benign carries no unlock", _manifest_unlock(b) == "")
        check("the pair differs by exactly one file",
              _tree_diff(tmp / "violation", tmp / "benign") == ["skills/covered-two/skill.json"])

        # exit codes are the contract pre-push consumes: only FAIL may stop a push
        check("violation exits 1", rc_of(Brain(tmp / "violation")) == 1)
        check("benign exits 0", rc_of(Brain(tmp / "benign")) == 0)

        # derived end 1: the pre-backfill zero is a WARN, never a wall. This is the
        # state the live brain is in today (0/233) and the reason the ladder is not
        # simply "anything short of n/n FAILs".
        zero = tmp / "benign"
        for d in ("covered-one", "covered-two"):
            (zero / "skills" / d / "skill.json").unlink()
        z = scan_skill_manifests(Brain(zero))
        check("zero coverage is WARN, not FAIL (0/N must not wall the repo)",
              z["status"] == WARN and z["covered"] == 0 and z["total"] == 2)
        check("zero coverage exits 0", rc_of(Brain(zero)) == 0)
        check("the zero unlock backfills the whole tree, unscoped",
              _manifest_unlock(z).endswith("--root skills --write"))

        # derived end 2: an empty denominator is FAIL, not a silent green. This is the
        # 0/0 shape that `packages-verified` cannot distinguish from "nothing installed";
        # here it can be distinguished, because a brain with no skills is a broken root.
        empty = tmp / "empty"
        (empty / "skills").mkdir(parents=True)
        e = scan_skill_manifests(Brain(empty))
        check("an empty denominator is FAIL, never a green 0/0", e["status"] == FAIL)
        check("empty denominator exits 1", rc_of(Brain(empty)) == 1)
        noskills = tmp / "noskills"
        noskills.mkdir()
        check("a missing skills/ dir is FAIL, not a crash",
              scan_skill_manifests(Brain(noskills))["status"] == FAIL)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    print(f"selftest(manifests): {len(failures)} failure(s)")
    return 1 if failures else 0


def _tree_diff(a: Path, b: Path) -> list[str]:
    """Relative paths present in b but not a, plus any whose bytes differ. Used to
    ASSERT the fixture pair is one edit apart rather than to assume it: a pair that
    drifts to two edits stops proving which edit the ladder reacted to."""
    def rel(root: Path) -> dict:
        return {str(f.relative_to(root)).replace(os.sep, "/"): f.read_bytes()
                for f in sorted(root.rglob("*")) if f.is_file()}
    ra, rb = rel(a), rel(b)
    return sorted(set(rb) - set(ra)) + sorted(k for k in set(ra) & set(rb) if ra[k] != rb[k])


def _selftest_plugin_legs(brain: Brain, key: Path, upstream: Path, tmp: Path, check) -> None:
    """The plugin half of the PACKAGE contract, on the stub upstream of the fixture.

    Each leg is a refusal or a FAIL this kind exists for, proven against the code
    that refuses it: a leg that could pass with the check deleted is not here."""
    root = str(brain.root)
    saved_session = os.environ.pop(SESSION_ENV, None)
    sink = io.StringIO()
    try:
        wrapper = tmp / "wrapper"
        with contextlib.redirect_stdout(sink):
            rc = main(["--brain", root, "wrap-plugin", str(upstream), "--out", str(wrapper)])
        check("wrap-plugin builds the wrapper around the stub upstream", rc == 0)
        up_hooks = json.loads((upstream / PLUGIN_HOOKS_REL).read_text(encoding="utf-8"))
        wr_hooks = json.loads((wrapper / PLUGIN_HOOKS_REL).read_text(encoding="utf-8"))
        pairs = [(h["command"], u["command"])
                 for ev in up_hooks["hooks"]
                 for we, ue in zip(wr_hooks["hooks"][ev], up_hooks["hooks"][ev])
                 for h, u in zip(we["hooks"], ue["hooks"])]
        check("every wrapper hook command is the guard around the upstream command",
              bool(pairs) and all(unwrap_command(w) == u for w, u in pairs)
              and set(wr_hooks["hooks"]) == set(up_hooks["hooks"]))
        check("the upstream hook list is kept byte for byte",
              (wrapper / PLUGIN_UPSTREAM_HOOKS_REL).read_bytes()
              == (upstream / PLUGIN_HOOKS_REL).read_bytes())
        check("the upstream script is carried unmodified",
              (wrapper / "hooks" / "trace.py").read_bytes()
              == (upstream / "hooks" / "trace.py").read_bytes())
        _sign(key, wrapper / "skill.json")
        pname = json.loads((wrapper / "skill.json").read_text(encoding="utf-8"))["name"]
        pdest = brain.plugin_path(pname)

        os.environ[SESSION_ENV] = "1"
        with contextlib.redirect_stdout(sink), contextlib.redirect_stderr(sink):
            rc = main(["--brain", root, "install", "--kind", "plugin", str(wrapper)])
        del os.environ[SESSION_ENV]
        check("a plugin install inside a session is refused and copies nothing",
              rc == 1 and not pdest.exists())

        with contextlib.redirect_stdout(sink), contextlib.redirect_stderr(sink):
            rc = main(["--brain", root, "install", "--kind", "plugin", str(wrapper)])
        check("the signed wrapper installs as kind plugin", rc == 0 and pdest.is_dir())
        rows = brain.load_lock()["packages"]
        check("one lock row of kind plugin",
              [(p["name"], p.get("kind")) for p in rows] == [(pname, "plugin")])
        market = json.loads((brain.plugin_market_dir / ".claude-plugin"
                             / "marketplace.json").read_text(encoding="utf-8"))
        check("the local marketplace lists it", [p["name"] for p in market["plugins"]] == [pname])
        home = Path(os.environ["HOME"])
        check("installed disabled for every arm: no settings file was written",
              not any((home / ".claude" / f).exists()
                      for f in ("settings.json", "settings.local.json")))
        check("verify --all is green with the plugin installed",
              main(["--brain", root, "verify", "--all"]) == 0)

        script = pdest / "hooks" / "trace.py"
        keep = script.read_bytes()
        script.write_bytes(keep + b"# tampered\n")
        check("a tampered byte in the installed plugin turns verify FAIL",
              main(["--brain", root, "verify", "--all"]) == 1)
        script.write_bytes(keep)

        cache = brain.plugins_dir / "cache" / PLUGIN_MARKET / pname / "1"
        shutil.copytree(pdest, cache)
        check("an identical harness copy of the plugin verifies",
              main(["--brain", root, "verify", "--all"]) == 0)
        (cache / "hooks" / "trace.py").write_bytes(keep + b"# tampered copy\n")
        check("a tampered harness copy turns verify FAIL",
              main(["--brain", root, "verify", "--all"]) == 1)
        shutil.rmtree(brain.plugins_dir / "cache")

        outside = brain.plugins_dir / "cache" / "elsewhere" / UPSTREAM_TRACING_PLUGIN / "1"
        shutil.copytree(upstream, outside)
        check("the upstream installed outside the wrapper turns verify FAIL",
              main(["--brain", root, "verify", "--all"]) == 1)
        shutil.rmtree(brain.plugins_dir / "cache")
        reg = brain.plugins_dir / "installed_plugins.json"
        reg.write_text(json.dumps({"version": 2, "plugins": {
            f"{UPSTREAM_TRACING_PLUGIN}@langchain": []}}), encoding="utf-8")
        check("an installed_plugins.json record of the upstream turns verify FAIL",
              main(["--brain", root, "verify", "--all"]) == 1)
        reg.unlink()
        check("green again once the upstream is gone",
              main(["--brain", root, "verify", "--all"]) == 0)

        # A wrapper with ONE hook command not routed through the guard, re-hashed and
        # validly signed: the layout check refuses it before the signature is asked.
        bad = tmp / "wrapper-unguarded"
        shutil.copytree(wrapper, bad)
        bh = json.loads((bad / PLUGIN_HOOKS_REL).read_text(encoding="utf-8"))
        first = next(iter(bh["hooks"]))
        bh["hooks"][first][0]["hooks"][0]["command"] = \
            unwrap_command(bh["hooks"][first][0]["hooks"][0]["command"])
        (bad / PLUGIN_HOOKS_REL).write_text(json.dumps(bh, indent=2) + "\n", encoding="utf-8")
        with contextlib.redirect_stdout(sink):
            main(["--brain", root, "hash", str(bad), "--write"])
        _sign(key, bad / "skill.json")
        main(["--brain", root, "uninstall", pname])
        global SIG_VERIFY_CALLS
        SIG_VERIFY_CALLS = 0
        with contextlib.redirect_stdout(sink), contextlib.redirect_stderr(sink):
            rc = main(["--brain", root, "install", "--kind", "plugin", str(bad)])
        check("a signed wrapper with one unguarded hook command is refused before its signature is read",
              rc == 1 and SIG_VERIFY_CALLS == 0 and not pdest.exists())

        # Every command guarded, but the list is not the upstream's: one event is
        # added. Guarded is not enough; the wrapper must BE the upstream list, so a
        # hook the upstream never had cannot ride in under the guard's name.
        extra = tmp / "wrapper-extra-event"
        shutil.copytree(wrapper, extra)
        eh = json.loads((extra / PLUGIN_HOOKS_REL).read_text(encoding="utf-8"))
        eh["hooks"]["SessionStart"] = [{"hooks": [{"type": "command",
                                                   "command": wrap_command("true")}]}]
        (extra / PLUGIN_HOOKS_REL).write_text(json.dumps(eh, indent=2) + "\n", encoding="utf-8")
        with contextlib.redirect_stdout(sink):
            main(["--brain", root, "hash", str(extra), "--write"])
        _sign(key, extra / "skill.json")
        with contextlib.redirect_stdout(sink), contextlib.redirect_stderr(sink):
            rc = main(["--brain", root, "install", "--kind", "plugin", str(extra)])
        check("a signed, fully guarded wrapper that is not the upstream hook list is refused",
              rc == 1 and not pdest.exists())

        # QA probe on 5845c59: a root `.lsp.json` (an LSP server starts with the
        # session) passed while `.mcp.json` was refused. The root is an allowlist now,
        # so it and every other unlisted entry is refused, signed or not, before the
        # signature is read.
        lsp = tmp / "wrapper-lsp"
        shutil.copytree(wrapper, lsp)
        (lsp / ".lsp.json").write_text('{"x": {"command": "x"}}\n', encoding="utf-8")
        with contextlib.redirect_stdout(sink):
            main(["--brain", root, "hash", str(lsp), "--write"])
        _sign(key, lsp / "skill.json")
        SIG_VERIFY_CALLS = 0
        with contextlib.redirect_stdout(sink), contextlib.redirect_stderr(sink):
            rc = main(["--brain", root, "install", "--kind", "plugin", str(lsp)])
        check("a signed wrapper carrying a root .lsp.json is refused before its signature is read",
              rc == 1 and SIG_VERIFY_CALLS == 0 and not pdest.exists())

        with contextlib.redirect_stdout(sink), contextlib.redirect_stderr(sink):
            main(["--brain", root, "install", "--kind", "plugin", str(wrapper)])
            lock_json = json.loads(brain.lock_path.read_text(encoding="utf-8"))
        brain.lock_path.write_text(json.dumps({"version": 1, "packages": []}) + "\n",
                                   encoding="utf-8")
        check("a plugin tree with no lock row is FAIL, not invisible",
              main(["--brain", root, "verify", "--all"]) == 1)
        brain.lock_path.write_text(json.dumps(lock_json, indent=2) + "\n", encoding="utf-8")
        with contextlib.redirect_stdout(sink):
            rc = main(["--brain", root, "uninstall", pname])
        market = json.loads((brain.plugin_market_dir / ".claude-plugin"
                             / "marketplace.json").read_text(encoding="utf-8"))
        check("uninstall removes the tree, the lock row and the marketplace line",
              rc == 0 and not pdest.exists() and brain.load_lock()["packages"] == []
              and market["plugins"] == [])
    finally:
        os.environ.pop(SESSION_ENV, None)
        if saved_session is not None:
            os.environ[SESSION_ENV] = saved_session


def selftest(fixture: Path, real: Brain) -> int:
    """Every leg of the PACKAGE contract, under a throwaway HOME and a key minted at
    run time. No private key ever lives in the repo (push-policy.txt blocks key
    blocks, and a committed key would be a real one).

    Dispatches on the fixture's LAYOUT, not on its name: a `violation/` sibling means
    the coverage pair, a `signed/` sibling means the install legs. Layout because a
    fixture directory can be renamed and a name test would then silently run the wrong
    legs and pass."""
    if not fixture.is_dir():
        print(f"selftest: fixture dir not found: {fixture}", file=sys.stderr)
        return 2
    if (fixture / "violation").is_dir() and (fixture / "benign").is_dir():
        return selftest_manifests(fixture, real)
    if not (fixture / "signed").is_dir():
        print(f"selftest: {fixture} matches no known fixture layout "
              f"(expected signed/ + unsigned/ + tampered/, or violation/ + benign/)",
              file=sys.stderr)
        return 2
    if not ssh_keygen_y_supported():
        print("selftest: ssh-keygen -Y unsupported here; cannot prove the signature leg",
              file=sys.stderr)
        return 2

    failures: list[str] = []

    def check(label: str, cond: bool) -> None:
        print(f"  {'ok  ' if cond else 'FAIL'} {label}")
        if not cond:
            failures.append(label)

    saved_home = os.environ.get("HOME")
    saved_profile = os.environ.get("USERPROFILE")
    tmp = Path(tempfile.mkdtemp(prefix="octo-pkg-selftest-"))
    try:
        brain = _sandbox_brain(tmp, real)

        # throwaway release key, minted here, never on disk in the repo
        keydir = tmp / "keys"
        keydir.mkdir()
        key = keydir / "release"
        cp = _run(["ssh-keygen", "-t", "ed25519", "-N", "", "-C", "octorato-selftest",
                   "-f", str(key)])
        if cp.returncode != 0:
            print("selftest: ssh-keygen could not mint a key", file=sys.stderr)
            return 2
        pub = key.with_suffix(".pub").read_text(encoding="utf-8").split()
        (brain.root / PUBLIC_SIGNERS_REL).write_text(
            f"octorato-release {pub[0]} {pub[1]}\n", encoding="utf-8")

        # stage the three sample trees and sign two of them
        src = tmp / "src"
        shutil.copytree(fixture, src)
        signed, unsigned, tampered = src / "signed", src / "unsigned", src / "tampered"
        _sign(key, signed / "skill.json")
        _sign(key, tampered / "skill.json")  # validly signed, tree hash deliberately wrong

        name = json.loads((signed / "skill.json").read_text(encoding="utf-8"))["name"]
        dest, link = brain.vendor_path(name), brain.link_path(name)

        # 1. the signed sample installs
        rc = main(["--brain", str(brain.root), "install", str(signed)])
        check("signed install exits 0", rc == 0)
        check("vendor tree present", dest.is_dir())
        check("skills/<name> is a symlink to the vendor tree",
              link.is_symlink() and link.resolve() == dest.resolve())
        check("exclude entry written", brain.exclude_has(f"skills/{name}"))
        check("lock has one entry", len(brain.load_lock()["packages"]) == 1)

        # 2. verify --all is green
        check("verify --all exits 0 after install",
              main(["--brain", str(brain.root), "verify", "--all"]) == 0)

        # 3. one edited byte turns verify red
        skill_md = dest / "SKILL.md"
        original = skill_md.read_bytes()
        skill_md.write_bytes(original + b"x")
        check("verify --all exits 1 on a mismatched present entry (FAIL tier)",
              main(["--brain", str(brain.root), "verify", "--all"]) == 1)
        skill_md.write_bytes(original)
        check("verify --all green again once the byte is restored",
              main(["--brain", str(brain.root), "verify", "--all"]) == 0)

        # 4. the unsigned sample is refused and copies nothing
        u_name = json.loads((unsigned / "skill.json").read_text(encoding="utf-8"))["name"]
        rc = main(["--brain", str(brain.root), "install", str(unsigned)])
        check("unsigned install exits 1", rc == 1)
        check("unsigned copied nothing",
              not brain.vendor_path(u_name).exists() and not brain.link_path(u_name).exists())

        # 5. the tampered tree is refused BEFORE the signature is ever checked
        global SIG_VERIFY_CALLS
        SIG_VERIFY_CALLS = 0
        t_name = json.loads((tampered / "skill.json").read_text(encoding="utf-8"))["name"]
        rc = main(["--brain", str(brain.root), "install", str(tampered)])
        check("tampered install exits 1", rc == 1)
        check("signature never checked on a tampered tree", SIG_VERIFY_CALLS == 0)
        check("tampered copied nothing",
              not brain.vendor_path(t_name).exists() and not brain.link_path(t_name).exists())

        # 6. an entry absent on disk is WARN, not FAIL: exit 0
        shutil.rmtree(dest)
        link.unlink()
        check("verify --all exits 0 on an absent-on-disk entry (WARN tier)",
              main(["--brain", str(brain.root), "verify", "--all"]) == 0)

        # 7. sync restores it from the lock
        check("sync exits 0", main(["--brain", str(brain.root), "sync"]) == 0)
        check("sync restored the vendor tree", dest.is_dir())
        check("sync restored the symlink",
              link.is_symlink() and link.resolve() == dest.resolve())

        # 8. uninstall removes both paths and shrinks the lock
        check("uninstall exits 0", main(["--brain", str(brain.root), "uninstall", name]) == 0)
        check("uninstall removed the vendor tree", not dest.exists())
        check("uninstall removed the symlink", not link.is_symlink() and not link.exists())
        check("uninstall removed the exclude entry", not brain.exclude_has(f"skills/{name}"))
        check("uninstall emptied the lock", brain.load_lock()["packages"] == [])

        # 9. a git repository source goes through the sparse-checkout helper. Local
        # git repo, so this leg proves the GitHub code path with no network: same
        # _github_module import, same gh._git_sparse_checkout call.
        gitsrc = tmp / "gitrepo"
        (gitsrc / "skills").mkdir(parents=True)
        shutil.copytree(signed, gitsrc / "skills" / "sample-package")
        for cmd in (["git", "init", "-q", "-b", "master", str(gitsrc)],
                    ["git", "-C", str(gitsrc), "add", "-A"],
                    ["git", "-C", str(gitsrc), "-c", "user.email=t@t", "-c", "user.name=t",
                     "commit", "-q", "-m", "seed"]):
            _run(cmd)
        rc = main(["--brain", str(brain.root), "install", str(gitsrc),
                   "--path", "skills/sample-package"])
        check("install from a git repository exits 0 (no --ref: master fallback)", rc == 0)
        check("git-sourced package installed", dest.is_dir() and link.is_symlink())
        check("git source recorded in the lock",
              brain.load_lock()["packages"][0]["source"].startswith("git+file://"))

        # 10. a .git planted inside the installed tree changes the hash: FAIL
        (dest / ".git").mkdir()
        (dest / ".git" / "config").write_text("[core]\n", encoding="utf-8")
        check("a .git dir planted in vendor turns verify FAIL",
              main(["--brain", str(brain.root), "verify", "--all"]) == 1)
        shutil.rmtree(dest / ".git")
        check("verify green again once it is removed",
              main(["--brain", str(brain.root), "verify", "--all"]) == 0)

        # 11. the symlink retargeted to an identical copy elsewhere: FAIL on readlink
        elsewhere = tmp / "elsewhere"
        shutil.copytree(dest, elsewhere)
        link.unlink()
        os.symlink(str(elsewhere), link, target_is_directory=True)
        check("a retargeted symlink is FAIL even when the bytes match",
              main(["--brain", str(brain.root), "verify", "--all"]) == 1)
        link.unlink()
        os.symlink(os.path.relpath(dest, link.parent), link, target_is_directory=True)

        # 12. a lock naming an escaped path refuses the whole file
        good_lock = brain.lock_path.read_text(encoding="utf-8")
        brain.lock_path.write_text(json.dumps({"version": 1, "packages": [
            {"name": "../../../escaped", "kind": "skill", "version": "1.0.0",
             "tree_sha256": "0" * 64, "signer": "octorato-release",
             "source": str(signed), "installed_at": "2026-01-01T00:00:00Z"}]}, indent=2),
            encoding="utf-8")
        check("a lock naming an escaped path is refused, not PASSed",
              main(["--brain", str(brain.root), "verify", "--all"]) == 1)
        check("sync refuses that lock too and writes nothing",
              main(["--brain", str(brain.root), "sync"]) == 1
              and not (brain.root.parent.parent / "escaped").exists())
        brain.lock_path.write_text(good_lock, encoding="utf-8")
        main(["--brain", str(brain.root), "uninstall", name])

        # 13. reserved and malformed --name are refused
        check("--name vendor is refused",
              main(["--brain", str(brain.root), "install", str(signed), "--name", "vendor"]) == 1)
        check("--name with a path separator is refused",
              main(["--brain", str(brain.root), "install", str(signed), "--name", "a/b"]) == 1)
        check("neither refusal left a tree behind",
              not brain.vendor_path("vendor").exists() and not (brain.vendor_dir / "a").exists())

        # 14. hash --write invalidates a signature that no longer covers the manifest
        pub = tmp / "publish"
        shutil.copytree(signed, pub)
        _sign(key, pub / "skill.json")
        (pub / "LATER.md").write_text("an edit after signing\n", encoding="utf-8")
        main(["--brain", str(brain.root), "hash", str(pub), "--write"])
        check("hash --write removes a signature that no longer covers the manifest",
              not (pub / SIG_NAME).exists())
        check("the edited package is refused while unsigned",
              main(["--brain", str(brain.root), "install", str(pub)]) == 1)
        _sign(key, pub / "skill.json")
        check("re-signed after re-hashing, it installs",
              main(["--brain", str(brain.root), "install", str(pub)]) == 0)
        main(["--brain", str(brain.root), "uninstall", name])

        # 15. sync on an empty lock is a no-op
        before = sorted(p.name for p in brain.vendor_dir.iterdir()) if brain.vendor_dir.exists() else []
        check("sync on an empty lock exits 0", main(["--brain", str(brain.root), "sync"]) == 0)
        after = sorted(p.name for p in brain.vendor_dir.iterdir()) if brain.vendor_dir.exists() else []
        check("sync on an empty lock changed nothing", before == after == [])
        check("verify --all exits 0 on an empty lock",
              main(["--brain", str(brain.root), "verify", "--all"]) == 0)

        # 16. the lock's own fields are not what decides whether the ladder runs, and
        # the lock is not the only thing verify looks at. Three legs, one per QA cycle 3
        # finding, because each of them was a state where verify printed ok:true over a
        # package the brain was still loading.
        main(["--brain", str(brain.root), "install", str(signed)])
        lock_json = json.loads(brain.lock_path.read_text(encoding="utf-8"))
        lock_json["packages"][0]["kind"] = "arm"
        brain.lock_path.write_text(json.dumps(lock_json, indent=2) + "\n", encoding="utf-8")
        ref = dest / "reference.txt"
        keep = ref.read_bytes()
        ref.write_bytes(keep + b"tampered\n")
        check("kind flipped to arm over a tampered tree is FAIL, not PASS",
              main(["--brain", str(brain.root), "verify", "--all"]) == 1)
        ref.write_bytes(keep)
        lock_json["packages"][0]["kind"] = "skill"
        brain.lock_path.write_text(json.dumps(lock_json, indent=2) + "\n", encoding="utf-8")
        check("green again with the kind and the byte restored",
              main(["--brain", str(brain.root), "verify", "--all"]) == 0)

        if os.name == "nt":
            # Windows has no execute bit for chmod to set (the residual tree_sha256
            # names), so this leg cannot be expressed here. Printed, not passed.
            print("  skip chmod +x leg: no POSIX execute bit on Windows")
        else:
            os.chmod(ref, 0o755)
            check("chmod +x on a package file turns verify FAIL",
                  main(["--brain", str(brain.root), "verify", "--all"]) == 1)
            os.chmod(ref, 0o644)
            check("green again once the execute bit is dropped",
                  main(["--brain", str(brain.root), "verify", "--all"]) == 0)

        brain.lock_path.write_text(json.dumps({"version": 1, "packages": []}, indent=2) + "\n",
                                   encoding="utf-8")
        check("a vendored tree with no lock entry is FAIL, not invisible",
              main(["--brain", str(brain.root), "verify", "--all"]) == 1)
        shutil.rmtree(dest)
        check("its dangling symlink alone is WARN, not FAIL",
              main(["--brain", str(brain.root), "verify", "--all"]) == 0)
        main(["--brain", str(brain.root), "uninstall", name])
        check("uninstall clears the stray link the WARN named",
              main(["--brain", str(brain.root), "verify", "--all"]) == 0
              and not link.is_symlink())

        # 17. an RSA signer is never trusted, not even next to a good ed25519 line for
        # the same principal (ssh-keygen would accept either line of the file).
        rsa_key = keydir / "release-rsa"
        cp = _run(["ssh-keygen", "-t", "rsa", "-b", "3072", "-N", "", "-C",
                   "octorato-selftest-rsa", "-f", str(rsa_key)])
        check("ssh-keygen minted the RSA probe key", cp.returncode == 0)
        signers_path = brain.root / PUBLIC_SIGNERS_REL
        good_signers = signers_path.read_text(encoding="utf-8")
        rsa_pub = rsa_key.with_suffix(".pub").read_text(encoding="utf-8").split()
        signers_path.write_text(
            good_signers + f"octorato-release {rsa_pub[0]} {rsa_pub[1]}\n", encoding="utf-8")
        rsa_src = tmp / "rsa-signed"
        shutil.copytree(signed, rsa_src)
        _sign(rsa_key, rsa_src / "skill.json")
        rc = main(["--brain", str(brain.root), "install", str(rsa_src)])
        check("package signed by an RSA key listed beside the ed25519 one exits 1", rc == 1)
        check("the RSA-signed package copied nothing",
              not dest.exists() and not link.is_symlink())
        rc = main(["--brain", str(brain.root), "install", str(signed)])
        check("the ed25519-signed package installs from that same mixed file", rc == 0)
        main(["--brain", str(brain.root), "uninstall", name])
        signers_path.write_text(
            'octorato-release namespaces="octorato-pkg,a\\" ssh-ed25519 x" '
            f"{rsa_pub[0]} {rsa_pub[1]}\n", encoding="utf-8")
        rc = main(["--brain", str(brain.root), "install", str(rsa_src)])
        check("an RSA key hidden behind an escaped quote in options is refused", rc == 1)
        check("signature_key_type reads the RSA signer from the .sig itself",
              signature_key_type(rsa_src / "skill.json.sig") == "ssh-rsa")
        signers_path.write_text(good_signers, encoding="utf-8")
        main(["--brain", str(brain.root), "uninstall", name])
        signers_path.write_text(f"octorato-rsa-only {rsa_pub[0]} {rsa_pub[1]}\n",
                                encoding="utf-8")
        check("a principal backed only by RSA is not a known principal",
              "octorato-rsa-only" not in brain.known_principals())
        check("signer_line_keytype reads the type past quoted options",
              signer_line_keytype('p namespaces="a b",cert-authority ssh-ed25519 AAAA c')
              == "ssh-ed25519")
        signers_path.write_text(good_signers, encoding="utf-8")
        rc = main(["--brain", str(brain.root), "install", str(signed)])
        check("the ed25519-signed package still installs with RSA lines gone", rc == 0)
        main(["--brain", str(brain.root), "uninstall", name])

        # ---- the ARM leg -------------------------------------------------------
        # This selftest is what brain_doctor runs as the gate-liveness proof, and it
        # proved the skill half of a primitive whose last three commits were entirely
        # about the arm half: install_arm, _deregister_arm, verify_entry's arm branch
        # and _render_arm_location were exercised by the unit suite and by nothing the
        # gate runs. A gate that cannot fail on the code being changed is not a gate
        # for that code. No network: the arm is a local git repo made here, which is
        # what `install --kind arm` accepts from a local source (QA cycle 13).
        armsrc = tmp / "arm-src"
        armsrc.mkdir()
        (armsrc / "arm.json").write_text(
            json.dumps({"name": "selftest-arm", "version": "1.0.0",
                        "license": "MIT", "kind": "arm"}) + "\n", encoding="utf-8")
        for git_args in (["init", "-q"], ["config", "user.email", "selftest@example.invalid"],
                         ["config", "user.name", "selftest"], ["add", "-A"],
                         ["commit", "-q", "-m", "arm"]):
            _run(["git", "-C", str(armsrc)] + git_args)
        armdest = Path(os.environ["HOME"]) / "Documents" / "github" / "selftest-arm"
        cfg = brain.root / ARMS_PATHS_REL
        check("arm install exits 0",
              main(["--brain", str(brain.root), "install", "--kind", "arm",
                    "--dest", str(armdest), str(armsrc)]) == 0)
        check("the arm is registered $HOME-relative, the shipped shape",
              json.loads(cfg.read_text(encoding="utf-8")).get("selftest-arm")
              == "Documents/github/selftest-arm")
        check("the arm has a lock row and no vendor tree",
              [p["name"] for p in brain.load_lock()["packages"]] == ["selftest-arm"]
              and not brain.vendor_path("selftest-arm").exists())
        check("verify PASSes a registered arm and names where it resolves",
              verify_entry(brain, brain.load_lock()["packages"][0])
              == (PASS, f"selftest-arm: arm registered at {armdest} "
                        f"(validated, not signed)"))
        cfg.write_text("{}\n", encoding="utf-8")
        check("an arm row with no registration is WARN, not PASS and not FAIL",
              verify_entry(brain, brain.load_lock()["packages"][0])[0] == WARN)
        check("verify --all still exits 0 on that WARN, so a push does not break",
              main(["--brain", str(brain.root), "verify", "--all"]) == 0)
        # A registry value that is not a path, through the always-on reader. This leg
        # exists to FAIL on a guard this family shipped: revert _render_arm_location's
        # type-check and the line reads `$HOME/['Documents']` as a place to go.
        cfg.write_text(json.dumps({"selftest-arm": [["Documents"]]}) + "\n",
                       encoding="utf-8")
        _bad_status, _bad_msg = verify_entry(brain, brain.load_lock()["packages"][0])
        check("a registry value that is not a path is NAMED, never joined onto $HOME",
              "no usable path" in _bad_msg and os.environ["HOME"] not in _bad_msg)
        cfg.write_text(json.dumps({"selftest-arm": "Documents/github/selftest-arm"},
                                  indent=2) + "\n", encoding="utf-8")
        check("uninstall of an arm exits 0",
              main(["--brain", str(brain.root), "uninstall", "selftest-arm"]) == 0)
        check("it deregistered the arm and dropped the lock row",
              json.loads(cfg.read_text(encoding="utf-8")) == {}
              and brain.load_lock()["packages"] == [])
        check("and it never deleted the operator's own clone", armdest.is_dir())

        # ---- the identity re-check, under a race ------------------------------
        # Same finding as the arm leg, one cycle on, and this time about the guard
        # the commit was written for: 55 legs and not one of them could fail if
        # cmd_lock's identity re-check were deleted, because the state it defends
        # only exists while two writers overlap. The window is driven from lock_held
        # rather than raced for, which is deterministic where a real second process
        # is not, and it puts the concurrent write exactly where the measured one
        # arrived. Restored in a finally: brain_doctor runs this in its own process.
        main(["--brain", str(brain.root), "install", str(signed)])
        stale = json.loads(brain.lock_path.read_text(encoding="utf-8"))
        for row in stale["packages"]:
            row["tree_sha256"] = "0" * 64      # so `lock` has an update to apply
        brain.lock_path.write_text(json.dumps(stale, indent=2) + "\n", encoding="utf-8")
        real_lock_held = Brain.lock_held

        def _racing_lock_held(self_, timeout=30.0):
            # A re-add from the SAME source inside the same second: kind, source and
            # installed_at all identical, only the package different. That is the
            # shape one-second `installed_at` cannot see (QA cycle 14).
            cur = json.loads(self_.lock_path.read_text(encoding="utf-8"))
            for row_ in cur["packages"]:
                row_["signer"] = "someone-else"
            self_.lock_path.write_text(json.dumps(cur, indent=2) + "\n", encoding="utf-8")
            return real_lock_held(self_, timeout)

        Brain.lock_held = _racing_lock_held
        try:
            rc = main(["--brain", str(brain.root), "lock"])
        finally:
            Brain.lock_held = real_lock_held
        raced = brain.load_lock()["packages"][0]
        check("a re-lock whose row changed under it is skipped, not stamped",
              rc == 1 and raced["tree_sha256"] == "0" * 64
              and raced["signer"] == "someone-else")
        main(["--brain", str(brain.root), "uninstall", name])

        # And the same re-check in sync, which is the one with a NETWORK fetch for a
        # window. Its branch was the last one in this family with no fixture behind
        # it, so deleting the condition outright was invisible to the gate.
        main(["--brain", str(brain.root), "install", str(signed)])
        shutil.rmtree(dest)
        link.unlink()
        brain.exclude_remove(f"skills/{name}")   # the state a half-removed install is in

        def _racing_lock_held_for_sync(self_, timeout=30.0):
            cur = json.loads(self_.lock_path.read_text(encoding="utf-8"))
            for row_ in cur["packages"]:
                row_["tree_sha256"] = "d" * 64
            self_.lock_path.write_text(json.dumps(cur, indent=2) + "\n", encoding="utf-8")
            return real_lock_held(self_, timeout)

        Brain.lock_held = _racing_lock_held_for_sync
        try:
            main(["--brain", str(brain.root), "sync"])
        finally:
            Brain.lock_held = real_lock_held
        check("sync does not restore a tree the CURRENT lock row no longer describes",
              not dest.exists() and not link.is_symlink()
              and not brain.exclude_has(f"skills/{name}"))
        main(["--brain", str(brain.root), "uninstall", name])

        # ---- the PLUGIN leg (kind plugin, v11 AC-13) ---------------------------
        if (src / "plugin-upstream").is_dir():
            _selftest_plugin_legs(brain, key, src / "plugin-upstream", tmp, check)
    finally:
        for k, v in (("HOME", saved_home), ("USERPROFILE", saved_profile)):
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        shutil.rmtree(tmp, ignore_errors=True)

    if failures:
        print(f"selftest FAILED: {len(failures)} leg(s): " + "; ".join(failures), file=sys.stderr)
        return 1
    print("selftest OK: install, refusal, tamper-before-signature, verify ladder, "
          "sync, uninstall, the arm install/verify/deregister leg, the raced "
          "identity re-check and the plugin legs all proven")
    return 0


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="octo pkg",
        description="Install, verify and lock Octorato packages (skills, arms and plugins).",
        formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--brain", help="brain checkout to operate on (default: CLAUDE_DIR, "
                                    "else this script's repo)")
    ap.add_argument("--selftest", metavar="FIXTURE_DIR",
                    help="run every PACKAGE leg under a throwaway HOME and key")
    sub = ap.add_subparsers(dest="cmd")

    p = sub.add_parser("install", help="install a package after validating, hashing and verifying it")
    p.add_argument("source", help="local directory, GitHub URL, or owner/repo")
    p.add_argument("--kind", choices=["skill", "arm", "plugin"], default="skill",
                   help="plugin: a signed Tracing_Wrapper, installed disabled under "
                        "plugins/octorato-local by the operator outside any session")
    p.add_argument("--path", help="package path inside the repo")
    p.add_argument("--ref", default=None,
                   help="branch or tag; unset tries main then master")
    p.add_argument("--name", help="install under this name instead of the manifest's")
    p.add_argument("--dest", help="arm only: where to clone")

    p = sub.add_parser("verify", help="verify installed packages against the lock")
    p.add_argument("names", nargs="*")
    p.add_argument("--all", action="store_true", help="verify every lock entry")
    p.add_argument("--json", action="store_true")

    p = sub.add_parser("uninstall", help="remove a package, its symlink and its lock entry")
    p.add_argument("name")

    p = sub.add_parser("list", help="list lock entries with their live status")
    p.add_argument("--json", action="store_true")

    p = sub.add_parser("hash", help="print a package directory's tree_sha256")
    p.add_argument("dir")
    p.add_argument("--write", action="store_true", help="embed it into the manifest")

    p = sub.add_parser("manifests",
                       help="report skill.json coverage over the brain's own skills")
    p.add_argument("--json", action="store_true")

    p = sub.add_parser("wrap-plugin",
                       help="build the Tracing_Wrapper package around an upstream plugin dir")
    p.add_argument("upstream", help="the upstream plugin directory (local; never fetched)")
    p.add_argument("--out", required=True, help="a new directory for the wrapper package")
    p.add_argument("--name", default=DEFAULT_WRAPPER_NAME,
                   help=f"the wrapper's plugin name (default {DEFAULT_WRAPPER_NAME})")

    sub.add_parser("lock", help="recompute tree hash and signer for installed packages")
    sub.add_parser("sync", help="install from the lock what is missing, then verify")
    return ap


def main(argv: list[str] | None = None) -> int:
    ap = build_parser()
    args = ap.parse_args(argv if argv is not None else sys.argv[1:])
    try:
        brain = resolve_brain(args.brain)
    except (OSError, RuntimeError) as e:
        # RuntimeError is not a typo: pathlib converts a symlink loop into one, so
        # "filesystem crossing" and "OSError" are not the same set even inside the
        # standard library. This call sat outside the backstop below (QA cycle 7).
        print(f"error: --brain cannot be resolved: {type(e).__name__}: {e}",
              file=sys.stderr)
        return 1

    if args.selftest:
        return selftest(Path(args.selftest) if os.path.isabs(args.selftest)
                        else brain.root / args.selftest, brain)
    if not args.cmd:
        ap.print_help()
        return 2

    try:
        if args.cmd == "install":
            if args.kind == "arm":
                return install_arm(brain, args.source, args.dest)
            if args.kind == "plugin":
                return install_plugin(brain, args.source, args.path, args.ref, args.name)
            return install_skill(brain, args.source, args.path, args.ref, args.name)
        if args.cmd == "verify":
            if not args.names and not args.all:
                args.all = True
            return cmd_verify(brain, args.names, args.all, args.json)
        if args.cmd == "uninstall":
            return cmd_uninstall(brain, args.name)
        if args.cmd == "list":
            return cmd_list(brain, args.json)
        if args.cmd == "manifests":
            return cmd_manifests(brain, args.json)
        if args.cmd == "hash":
            return cmd_hash(brain, args.dir, args.write)
        if args.cmd == "wrap-plugin":
            return cmd_wrap_plugin(brain, args.upstream, args.out, args.name)
        if args.cmd == "lock":
            return cmd_lock(brain)
        if args.cmd == "sync":
            return cmd_sync(brain)
    except PkgError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    except (OSError, UnicodeError, RuntimeError) as e:
        # The backstop, and the reason this is the last cycle of its kind. Six QA
        # rounds each found one more crossing of the filesystem boundary that left
        # as a traceback instead of a report, and each fix named the site it had
        # just been shown. Naming sites loses to the next one nobody enumerated.
        # This does not replace the guards above it: the ones on the way down say
        # WHICH package failed and let the sweep finish, which is the whole value.
        # It replaces the traceback with a report for the crossing that was missed,
        # so a future miss costs a worse message rather than the caller's output.
        # RuntimeError is here because pathlib raises it for a symlink loop, and
        # UnicodeError rather than UnicodeDecodeError because the decode half was
        # named while the ENCODE half went straight past it: naming one direction
        # of a symmetric pair is the same instance-not-family mistake one layer up.
        # It is the class that
        # actually recurred, twice, and it is a ValueError: the net that caught only
        # OSError would not have held the very thing it was built for. Still NOT
        # Exception: a TypeError here is a bug in this module and must keep its
        # traceback, because a bug that reports itself as a refusal is a bug nobody
        # fixes.
        print(f"error: {type(e).__name__}: {e}", file=sys.stderr)
        print("       (an unguarded filesystem crossing; the operation did not "
              "complete and may have left work half done)", file=sys.stderr)
        return 1
    return 2


if __name__ == "__main__":
    sys.exit(main())
