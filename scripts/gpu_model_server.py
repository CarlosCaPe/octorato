#!/usr/bin/env python3
"""gpu_model_server.py: an on-demand, capped GPU model server for mechanical-tier work.

Spec: docs/specs/202612030652-gpu-model-server/ (feature.md, measurement.md).

A model server is NOT a runtime: it loads no brain, fires no hooks and owns no
gates. A runtime that already loads the brain calls it over HTTP for text work.

    gpu_model_server.py plan   [--server NAME]             # renders, no cloud call
    gpu_model_server.py up     [--server NAME] [--execute] # launch one capped instance
    gpu_model_server.py status [--server NAME]             # instances, cap, readiness
    gpu_model_server.py tunnel [--server NAME] [--execute] # SSM port forward to localhost
    gpu_model_server.py down   [--server NAME] [--execute] # terminate the server's instances
    gpu_model_server.py --selftest

Config: registry/model-servers.yaml (tracked, generic) plus the Account_Keys of
company/config/model-servers.json (gitignored). OCTO_MODEL_SERVER_OVERLAY points
at another overlay file. Every cloud call goes through run_cloud(), which runs
the `aws` CLI v2; `tunnel` also needs session-manager-plugin.

Exit codes: 0 ok, 1 runtime failure (cloud error, tunnel target not unique),
2 bad input (unshaped value, cap out of range, missing Account_Key).
"""
from __future__ import annotations

import argparse
import datetime as _dt
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REGISTRY = ROOT / "registry" / "model-servers.yaml"
OVERLAY = ROOT / "company" / "config" / "model-servers.json"

CAP_CEILING = 55
PORT_WAIT_S = 120
TAG_KEY = "octorato-model-server"
REQUIRED_ACCOUNT_KEYS = ("profile", "region", "image_id", "instance_profile")
OPTIONAL_ACCOUNT_KEYS = ("subnet_id",)
ACCOUNT_KEYS = REQUIRED_ACCOUNT_KEYS + OPTIONAL_ACCOUNT_KEYS
MUTATING = {("ec2", "run-instances"), ("ec2", "terminate-instances"), ("ssm", "start-session")}
LIVE_STATES = ("pending", "running")

_DURATION = r"^[0-9]{1,4}[smh]$"
SHAPES = {
    "name": r"^[a-z0-9-]{1,40}$",
    "engine": r"^ollama$",
    "tier": r"^mechanical$",
    "model": r"^[A-Za-z0-9._:/-]{1,80}$",
    "instance_type": r"^[a-z0-9]{1,12}\.[a-z0-9]{1,12}$",
    "load_timeout": _DURATION,
    "keep_alive": _DURATION,
    "profile": r"^[A-Za-z0-9_.-]{1,64}$",
    "region": r"^[a-z]{2}(-[a-z]+)+-[0-9]$",
    "image_id": r"^ami-[0-9a-f]{8,17}$",
    "instance_profile": r"^[A-Za-z0-9+=,.@_-]{1,128}$",
    "subnet_id": r"^subnet-[0-9a-f]{8,17}$",
}
INT_RANGES = {"model_port": (1024, 65535), "local_port": (1024, 65535), "root_gb": (30, 500)}


class InputError(Exception):
    """Bad input: exit 2."""


class CloudError(Exception):
    """A cloud call failed: exit 1."""


# ---------------------------------------------------------------- cloud seam

def run_cloud(argv: list[str], interactive: bool = False) -> tuple[int, str]:
    """The only place the tool reaches the cloud. The selftest replaces it.

    interactive=True (the tunnel) streams to the terminal; Ctrl-C closes it cleanly."""
    if interactive:
        try:
            return subprocess.run(["aws", *argv]).returncode, ""
        except KeyboardInterrupt:
            return 0, ""
    proc = subprocess.run(["aws", *argv], capture_output=True, text=True)
    return proc.returncode, (proc.stdout if proc.returncode == 0 else proc.stderr)


def port_free(port: int) -> bool:
    """True when 127.0.0.1:<port> can be bound. The selftest replaces it."""
    import socket
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        try:
            sock.bind(("127.0.0.1", port))
        except OSError:
            return False
    return True


def is_mutating(argv: list[str]) -> bool:
    return len(argv) >= 2 and (argv[0], argv[1]) in MUTATING


