# Cerebrum Sandbox Runner

Isolated FastAPI service that executes user-supplied Python or argv-split
shell commands for the `code`, `sandbox`, and `formula_executor.custom_code`
blocks, and the code `formula_executor_v2` has a model write. Exists so the API
worker never spawns untrusted code in its own process namespace.

`formula_executor.custom_code` and `formula_executor_v2` refuse to run code
when `SANDBOX_RUNNER_URL` is not set on the API worker or this service does not
answer. An operator who trusts every caller can set `SANDBOX_ALLOW_IN_PROCESS=1`
there to run it on that machine instead. This image holds Python's own library
only: code that imports numpy, sympy or pint fails here.

## Build

    docker build -t cerebrum-sandbox-runner ./sandbox-runner

## Run (hardened — operator command)

    docker run --rm -p 8001:8001 \
      --read-only \
      --tmpfs /scratch:size=64m,mode=1777 \
      --network=none \
      --cap-drop=ALL \
      --pids-limit=128 \
      --memory=256m --cpus=0.5 \
      --user=999:999 \
      cerebrum-sandbox-runner

For Render private services, the network restriction comes from the
private-network boundary; `--network=none` is for self-hosted operators.

## Endpoints

- `GET /health` — liveness probe (`{"status":"ok"}`).
- `POST /exec` — body `{language: "python"|"bash", code, input_values, timeout_s}`,
  returns `{status, result, result_left_out, stdout, stdout_cut_short, stderr,
  stderr_cut_short, elapsed_ms, exit_code, timed_out}`. stdout and stderr are
  given up to 262,144 characters each, and the two `_cut_short` say when there
  was more; the result is given all the same. A result longer than that as JSON
  is null, and `result_left_out` says so.

## Env

None. The container deliberately runs with no inherited env — the parent
worker should not pass any secrets through.

## Threat model

Trusted: container-level isolation (`--read-only`, dropped caps, no net,
unprivileged uid). Not trusted: kernel-level escapes — that's a future
gVisor/Kata upgrade. Per-request scratch dirs are wiped after exec.
