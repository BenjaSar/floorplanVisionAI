# floorplan-service

An HTTP service that runs the **pinned floor plan annotation release**: it accepts floor plan
PDFs or images, runs the fine-tuned Qwen3-VL pipeline over them as a background job, draws the
result, and reports whether the run was a valid release.

This repository is the serving layer only. The pipeline lives in the
[`preprocessing/`](preprocessing/) git submodule and is **never imported** here. Every
run goes through `preprocessing/deploy/release.py`, so the release's own preflight
(code fingerprint, adapter content digest, recall band) and postflight (what the run
recorded about itself) remain the single definition of a valid run.

| Path | Role |
|---|---|
| `preprocessing/` | The pipeline — submodule, read-only from here. Its own docs: `preprocessing/README.md`, `preprocessing/deploy/README.md` |
| `src/floorplan_service/` | The service: `settings`, `releases` (adapter over `release.py`), `visualize` (adapter over `visualize_bbox.py`), `uploads`, `results`, `jobs/`, `api/` |
| `ui/` | A Streamlit page. A **separate process and a separate install** — it talks to this service over HTTP and imports nothing from it |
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
| `POST` | `/uploads` | Multipart `files`. Stores them under a server-generated directory in the input root and returns its name for `POST /jobs`. `201`; `400` if a file is not a PDF/PNG/JPG/TIFF, is nameless or repeats another's name; `422` if no file is sent |
| `GET` | `/jobs/{id}` | `status` (`queued` → `running` → `succeeded` \| `failed`), `exit_code`, `verdict`, `error`, `visualization`. `404` if unknown |
| `POST` | `/jobs/{id}/visualize` | Draws the job's run again and answers with the job. Synchronous — the run is on disk and drawing it is CPU work. `404` if unknown; `409` if the job produced no valid release |
| `GET` | `/jobs/{id}/pages` | Every annotated page of the run: `stem`, `image_file`, `room_count`, and the URLs of its overview, crops and room list. Empty while the job is unfinished or if every page was skipped |
| `GET` | `/jobs/{id}/pages/{stem}/rooms` | The page's rooms, with `box_convention` stated on the wire |
| `GET` | `/jobs/{id}/pages/{stem}/overview.png` | The full-page overlay |
| `GET` | `/jobs/{id}/pages/{stem}/regions/{name}` | One room crop. `404` if the crop does not belong to that page |

A job's directory under the runs root holds `release.log` (console output), `verdict.json`
(release.py's verdict), `visualize.log` and `run/` (the pipeline's output, laid out as in the
pipeline README, plus `visualizations/`).
A job that fails preflight carries the verdict naming which check failed and never creates `run/`.
A job whose pipeline died has no verdict; `error` holds the tail of `release.log`.

Runs are serialized: one pipeline run fills the GPU, and the pipeline's own run lock enforces
the same across processes.

### Both subprocesses are bounded

One worker runs jobs, so a subprocess that never ends stops every job behind it for as long as
the service stays up. Each is given a ceiling — not an expectation:

| Subprocess | Ceiling | Measured reality | On expiry |
|---|---|---|---|
| `release.py` | 12 h | 3 h 27 m for 48 pages; the pipeline's RAM caps a run near 100 pages | job `failed`, `error` names the budget |
| `visualize_bbox.py` | 30 min | CPU drawing over files already written | `visualization.error` names the budget; **the job stays `succeeded`** |

The whole process group is killed, not the direct child. `release.py` spawns `main.py`, and
`main.py` is what holds the card: kill only the parent and the service believes the GPU is free
while the pipeline is still on it, so the queue moves on and two runs share one T4
(`src/floorplan_service/process.py`).

### Drawing is part of a job, not something to remember

`preprocessing/scripts/visualize_bbox.py` was always able to draw a run and nothing ever called
it, so runs finished with annotations no one could look at. A job now draws its own run, and
`GET /jobs/{id}` reports how that went in `visualization`:

| `visualization` | Means |
|---|---|
| `null` | The run was not a valid release, so there was nothing to draw |
| `{"ok": true, …}` | PNGs are under `run/visualizations/` |
| `{"skipped": "images/ is empty", …}` | A run whose pages were all skipped. Not a failure |
| `{"ok": false, "error": …}` | The script ran and failed. **The job stays `succeeded`**: the detections are the product, the pictures are a view of them |

A drawing that failed does not cost the run. `POST /jobs/{id}/visualize` draws it
again from the files already on disk — no GPU, no pipeline — and the UI offers the same
thing as a button beside the banner.

The script imports the pipeline package, which this image does not install, so the service puts
`preprocessing/src` on the subprocess's `PYTHONPATH` (`src/floorplan_service/visualize.py`) and
the Dockerfile sets the same for a shell inside the container. Without it the script dies at
import, before parsing an argument.

**The boxes are label-sized.** They bound each room's text, not its walls (`box_convention:
"label"`). `GET .../rooms` says so in its response; anything that renders them must say so too.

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
| `unit/test_jobs.py` | Job lifecycle, serialization of runs, a run that cannot start ends `failed` with a reason, a valid release is drawn without anyone asking — while an invalid one is not — a timed-out run fails the job while a timed-out drawing does not, and a redraw reuses the run instead of making a new one |
| `unit/test_process.py` | Real subprocesses: the exit code and console come back, a child that overruns is killed and raises, and **a grandchild dies with its parent** — the case that keeps a second run off an occupied card |
| `unit/test_visualize.py` | Real subprocess against a stub script: the run directory is passed, `PYTHONPATH` leads with the pipeline's `src` and does not discard an existing one, an empty run is skipped rather than run and failed |
| `unit/test_uploads.py` | A traversing or absolute filename keeps only its basename, an unreadable type is refused before GPU time is spent, and one bad file in a batch writes nothing |
| `unit/test_results.py` | Room counts come from the list the visualizer draws, not the legacy one; a corrupt page does not take down the listing; artifact paths cannot leave the run |
| `integration/test_api.py` | Routes, status codes, a caller cannot choose where a run is written, an upload cannot write outside the input root, and every URL a page advertises resolves |

The suite installs only this service's dependencies (verified in a fresh virtualenv with no
torch, unsloth, ultralytics, transformers or paddle). It never starts the real pipeline.

## UI

```bash
pip install -r ui/requirements.txt                       # separate install, not the service's
FLOORPLAN_SERVICE_URL=http://127.0.0.1:8000 streamlit run ui/app.py
```

Upload PDFs or images, watch the job, read the rooms. The page polls and a reload resumes the
same job — a page costs about three minutes of GPU time, measured, so there is no request that
returns a result.

It is a separate process on purpose. The service shares its image and its GPU with the
pipeline's stack; a browser form does not belong in there. It imports nothing from this
service, so it can also be run from another machine that can reach the port.

The first thing it shows is `GET /release`. A stale release pin or a detector that cannot load
fails every job at preflight, and that is worth knowing before an upload rather than after a
three-hour wait.

**Verified:** the page serves and renders against a running service.
**Not verified:** no job has been driven through it end to end — that needs a valid release pin
and a free GPU (see the spike in `../plan/inference-pipeline-and-ui-design-2026-11-13.md`).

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

<!--
## Known limits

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