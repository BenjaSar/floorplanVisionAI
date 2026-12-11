"""Drive the UI through one real run in a headless browser, recording all of it.

    python -m demo.record --ui-url http://127.0.0.1:8501 \
        --input plan.pdf [--input second.pdf] --out-dir out/ --name demo

Writes `<name>.webm`, the browser's own recording at the viewport size, and
`<name>.marks.json`, the moments `demo.compose` cuts at. Nothing is staged:
the files are uploaded through the page, the run is the service's real run,
and the recording ends after a tour of what that run produced.

The browser is the only thing this touches. It never calls the service, so a
recording cannot change what the run does.
"""

import argparse
import json
import re
import sys
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import List, Optional, Tuple

from playwright.sync_api import Page, sync_playwright
from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

from .watchdog import Stall

# Labels the UI renders (ui/app.py). A rename there must be made here too.
TITLE = "Floor plan rooms"
RUN_BUTTON = "Run the pipeline"
RUN_STARTED = "Elapsed"
# Streamlit's test id for a metric's value; the run's first metric is Elapsed.
METRIC_VALUE = "stMetricValue"
RUN_OVER = re.compile(r"^Run (finished|failed)$")
# The same label as a summary carries it, beside its status icon.
STEPS_SUMMARY = re.compile(r"Run (finished|failed)")
DROPS_SUMMARY = "Detections dropped, per filter"
RESULTS_HEADER = "3. Detected room labels"
SKIPPED_HEADER = "4. Pages set aside"
DOWNLOAD_BUTTON = "Download annotations"
# Opens inside a page's expander only when the run combined that page.
COMBINED_SUMMARY = "Combined:"
# Containers the UI keys so a page's expanders can be told from a skipped page's.
PAGES_KEY = ".st-key-pages"
SKIPPED_KEY = ".st-key-skipped"
EXPANDER = "details summary"

DEFAULT_SIZE = (1920, 1080)
POLL_SECONDS = 5
READ_TIMEOUT_MS = 5_000
RELOAD_TIMEOUT_MS = 60_000


@dataclass
class Marks:
    """Seconds since the page was opened, which is when the browser starts recording.

    `reloads` counts the times the watchdog reloaded a stalled page, so a cut
    that contains a reload says so.
    """

    video: str
    outcome: str
    reloads: int
    wait_start: float
    wait_end: float
    end: float


class Clock:
    def __init__(self):
        self._origin = time.monotonic()

    def now(self) -> float:
        return round(time.monotonic() - self._origin, 3)


def record(page: Page, clock: Clock, args) -> tuple:
    """Upload, run, wait, tour. Returns (outcome, wait_start, wait_end)."""
    hold = args.hold_seconds * 1000
    page.goto(args.ui_url)
    page.get_by_role("heading", name=TITLE).wait_for()
    page.wait_for_timeout(hold)

    page.locator('input[type="file"]').set_input_files([str(path) for path in args.input])
    page.wait_for_timeout(hold)
    page.get_by_role("button", name=RUN_BUTTON).click()
    page.get_by_text(RUN_STARTED, exact=True).wait_for(timeout=args.start_timeout * 1000)
    page.wait_for_timeout(args.lead_seconds * 1000)

    wait_start = clock.now()
    outcome, reloads = wait_for_run_end(page, clock, args)
    wait_end = clock.now()

    page.wait_for_timeout(hold)
    tour(page, hold)
    return outcome, reloads, wait_start, wait_end


def wait_for_run_end(page: Page, clock: Clock, args) -> Tuple[str, int]:
    """Wait for the run to end, reloading the page if it stops refreshing.

    The page keeps its job in the URL, so a reload resumes the same run.
    Every browser call here has its own timeout: a frozen page must not be
    able to freeze this loop too. Returns (outcome, reloads).
    """
    over = page.get_by_text(RUN_OVER)
    elapsed = page.get_by_test_id(METRIC_VALUE).first
    stall = Stall(args.stall_seconds)
    deadline = clock.now() + args.run_timeout
    reloads = 0
    while not appeared(over, POLL_SECONDS):
        if clock.now() > deadline:
            raise TimeoutError(f"the run did not end within {args.run_timeout} s")
        if stall.seen(text(elapsed), clock.now()):
            print(f"page stalled for {args.stall_seconds} s at {clock.now()} s; reloading",
                  file=sys.stderr)
            reload(page)
            reloads += 1
            stall.reset()
    return over.inner_text(timeout=READ_TIMEOUT_MS).split()[-1], reloads


def appeared(locator, seconds: float) -> bool:
    try:
        locator.wait_for(timeout=seconds * 1000)
    except PlaywrightTimeoutError:
        return False
    return True


def text(locator) -> Optional[str]:
    try:
        return locator.inner_text(timeout=READ_TIMEOUT_MS)
    except PlaywrightTimeoutError:
        return None


