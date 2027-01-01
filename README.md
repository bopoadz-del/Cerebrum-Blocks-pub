# Cerebrum Blocks (the Store)

A shelf of reusable Python building blocks for AI products: signed blocks, domain kits, teaching packs, and a FastAPI service that can run them.
The CerebrumDev.ai Factory takes blocks from here to assemble products. This repository is not a customer product by itself.

The order things were built: The Fork (the-shovel) came first, by hand. Blocks were taken from its code to make this Store, and the Factory was built on the Store afterwards. The Fork is not a Factory product.

## Status

**In progress, used as a shelf.** Checked on 1 January 2027 at commit `a24522f`.

| | |
|---|---|
| Last activity | 1 January 2027: the harness pack got its own name, `kernel_harness_server`, and was graded again (#151). On 31 December 2026 the `notification` block's mail was changed (#150). |
| Pull request check | `Shelf check` passed on 1 January 2027 on exactly the files that are now on `main`. It is the one check `main` requires. |
| Full CI on `main` | Last run 20 November 2026 at commit `85eb625`: passed, 5040 tests passed and 98 skipped. `main` has moved several hundred commits since. `ci.yml` has been started by hand only since 23 December 2026 and has not been run on `main` since then. |
| Would full CI pass today? | No. Two of its steps, `scripts/audit_stubs.py` and `scripts/scan_exception_pass.py`, end with findings at this commit. |
| Deployment | None from this repository. Every `deploy-aws` run here has failed (the last on 20 November 2026, at the AWS sign-in step), and it is now started by hand. Whether a copy deployed from elsewhere is still running was not checked. |

## What works

- **Signatures.** Every block in `block_registry/` carries an Ed25519 signature, checked against `data/publishers.json`. `scripts/shelf_check.py cards` proves it on every pull request, and the service leaves out a non-core block that does not verify when it loads.
- **Certificates.** Each block, each pack in `block_store/packs/` and some kernel parts, domain packs and containers carry a `certificate.json`: what was run, what was judged, and the limits found. A certificate holds the hash of the files it covers and ends when one of them changes; `scripts/certificates.py check` proves that on every pull request.
- **Import closure.** A test on every pull request checks that each block only imports files the Store ships.
- **Pack images.** A pack that has a Dockerfile runs its own release gate inside the image build. The build runs on a pull request that changes the pack. For `kernel_harness_server` it passed on 1 January 2027. That gate is smaller than the trial behind the pack's certificate, which did not pass; see below.
- **The API service** (`app/`). It is covered by the full test suite, last run on `main` on 20 November 2026 (see Status).

### What a certificate says, and does not say

It is an internal check, run and judged by an AI grading lane. It is not a certification by an outside body.
A certificate can also say that an item fails. At this commit two do: the block `construction_v2` and the pack `kernel_harness_server`. The others pass, at level `pilot` or `prototype`, most of them as `pass_with_limits`, so read the `limits` list before you use an item.

## What does not work yet

- **`construction_v2` fails its certificate.** It gives the same answers as The Fork's own code but does not refuse figures that are out of range, as the Store's rule asks. See `block_registry/construction_v2/certificate.json`.
- **`kernel_harness_server` does not pass its certificate.** It was graded again on 1 January 2027 and 4 of 94 trials failed. The use count and last use of a saved method are lost at a restart, so a method in daily use is shown as unused. A right figure was also removed from an answer because a plain word stood before its source tag. No wrong figure got through. See `block_store/packs/kernel_harness_server/certificate.json`. The `kernel_harness` block has its own certificate, `pass_with_limits`.
- **`Publish Construction Kit` has failed on every run since 24 December 2026.** It copies files from The Fork's repository, and the workflow's own token cannot read that repository. The construction kit already in this repository is not affected; it is just not refreshed by that workflow.
- **No kit has a provenance file.** The installer verifies a kit's `provenance.json` when there is one. No kit ships one today, so every install is reported as `absent — unverified`.
- **Kits that are not finished:** `mep_coordination` is marked `in_development`; `automotive` holds sources, schemas and a prompt, with nothing harvested; `_template` is an empty skeleton.
- **`blockstore.py` does not start.** It imports `app/containers/store.py`, which is not in this repository.
- **Carry-back** (`carry_back/`, proposing fixes from products back to the Store) is proposal-only; its live mode is switched off in code.
- **Block images are not published.** The image names `ghcr.io/cerebrum-blocks/...` in the block cards are names only: no workflow here builds or pushes them. `docker-publish.yml` built the main image on its last run on `main` but did not push it, because no Docker Hub sign-in is set.
- **Functions known to be incomplete** are listed in [KNOWN_INCOMPLETE.md](KNOWN_INCOMPLETE.md), kit gaps in [KNOWN_KIT_GAPS.md](KNOWN_KIT_GAPS.md), and measured limits in [KNOWN_LIMITATIONS.md](KNOWN_LIMITATIONS.md).

## Layout

| Path | What it holds |
|---|---|
| `block_registry/<id>/` | One folder for each block: `block.json` (the signed card), `block.py` (the adapter), `Dockerfile`, `certificate.json` |
| `app/blocks/` | The code of most blocks. Some blocks carry their code in their registry folder instead (for example `kernel_harness`, `construction_v2`). |
| `app/core/` | Shared runtime: input and output checks, sign-in, signature checks, grounding, kit installer |
| `app/routers/`, `app/main.py` | The HTTP service |
| `block_store/kits/` | Domain kits (automotive, construction, insurance, mep_coordination, private_estate_operations, real_estate), the `universal_kernel` parts, and `_template` |
| `block_store/packs/` | `teaching_*` packs (what an assistant for a field has to know), `console_floor` (a console page and boot checks) and `kernel_harness_server` (the harness as its own server) |
| `domain_packs/` | Rule and formula packs for the reasoning kernel in `app/reasoning_kernel/` |
| `sandbox-runner/` | A separate service that runs submitted code away from the API |
| `neutral_platform/` | A small equipment-maintenance app that proves the reasoning kernel outside construction |
| `frontend/` | A React page. Full CI builds it; the API does not serve it. |
| `cli/`, `agents/`, `deploy/` | A terminal client, build-team agent texts, a second Dockerfile |
| `scripts/`, `tests/`, `docs/` | Checks and tools, tests, documents |

There is no block or kit list here because it goes stale. The folders are the list; [docs/STORE_INVENTORY.md](docs/STORE_INVENTORY.md) describes them.

The `kernel_harness` block and the `kernel_harness_server` pack come from the `universal-kernel-harness` repository with `scripts/copy_from_harness.py`, and `construction_v2` from The Fork with `scripts/copy_from_shovel.py`. Change those at their source, not here.

## Run it

Python 3.11. The requirements are large (they include PyTorch through `sentence-transformers`).

```bash
git clone https://github.com/bopoadz-del/Cerebrum-Blocks-pub.git
cd Cerebrum-Blocks-pub
pip install -r requirements.txt

export CEREBRUM_MASTER_KEY="$(python -c 'import secrets;print(secrets.token_urlsafe(32))')"
export DATA_DIR=./data
uvicorn app.main:app --reload      # http://localhost:8000
curl http://localhost:8000/health  # {"status":"ok"}
```

Health, version, metrics and catalogue pages are open. Every other call needs `Authorization: Bearer <key>`; the master key works as an admin key. The interactive API list is at `/docs`.

```bash
curl -H "Authorization: Bearer $CEREBRUM_MASTER_KEY" http://localhost:8000/v1/blocks
```

To run a block, `POST /v1/execute` with `block` (its id), `input` and `params`. The block's card, `block_registry/<id>/block.json`, lists what it takes.

By default the service loads only the generic blocks at start. A signed registry block that is not loaded is run through its adapter in a child process. Set `CEREBRUM_VIRGIN=false` to load the extended blocks at start.

With Docker: `docker compose up` starts the API on port 8000 and the sandbox runner on port 8001. It mounts a `.env` file from this folder, so make one from `.env.example` first.

### Main settings

Names only; `.env.example` has the full list.

| Name | Used for |
|---|---|
| `CEREBRUM_MASTER_KEY` | The admin key, and the key of the `secrets` block, which stores nothing without it |
| `CEREBRUM_API_KEY_<NAME>` | One standard user key each |
| `KIMI_API_KEY` or `MOONSHOT_API_KEY` | The language model. Without one, blocks that need a model cannot answer. |
| `DATA_DIR`, `STORAGE_PATH` | Where keys, uploads and backups go, and where the grounding log goes |
| `DATABASE_URL` | Postgres with pgvector, for vector search and document retrieval |
| `REDIS_URL` | Queue and cache |
| `SANDBOX_RUNNER_URL` | Where the sandbox runner answers |
| `SANDBOX_ALLOW_IN_PROCESS` | `1` runs submitted code on the API machine instead. Only where every caller is trusted. |
| `CORS_ORIGINS` | Web origins that may call the API |
| `ENV` | `production` when unset. `dev`, `local` and `test` are for your own machine only. |

## Test it

What a pull request is held to:

```bash
python scripts/scan_secrets.py                                             # needs nothing installed
python -m pytest -q --noconftest tests/test_block_import_closure.py        # needs only pytest
python scripts/shelf_check.py cards                                        # every card whole and signed
python scripts/certificates.py check                                       # every certificate still holds
python scripts/shelf_check.py tests --base origin/main                     # lists the tests of what you changed
```

The API tests and the whole suite:

```bash
python -m pytest -q tests/integration
python -m pytest -q tests/
```

CI runs the whole suite with Postgres (pgvector) after applying the two files in `migrations/`, with `tesseract-ocr` and `poppler-utils` installed and the sandbox runner started. Without them some tests skip or fail.

### Workflows

| Workflow | When it runs |
|---|---|
| `shelf.yml` (Shelf check) | Every pull request to `main`, or by hand |
| `actionlint.yml` | A pull request or push to `main` that changes a workflow |
| `publish-construction-kit.yml` | A push to `main` that changes the construction manifest or the workflow, or by hand. Failing, see above. |
| `ci.yml`, `docker-publish.yml`, `lane2-conformance.yml`, `neutral-platform.yml`, `deploy-aws.yml`, `re-sign.yml` | By hand only |
| `carry-back-propose.yml` | By hand or by a repository event. Never run so far. |

## How a block is run and checked

- `/v1/execute` drops any tenant or permission value the caller puts in the request and uses the ones that belong to the API key.
- The restricted blocks (code, sandbox, database, secrets and others) need the unlimited tier.
- On `/v1/execute`, answers of the `chat` and `knowledge` blocks get a grounding check, and the verdict is logged. An answer with a link that is in no source is returned empty. An answer with figures that are in no source is returned with a note that names them as unverified. The check does not catch wrong prose that holds neither. The other routes, `/v1/chat` among them, do not run it.
- Where a block runs depends on its publisher's tier in `data/publishers.json`. A `community` publisher always runs in the sandbox runner and a `revoked` one is refused. Every block here belongs to the platform's own publisher, tier `certified`, so today all of them run on the API machine, including those that use the network or files.
- Code that a caller or a model writes is different: the code blocks send it to the sandbox runner and refuse to run it when the runner does not answer, unless `SANDBOX_ALLOW_IN_PROCESS=1` is set.

## Contribute a block or a kit

Open a pull request to `main`.

1. **A block** is `block_registry/<id>/` with `block.json`, `block.py` (a `run(**kwargs)` function) and a `Dockerfile`. The card must have `id` (the folder's name), `name`, `version`, `publisher_id`, `permissions` and `trust_tier`.
2. **The card must be signed.** Signing uses the publisher's private key, which is not in this repository. The owner starts `re-sign.yml`; it pushes the signed cards to a `bot/re-sign-<run>` branch to merge into yours. Any later change to a signed file needs a new signature.
3. **No stubs.** A failure is an error status or a raised error, never a silent "ok". What cannot be built yet is left out, and the pull request says so.
4. **Describe what it does,** not what it should do.
5. **Refuse bad input.** Missing, wrong type, out of range and empty input must each be refused in words.
6. **A test must prove the refusal,** not only the good case.
7. **A kit** is `block_store/kits/<kit>/manifest.json` plus `bundle/`. A bundled file that mirrors one in this repository must equal it (`tests/test_kit_bundle_freshness.py`).
8. **A field's knowledge** goes into a teaching pack as methods and formulas, not into code that looks for words. Start from `block_store/packs/teaching_pattern/`.
9. **Do not edit a certified file in passing.** Every file named in a certificate, the pack READMEs included, ends the certificate when it changes.

## Documents

- [docs/STORE_INVENTORY.md](docs/STORE_INVENTORY.md): what is on the shelf, and known defects
- [docs/BLOCK_CERTIFICATION.md](docs/BLOCK_CERTIFICATION.md): the older three-bar check run by `scripts/certify_block.py`
- [API.md](API.md): the HTTP API. Some examples are old: they name a `construction` and an `ai_core` block that the service no longer loads, and a suspended address. `/docs` on a running service is current.
- [docs/RUNBOOK.md](docs/RUNBOOK.md) and [RENDER_DEPLOY.md](RENDER_DEPLOY.md): how the service was operated. They describe automatic deployment, which no longer happens. `render.yaml` describes a suspended service.
- [REPO_STATUS.md](REPO_STATUS.md): a status note of 19 September 2026. Its counts are old.
- [PARKED_BLOCKERS.md](PARKED_BLOCKERS.md), [docs/decisions/](docs/decisions/): parked work and past decisions

## License

MIT, see [LICENSE](LICENSE).
