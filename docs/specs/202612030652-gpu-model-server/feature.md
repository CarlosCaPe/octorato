# Feature: On-Demand GPU Model Server

> **Status:** converged
> **Spec-Format:** ears-1
> **Date:** 2026-12-03
> **Classification:** LARGE (score 7: 4-10 files, new feature, architecture decision)

The brain has no model of its own. Every tier binds to a vendor's hosted model, so an outage, a quota or a policy change at that vendor stops the mechanical work too. A laptop CPU is not an answer: a 7B open-weight model ran at about 2 tok/s on CPU and a 1.5B model never executed a tool call under an agent harness (measured 2026-12-02 in an earlier session; context only, not published by this feature). A rented GPU is: on 2026-12-03 an on-demand `g6.xlarge` (NVIDIA L4, 23034 MiB) served `qwen3-coder:30b` through Ollama at 49.33 tok/s warm and emitted the expected tool call in 2 of 2 runs; the cold load took 570 s, cause not measured. Source: `measurement.md` in this directory (raw console lines of the three runs).

This feature turns that measurement into a repeatable, capped tool. It is a **model server**, not a runtime: it loads no brain, fires no hooks and owns no gates, so it never enters `registry/runtimes.yaml`. A runtime that already loads the brain calls it over HTTP for mechanical-tier text work.

## Summary

`scripts/gpu_model_server.py` reads one server definition from `registry/model-servers.yaml` (tracked, generic) merged with the operator's private overlay `company/config/model-servers.json` (gitignored: cloud profile, region, image, instance profile, optional subnet). Every cloud call goes through the `aws` CLI v2; `tunnel` also needs `session-manager-plugin`. `plan` prints the exact launch call and boot script and makes no cloud call. `up --execute` launches one instance with a guest-side self-shutdown timer, `status` reports the server's instances and their readiness, `tunnel` forwards the model port to localhost through the session manager with no inbound port opened, and `down --execute` terminates the server's instances. The boot script carries the two measured fixes: start the model server by hand (the vendor installer cannot enable its service under cloud-init) and raise the load timeout above the measured cold load.

## Glossary

- **Model_Server_Tool**: `scripts/gpu_model_server.py`, subcommands `plan`, `up`, `status`, `tunnel`, `down`, and `--selftest`.
- **Server_Registry**: `registry/model-servers.yaml`, schema 1, one entry per named server under `servers:`.
- **Private_Overlay**: `company/config/model-servers.json`, gitignored, keyed by server name.
- **Account_Keys**: `profile`, `region`, `image_id`, `instance_profile` (required) and `subnet_id` (optional); the only keys the Private_Overlay may set.
- **Server_Definition**: a Server_Registry entry plus the Account_Keys of its Private_Overlay entry.
- **Shaped_Value**: a Server_Definition value that matches its allowlist pattern: server name `^[a-z0-9-]{1,40}$`, model `^[A-Za-z0-9._:/-]{1,80}$`, durations `^[0-9]{1,4}[smh]$`, ports integers 1024..65535, `root_gb` integer 30..500, `max_minutes` integer, `engine` `ollama`, `tier` `mechanical`, `instance_type` `^[a-z0-9]{1,12}\.[a-z0-9]{1,12}$`, `profile` `^[A-Za-z0-9_.-]{1,64}$`, `region` `^[a-z]{2}(-[a-z]+)+-[0-9]$`, `image_id` `^ami-[0-9a-f]{8,17}$`, `instance_profile` `^[A-Za-z0-9+=,.@_-]{1,128}$`, `subnet_id` `^subnet-[0-9a-f]{8,17}$`.
- **Mutating_Call**: an `aws` call that creates, changes or ends a resource or a session: `ec2 run-instances`, `ec2 terminate-instances`, `ssm start-session`. `describe-*` and `get-console-output` are read calls.
- **Boot_Script**: the user-data the Model_Server_Tool renders for an instance.
- **Server_Tag**: the instance tag `octorato-model-server=<name>`.
- **Minute_Cap**: `max_minutes` of a Server_Definition, the delay of the Boot_Script's self-shutdown.
- **Cap_Ceiling**: 55 minutes, the largest Minute_Cap the Model_Server_Tool accepts.
- **Ready_Line**: the console line `MODEL-SERVER READY <name>`.
- **Failed_Line**: a console line starting `MODEL-SERVER FAILED <name>`.
- **Lineage_Graph**: `connectome/lineage.yaml`.
- **Routing_Doc**: `docs/architecture/multi-runtime.md` and `skills/model-routing-by-complexity/SKILL.md`.

