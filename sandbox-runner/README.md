# Cerebrum Sandbox Runner

Isolated FastAPI service that executes user-supplied Python or argv-split
shell commands for the `code`, `sandbox`, and `formula_executor.custom_code`
blocks, and the code `formula_executor_v2` has a model write. Exists so the API
worker never spawns untrusted code in its own process namespace.

`formula_executor.custom_code` and `formula_executor_v2` refuse to run code
when `SANDBOX_RUNNER_URL` is not set on the API worker or this service does not
answer. An operator who trusts every caller can set `SANDBOX_ALLOW_IN_PROCESS=1`
there to run it on that machine instead. Python code sent to `/exec` runs with
Python's own library only (`python -E -S`): code that imports numpy, sympy or
pint fails here.

## Build

Build from the repository root. The Dockerfile copies `app/`, `block_registry/`
and `sandbox-runner/`, so building with this folder as the context fails. The
root `requirements.txt` is what gets installed.

    docker build -f sandbox-runner/Dockerfile -t cerebrum-sandbox-runner .

## Run (hardened, operator command)

    docker run --rm -p 8001:8001 \
      --read-only \
      --tmpfs /scratch:size=64m,mode=1777 \
      -e SANDBOX_NETWORK=none \
      --cap-drop=ALL \
      --pids-limit=128 \
      --memory=256m --cpus=0.5 \
      --user=999:999 \
      cerebrum-sandbox-runner

`docker compose up` in the repository root starts it beside the API, read-only
and with capabilities dropped but without the memory, CPU and process limits
above. Do not add `--network=none`: the API could then not reach port 8001.
`SANDBOX_NETWORK=none` is a setting that a block's adapter reads, not a network
rule. Put the container on a network that has no internet access and that only
the API can reach.

## Endpoints

- `GET /health` — liveness probe (`{"status":"ok"}`).
- `POST /exec` — body `{language: "python"|"bash", code, input_values, timeout_s}`,
  returns `{status, result, result_left_out, stdout, stdout_cut_short, stderr,
  stderr_cut_short, elapsed_ms, exit_code, timed_out}`. stdout and stderr are
  given up to 262,144 characters each, and the two `_cut_short` say when there
  was more; the result is given all the same. A result longer than that as JSON
  is null, and `result_left_out` says so.

- `POST /run_block` — runs a registry block's adapter in a child process with a
  minimal environment. The API uses it for blocks of a publisher it does not
  trust (tier `community`).

## Env

`PORT` (8001), `BLOCK_REGISTRY_ROOT` (`/app/block_registry`) and
`SANDBOX_NETWORK`. Pass no secrets to this container.

## Threat model

Trusted: container-level isolation (`--read-only`, dropped caps, a network
without internet access, unprivileged uid). Not trusted: kernel-level escapes — that's a future
gVisor/Kata upgrade. Per-request scratch dirs are wiped after exec.
