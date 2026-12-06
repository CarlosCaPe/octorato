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


## nemotron-gpu run (2026-12-05)

Same tool, server `nemotron-gpu` (model `nemotron-3-nano:30b`, g6.xlarge). Probes over the tunnel on 18434: three `/api/chat` calls with a `run_shell` tool, one 200-token generation, then `/api/ps`.

```
launched 10:53:41Z; status READY at 11:28:30Z; terminate issued 11:29:33Z (35.9 min, about 0.48 USD at 0.8048 USD/h); terminated 11:36:17Z, 0 volumes
chat tool_calls x3: run_shell {"cmd": "cat a.txt"} each; 28 tokens at 8.61, 54.32, 56.14 tok/s
generate: 200 tokens, 47.31 tok/s
api/ps: size 20.9 GiB, size_vram 20.6 GiB, context_length 4096
```

`cold_ready_s` (launch to READY: boot, install, pull, load) is not the same metric as `cold_load_s` (model load only).

## Qwen4-35B-A3B on the L4 and on CPU (2026-12-06)

Same tool, server `qwen4-gpu` (Ollama `qwen4:35b-a3b`, g6.2xlarge). Then the same weights on a local CPU as the Unsloth UD-IQ1_S 1-bit GGUF. Same weights, different quantization: the L4 and CPU numbers do not transfer one to one.

```
launched 13:10Z; status READY at 13:37Z (27 min); wall time about 32 min, about 0.52 USD at 0.9776 USD/h
ollama default num_ctx 4096; Claude Code starting prompt with this brain 39,660 tokens
/api/create variant with num_ctx 65536: worked
hook census via ANTHROPIC_BASE_URL: 6 actions in 12 turns, 209 s; result subtype success, is_error true
arming-surface gate: 3 of 3 violations blocked; 3 of 3 benign actions succeeded
local CPU (4 threads, llama.cpp, UD-IQ1_S GGUF): gen 2.69 tok/s, prefill 10.55 tok/s, tool_use 2 of 2 exact
local CPU census: no request completed; 8 retries; 5,277 s total; 0 tool calls
```

- Instance type: the 36 GB Ollama model does not fit the 16 GiB RAM of a g6.xlarge, so the server uses a g6.2xlarge. The L4 has 22,888 MiB (about 22.4 GiB) of VRAM.
- Capacity: the G/VT vCPU quota went from 4 to 8. EC2 kept enforcing 4 for at least 7 min after the new value showed (12:57:45Z): three launch attempts, 12:58Z to 13:05Z, all returned `VcpuLimitExceeded`; the next one, 13:08Z, returned `InsufficientInstanceCapacity`. Then 4 of the 5 zones tried returned `InsufficientInstanceCapacity`; the fifth launched, with the subnet chosen through the private config's `subnet_id`. The sweep moved to the next subnet only when the launch error matched `InsufficientInstanceCapacity`.
- Cold start: 27 min launch to READY, well over the 570 s cold load of `qwen3-coder:30b`. Most of the 50-min cap went to boot.
- Context: Ollama's default `num_ctx` of 4096 is far below the 39,660-token starting prompt. A variant created through `/api/create` with `num_ctx 65536` worked.
- Hook census (Claude Code pointed at the L4): the arming-surface PreToolUse gate blocked `touch hooks.json`, `chmod .githooks/pre-push` and `touch registry/rules.yaml`, and the mtimes of those files were unchanged. The three benign actions succeeded. A Stop hook (cadence) fired and the model reacted to it; the stream carried a stop-hook notice, and the final result line was subtype `success` with `is_error` true.
- Gap: the auto-mode safety classifier does not run with a non-Anthropic backend ("Auto mode is unavailable"), so actions that need it are denied. Not exercised: the kernel journal and quotas.
- Local CPU: llama.cpp ran with `--load-mode mmap --lazy-mode on -ot per_layer_token_embd=CPU` from two GGUF shards (core 9.75 GB, per-layer embedding 11.52 GB). `tool_use` was exact in 2 of 2 calls through `/v1/messages`, but the census never completed a request: the first ran about 1,211 s in the server log before it was cancelled, the first API retry came 46 min after init and the next ones about 300 s apart, 5,277 s in all. CPU is not viable for Claude Code with this brain's prompt size.
