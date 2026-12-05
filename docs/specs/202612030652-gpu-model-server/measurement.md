# Measurement: Ollama qwen3-coder:30b on an on-demand g6.xlarge

Raw `RESULT` lines copied from the instance console (`get-console-output`) of three runs on 2026-12-03, one US region, Deep Learning Base GPU AMI (Ubuntu), Ollama installed by its official script at boot. Instance ids and account data removed. Price: g6.xlarge Linux on-demand in that region 0.8048 USD/h (AWS Pricing API, same day).

## Run 1

```
RESULT start 2026-12-03T02:17:22Z
RESULT gpu NVIDIA L4, 23034 MiB
RESULT pull_rc 2
RESULT done 2026-12-03T02:17:41Z
```

## Run 2

```
RESULT start 2026-12-03T02:25:40Z
RESULT gpu NVIDIA L4, 23034 MiB
RESULT server_up_after 2x2s
RESULT pull_rc 0
RESULT gen_raw {"error":"timed out waiting for llama-server to start - "}
RESULT tool_calls [{"id": "call_bzbmkc81", "function": {"index": 0, "name": "run_shell", "arguments": {"cmd": "cat a.txt"}}}]
RESULT done 2026-12-03T02:48:26Z
```

## Run 3

```
RESULT start 2026-12-03T02:56:25Z
RESULT gpu NVIDIA L4, 23034 MiB
RESULT server_up_after 2x2s
RESULT pull_rc 0
RESULT warm_load_s 570
RESULT tok_s 49.33 eval_count 200 load_s 0.0
RESULT tool_calls [{"id": "call_t6y4r7ln", "function": {"index": 0, "name": "run_shell", "arguments": {"cmd": "cat a.txt"}}}]
RESULT done 2026-12-03T03:16:34Z
```

## What each run shows

- Run 1: the installer printed `WARNING: systemd is not running` under cloud-init, the service never started and `ollama pull` exited 2. Fix: start `ollama serve` directly and wait for the port.
- Run 2: the server came up, the pull succeeded, the first generate failed with `timed out waiting for llama-server to start` (default load timeout 5 min); the tool-call request that followed succeeded once the load finished.
- Run 3: `OLLAMA_LOAD_TIMEOUT=20m` and a one-token warm-up: warm-up 570 s, then 49.33 tok/s over 200 tokens, and the tool call again.

The cause of the 570 s cold load (disk read or GPU load) was not measured.

## End-to-end run of the tool (2026-12-03)

`gpu_model_server.py up --execute`, then `status` until READY, a tunnel, two generations and one tool-call chat, then `down --execute`.

```
launched 06:50:07Z; status READY at 07:12:27Z; terminate issued 07:13:39Z (23.5 min, about 0.32 USD at 0.8048 USD/h)
console: MODEL-SERVER READY ollama-gpu
generate 1: 256 tokens, 55.23 tok/s, load_s 0.0
generate 2: 256 tokens, 97.66 tok/s, load_s 0.0
chat tool_calls: [{"function": {"name": "get_weather", "arguments": {"city": "Madrid"}}}]
tunnel (local_port 11434): "listen tcp 127.0.0.1:11434: bind: address already in use", exit 0
```

The boot script reached READY in one pass. The tool's tunnel failed because a local Ollama already held 11434 and the session plugin still exited 0; the measurement used a manual tunnel on 18434. That defect is AC-24.

