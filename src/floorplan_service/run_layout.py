"""The names inside a run directory, written by the pipeline.

One place for them. The pipeline owns this layout
(`preprocessing/src/preprocessing_annotations/orchestration/pipeline.py`,
`run()`), `scripts/visualize_bbox.py` extends it with `visualizations/`, and
this service only reads it -- so a name that drifts there has to be changed
here once, not hunted for across every reader.
"""

# Page images. STEP 1 writes every page here; the page classifier (STEP 1b) and
# the zero-room branch of STEP 4 move a page out of it into SKIPPED_DIR.
IMAGES_DIR = "images"
SKIPPED_DIR = "skipped_pages"

# STEP 4: one JSON per page that kept rooms, and one record per page that
# reached STEP 4 and left no processed annotation (zero rooms, or a failure).
ANNOTATIONS_DIR = "processed_annotations"
DROPPED_DIR = "dropped_page_attribution"

# STEP 7 COCO splits.
COCO_DIR = "coco"

# STEP 3 draws the VLM's raw boxes on each page as soon as that page is done.
DEBUG_OVERLAYS_DIR = "debug_overlays"
RAW_OVERLAY_SUFFIX = "_overlay_raw_vlm.png"

# Per-page, per-stage rows, appended and flushed while the run is going
# (`_emit_metric`). The run's last row is a summary of drops per filter.
RUN_METRICS_FILE = "run_metrics.jsonl"

# Written once, at the end of the run: every page's status, including why the
# page classifier set it aside.
RUN_MANIFEST_GLOB = "run_manifest_*.json"

# Drawn by visualize_bbox.py after the run.
VISUALIZATIONS_DIR = "visualizations"
OVERVIEW_DIR = "overview"
REGIONS_DIR = "regions"
OVERVIEW_SUFFIX = "_overview.png"

# Written by release.py's room-combine step (preprocessing/deploy/combine_step.py)
# after an accepted run: one JSON per combined page, a summary, and a picture
# per page. Present only when the step succeeded -- it is built aside and
# renamed into place, and removed when the step fails.
COMBINE_DIR = "room_combine"
COMBINE_SUMMARY_FILE = "summary.json"
COMBINE_OVERVIEW_DIR = "overview"
COMBINE_OVERVIEW_SUFFIX = ".png"
