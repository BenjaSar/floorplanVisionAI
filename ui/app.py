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
from typing import Any, Dict, List, Optional

import requests
import streamlit as st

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


def main() -> None:
    st.set_page_config(page_title="Floor plan rooms", layout="wide")
    st.title("Floor plan rooms")
    st.caption(f"service: {SERVICE_URL}")

    render_release()
    render_submit()
    job_id = st.session_state.get(JOB_KEY)
    if job_id:
        render_job(job_id)


# --------------------------------------------------------------------------
# Release health
# --------------------------------------------------------------------------
def render_release() -> None:
    """The deep check, up front.

    A stale release pin or a detector that cannot load makes every job fail at
    preflight. Showing it here costs one request and saves a three-hour wait
    for a failure that was knowable before the upload.
    """
    try:
        response = requests.get(f"{SERVICE_URL}/release", timeout=REQUEST_TIMEOUT)
    except requests.RequestException as exc:
        st.error(f"Service unreachable: {exc}")
        st.stop()

    if response.status_code == requests.codes.ok:
        st.success("Release intact. Preflight passes.")
        return

    st.error("Release is not runnable. Jobs will fail at preflight.")
    with st.expander("Which check failed"):
        st.json(response.json())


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

    st.session_state[JOB_KEY] = job.json()["id"]
    st.rerun()


# --------------------------------------------------------------------------
# Job state
# --------------------------------------------------------------------------
def render_job(job_id: str) -> None:
    st.subheader("2. Run")
    job = get(f"/jobs/{job_id}")
    if job is None:
        st.warning("That job is no longer known to the service.")
        st.session_state.pop(JOB_KEY, None)
        return

    status = job["status"]
    st.write(f"Job `{job_id}` — **{status}**")

    if status in RUNNING:
        st.progress(0.0, text="Running. This page refreshes itself.")
        st.caption("Leaving this page does not stop the run.")
        time.sleep(POLL_SECONDS)
        st.rerun()
        return

    if status == "failed":
        render_failure(job)
        return

    render_visualization(job_id, job.get("visualization"))
    render_pages(job_id)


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
def render_pages(job_id: str) -> None:
    st.subheader("3. Detected room labels")
    st.caption(
        "Boxes bound each room's **label text**, not its walls "
        "(box convention: label)."
    )
    listing = get(f"/jobs/{job_id}/pages")
    pages = (listing or {}).get("pages", [])
    if not pages:
        st.info("The run produced no annotated pages.")
        return

    st.write(f"{len(pages)} page(s), {sum(p['room_count'] for p in pages)} room label(s).")
    for page in pages:
        with st.expander(f"{page['stem']} — {page['room_count']} room(s)"):
            render_page(page)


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
        with st.expander(f"{len(crops)} room crop(s)"):
            for url in crops:
                image = fetch(url)
                if image:
                    st.image(image, caption=url.rsplit("/", 1)[-1])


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


def detail(response: requests.Response) -> str:
    try:
        return str(response.json().get("detail", response.text))
    except ValueError:
        return response.text


main()