def _cloud(argv: list[str]) -> str:
    rc, out = run_cloud(argv)
    if rc != 0:
        raise CloudError(f"aws {' '.join(argv[:2])} failed: {out.strip()[:300]}")
    return out


# ---------------------------------------------------------------- config

def _load_yaml(path: Path) -> dict:
    import yaml  # PyYAML; already a brain dependency (brain_doctor)
    with open(path, encoding="utf-8") as fh:
        return yaml.safe_load(fh) or {}


def load_definition(name: str, registry: dict | None = None, overlay: dict | None = None,
                    warn=print) -> tuple[dict, list[str]]:
    """Return (Server_Definition, missing required Account_Keys)."""
    if registry is None:
        registry = _load_yaml(REGISTRY)
    servers = (registry or {}).get("servers") or {}
    if name not in servers:
        raise InputError(f"server {name!r} is not in registry/model-servers.yaml")
    leaked = [k for k in ACCOUNT_KEYS if k in servers[name]]
    if leaked:
        raise InputError(f"registry entry {name!r} holds account keys {leaked}; "
                         "they belong in company/config/model-servers.json")
    definition = {k: v for k, v in servers[name].items() if k != "measured"}
    definition["name"] = name
    if overlay is None:
        path = Path(os.environ.get("OCTO_MODEL_SERVER_OVERLAY") or OVERLAY)
        try:
            overlay = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
        except (OSError, ValueError) as exc:
            raise InputError(f"{path}: unreadable overlay ({exc})") from exc
    entry = (overlay or {}).get(name) or {}
    for key in sorted(entry):
        if key in ACCOUNT_KEYS:
            definition[key] = entry[key]
        else:
            warn(f"warning: overlay key {key!r} of {name!r} ignored (only {', '.join(ACCOUNT_KEYS)})",
                 file=sys.stderr)
    missing = [k for k in REQUIRED_ACCOUNT_KEYS if not definition.get(k)]
    return definition, missing


def validate(definition: dict) -> None:
    """Every value shaped, the cap in range. Raises InputError naming the key."""
    for key, pattern in SHAPES.items():
        if key not in definition:
            if key in REQUIRED_ACCOUNT_KEYS or key in OPTIONAL_ACCOUNT_KEYS:
                continue  # missing account keys are reported by the caller
            raise InputError(f"{key}: missing")
        if not re.fullmatch(pattern, str(definition[key])):
            raise InputError(f"{key}: {definition[key]!r} does not match {pattern}")
    for key, (lo, hi) in INT_RANGES.items():
        val = definition.get(key)
        if not isinstance(val, int) or isinstance(val, bool) or not lo <= val <= hi:
            raise InputError(f"{key}: {val!r} is not an integer in {lo}..{hi}")
    cap = definition.get("max_minutes")
    if not isinstance(cap, int) or isinstance(cap, bool) or not 1 <= cap <= CAP_CEILING:
        raise InputError(f"max_minutes: {cap!r} is not an integer in 1..{CAP_CEILING}")


def with_placeholders(definition: dict) -> dict:
    out = dict(definition)
    for key in REQUIRED_ACCOUNT_KEYS:
        out.setdefault(key, f"<{key}>")
        if not out[key]:
            out[key] = f"<{key}>"
    return out


# ---------------------------------------------------------------- boot script

