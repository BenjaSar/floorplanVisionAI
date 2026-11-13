# floorplan-service

An HTTP service that runs the **pinned floor plan annotation release**: it accepts a
directory of floor plan PDFs, runs the fine-tuned Qwen3-VL pipeline over them as a
background job, and reports whether the run was a valid release.

This repository is the serving layer only. The pipeline lives in the
[`preprocessing/`](preprocessing/) git submodule and is **never imported** here. Every
run goes through `preprocessing/deploy/release.py`, so the release's own preflight
(code fingerprint, adapter content digest, recall band) and postflight (what the run
recorded about itself) remain the single definition of a valid run.

| Path | Role |
|---|---|
| `preprocessing/` | The pipeline — submodule, read-only from here. Its own docs: `preprocessing/README.md`, `preprocessing/deploy/README.md` |
| `src/floorplan_service/` | The service: `settings`, `releases` (adapter over `release.py`), `jobs/`, `api/` |
| `tests/` | `unit/` and `integration/`; no GPU, no pipeline stack |
| `deploy/` | `Dockerfile`, `compose.yaml`, `pipeline-extras.txt` |
| `.github/workflows/ci.yml` | Submodule-aware CI |

## Setup

```bash
git clone --recurse-submodules <url>     # or, in an existing clone: git submodule update --init
python3.12 -m venv .venv && source .venv/bin/activate

pip install -r preprocessing/requirements.txt   # the pipeline's pinned stack
pip install -r deploy/pipeline-extras.txt       # ultralytics — see "Weights layout"
pip install -e ".[dev]"                         # this service
```

The service launches the pipeline with the interpreter it runs under, so that
environment must be able to run the pipeline.

## Configure

Copy [`.env.example`](.env.example) to `.env`. Nothing has a default: a missing
variable stops startup and names every variable that is missing.

| Variable | Meaning |
|---|---|
| `FLOORPLAN_ADAPTER_ROOT` | Directory **containing** the adapter directory named in `release.json` |
| `FLOORPLAN_INPUT_ROOT` | `POST /jobs` takes a name under this root; it cannot point outside it |
| `FLOORPLAN_RUNS_ROOT` | One subdirectory per job is created here |
| `FLOORPLAN_PIPELINE_ROOT` | Optional. Defaults to the `preprocessing/` submodule |
| `UVICORN_HOST`, `UVICORN_PORT` | Bind address; uvicorn reads these itself |

## Run

```bash
set -a; source .env; set +a
uvicorn --factory floorplan_service.api.app:build_app
```

| Method | Path | Behaviour |
|---|---|---|
| `GET` | `/health` | Liveness only. Cheap |
| `GET` | `/release` | Runs `release.py --check` (fingerprint, adapter digest, band). `200` + verdict if intact, `503` + the failing check if not. Digests ~100 MB of weights, so it is a deep check, not a probe |
| `POST` | `/jobs` | Body `{"input": "<name under the input root>"}`. `202` + job; `400` if the name leaves the root; `404` if it is not a directory; `422` if empty |
| `GET` | `/jobs/{id}` | `status` (`queued` → `running` → `succeeded` \| `failed`), `exit_code`, `verdict`, `error`. `404` if unknown |

A job's directory under the runs root holds `release.log` (console output), `verdict.json`
(release.py's verdict) and `run/` (the pipeline's output, laid out as in the pipeline README).
A job that fails preflight carries the verdict naming which check failed and never creates `run/`.
A job whose pipeline died has no verdict; `error` holds the tail of `release.log`.

Runs are serialized: one pipeline run fills the GPU, and the pipeline's own run lock enforces
the same across processes.

## Weights layout — read before a real run

Three things make a run finish **successfully with missing door/window detections**. None of
them raises: both detectors catch the load failure, log it, and carry on.

The pipeline's `release.py` can catch all three: a later pipeline commit fails preflight when a
detector the release enables cannot load (`GET /release` then returns `503`, and a job fails
before any GPU work, both naming the path or error), and fails postflight on a
`model load failed` in the run's log. **The commit pinned here (`8434d9d`) predates those
checks**, so with this pin nothing reports it and the `grep` below is the only check. Bump the
pin to get them.

