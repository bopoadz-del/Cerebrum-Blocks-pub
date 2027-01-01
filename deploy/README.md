# Deployment files

Checked on 1 January 2027 at commit `a24522f`.

This folder holds one file: `cloud/Dockerfile`, a multi-stage image of the API.
The main image is the `Dockerfile` in the repository root. That is the one
`docker compose`, `docker-publish.yml` and `deploy-aws.yml` build.

The two differ. The root image installs Tesseract, Poppler and a health check and
runs as an unprivileged user. The one here has none of these, so the OCR blocks
do not work in it.

There is no Jetson image, Celery worker image or dashboard here.

## Build and run

From the repository root:

```bash
# the main image, with the sandbox runner beside it; needs a .env file
docker compose up -d

# the main image alone
docker build -t cerebrum-blocks .
docker run -p 8000:8000 -e CEREBRUM_MASTER_KEY="$CEREBRUM_MASTER_KEY" cerebrum-blocks

# the image in this folder
docker build -f deploy/cloud/Dockerfile -t cerebrum:cloud .
docker run -p 8000:8000 -e CEREBRUM_MASTER_KEY="$CEREBRUM_MASTER_KEY" cerebrum:cloud
```

Mount a volume at `/app/data` and set `DATA_DIR=/app/data` to keep keys, uploads
and backups between runs.

## Nothing here deploys by itself

- `.github/workflows/deploy-aws.yml` builds the root image and rolls an AWS ECS
  service. It is started by hand, and every run in this repository has failed;
  the last one, on 20 November 2026, failed at the AWS sign-in step.
- `render.yaml` in the root describes a Render service that the file itself calls suspended. It is set to
  `autoDeploy: true`, so that service would deploy on every push to `main` if it were started again.
- `docs/RUNBOOK.md` describes how the service was operated and still says it
  deploys on every push. It no longer does.

## Settings

The names are in `.env.example`; the main ones are explained in the root README.

## Health checks

- `GET /health`: the process is up. Always 200.
- `GET /ready`: the data folder is writable and blocks are loaded. 503 when not.
  Point a load balancer or monitor at this one.
