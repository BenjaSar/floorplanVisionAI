"""A finished run's annotations as one download.

What goes in is what the pipeline already wrote, byte for byte: the per-page
annotations of STEP 4 and the COCO splits of STEP 7. Nothing is converted or
recomputed here, so the download cannot disagree with the run on disk.

The archive is built once per job and kept beside the run. The caller only asks
for it once the job has finished, so the files it packs no longer change.
"""

import os
import tempfile
import zipfile
from pathlib import Path

from .run_layout import ANNOTATIONS_DIR, COCO_DIR

ARCHIVE_FILE = "export.zip"
EXPORTED_DIRS = (ANNOTATIONS_DIR, COCO_DIR)


class NothingToExport(LookupError):
    """The run wrote none of the directories a download is made of."""


def archive(run_dir: Path, workdir: Path) -> Path:
    """The zip of the run's annotations under `workdir`, built on first request.

    Written to a temporary name and renamed into place, so a second request
    arriving mid-build never serves a half-written archive.
    """
    target = Path(workdir) / ARCHIVE_FILE
    if target.is_file():
        return target
    sources = [Path(run_dir) / name for name in EXPORTED_DIRS if (Path(run_dir) / name).is_dir()]
    if not sources:
        raise NothingToExport(f"the run wrote none of {', '.join(EXPORTED_DIRS)}")

    handle, partial = tempfile.mkstemp(dir=workdir, prefix=f".{ARCHIVE_FILE}.", suffix=".part")
    os.close(handle)
    try:
        with zipfile.ZipFile(partial, "w", compression=zipfile.ZIP_DEFLATED) as bundle:
            for source in sources:
                for path in sorted(source.rglob("*")):
                    # Regular files only: a link could point anywhere on the host.
                    if path.is_file() and not path.is_symlink():
                        bundle.write(path, path.relative_to(run_dir).as_posix())
        os.replace(partial, target)
    except BaseException:
        Path(partial).unlink(missing_ok=True)
        raise
    return target
