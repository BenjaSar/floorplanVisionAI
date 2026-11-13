"""The `preprocessing` submodule is the whole pipeline; this repository is only the
service around it. Its pointer once named a commit that no longer existed and
nothing reported it for about two months -- `git submodule update` simply failed.

These tests fail loudly rather than skip: a guard that skips on a broken
checkout is a guard that stops running exactly when it is needed.
"""

import subprocess
import sys
from pathlib import Path

from floorplan_service.releases import Flag
from floorplan_service.settings import DEFAULT_PIPELINE_ROOT, RELEASE_SCRIPT

REPO_ROOT = Path(__file__).resolve().parents[2]
SUBMODULE = REPO_ROOT / DEFAULT_PIPELINE_ROOT.name
GITLINK_MODE = "160000"


def _git(*args: str, cwd: Path) -> str:
    return subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True
    ).stdout.strip()


def test_the_submodule_is_checked_out_at_the_commit_the_repository_pins():
    assert (SUBMODULE / ".git").exists(), (
        f"{SUBMODULE.name}/ is not an initialised submodule: "
        "run `git submodule update --init`"
    )
    entry, _ = _git("ls-tree", "HEAD", SUBMODULE.name, cwd=REPO_ROOT).split("\t")
    mode, kind, pinned = entry.split()
    assert (mode, kind) == (GITLINK_MODE, "commit"), (
        f"{SUBMODULE.name} is tracked as {mode} {kind}, not as a submodule pointer"
    )
    checked_out = _git("rev-parse", "HEAD", cwd=SUBMODULE)
    assert checked_out == pinned, (
        f"{SUBMODULE.name} is at {checked_out[:12]} but the committed pointer is "
        f"{pinned[:12]}: commit the bump, or `git submodule update` to restore it"
    )


def test_the_pinned_release_cli_accepts_every_flag_the_service_passes():
    script = SUBMODULE / RELEASE_SCRIPT
    assert script.is_file(), f"{script.relative_to(REPO_ROOT)} is missing from the pinned checkout"
    # -B: importing release.py's helpers would otherwise write __pycache__ into
    # the pinned checkout, which then reads as a modified submodule.
    help_text = subprocess.run(
        [sys.executable, "-B", str(script), "--help"],
        check=True, capture_output=True, text=True,
    ).stdout
    unsupported = [flag for flag in Flag.all() if flag not in help_text]
    assert not unsupported, f"the pinned release.py no longer offers: {unsupported}"
