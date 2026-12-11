"""Upload a floor plan, wait for the release to run it, look at what it found.

A Streamlit process that talks to floorplan-service over HTTP and nothing else.
It is deliberately a separate deployable: the service shares its image and its
GPU with the pipeline's stack, and nothing about a browser form belongs in
there.

The waiting is the design problem. A page costs about three minutes of GPU
time, measured, so there is no request that returns a result. The job id is
held in session state, the page polls, and a reload resumes the same job.

Run:
    pip install -r ui/requirements.txt
    FLOORPLAN_SERVICE_URL=http://127.0.0.1:8000 streamlit run ui/app.py
"""

import os
import time
from typing import Any, Callable, Dict, List, Optional

import requests
import streamlit as st

from run_view import (
    combine_summary,
    combined_room_rows,
    drop_rows,
    elapsed_text,
    fraction,
    latest_overlay,
    release_checks,
    set_aside_count,
    skip_reason,
)

SERVICE_URL = os.environ.get("FLOORPLAN_SERVICE_URL", "http://127.0.0.1:8000")

# What the pipeline can read (floorplan_service/uploads.py ALLOWED_SUFFIXES),
# without the leading dots Streamlit does not want.
ACCEPTED_TYPES = ["pdf", "png", "jpg", "jpeg", "tif", "tiff"]

# Measured on a real run: median 173 s per page, max 478 s.
SECONDS_PER_PAGE = 180
POLL_SECONDS = 10
REQUEST_TIMEOUT = 30
UPLOAD_TIMEOUT = 300
# Redrawing is synchronous at the service: it answers once the run is drawn.
DRAW_TIMEOUT = 30 * 60

RUNNING = ("queued", "running")
JOB_KEY = "job_id"
# The job id is also kept in the URL: session state lives only as long as one
# browser session, so without it a reload would lose the job it was showing.
JOB_PARAM = "job"
RELEASE_KEY = "release"


def main() -> None:
    st.set_page_config(page_title="Floor plan rooms", layout="wide")
    st.title("Floor plan rooms")
    st.caption(f"service: {SERVICE_URL}")

    render_release()
    render_submit()
    job_id = current_job()
    if job_id:
        render_job(job_id)


def current_job() -> Optional[str]:
    if JOB_KEY not in st.session_state and JOB_PARAM in st.query_params:
        st.session_state[JOB_KEY] = st.query_params[JOB_PARAM]
    return st.session_state.get(JOB_KEY)


def remember_job(job_id: str) -> None:
    st.session_state[JOB_KEY] = job_id
    st.query_params[JOB_PARAM] = job_id


def forget_job() -> None:
    st.session_state.pop(JOB_KEY, None)
    st.query_params.pop(JOB_PARAM, None)


# --------------------------------------------------------------------------
# Release health
# --------------------------------------------------------------------------
def render_release() -> None:
    """The deep check, up front, and the release it describes, in the sidebar.

    A stale release pin or a detector that cannot load makes every job fail at
    preflight. Showing it here costs one request and saves a three-hour wait
    for a failure that was knowable before the upload.

    Asked once per browser session, not on every refresh: the service answers
    it by running `release.py --check`, measured at 754 MB and 18 s, and a
    page polling a run every few seconds would keep one running beside the
    pipeline for the whole run. A reload asks again.

    Read-only on purpose: postflight compares the run against every setting the
    release pins, so a threshold changed from this page would produce a run
    the release refuses.
    """
    if RELEASE_KEY not in st.session_state:
        try:
            response = requests.get(f"{SERVICE_URL}/release", timeout=REQUEST_TIMEOUT)
        except requests.RequestException as exc:
            st.error(f"Service unreachable: {exc}")
            st.stop()
        st.session_state[RELEASE_KEY] = (
            response.status_code == requests.codes.ok,
            body(response) or {},
        )

    intact, verdict = st.session_state[RELEASE_KEY]
    with st.sidebar:
        st.header("Release")
        if verdict.get("release"):
            st.write(f"**{verdict['release']}**")
        if intact:
            st.success("Intact. Preflight passes.")
        else:
            st.error("Not runnable.")
        # Material icons ship with Streamlit; emoji depend on the viewer's fonts.
        for name, ok in release_checks(verdict):
            icon = ":green[:material/check_circle:]" if ok else ":red[:material/cancel:]"
            st.markdown(f"{icon} {name}")
        st.caption("Settings are pinned by the release and are not editable here.")
    if intact:
        return

    st.error("Release is not runnable. Jobs will fail at preflight.")
    with st.expander("Which check failed"):
        st.json(verdict)


