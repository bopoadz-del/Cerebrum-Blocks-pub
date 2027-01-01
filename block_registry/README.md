# Cerebrum Block Registry

One folder for each block of the Store: its signed card, its adapter, its Dockerfile and its certificate.

Most adapters load the block's code from `app/blocks/`, so a folder copied out alone does not run. Some blocks carry
their code in their own folder instead, for example `kernel_harness` and `construction_v2`.

## Structure

```
block_registry/
├── Dockerfile.base              # Shared base image for all blocks
├── run.py                       # Universal stdin/stdout wrapper
├── chat/
│   ├── block.json               # The signed card (inputs, outputs, permissions, UI schema)
│   ├── block.py                 # Thin adapter wrapping app.blocks.chat
│   ├── Dockerfile               # Per-block Docker image
│   └── certificate.json         # What testing and grading found, and the limits
├── pdf/
│   ├── block.json
│   ├── block.py
│   ├── Dockerfile
│   └── certificate.json
└── ... (more blocks)
```

## Signed and certified files

Do not edit a file here without its signature and certificate being renewed.

- `signature` and `digests` in `block.json` cover the card, the adapter, the Dockerfile, the certificate and any
  code files in the folder. `python scripts/shelf_check.py cards` checks them all. The key is not in the repository: the owner starts the
  `re-sign` workflow after a change.
- `certificate.json` ends when any file it lists changes. `python scripts/certificates.py check` says which ended.

This README is covered by neither.

## block.json Schema

Each block manifest follows this structure. Inline blocks (`app/blocks/*.py`) use the same contract via `UniversalBlock.ui_schema`:

```json
{
  "id": "chat",
  "name": "Chat",
  "version": "2.0.0",
  "author": "Cerebrum Team",
  "description": "AI chat completions",
  "layer": 2,
  "requires": [],
  "tags": ["ai", "core", "llm", "chat"],
  "permissions": {"network": true, "filesystem": true, "imports": [], "blocks": []},
  "trust_tier": "platform",
  "publisher_id": "...",
  "digests": {"block.json": "...", "block.py": "...", "Dockerfile": "...", "certificate.json": "..."},
  "signature": "...",
  "inputs": [
    {"name": "input", "type": "string", "required": false, "description": "..."}
  ],
  "outputs": [
    {"name": "text", "type": "markdown", "description": "Response"}
  ],
  "execution": {
    "type": "docker",
    "image": "ghcr.io/cerebrum-blocks/chat:latest"
  },
  "ui_schema": [
    {"name": "input", "widget": "text", "label": "Ask anything..."},
    {"name": "action", "widget": "select", "label": "Action", "options": ["get", "set"]}
  ]
}
```

The image name is only a name: no workflow in this repository builds or pushes these images.

Python blocks should also define:

```python
ui_schema = {
    "input": {"type": "json", "placeholder": "...", "multiline": True},
    "output": {"type": "json", "fields": [{"name": "result", "type": "json", "label": "Result"}]},
    "params": [
        {"name": "action", "type": "select", "label": "Action", "options": [...], "default": "get"},
        {"name": "max_tokens", "type": "number", "label": "Max tokens", "default": 2048},
    ],
    "quick_actions": [],
}
```

Use `app/core/ui_schema_builder.py` helpers (`action_ui_schema`, `file_ui_schema`, etc.) to stay consistent.

## Running a Block Standalone

`run.py` is the entry point inside a block's image, where it stands beside `block.py`. Started from this folder it
does not find the block. Outside Docker, call the adapter.

### Via the adapter (needs `requirements.txt` installed)

```bash
cd /path/to/cerebrum-blocks
python -c "
import json
from block_registry.chat.block import run
result = run(input='Hello!')
print(json.dumps(result, indent=2))
"
```

### Docker

```bash
# Build the base image first
docker build -f block_registry/Dockerfile.base -t cerebrum-block-base:latest .

# Build a specific block
docker build -t ghcr.io/cerebrum-blocks/chat:latest block_registry/chat/

# Run it
echo '{"input": "Hello!"}' | docker run -i ghcr.io/cerebrum-blocks/chat:latest
```

## Adding a New Block

1. Create a folder: `block_registry/my_block/`
2. Add `block.json` with `id` (the folder's name), `name`, `version`, `publisher_id`, `permissions` and `trust_tier`
3. Add `block.py` with a `run(**kwargs)` function
4. Add `Dockerfile` (copy from an existing block)
5. Test: `python scripts/test_block_registry.py my_block`, and add a test file under `tests/blocks/`
6. Have it signed, then run `python scripts/shelf_check.py cards`

## Auto-Generation

To write a first `block.json`, `block.py` and `Dockerfile` for a block that has a class in `app/blocks/`:

```bash
python scripts/generate_block_registry.py my_block
```

Files that exist are left alone. `--force` overwrites them, which breaks their signature and certificate; do not use it
on a block that is already on the shelf.

## Batch Build

To build all Docker images:

```bash
./scripts/build_all_images.sh
```

To push to a registry:

```bash
./scripts/build_all_images.sh ghcr.io/your-org
```

## Backward Compatibility

`/v1/execute` runs a block in the API process when its class is loaded there. A block that stands only in this registry
is run through its adapter in a child process.
