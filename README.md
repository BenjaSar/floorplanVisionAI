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
| `src/floorplan_service/` | The service: `settings`, `releases` (adapter over `release.py`), `visualize` (adapter over `visualize_bbox.py`), `uploads`, `results`, `progress`, `exports`, `run_layout` (the run directory's file names, each citing its pipeline writer), `jobs/`, `api/` |
| `ui/` | A Streamlit page. A **separate process and a separate install** — it talks to this service over HTTP and imports nothing from it. `run_view.py` holds the page's arithmetic, without Streamlit, so it is unit-tested |
| `demo/` | Records the UI processing real files in a headless browser and cuts the recording to a length. A **third separate install**; touches only the browser |
| `tests/` | `unit/`, `integration/` and `demo/`; no GPU, no pipeline stack, no browser |
| `deploy/` | `Dockerfile`, `compose.yaml`, `pipeline-extras.txt`; `run_local.sh` starts service + UI on a host without Docker |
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

`deploy/compose.yaml` takes four more host paths — the adapter, input and runs
roots, the Hugging Face cache, the YOLO checkpoints and `HOST_GT_SEGMENTATION`.
The last two are mounted **inside the image at fixed paths** because the pipeline
finds them by layout; see "Data and weights layout" below.

## Run

```bash
set -a; source .env; set +a
uvicorn --factory floorplan_service.api.app:build_app
```

**On a host without Docker** (service in the pipeline's venv, UI in its own),
[`deploy/run_local.sh`](deploy/run_local.sh) does setup and start in one command:

```bash
deploy/run_local.sh --input <inputs dir> --output <runs dir> [--service-port 8000] [--ui-port 8501]
```

It creates both directories if missing, installs `python-multipart` (pin read from
`pyproject.toml`) beside the pipeline venv and the UI's venv if missing, refuses a busy port,
starts the service on 127.0.0.1, waits for `/health`, stops with exit 1 unless `/release` is 200,
then runs the UI in the foreground. Ctrl+C stops both (a job already running is not stopped).
Service log: `<runs dir>/service.log`. Other locations default to the workspace above this
checkout and are overridden by `FLOORPLAN_WORKSPACE`, `FLOORPLAN_PYTHON`,
`FLOORPLAN_PIPELINE_ROOT`, `FLOORPLAN_ADAPTER_ROOT`, `FLOORPLAN_SVC_DEPS`, `FLOORPLAN_UI_VENV`
(see the script header). Exit codes: 0 stopped normally, 1 startup failed, 2 bad usage.

| Method | Path | Behaviour |
|---|---|---|
| `GET` | `/health` | Liveness only. Cheap |
| `GET` | `/release` | Runs `release.py --check` (fingerprint, adapter digest, band). `200` + verdict if intact, `503` + the failing check if not. Digests ~100 MB of weights, so it is a deep check, not a probe |
| `POST` | `/jobs` | Body `{"input": "<name under the input root>"}`. `202` + job; `400` if the name leaves the root; `404` if it is not a directory; `422` if empty |
| `POST` | `/uploads` | Multipart `files`. Stores them under a server-generated directory in the input root and returns its name for `POST /jobs`. `201`; `400` if a file is not a PDF/PNG/JPG/TIFF, is nameless or repeats another's name; `422` if no file is sent |
| `GET` | `/jobs/{id}` | `status` (`queued` → `running` → `succeeded` \| `failed`), `exit_code`, `verdict`, `error`, `visualization`, `started_at`, `finished_at`, `elapsed_seconds` (measured by the service's clock, `null` until the job starts). `404` if unknown |
| `GET` | `/jobs/{id}/progress` | How far the run has got, read from the files it is writing: the `STEP n:` headers printed so far, every page and where it is, per-page `vlm_annotation` / `sft_filter` rows from `run_metrics.jsonl`, the order STEP 3 finished pages in, and drops per filter once the run has written them. Empty for a job that has written nothing. `404` if unknown |
| `GET` | `/jobs/{id}/pages/{stem}/raw_overlay.png` | STEP 3's raw VLM boxes on one page (`debug_overlays/`), available while the run is still going. Served only once the PNG is whole (it ends in its IEND chunk): STEP 3 writes it in place, and streaming a file still being written broke the response in a live run. `404` if not drawn yet or still being written; `400` if the stem leaves the run |
| `GET` | `/jobs/{id}/skipped` | Every page that left no processed annotation, with each reason the run recorded: the classifier's `skip_reason` (from the run manifest, written at the end of the run), STEP 4's `page_reason`, drops per filter and `error` (from `dropped_page_attribution/`) |
| `GET` | `/jobs/{id}/skipped/{name}` | A set-aside page's image. `404` if absent; `400` if the name leaves `skipped_pages/` |
| `GET` | `/jobs/{id}/export.zip` | `processed_annotations/` and `coco/` as written, in one zip built once per job. `409` while the job is unfinished or if it produced no valid release; `404` if the run wrote neither directory |
| `POST` | `/jobs/{id}/visualize` | Draws the job's run again and answers with the job. Synchronous — the run is on disk and drawing it is CPU work. `404` if unknown; `409` if the job produced no valid release |
| `GET` | `/jobs/{id}/pages` | Every annotated page of the run: `stem`, `image_file`, `room_count`, and the URLs of its overview, crops and room list. Empty while the job is unfinished or if every page was skipped |
| `GET` | `/jobs/{id}/pages/{stem}/rooms` | The page's rooms, with `box_convention` stated on the wire |
| `GET` | `/jobs/{id}/pages/{stem}/overview.png` | The full-page overlay |
| `GET` | `/jobs/{id}/pages/{stem}/regions/{name}` | One room crop. `404` if the crop does not belong to that page |
| `GET` | `/jobs/{id}/pages/{stem}/combined` | The page after the room-combine step: each named room with its `label_bbox` and, when one was attached, its `extent_bbox` / `extent_score`; `unnamed_rooms` (room boxes no single label claimed); `counts`; `extent_source`. `404` when the run has no combined result for the page — the job's `verdict.room_combine` says why |
| `GET` | `/jobs/{id}/pages/{stem}/combined.png` | The combined picture: blue = named room's extent, grey = named room with label box only, orange = unnamed room |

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

### Room combine: room-sized boxes, on by default

`release.py` runs its room-combine step after every accepted run (preprocessing/deploy/README.md,
"Room combine"): xmarva room boxes become the extents of the run's named rooms, written to
`run/room_combine/`. The service passes no flag for it. Its outcome is `verdict.room_combine`
(`status` `ok` | `failed` | `skipped`, with a `reason`); it never changes the job's status, so a
failed combine leaves a succeeded job whose label results stand. `GET /jobs/{id}/pages` adds
`combined_room_count`, `combined_url` and `combined_overview_url` to each page, `null` when the
page was not combined; every existing field is unchanged. The step adds about 44 s of CPU per
page after the GPU run (measured: 42 m 41 s for 58 pages).

## Data and weights layout — read before a real run

The pipeline resolves both its weights and one data file from its **project root**, which is
`parents[4]` of `preprocessing/src/preprocessing_annotations/config/config.py` — this
repository's root, and `/app` in the image. There is no environment override for any of them.

**The one that stops a run dead:** STEP 7's COCO export loads
`<root>/gt_segmentation/split_group_map.json` (`orchestration/pipeline.py:1458` →
`export/group_split.py:GroupMap.load`), and that call **raises** when the file is absent.
Measured 2026-11-19 from a checkout without it: the run annotated all four pages, exited 1 at
the export and wrote no `coco/` at all — hours of GPU time and no dataset. Mount it:
`HOST_GT_SEGMENTATION` → `/app/gt_segmentation` (`deploy/compose.yaml`). Only
`split_group_map.json` is read by a run; the GT images and `result.json` in that directory
belong to the offline eval harnesses. On a development checkout of this repository, link it in
beside `yolo_checkpoints`:

```bash
ln -s /path/to/gt_segmentation gt_segmentation
```

A pipeline commit later than the pinned one reports it before the GPU is spent, as the
`export_inputs` check of `release.py --check` (and therefore in `GET /release`).

Three further things make a run finish **successfully with missing door/window detections**.
None of them raises: both detectors catch the load failure, log it, and carry on.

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
| `unit/test_progress.py` | Step headers are the lines `_print_step` prints and nothing mentioned mid-line; every page counts once wherever it is; a classifier skip is not work to do; the last row per page and stage wins; a half-written last row is skipped until whole; a raw-overlay stem cannot leave its directory; an overlay is served only once it is a whole PNG |
| `unit/test_skipped_pages.py` | A classifier skip carries the manifest's reason, a zero-room page its drops per filter, a failed page its error without an image; nothing is guessed before the manifest exists; the newest manifest wins |
| `unit/test_exports.py` | The zip holds the annotation and COCO files byte for byte, is built once, never contains a symlink, and leaves no partial file behind |
| `unit/test_run_view.py` | The UI's arithmetic: bars never divide by zero or overfill, elapsed time reads as a clock, release checks show name and outcome but **never a host path**, the newest drawn overlay is chosen, each skip states the recorded reason |
| `integration/test_api.py` | Routes, status codes, a caller cannot choose where a run is written, an upload cannot write outside the input root, every URL a page, a progress report or a skipped list advertises resolves, elapsed time comes from the service's clock, a running or invalid job cannot be downloaded, and progress/skipped paths cannot leave the run |
| `demo/test_timeline.py` | A cut never exceeds its limit, the wait is sped up by the smallest whole factor that fits, real-time parts that fill the limit are refused, marks out of order are refused |
| `demo/test_compose.py` | ffmpeg's two-level filter escaping, trims at the marks, the "×N" label only on a sped-up wait, H.264 at 1920×1080, and a missing font, a missing recording or one that cannot fit stops before ffmpeg starts |
| `demo/test_watchdog.py` | The recorder's stall rule: a value unchanged (or unreadable) for the limit is a stall, any change restarts the clock |
| `integration/test_real_release_check.py` | The only test that runs the **real** pinned `release.py` through this service's own `ReleaseCli` (`--check`, no GPU): a verdict is written, it names its stage and its per-check verdicts, and `ReleaseResult.ok` agrees with it. Skips unless `FLOORPLAN_ADAPTER_ROOT` names a directory **and** the running interpreter can import the pipeline stack, so CI and a service-only virtualenv are unaffected |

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

The first thing it shows is `GET /release`, in the sidebar: the release name and each check
by name and outcome — never a check's detail, which carries host paths. A stale release pin or
a detector that cannot load fails every job at preflight, and that is worth knowing before an
upload rather than after a three-hour wait. Settings are shown, not edited: postflight compares
the run against every setting the release pins, so an edited threshold would produce a run the
release refuses.

While a job runs the page shows elapsed time, the step the run is in, VLM-annotation and
SFT-filter page counts, and the newest page's raw VLM boxes — all from `GET /jobs/{id}/progress`.
After it: drops per filter, a download of the annotations, the pages, and every page set aside
with its recorded reason.

Three choices keep the page light beside a run, each from a measurement on a live run:

- **The release is checked once per browser session**, not on every refresh. `GET /release` runs
  `release.py --check` (754 MB peak, 18 s); asked on every 10-second refresh, one was running
  beside the pipeline for the whole run. A reload asks again.
- **The job is kept in the URL** (`?job=<id>`), so a reload resumes the job it was showing.
  Session state alone is lost on reload.
- **Pages, crops and set-aside pages open lazily**: each expander fetches its images only while
  open. Fetching them eagerly drew all 151 crops and every overview of a 7-page run on each
  render — about 250 s; lazily, the results render in about 10 s.

**Verified (2026-12-09):** against the service running the live pipeline checkout, `GET /release`
returns `200` with all five checks passing. A real 7-page GPU job ran through the service
(succeeded in 37 min): step headers arrived as printed, page counts rose, each page's raw overlay
was served. The finished job's results were reopened from its URL in a fresh browser.
`demo.record` / `demo.compose` were driven end to end against the real `create_app` serving a
copy of a finished real run (no GPU), including a UI server frozen for 50 s mid-run: the
recorder reloaded once and resumed the job.

## Demo recording

A recording of the UI running real files: uploaded through the page, processed by the
service's real run, and toured afterwards. Nothing is staged or composited from stills.

```bash
pip install -r demo/requirements.txt                     # separate install
python -m playwright install chromium-headless-shell

# 1. Record. Needs the service and the UI running, and a free GPU.
python -m demo.record --ui-url <UI URL> --input <plan.pdf> [--input <second.pdf>] \
    --out-dir <dir> --name <name> --run-timeout <seconds>

# 2. Cut. Re-runnable without the GPU.
python -m demo.compose --marks <dir>/<name>.marks.json --font <a .ttf file> \
    --out <dir>/<name>.mp4 [--max-seconds 180]
```

`record` writes the browser's own recording (`<name>.webm`, at the 1920×1080 viewport) and the
three moments it marked: when the wait for the run began, when the run ended, and when the
tour of the results ended. It exits `1` if the run failed — the recording is still written.
`--run-timeout` has no default: size it to the input (STEP 3 measured 49–478 s a page).

While it waits, `record` reloads the page if its elapsed time has not changed for
`--stall-seconds` (default 120): on a live run the page stopped refreshing 5:34 in, while the
model load took host memory to 220 MB free, and showed that frame for the rest of the run. The
reload resumes the job from its URL; `reloads` in the marks file says how many there were.

`compose` plays everything outside the wait in real time and speeds the wait up by the
smallest whole factor that fits `--max-seconds`, labelled "×N" on screen for as long as it
plays. It refuses a recording whose real-time parts alone exceed the limit; shorten
`--hold-seconds` or `--lead-seconds` on `record` instead. Output is H.264, 1920×1080, 30 fps.

Neither step calls the service: `record` drives a browser, `compose` reads `record`'s files.

The headless Chromium Playwright downloads needs the host's shared libraries; `ldd` on its
binary lists any that are missing (on the 2026-12-09 host: `libasound.so.2`). Emoji are not
used in the UI because a headless host may have no emoji font; its icons are Streamlit's own.

## Container

```bash
docker compose -f deploy/compose.yaml --env-file .env up --build
```

**Verified:** `docker compose config` resolves every variable and a missing required one fails
with its name; the Dockerfile lints clean (`docker buildx build --check`).
**Not verified:** the image has never been built, and no job has run in it. Installing the
pinned requirements into your `BASE_IMAGE` (CUDA + Python 3.12), and a GPU run inside the
container, are untested. The same holds for the room-combine detector's environment the
Dockerfile builds under `/app/third_party` (`deploy/xmarva-requirements.txt`, CPython 3.11.18
via uv 0.13.12) and for its `HOST_XMARVA_REPO` mount; `release.py`'s preflight
(`GET /release`) is what proves both inside a built container. The YOLO mount at `/app/yolo_checkpoints` is fixed by the layout rule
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