# --------------------------------------------------------------------------
# Submit
# --------------------------------------------------------------------------
def render_submit() -> None:
    st.subheader("1. Upload")
    files = st.file_uploader(
        "Floor plan PDFs or images",
        type=ACCEPTED_TYPES,
        accept_multiple_files=True,
    )
    if files:
        st.info(
            f"{len(files)} file(s). Expect about {SECONDS_PER_PAGE // 60} minutes of "
            "GPU time per page, and one run at a time."
        )
    if st.button("Run the pipeline", disabled=not files, type="primary"):
        start(files)


def start(files: List[Any]) -> None:
    payload = [("files", (file.name, file.getvalue())) for file in files]
    try:
        upload = requests.post(
            f"{SERVICE_URL}/uploads", files=payload, timeout=UPLOAD_TIMEOUT
        )
    except requests.RequestException as exc:
        st.error(f"Upload failed: {exc}")
        return
    if upload.status_code != requests.codes.created:
        st.error(f"Upload refused: {detail(upload)}")
        return

    job = requests.post(
        f"{SERVICE_URL}/jobs",
        json={"input": upload.json()["input"]},
        timeout=REQUEST_TIMEOUT,
    )
    if job.status_code != requests.codes.accepted:
        st.error(f"Job refused: {detail(job)}")
        return

    remember_job(job.json()["id"])
    st.rerun()


# --------------------------------------------------------------------------
# Job state
# --------------------------------------------------------------------------
def render_job(job_id: str) -> None:
    st.subheader("2. Run")
    job = get(f"/jobs/{job_id}")
    if job is None:
        st.warning("That job is no longer known to the service.")
        forget_job()
        return

    status = job["status"]
    st.write(f"Job `{job_id}` — **{status}**")
    progress = get(f"/jobs/{job_id}/progress") or {}
    running = status in RUNNING
    render_progress(job, progress, running)

    if running:
        st.caption("This page refreshes itself. Leaving it does not stop the run.")
        time.sleep(POLL_SECONDS)
        st.rerun()
        return

    if status == "failed":
        render_failure(job)
        render_skipped(job_id)
        return

    render_drops(progress)
    render_visualization(job_id, job.get("visualization"))
    render_combine_status(job.get("verdict"))
    render_pages(job_id)
    render_skipped(job_id)


def render_combine_status(verdict: Optional[Dict[str, Any]]) -> None:
    """The room-combine step's outcome. A failed or skipped step is a banner: the label results stand."""
    status, sentence = combine_summary(verdict)
    if status == "ok":
        st.success(sentence)
    elif status == "failed":
        st.warning(sentence)
    else:
        st.info(sentence)


