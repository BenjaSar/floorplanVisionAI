"""The one test that runs the REAL `preprocessing/deploy/release.py`.

Everywhere else the process boundary is doubled (`tests/fakes.py`) because a
real release run starts a 3.5-hour GPU job, and `unit/test_releases.py` tests
the subprocess contract against stub scripts. Both are deliberate. What
neither covers is that the pinned script, run by this service's own
`ReleaseCli`, still answers in the shape this service reads -- the thing a
pin bump can break without any stub noticing.

`--check` only: it digests the adapter weights and probes the detectors, no
GPU and no pipeline run.

Skipped unless FLOORPLAN_ADAPTER_ROOT names a directory, so CI (which has no
weights) is unaffected. It is deliberately NOT asserted that the verdict is
`ok`: a developer machine without the adapter should produce a *structured*
failure, and the structure is what this test is for.
"""

import importlib.util
import os
from pathlib import Path

import pytest

from floorplan_service.releases import ReleaseCli
from floorplan_service.settings import ENV_ADAPTER_ROOT, DEFAULT_PIPELINE_ROOT, RELEASE_SCRIPT

PREFLIGHT_CHECKS = {"code", "adapter", "band"}

# release.py imports the pipeline package, and ReleaseCli launches it with the
# interpreter this service runs under (releases.py: `python: str =
# sys.executable`). A venv holding only the service's own dependencies cannot
# run it -- it dies on the first pipeline import -- which is the setup
# README.md describes installing preprocessing/requirements.txt into. PyMuPDF
# stands in for that whole stack: it is imported at module scope by the
# pipeline, so if it is absent nothing downstream can run either.
PIPELINE_STACK_PROBE = "fitz"


def _adapter_root() -> Path:
    root = os.environ.get(ENV_ADAPTER_ROOT)
    if not root or not Path(root).is_dir():
        pytest.skip(f"{ENV_ADAPTER_ROOT} does not name a directory on this host")
    return Path(root)


def _require_an_interpreter_that_can_run_the_pipeline() -> None:
    if importlib.util.find_spec(PIPELINE_STACK_PROBE) is None:
        pytest.skip(
            "this interpreter cannot run the pipeline "
            f"({PIPELINE_STACK_PROBE!r} is not installed); see README.md's Setup"
        )


def test_the_pinned_release_answers_in_the_shape_this_service_reads():
    script = DEFAULT_PIPELINE_ROOT / RELEASE_SCRIPT
    if not script.is_file():
        pytest.fail(f"{script} is missing: run `git submodule update --init`")
    _require_an_interpreter_that_can_run_the_pipeline()

    result = ReleaseCli(script, _adapter_root()).check()

    assert result.verdict is not None, (
        f"release.py exited {result.exit_code} without writing a verdict; "
        f"log tail: {result.log_tail}"
    )
    verdict = result.verdict
    assert verdict["stage"] == "preflight"
    assert isinstance(verdict["ok"], bool)
    # Every preflight the service has ever read reports at least these three.
    # A pin that drops one changes what `GET /release` can tell an operator.
    assert PREFLIGHT_CHECKS <= set(verdict["checks"])
    for name, check in verdict["checks"].items():
        assert "ok" in check, f"check {name!r} reports no verdict of its own"
    assert result.ok == (verdict["ok"] and result.exit_code == 0)