def reload(page: Page) -> None:
    """Reload; a failed navigation is reported and left for the watchdog to retry.

    Any navigation error, not just a timeout: measured with the UI server down,
    a reload fails at once with net::ERR_CONNECTION_REFUSED.
    """
    try:
        page.reload(timeout=RELOAD_TIMEOUT_MS)
    except PlaywrightError as error:
        print(f"reload failed ({error.message.splitlines()[0]}); the watchdog will retry",
              file=sys.stderr)


def tour(page: Page, hold: float) -> None:
    """Show what the run produced.

    The steps it ran and its drops per filter, then the download, one page's
    rooms and, when the run combined it, that page's combined rooms, and every
    page set aside with its reason.
    """
    for label in (STEPS_SUMMARY, DROPS_SUMMARY):
        open_expanders(page, page.locator(EXPANDER).filter(has_text=label), hold, limit=1)
    show(page, page.get_by_text(RESULTS_HEADER, exact=True), hold)
    download = page.get_by_role("button", name=re.compile(DOWNLOAD_BUTTON))
    if download.count():
        download.hover()
        page.wait_for_timeout(hold)
    pages = page.locator(f"{PAGES_KEY} {EXPANDER}")
    open_expanders(page, pages, hold, limit=1)
    combined = pages.filter(has_text=COMBINED_SUMMARY)
    if appeared(combined.first, READ_TIMEOUT_MS / 1000):
        open_expanders(page, combined, hold, limit=1)

    show(page, page.get_by_text(SKIPPED_HEADER, exact=True), hold)
    open_expanders(page, page.locator(f"{SKIPPED_KEY} {EXPANDER}"), hold)


def show(page: Page, target, hold: float) -> None:
    """Scroll `target` into view and hold on it; a section the run did not render is passed by."""
    if target.count():
        target.scroll_into_view_if_needed()
        page.wait_for_timeout(hold)


def open_expanders(page: Page, expanders, hold: float, limit: int = None) -> None:
    count = expanders.count() if limit is None else min(limit, expanders.count())
    for index in range(count):
        summary = expanders.nth(index)
        summary.scroll_into_view_if_needed()
        summary.click()
        page.wait_for_timeout(hold / 2)
        # Bring the opened content up the screen, so its image is in frame.
        page.mouse.wheel(0, page.viewport_size["height"] // 2)
        page.wait_for_timeout(hold)


def parse(argv: List[str]):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--ui-url", required=True)
    parser.add_argument("--input", type=Path, action="append", required=True,
                        help="a floor plan to upload; repeat for a second")
    parser.add_argument("--out-dir", type=Path, required=True)
    parser.add_argument("--name", required=True, help="stem of the .webm and .marks.json")
    parser.add_argument("--run-timeout", type=float, required=True,
                        help="seconds to wait for the run to end; size it to the input's pages")
    parser.add_argument("--start-timeout", type=float, default=120,
                        help="seconds for the upload and job submission to show progress")
    parser.add_argument("--lead-seconds", type=float, default=20,
                        help="real-time seconds of the run shown before the wait is sped up")
    parser.add_argument("--hold-seconds", type=float, default=4,
                        help="real-time pause on each thing the tour shows")
    parser.add_argument("--stall-seconds", type=float, default=120,
                        help="reload the page once its elapsed time has not changed for this "
                             "long; longer than one UI refresh (ui/app.py POLL_SECONDS plus "
                             "its requests)")
    parser.add_argument("--width", type=int, default=DEFAULT_SIZE[0])
    parser.add_argument("--height", type=int, default=DEFAULT_SIZE[1])
    args = parser.parse_args(argv)
    missing = [str(path) for path in args.input if not path.is_file()]
    if missing:
        parser.error(f"no such input: {', '.join(missing)}")
    return args


def main(argv=None) -> int:
    args = parse(argv)
    args.out_dir.mkdir(parents=True, exist_ok=True)
    size = {"width": args.width, "height": args.height}
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        context = browser.new_context(
            viewport=size, record_video_dir=str(args.out_dir), record_video_size=size
        )
        page = context.new_page()
        clock = Clock()
        try:
            outcome, reloads, wait_start, wait_end = record(page, clock, args)
            end = clock.now()
        finally:
            video = page.video
            context.close()
            browser.close()
        recorded = Path(video.path())
        target = args.out_dir / f"{args.name}.webm"
        recorded.replace(target)

    marks = Marks(video=target.name, outcome=outcome, reloads=reloads,
                  wait_start=wait_start, wait_end=wait_end, end=end)
    (args.out_dir / f"{args.name}.marks.json").write_text(json.dumps(asdict(marks), indent=2))
    print(json.dumps(asdict(marks)), file=sys.stderr)
    return 0 if outcome == "finished" else 1


if __name__ == "__main__":
    sys.exit(main())