def render_progress(job: Dict[str, Any], progress: Dict[str, Any], running: bool) -> None:
    """Where the run is, read from what it has written so far. Nothing is estimated."""
    elapsed, pages, set_aside = st.columns(3)
    elapsed.metric("Elapsed", elapsed_text(job.get("elapsed_seconds")))
    pages.metric("Pages", progress.get("pages_total", 0))
    set_aside.metric("Set aside before annotation", set_aside_count(progress))

    steps = progress.get("steps") or []
    if running:
        label, state = (steps[-1] if steps else "Waiting for the run to start"), "running"
    elif job["status"] == "succeeded":
        label, state = "Run finished", "complete"
    else:
        label, state = "Run failed", "error"
    with st.status(label, state=state, expanded=running):
        for step in steps:
            st.write(step)

    total = progress.get("pages_to_annotate", 0)
    vlm_done = progress.get("vlm_done", 0)
    filter_done = progress.get("filter_done", 0)
    st.progress(fraction(vlm_done, total), text=f"VLM annotation: {vlm_done}/{total} page(s)")
    st.progress(fraction(filter_done, total), text=f"SFT filter: {filter_done}/{total} page(s)")

    latest = latest_overlay(progress) if running else None
    if latest:
        stem, url = latest
        image = fetch(url)
        if image:
            st.image(image, caption=f"{stem} — raw VLM boxes, before filtering")


def render_drops(progress: Dict[str, Any]) -> None:
    rows = drop_rows(progress.get("drop_attribution"))
    if rows:
        with st.expander("Detections dropped, per filter"):
            st.dataframe(rows, width="stretch")


def render_failure(job: Dict[str, Any]) -> None:
    st.error("The run failed.")
    if job.get("verdict"):
        with st.expander("Release verdict"):
            st.json(job["verdict"])
    if job.get("error"):
        with st.expander("Log tail"):
            st.code(job["error"])


def render_visualization(job_id: str, visualization: Optional[Dict[str, Any]]) -> None:
    """A failed drawing is a banner, not an error page.

    The detections are the product. If the pictures could not be drawn, the
    room lists below are still the run's real output -- and the run itself is
    on disk, so the drawing can be retried without spending the GPU again.
    """
    if not visualization or visualization.get("ok"):
        return
    if visualization.get("skipped"):
        st.info(f"Nothing was drawn: {visualization['skipped']}")
        return

    st.warning("The run succeeded but its overlays could not be drawn.")
    with st.expander("Why"):
        st.code(visualization.get("error") or "no detail")
    if st.button("Draw it again"):
        redraw(job_id)


def redraw(job_id: str) -> None:
    """Ask the service to draw the run again. Minutes of CPU, no GPU."""
    try:
        response = requests.post(
            f"{SERVICE_URL}/jobs/{job_id}/visualize", timeout=DRAW_TIMEOUT
        )
    except requests.RequestException as exc:
        st.error(f"Could not reach the service: {exc}")
        return
    if response.status_code != requests.codes.ok:
        st.error(f"The service refused to redraw: {response.status_code}")
        return
    st.rerun()


# --------------------------------------------------------------------------
# Results
# --------------------------------------------------------------------------
def render_download(job_id: str) -> None:
    """The run's annotations and COCO splits, as the service packed them."""
    archive = fetch(f"/jobs/{job_id}/export.zip")
    if archive is None:
        st.caption("This run wrote no annotations to download.")
        return
    st.download_button(
        "Download annotations (per-page JSON + COCO)",
        data=archive,
        file_name=f"{job_id}.zip",
        mime="application/zip",
    )


def render_pages(job_id: str) -> None:
    st.subheader("3. Detected room labels")
    st.caption(
        "Boxes bound each room's **label text**, not its walls "
        "(box convention: label). A page's **Combined** section adds room-sized "
        "boxes from the room-combine step."
    )
    render_download(job_id)
    listing = get(f"/jobs/{job_id}/pages")
    pages = (listing or {}).get("pages", [])
    if not pages:
        st.info("The run produced no annotated pages.")
        return

    st.write(f"{len(pages)} page(s), {sum(p['room_count'] for p in pages)} room label(s).")
    # Keyed so a page's expanders can be found apart from a skipped page's (demo/record.py).
    with st.container(key="pages"):
        for page in pages:
            label = f"{page['stem']} — {page['room_count']} room(s)"
            lazy_expander(label, f"page-{page['stem']}", lambda page=page: render_page(page))