def boot_script(d: dict) -> str:
    """User-data. Every embedded value is shlex-quoted (FR-02)."""
    q = {k: shlex.quote(str(d[k])) for k in
         ("name", "model", "load_timeout", "keep_alive", "model_port", "max_minutes")}
    return f"""#!/bin/bash
# octorato model server (scripts/gpu_model_server.py)
shutdown -h +{q['max_minutes']}
NAME={q['name']}; MODEL={q['model']}; PORT={q['model_port']}
exec > >(tee /var/log/model-server.log | sed -u 's/^/MODEL-SERVER-LOG /' > /dev/console) 2>&1
fail() {{ echo "MODEL-SERVER FAILED $NAME $1" > /dev/console; shutdown -h now; exit 1; }}
command -v ollama >/dev/null 2>&1 || curl -fsSL https://ollama.com/install.sh | sh
export HOME=/root
# The installer cannot enable its systemd unit under cloud-init: start the server by hand.
OLLAMA_HOST=127.0.0.1:$PORT OLLAMA_LOAD_TIMEOUT={q['load_timeout']} OLLAMA_KEEP_ALIVE={q['keep_alive']} \\
  nohup ollama serve >/var/log/ollama.log 2>&1 &
up=0
WAIT_S={PORT_WAIT_S}
deadline=$((SECONDS + WAIT_S))
while [ "$SECONDS" -lt "$deadline" ]; do
  curl -sf --max-time 5 "http://127.0.0.1:$PORT/api/tags" >/dev/null && {{ up=1; break; }}
  sleep 2
done
[ "$up" = 1 ] || fail port
OLLAMA_HOST=127.0.0.1:$PORT ollama pull "$MODEL" >/var/log/ollama-pull.log 2>&1 || fail pull
curl -sf "http://127.0.0.1:$PORT/api/generate" \\
  -d "{{\\"model\\":\\"$MODEL\\",\\"prompt\\":\\"hi\\",\\"stream\\":false,\\"options\\":{{\\"num_predict\\":1}}}}" \\
  >/dev/null || fail warmup
echo "MODEL-SERVER READY $NAME" > /dev/console
"""


# ---------------------------------------------------------------- calls

def _base(d: dict) -> list[str]:
    return ["--profile", str(d["profile"]), "--region", str(d["region"])]


def describe_argv(d: dict, states: tuple[str, ...]) -> list[str]:
    return ["ec2", "describe-instances", *_base(d),
            "--filters", f"Name=tag:{TAG_KEY},Values={d['name']}",
            f"Name=instance-state-name,Values={','.join(states)}",
            "--query", "Reservations[].Instances[].[InstanceId,State.Name,LaunchTime]",
            "--output", "json"]


def launch_argv(d: dict, root_device: str, user_data_path: str) -> list[str]:
    argv = ["ec2", "run-instances", *_base(d),
            "--image-id", str(d["image_id"]), "--instance-type", str(d["instance_type"]),
            "--count", "1",
            "--instance-initiated-shutdown-behavior", "terminate",
            "--metadata-options", "HttpTokens=required,HttpEndpoint=enabled",
            "--iam-instance-profile", f"Name={d['instance_profile']}",
            "--block-device-mappings",
            json.dumps([{"DeviceName": root_device,
                         "Ebs": {"VolumeSize": d["root_gb"], "VolumeType": "gp3",
                                 "DeleteOnTermination": True}}]),
            "--user-data", f"file://{user_data_path}",
            "--tag-specifications",
            f"ResourceType=instance,Tags=[{{Key={TAG_KEY},Value={d['name']}}},"
            f"{{Key=Name,Value=octorato-model-server-{d['name']}}}]",
            "--query", "Instances[0].InstanceId", "--output", "text"]
    if d.get("subnet_id"):
        argv[argv.index("--count"):argv.index("--count")] = ["--subnet-id", str(d["subnet_id"])]
    return argv


def _instances(d: dict, states: tuple[str, ...]) -> list[list[str]]:
    return json.loads(_cloud(describe_argv(d, states)) or "[]")


def _show(argv: list[str]) -> str:
    return "aws " + " ".join(shlex.quote(a) for a in argv)


# ---------------------------------------------------------------- commands

def cmd_plan(d: dict, out=print) -> int:
    d = with_placeholders(d)
    out(_show(launch_argv(d, "<root-device>", "<user-data-file>")))
    out("--- user-data ---")
    out(boot_script(d))
    return 0


def cmd_up(d: dict, execute: bool, out=print) -> int:
    live = _instances(d, LIVE_STATES)
    if live:
        for iid, state, launched in live:
            out(f"already {state}: {iid} (launched {launched}); nothing launched")
        return 0
    root_device = _cloud(["ec2", "describe-images", *_base(d), "--image-ids", str(d["image_id"]),
                          "--query", "Images[0].RootDeviceName", "--output", "text"]).strip()
    with tempfile.NamedTemporaryFile("w", suffix=".sh", delete=False) as fh:
        fh.write(boot_script(d))
        path = fh.name
    try:
        argv = launch_argv(d, root_device, path)
        if not execute:
            out("dry-run (add --execute to launch): "
                + _show(launch_argv(d, root_device, "<user-data-file>")))
            return 0
        iid = _cloud(argv).strip()
        out(f"launched {iid}; self-shutdown in {d['max_minutes']} min; "
            f"watch with: gpu_model_server.py status --server {d['name']}")
        return 0
    finally:
        os.unlink(path)