1. **YOLO weights are found by directory layout, not by setting.** The pipeline takes
   `parents[4]` of `preprocessing/src/preprocessing_annotations/config/config.py` as its
   project root — this repository's root — and looks for its checkpoint at
   `<root>/yolo_checkpoints/runs/kaggle_door_window-7/weights/best.pt`. There is no
   environment override. If the file is absent, `YoloObjectDetector` logs
   `model load failed` (`detection/yolo_detector.py:80`, `:139`).
   On a development machine, link the real directory in; the path is gitignored:

   ```bash
   ln -s /path/to/yolo_checkpoints yolo_checkpoints
   ```

2. **`ultralytics` is missing from the pinned `preprocessing/requirements.txt`**, yet the YOLO
   and SAM3 code both import it. [`deploy/pipeline-extras.txt`](deploy/pipeline-extras.txt) pins
   the version from the environment the release was measured in, until the pin moves past a
   pipeline commit that lists it.

3. **SAM3's checkpoint (`facebook/sam3`) must already be in the Hugging Face cache** (`HF_HOME`;
   resolved with `local_files_only=True`). When it is not, `resolve_sam3_checkpoint` raises, and
   the detector's own handler swallows it and logs `SAM3 exemplar detector: model load failed`
   (`detection/sam3_exemplar_detector.py:257-258`). The run then has YOLO detections only.

The recall band cannot catch any of these: object detections are tag-only and never accept or
reject a room, so label recall is unaffected. All three log the same phrase, so one check
covers them. With the pinned commit, after every run:

```bash
grep -c "model load failed" <runs root>/<job id>/run/pipeline_*.log   # must be 0
```

## Tests

```bash
pytest
```

| Test | Pins |
|---|---|
| `unit/test_submodule_pin.py` | The checkout is at the commit the repository records, and the pinned `release.py` still accepts every flag this service passes. Fails rather than skips on a broken checkout. The pointer once named a commit that no longer existed, unnoticed for ~2 months |
| `unit/test_no_pipeline_imports.py` | The service never imports pipeline code, so it cannot change pipeline behaviour without moving `code_fingerprint` |
| `unit/test_settings.py` | Missing variables are named; `..`, absolute names and escaping symlinks are refused |
| `unit/test_releases.py` | Real subprocess against a stub `release.py`: verdict read from `--out`, stdout noise tolerated, dead-pipeline log tail bounded, no bytecode written into the submodule |
| `unit/test_jobs.py` | Job lifecycle, serialization of runs, a run that cannot start ends `failed` with a reason |
| `integration/test_api.py` | Routes, status codes, a caller cannot choose where a run is written |

The suite installs only this service's dependencies (verified in a fresh virtualenv with no
torch, unsloth, ultralytics, transformers or paddle). It never starts the real pipeline.

## Container

```bash
docker compose -f deploy/compose.yaml --env-file .env up --build
```

**Verified:** `docker compose config` resolves every variable and a missing required one fails
with its name; the Dockerfile lints clean (`docker buildx build --check`).
**Not verified:** the image has never been built, and no job has run in it. Installing the
pinned requirements into your `BASE_IMAGE` (CUDA + Python 3.12), and a GPU run inside the
container, are untested. The YOLO mount at `/app/yolo_checkpoints` is fixed by the layout rule
above, not by preference.

## Moving the pipeline pin

```bash
git submodule update --remote preprocessing
# re-pin per preprocessing/deploy/README.md ("Re-pinning after a legitimate code change")
git add preprocessing && git commit
pytest
```

`pytest` fails if the checkout and the committed pointer disagree, or if the pinned
`release.py` drops a flag this service uses. `GET /release` shows whether the new code still
matches the release's fingerprint.

%## Known limits
<!--
- **No authentication.** Anything that can reach the port can start multi-hour GPU runs and read
  verdicts. Run it behind a trusted network or gateway.
- **Job records are in memory.** A restart forgets them; the files under each job directory
  remain. There is no endpoint to list jobs.
- **Stopping the service does not stop a run in flight.** Shutdown drops queued jobs only; the
  pipeline's run lock still prevents a second run.
- **The queue is unbounded.**
- **CI fetches the submodule with the workflow's default token.** If the pipeline repository is
  private, `actions/checkout` needs a token that can read it.
- **`pytest` prints a deprecation warning** from Starlette about `httpx` in `TestClient`. It is a
  warning only.
- The pinned `preprocessing/deploy/README.md` (`8434d9d`) still describes the submodule pointer as
  broken. It was re-pointed to current `main`; that file lives in the pipeline repository and is
  corrected in later commits there.
-->