def lazy_expander(label: str, key: str, render: Callable[[], None]) -> None:
    """An expander whose body is fetched and drawn only while it is open.

    A plain expander runs its body on every rerun even when closed; measured on
    a 7-page run, that fetched all 151 room crops and every overview on each
    render and took about four minutes. A state-tracking expander reruns the
    page when it is opened and reports `.open`.
    """
    expander = st.expander(label, key=key, on_change="rerun")
    with expander:
        if expander.open:
            render()


def render_page(page: Dict[str, Any]) -> None:
    if page.get("overview_url"):
        image = fetch(page["overview_url"])
        if image:
            st.image(image, caption=page.get("image_file") or page["stem"])
    else:
        st.caption("No overlay for this page.")

    rooms = get(page["rooms_url"])
    if rooms and rooms["rooms"]:
        st.dataframe(rooms["rooms"], width="stretch")

    crops = page.get("region_urls") or []
    if crops:
        lazy_expander(f"{len(crops)} room crop(s)", f"crops-{page['stem']}",
                      lambda: render_crops(crops))

    if page.get("combined_url"):
        lazy_expander(f"Combined: {page['combined_room_count']} room(s), label + extent",
                      f"combined-{page['stem']}", lambda: render_combined_view(page))


def render_combined_view(page: Dict[str, Any]) -> None:
    """Pipeline names with xmarva extents: blue = named room's extent, grey = label only, orange = unnamed."""
    if page.get("combined_overview_url"):
        image = fetch(page["combined_overview_url"])
        if image:
            st.image(image, caption=(
                f"{page['stem']} — blue: named room extent, grey: label only, orange: unnamed room"))
    rows = combined_room_rows(get(page["combined_url"]))
    if rows:
        st.dataframe(rows, width="stretch")


def render_crops(urls: List[str]) -> None:
    for url in urls:
        image = fetch(url)
        if image:
            st.image(image, caption=url.rsplit("/", 1)[-1])


def render_skipped(job_id: str) -> None:
    """Every page the run set aside, and the reason it recorded for each."""
    st.subheader("4. Pages set aside")
    listing = get(f"/jobs/{job_id}/skipped")
    pages = (listing or {}).get("pages", [])
    if not pages:
        st.info("No page was set aside.")
        return

    with st.container(key="skipped"):
        for page in pages:
            lazy_expander(f"{page['stem']} — {skip_reason(page)}", f"skipped-{page['stem']}",
                          lambda page=page: render_skipped_page(page))


def render_skipped_page(page: Dict[str, Any]) -> None:
    if page.get("image_url"):
        image = fetch(page["image_url"])
        if image:
            st.image(image, caption=page.get("image_file") or page["stem"])
    rows = drop_rows(page.get("drop_attribution"))
    if rows:
        st.dataframe(rows, width="stretch")


# --------------------------------------------------------------------------
# HTTP
# --------------------------------------------------------------------------
def get(path: str) -> Optional[Dict[str, Any]]:
    try:
        response = requests.get(f"{SERVICE_URL}{path}", timeout=REQUEST_TIMEOUT)
    except requests.RequestException as exc:
        st.error(f"Request failed: {exc}")
        return None
    if response.status_code != requests.codes.ok:
        return None
    return response.json()


def fetch(path: str) -> Optional[bytes]:
    """Image bytes, fetched here rather than linked.

    The browser may not be able to reach the service directly; this process
    always can, because it just did.
    """
    try:
        response = requests.get(f"{SERVICE_URL}{path}", timeout=REQUEST_TIMEOUT)
    except requests.RequestException:
        return None
    return response.content if response.status_code == requests.codes.ok else None


def body(response: requests.Response) -> Optional[Dict[str, Any]]:
    try:
        parsed = response.json()
    except ValueError:
        return None
    return parsed if isinstance(parsed, dict) else None


def detail(response: requests.Response) -> str:
    try:
        return str(response.json().get("detail", response.text))
    except ValueError:
        return response.text


main()