def _readiness(d: dict, iid: str) -> str:
    rc, text = run_cloud(["ec2", "get-console-output", *_base(d), "--instance-id", iid,
                          "--latest", "--query", "Output", "--output", "text"])
    if rc != 0:
        return "BOOTING"
    name = re.escape(str(d["name"]))
    if re.search(rf"MODEL-SERVER FAILED {name}( |$)", text, re.M):
        return "FAILED"
    if re.search(rf"MODEL-SERVER READY {name}\r?$", text, re.M):
        return "READY"
    return "BOOTING"


def cmd_status(d: dict, out=print, now: _dt.datetime | None = None) -> int:
    rows = _instances(d, ("pending", "running", "stopping", "stopped", "shutting-down"))
    if not rows:
        out(f"no instance for server {d['name']}")
        return 0
    now = now or _dt.datetime.now(_dt.timezone.utc)
    for iid, state, launched in rows:
        start = _dt.datetime.fromisoformat(str(launched).replace("Z", "+00:00"))
        left = d["max_minutes"] - int((now - start).total_seconds() // 60)
        left_s = f"{left} min left" if left >= 0 else "OVER-CAP"
        ready = _readiness(d, iid)
        out(f"{iid} {state} launched {launched} {left_s} {ready}")
    return 0


def cmd_down(d: dict, execute: bool, out=print) -> int:
    ids = [r[0] for r in _instances(d, ("pending", "running", "stopping", "stopped"))]
    if not ids:
        out("nothing to stop")
        return 0
    argv = ["ec2", "terminate-instances", *_base(d), "--instance-ids", *ids,
            "--query", "TerminatingInstances[].[InstanceId,CurrentState.Name]", "--output", "text"]
    if not execute:
        out("dry-run (add --execute to terminate): " + _show(argv))
        return 0
    out(_cloud(argv).strip())
    return 0


def tunnel_argv(d: dict, iid: str) -> list[str]:
    params = json.dumps({"portNumber": [str(d["model_port"])],
                         "localPortNumber": [str(d["local_port"])]})
    return ["ssm", "start-session", *_base(d), "--target", iid,
            "--document-name", "AWS-StartPortForwardingSession", "--parameters", params]


def cmd_tunnel(d: dict, execute: bool, out=print) -> int:
    ids = [r[0] for r in _instances(d, ("running",))]
    if len(ids) != 1:
        out(f"tunnel needs exactly one running instance of {d['name']}; found {ids or 'none'}")
        return 1
    argv = tunnel_argv(d, ids[0])
    if not execute:
        out("dry-run (add --execute to open the tunnel): " + _show(argv))
        return 0
    # The session plugin exits 0 even when it cannot bind, so check first (AC-24).
    if not port_free(d["local_port"]):
        out(f"local port {d['local_port']} is in use (a local Ollama listens on 11434 by default); "
            "free it or change local_port in registry/model-servers.yaml")
        return 1
    out(f"forwarding localhost:{d['local_port']} -> {ids[0]}:{d['model_port']} (Ctrl-C to close)")
    rc, _ = run_cloud(argv, interactive=True)
    return 0 if rc == 0 else 1


# ---------------------------------------------------------------- main

def run(argv: list[str], out=print, warn=print, registry=None, overlay=None) -> int:
    ap = argparse.ArgumentParser(prog="gpu_model_server.py", description=__doc__.splitlines()[0])
    ap.add_argument("command", choices=("plan", "up", "status", "tunnel", "down"))
    ap.add_argument("--server", default="ollama-gpu")
    ap.add_argument("--execute", action="store_true", help="make the mutating call")
    args = ap.parse_args(argv)
    try:
        d, missing = load_definition(args.server, registry, overlay, warn=warn)
        if args.command == "plan":
            _validate_plan(d) if missing else validate(d)
            return cmd_plan(d, out)
        if missing:
            raise InputError("company/config/model-servers.json lacks "
                             + ", ".join(missing) + f" for server {args.server!r}")
        validate(d)
        if args.command == "up":
            return cmd_up(d, args.execute, out)
        if args.command == "status":
            return cmd_status(d, out)
        if args.command == "down":
            return cmd_down(d, args.execute, out)
        return cmd_tunnel(d, args.execute, out)
    except InputError as exc:
        warn(f"input error: {exc}", file=sys.stderr)
        return 2
    except CloudError as exc:
        warn(str(exc), file=sys.stderr)
        return 1


def _validate_plan(d: dict) -> None:
    """plan with missing Account_Keys: validate everything except the missing ones."""
    present = {k: v for k, v in d.items() if not (k in REQUIRED_ACCOUNT_KEYS and not v)}
    validate(present)


# ---------------------------------------------------------------- selftest

def selftest() -> int:  # noqa: C901 (one check per criterion, kept flat on purpose)
    global run_cloud, port_free
    real = run_cloud
    real_port_free = port_free
    port_state = {"free": True}
    port_free = lambda port: port_state["free"]  # noqa: E731
    reg = {"servers": {"t": {"engine": "ollama", "model": "qwen3-coder:30b",
                             "instance_type": "g6.xlarge", "max_minutes": 50, "root_gb": 100,
                             "load_timeout": "20m", "keep_alive": "30m", "model_port": 11434,
                             "local_port": 18000, "tier": "mechanical"}}}
    ov = {"t": {"profile": "p", "region": "us-east-1", "image_id": "ami-0123456789abcdef0",
                "instance_profile": "ip", "subnet_id": "subnet-0123abcd"}}
    calls: list[list[str]] = []
    state = {"live": [], "console": "", "any": []}

    def fake(argv, interactive=False):
        calls.append(argv)
        if argv[:2] == ["ec2", "describe-instances"]:
            vals = [a for a in argv if a.startswith("Name=instance-state-name")][0]
            rows = state["live"] if "pending" in vals and "stopped" not in vals else state["any"]
            if vals.endswith("Values=running"):
                rows = [r for r in state["any"] if r[1] == "running"]
            return 0, json.dumps(rows)
        if argv[:2] == ["ec2", "describe-images"]:
            return 0, "/dev/sda1\n"
        if argv[:2] == ["ec2", "get-console-output"]:
            con = state["console"]
            return 0, (con.get(argv[argv.index("--instance-id") + 1], "") if isinstance(con, dict) else con)
        if argv[:2] == ["ec2", "run-instances"]:
            return 0, "i-0new\n"
        if argv[:2] == ["ec2", "terminate-instances"]:
            return 0, "i-0a\tshutting-down\n"
        if argv[:2] == ["ssm", "start-session"]:
            return 0, ""
        return 1, "unexpected"

    fails: list[str] = []

    def check(ac, cond, msg=""):
        print(f"{'ok  ' if cond else 'FAIL'} {ac} {msg}")
        if not cond:
            fails.append(ac)

    def go(argv, registry=reg, overlay=ov):
        lines: list[str] = []
        warns: list[str] = []
        calls.clear()
        rc = run(argv, out=lines.append, warn=lambda m, **_: warns.append(m),
                 registry=registry, overlay=overlay)
        return rc, "\n".join(lines), warns

    def with_def(**kw):
        r = json.loads(json.dumps(reg))
        r["servers"]["t"].update(kw)
        return r

    run_cloud = fake
    try:
        rc, text, _ = go(["plan", "--server", "t"])
        check("AC-01", rc == 0 and "run-instances" in text and "MODEL-SERVER READY" in text and not calls,
              "plan prints launch + boot script, no cloud call")
        for cmd in ("up", "down", "tunnel"):
            state.update(live=[], any=[["i-0a", "running", "2026-12-03T00:00:00+00:00"]])
            go([cmd, "--server", "t"])
            check("AC-02", not any(is_mutating(c) for c in calls), f"{cmd} without --execute")
        for bad in (0, 56):
            for cmd in ("plan", "up", "status", "tunnel", "down"):
                rc, _, _ = go([cmd, "--server", "t"], registry=with_def(max_minutes=bad))
                check("AC-03", rc == 2 and not calls, f"{cmd} max_minutes={bad}")
        for key, val in (("model", "x; rm -rf /"), ("load_timeout", "20m$(id)"),
                         ("instance_type", "g6 xlarge"), ("model_port", "11434")):
            rc, _, w = go(["up", "--server", "t"], registry=with_def(**{key: val}))
            check("AC-04", rc == 2 and not calls and any(key in m for m in w), f"{key}={val!r}")
        rc, _, w = go(["up", "--server", "t"], overlay={"t": {**ov["t"], "region": "us-east-1; x"}})
        check("AC-04", rc == 2 and any("region" in m for m in w), "overlay region unshaped")
        d, _ = load_definition("t", reg, ov, warn=lambda *a, **k: None)
        # Bypass the shape check on purpose: the renderer must quote on its own (AC-05).
        for key in ("name", "model", "load_timeout", "keep_alive", "model_port", "max_minutes"):
            for payload in ("x$(touch PWN1)", "x`touch PWN2`", "x\ntouch PWN3", "x'; touch PWN4; '"):
                bad = dict(d, **{key: payload})
                _, _, _, made = _boot_exec(boot_script(bad), "0", "0", "0")
                check("AC-05", not made, f"{key}={payload!r} stays inert")
        state.update(live=[], any=[])
        rc, text, _ = go(["up", "--server", "t", "--execute"])
        launch = [c for c in calls if c[:2] == ["ec2", "run-instances"]]
        a = launch[0] if launch else []
        check("AC-06", rc == 0 and len(launch) == 1 and a[a.index("--count") + 1] == "1"
              and "--instance-initiated-shutdown-behavior" in a and "terminate" in a
              and "HttpTokens=required,HttpEndpoint=enabled" in a and "Name=ip" in a
              and "subnet-0123abcd" in a and '"VolumeSize": 100' in " ".join(a)
              and f"Key={TAG_KEY},Value=t" in " ".join(a) and '"/dev/sda1"' in " ".join(a),
              "launch flags")
        all_calls = [c for c in calls]
        check("AC-07", not any("security-group" in " ".join(c) for c in all_calls)
              and "--security-group-ids" not in a, "no security-group call")
        script = boot_script(d)
        first = [l for l in script.splitlines() if l and not l.startswith("#")][0]
        check("AC-08", first.startswith("shutdown -h +"), "shutdown scheduled first")
        check("AC-09", "OLLAMA_LOAD_TIMEOUT=20m" in script and "OLLAMA_KEEP_ALIVE=30m" in script
              and "nohup ollama serve" in script and f"WAIT_S={PORT_WAIT_S}" in script
              and "curl -sf --max-time 5" in script
              and script.index("api/tags") < script.index("ollama pull"), "server by hand, bounded wait")
        _boot_runs(boot_script(load_definition("t", reg, ov, warn=lambda *a, **k: None)[0]), check)
        state.update(live=[["i-0a", "running", "2026-12-03T00:00:00+00:00"]])
        rc, text, _ = go(["up", "--server", "t", "--execute"])
        check("AC-12", rc == 0 and "i-0a" in text
              and not any(c[:2] == ["ec2", "run-instances"] for c in calls), "idempotent up")
        partial = {"t": {"profile": "p", "region": "us-east-1"}}
        for cmd in ("up", "status", "tunnel", "down"):
            rc, _, w = go([cmd, "--server", "t"], overlay=partial)
            check("AC-13", rc == 2 and any("image_id" in m and "instance_profile" in m for m in w), cmd)
        rc, text, _ = go(["plan", "--server", "t"], overlay={})
        check("AC-14", rc == 0 and "<image_id>" in text and "<instance_profile>" in text, "plan placeholders")
        rc, _, w = go(["plan", "--server", "t"], overlay={"t": {**ov["t"], "instance_type": "p5.48xlarge"}})
        d2, _ = load_definition("t", reg, {"t": {**ov["t"], "instance_type": "p5.48xlarge"}},
                                warn=lambda *a, **k: None)
        check("AC-15", rc == 0 and any("instance_type" in m for m in w)
              and d2["instance_type"] == "g6.xlarge", "non-account overlay key ignored and named")
        now = _dt.datetime(2026, 12, 3, 1, 0, tzinfo=_dt.timezone.utc)
        dd, _ = load_definition("t", reg, ov, warn=lambda *a, **k: None)
        state.update(any=[["i-0a", "running", "2026-12-03T00:30:00+00:00"],
                          ["i-0b", "running", "2026-12-02T23:00:00+00:00"],
                          ["i-0c", "pending", "2026-12-03T00:59:00+00:00"],
                          ["i-0d", "shutting-down", "2026-12-03T00:10:00+00:00"],
                          ["i-0f", "running", "2026-12-03T00:50:00+00:00"],
                          ["i-0e", "running", "2026-12-03T00:40:00+00:00"]],
                     console={"i-0a": "... MODEL-SERVER READY t\n",
                              "i-0b": "MODEL-SERVER READY t\n",
                              "i-0d": "MODEL-SERVER FAILED t pull\n",
                              "i-0e": "MODEL-SERVER READY tt\n",
                              "i-0f": "MODEL-SERVER READY t\r\n"})
        lines: list[str] = []
        calls.clear()
        cmd_status(dd, out=lines.append, now=now)
        text = "\n".join(lines)
        check("AC-16", "i-0a running launched 2026-12-03T00:30:00+00:00 20 min left READY" in text
              and "i-0b running launched 2026-12-02T23:00:00+00:00 OVER-CAP READY" in text,
              "status columns, READY and OVER-CAP")
        check("AC-16", "i-0c pending launched 2026-12-03T00:59:00+00:00 49 min left BOOTING" in text,
              "status BOOTING")
        check("AC-16", "i-0d shutting-down launched 2026-12-03T00:10:00+00:00 0 min left FAILED" in text,
              "status FAILED on a non-running row")
        check("AC-16", "i-0f running launched 2026-12-03T00:50:00+00:00 40 min left READY" in text,
              "a CRLF console still reads READY")
        check("AC-16", text.rstrip().endswith("BOOTING") and "i-0e" in text.splitlines()[-1],
              "another server's Ready_Line is not this one's")
        state.update(any=[["i-0a", "running", "x"], ["i-0c", "stopped", "x"]])
        rc, text, _ = go(["down", "--server", "t", "--execute"])
        term = [c for c in calls if c[:2] == ["ec2", "terminate-instances"]]
        check("AC-17", rc == 0 and term and "i-0a" in term[0] and "i-0c" in term[0], "down terminates all")
        state.update(any=[])
        rc, text, _ = go(["down", "--server", "t", "--execute"])
        check("AC-17", rc == 0 and "nothing to stop" in text
              and not any(is_mutating(c) for c in calls), "down with none")
        state.update(any=[["i-0a", "running", "x"]])
        rc, text, _ = go(["tunnel", "--server", "t", "--execute"])
        ssm = [c for c in calls if c[:2] == ["ssm", "start-session"]]
        params = json.loads(ssm[0][ssm[0].index("--parameters") + 1]) if ssm else {}
        check("AC-18", rc == 0 and ssm and "AWS-StartPortForwardingSession" in ssm[0]
              and params == {"portNumber": ["11434"], "localPortNumber": ["18000"]}
              and "i-0a" in ssm[0], "tunnel forward model_port -> local_port")
        for rows, want in (([], ["none"]),
                           ([["i-0a", "running", "x"], ["i-0b", "running", "x"]], ["i-0a", "i-0b"])):
            for flag in ([], ["--execute"]):
                state.update(any=rows)
                rc, text, _ = go(["tunnel", "--server", "t", *flag])
                check("AC-23", rc == 1 and all(w in text for w in want)
                      and not any(is_mutating(c) for c in calls), f"{len(rows)} instances {flag}")
        state.update(any=[["i-0a", "running", "x"]])
        port_state["free"] = False
        rc, text, _ = go(["tunnel", "--server", "t", "--execute"])
        check("AC-24", rc == 1 and "18000" in text and not any(is_mutating(c) for c in calls),
              "busy local port refused before the session")
        port_state["free"] = True
        import socket
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as held:
            held.bind(("127.0.0.1", 0))
            held.listen(1)
            busy = held.getsockname()[1]
            taken = real_port_free(busy)
        check("AC-24", taken is False and real_port_free(busy) is True,
              f"real bind check: port {busy} busy while held, free once closed")
        real_reg = _load_yaml(REGISTRY)
        check("AC-19", not any(k in s for s in real_reg.get("servers", {}).values() for k in ACCOUNT_KEYS)
              and not re.search(r"ami-[0-9a-f]{8}|subnet-[0-9a-f]{8}|arn:aws", REGISTRY.read_text()),
              "registry holds no account keys")
        rc, _, w = go(["plan", "--server", "t"], registry={"servers": {"t": {**reg["servers"]["t"],
                                                                         "profile": "x"}}})
        check("AC-19", rc == 2, "account key in registry refused")
    finally:
        run_cloud = real
        port_free = real_port_free
    print(f"selftest: {'PASS' if not fails else 'FAIL ' + ', '.join(sorted(set(fails)))}")
    return 0 if not fails else 1


def _boot_exec(script: str, tags_rc: str, pull_rc: str, gen_rc: str,
               wait_s: int | None = None) -> tuple[str, str, float, list[str]]:
    """Run a Boot_Script under bash with stub commands on PATH, in an empty dir.

    Returns (events, console, seconds, files the script created in its cwd)."""
    import time
    with tempfile.TemporaryDirectory() as tmp:
        t = Path(tmp)
        (t / "bin").mkdir()
        work = t / "cwd"
        work.mkdir()
        log = t / "events"
        console = t / "console"
        stubs = {
            "shutdown": f'echo "shutdown $*" >> {log}',
            "ollama": (f'echo "ollama $*" >> {log}; '
                       f'if [ "$1" = pull ]; then exit {pull_rc}; fi; exit 0'),
            "curl": (f'echo "curl $*" >> {log}; case "$*" in *api/tags*) exit {tags_rc};; '
                     f'*api/generate*) exit {gen_rc};; esac; exit 0'),
            "nohup": f'echo "nohup $*" >> {log}; exit 0',
            "tee": "cat >/dev/null",
        }
        for name, body in stubs.items():
            p = t / "bin" / name
            p.write_text(f"#!/bin/bash\n{body}\n")
            p.chmod(0o755)
        # /dev/console is a device on the instance; here it is a plain file, so every
        # writer appends: a `>` would let the async log pipe truncate the Failed_Line.
        assert script.count("> /dev/console") == 3, "console redirects changed"
        body = (script.replace("> /dev/console", f">> {console}")
                .replace("/var/log/", f"{tmp}/").replace("command -v ollama", "true"))
        if wait_s is not None:
            body = body.replace(f"WAIT_S={PORT_WAIT_S}", f"WAIT_S={wait_s}")
        env = {"PATH": f"{t / 'bin'}:/usr/bin:/bin", "HOME": tmp}
        t0 = time.monotonic()
        subprocess.run(["bash", "-c", body], env=env, cwd=work, capture_output=True, text=True,
                       timeout=PORT_WAIT_S + 30)
        took = time.monotonic() - t0
        made = sorted(f.name for f in work.iterdir())
        return (log.read_text() if log.exists() else "",
                console.read_text() if console.exists() else "", took, made)


def _boot_runs(script: str, check) -> None:
    """AC-08..AC-11 by execution, not by reading the text."""
    cases = {
        "ready": ("0", "0", "0", True, None),
        "port": ("1", "0", "0", False, "port"),
        "pull": ("0", "1", "0", False, "pull"),
        "warmup": ("0", "0", "1", False, "warmup"),
    }
    for label, (tags_rc, pull_rc, gen_rc, ready, reason) in cases.items():
        wait = 3 if label == "port" else None  # a short wall-clock bound, same code path
        events, out, took, _ = _boot_exec(script, tags_rc, pull_rc, gen_rc, wait_s=wait)
        ev = events.splitlines()
        if label == "ready":
            check("AC-08", ev and ev[0].startswith("shutdown -h +50"), "shutdown is the first action")
            pull_i = next((i for i, l in enumerate(ev) if l.startswith("ollama pull")), -1)
            tags_i = next((i for i, l in enumerate(ev) if "api/tags" in l), -1)
            check("AC-09", 0 < tags_i < pull_i, "port waited before pull")
        check("AC-10" if ready else "AC-11",
              ("MODEL-SERVER READY t" in out) == ready
              and ((f"MODEL-SERVER FAILED t {reason}" in out and "shutdown -h now" in events)
                   if reason else "FAILED" not in out),
              f"boot run {label}")
        if label == "port":
            # $SECONDS is whole seconds, so WAIT_S=3 ends between 2 and 3 s plus one probe.
            check("AC-09", 2 <= took < 10 and "ollama pull" not in events,
                  f"port wait ends on the wall clock ({took:.1f}s for WAIT_S=3), no pull")


if __name__ == "__main__":
    if sys.argv[1:] == ["--selftest"]:
        sys.exit(selftest())
    sys.exit(run(sys.argv[1:]))