## Functional Requirements

### FR-01: Dry-run by default

`plan` makes no cloud call. `up`, `down` and `tunnel` without `--execute` print the Mutating_Call they would make and make none.

### FR-02: Shaped and capped input

Every Server_Definition value is a Shaped_Value and the Minute_Cap is between 1 and the Cap_Ceiling, checked before any cloud call by every subcommand; a failure exits 2 naming the key. Values reach the Boot_Script and the launch call only after that check, and the Boot_Script quotes each one for the shell.

### FR-03: Capped launch

`up --execute` launches exactly one instance with the Server_Tag, instance-initiated shutdown set to terminate, IMDSv2 required, the overlay's instance profile, a root volume of `root_gb`, the overlay's subnet when set, and no security-group ingress of its own.

### FR-04: Idempotent up

If an instance with the Server_Tag is pending or running, `up --execute` reports it and launches nothing.

### FR-05: Boot_Script carries the measured fixes

The Boot_Script first schedules shutdown after the Minute_Cap, then starts the model server process directly with the definition's load timeout and keep-alive, waits at most 120 s for its port, pulls the model, runs a one-token warm-up and prints the Ready_Line. A port that does not open in time, a failed pull or a failed warm-up prints a Failed_Line and shuts down.

### FR-06: Private by construction

Account_Keys are read only from the Private_Overlay; any other overlay key is ignored with a warning. A missing required Account_Key makes `up`, `status`, `tunnel` and `down` exit 2 naming the key; `plan` renders with `<placeholder>` values and exits 0. `plan` names the root device `<root-device>`; `up --execute` reads it from the image with a read call.

### FR-07: Status

`status` lists every instance with the Server_Tag that is not terminated: id, state, launch time, minutes left before the Minute_Cap (`OVER-CAP` when negative) and readiness from the console (`READY` on the Ready_Line, `FAILED` on a Failed_Line, else `BOOTING`).

### FR-08: Down

`down --execute` terminates every pending, running or stopped instance with the Server_Tag and prints their ids; with none it prints `nothing to stop` and exits 0.

### FR-09: Tunnel

`tunnel` prints, and with `--execute` runs, an `AWS-StartPortForwardingSession` session to the single running instance with the Server_Tag, from its model port to the definition's `local_port`.

### FR-10: Documented as a model server

The Routing_Doc states that a model server is not a runtime and binds no tier slug in `registry/runtimes.yaml`, and records the measured numbers with their date and `measurement.md` as source, as an optional off-vendor engine for mechanical-tier text work.

## Acceptance Criteria

- [ ] AC-01: WHEN `plan` runs on a Server_Definition of Shaped_Values with a Minute_Cap between 1 and the Cap_Ceiling, THE Model_Server_Tool SHALL print the launch call and the Boot_Script and SHALL make no cloud call.
- [ ] AC-02: IF `up`, `down` or `tunnel` runs without `--execute`, THEN THE Model_Server_Tool SHALL make no Mutating_Call.
- [ ] AC-03: IF the Minute_Cap is above the Cap_Ceiling or below 1, THEN THE Model_Server_Tool SHALL exit 2 before any cloud call on every subcommand.
- [ ] AC-04: IF a Server_Definition value is not a Shaped_Value, THEN THE Model_Server_Tool SHALL exit 2 naming the key before any cloud call.
- [ ] AC-05: THE Boot_Script SHALL quote every Server_Definition value it embeds for the shell.
- [ ] AC-06: WHEN `up --execute` launches, THE Model_Server_Tool SHALL pass count 1, the Server_Tag, shutdown behavior terminate, IMDSv2 required, the overlay's instance profile, the overlay's subnet when set and a `root_gb` root volume on the image's root device.
- [ ] AC-07: THE Model_Server_Tool SHALL make no call that creates or changes a security group.
- [ ] AC-08: THE Boot_Script SHALL schedule shutdown after the Minute_Cap before any other step.
- [ ] AC-09: THE Boot_Script SHALL start the model server process directly with the definition's load timeout and keep-alive and SHALL wait at most 120 s for its port before pulling.
- [ ] AC-10: THE Boot_Script SHALL print the Ready_Line only after a successful one-token warm-up.
- [ ] AC-11: IF the port does not open within 120 s, or the pull or the warm-up fails, THEN THE Boot_Script SHALL print a Failed_Line and shut down.
- [ ] AC-12: IF an instance with the Server_Tag is pending or running, THEN THE Model_Server_Tool SHALL launch nothing on `up --execute` and SHALL report that instance.
- [ ] AC-13: IF the Private_Overlay lacks a required Account_Key, THEN THE Model_Server_Tool SHALL exit 2 on `up`, `status`, `tunnel` and `down`, naming the key.
- [ ] AC-14: IF the Private_Overlay lacks a required Account_Key, THEN THE Model_Server_Tool SHALL render `plan` with `<placeholder>` values and exit 0.
- [ ] AC-15: IF the Private_Overlay entry holds a key outside the Account_Keys, THEN THE Model_Server_Tool SHALL ignore it and print a warning naming it.
- [ ] AC-16: WHEN `status` runs, THE Model_Server_Tool SHALL print for each non-terminated Server_Tag instance its id, state, launch time, minutes left or `OVER-CAP`, and `READY`, `FAILED` or `BOOTING` from the console.
- [ ] AC-17: WHEN `down --execute` runs, THE Model_Server_Tool SHALL terminate every pending, running or stopped Server_Tag instance, and IF there is none, THEN it SHALL print `nothing to stop` and exit 0.
- [ ] AC-18: WHEN `tunnel --execute` runs with exactly one running Server_Tag instance, THE Model_Server_Tool SHALL start an `AWS-StartPortForwardingSession` from the model port to `local_port`.
- [ ] AC-24: IF `tunnel --execute` finds `local_port` already bound on 127.0.0.1, THEN THE Model_Server_Tool SHALL exit 1, name the port and make no Mutating_Call.
- [ ] AC-23: IF `tunnel` finds zero or more than one running Server_Tag instance, THEN THE Model_Server_Tool SHALL exit 1 and print the ids it found.
- [ ] AC-19: THE Server_Registry SHALL hold no account identifier, profile, region, image id, subnet or instance profile name.
- [ ] AC-20: THE Routing_Doc SHALL state in `docs/architecture/multi-runtime.md` that a model server is not a runtime, with the 2026-12-03 measurement, its date and `measurement.md` as source, and `skills/model-routing-by-complexity/SKILL.md` SHALL point to that section.
- [ ] AC-21: THE Lineage_Graph SHALL hold an edge linking the Model_Server_Tool, the Server_Registry and the Routing_Doc.
- [ ] AC-22: WHEN `--selftest` runs, THE Model_Server_Tool SHALL check AC-01 through AC-18, AC-23 and AC-24 with a stubbed cloud seam, SHALL run the rendered Boot_Script under bash with stub `ollama`, `curl` and `shutdown` commands for AC-08 through AC-11, and SHALL exit 0 only if all pass.

## Residuals

- The self-shutdown timer runs inside the guest: if the Boot_Script never runs, nothing stops the instance on its own. `status` shows `OVER-CAP` and `down --execute` stops it.
- The cold-load cause (disk or GPU) is unmeasured; a prebuilt image with the model inside is a later, separately approved spend.
- An end-to-end `up --execute` is a spend and needs the operator's approval; the selftest stubs the cloud.
- The model server has no hook surface: a runtime that calls it keeps its own gates; the server returns text, never a tool action.
- Prerequisites: `aws` CLI v2 and, for `tunnel`, `session-manager-plugin`; the instance profile must allow the SSM agent; the image must carry the SSM agent and the GPU driver.
