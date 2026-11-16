"""Bytes in. The one place a caller-supplied filename is handled at all.

`POST /jobs` takes a *name* under the input root and refuses anything that
leaves it, which is why it cannot also accept bytes: an upload has to land
inside that root before a job can name it. This module puts it there, and
keeps the same rule -- the caller never chooses a path, and never chooses a
directory name either. The directory is server-generated; only the file's own
basename survives, and only if its type is one the pipeline can read.

Every file is checked before any file is written, so a rejected batch leaves
no half-filled directory for a job to pick up.
"""

import logging
import shutil
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO, Iterable, List, Sequence, Tuple

logger = logging.getLogger(__name__)

# What the pipeline can resolve to images: PDFs via the extractor, and the
# image types it iterates (preprocessing/src/.../orchestration/pipeline.py,
# AnnotationPipeline._IMAGE_EXTS).
ALLOWED_SUFFIXES = frozenset({".pdf", ".png", ".jpg", ".jpeg", ".tif", ".tiff"})


class UnsupportedUpload(ValueError):
    """A submitted file is not something the pipeline can read."""


class EmptyUpload(ValueError):
    """An upload carrying no file at all."""


@dataclass(frozen=True)
class Upload:
    """What the caller passes to `POST /jobs` next, and what it holds."""

    input: str
    files: List[str]


class UploadStore:
    """Writes uploads under the input root, one directory per upload.

    Constructed from settings rather than injected: it starts no process and
    holds no connection, so a test exercises the real thing against tmp_path.
    """

    def __init__(self, input_root: Path):
        self._input_root = input_root

    def create(self, files: Sequence[Tuple[str, BinaryIO]]) -> Upload:
        """Store `files`, returning the name a job submission will use."""
        names = _accepted_names(files)

        name = uuid.uuid4().hex
        directory = self._input_root / name
        directory.mkdir(parents=True)
        for (_, stream), filename in zip(files, names):
            with open(directory / filename, "wb") as handle:
                shutil.copyfileobj(stream, handle)
        logger.info("upload %s stored %d file(s)", name, len(names))
        return Upload(input=name, files=names)


def _accepted_names(files: Sequence[Tuple[str, BinaryIO]]) -> List[str]:
    """Every file's stored name, or raise before anything is written."""
    if not files:
        raise EmptyUpload("no file in the upload")
    names = [_safe_name(filename) for filename, _ in files]
    duplicates = _duplicates(names)
    if duplicates:
        # Two files of the same name would silently become one page set.
        raise UnsupportedUpload(f"duplicate filename(s): {', '.join(duplicates)}")
    return names


def _safe_name(filename: str) -> str:
    """The basename of `filename`, if the pipeline can read that type.

    `Path(...).name` drops every directory part, so `../../etc/passwd` is
    `passwd` and a traversal cannot survive into the input root. The suffix
    check is what keeps a GPU run from being spent on a file the pipeline
    would skip.
    """
    name = Path(filename or "").name
    if not name:
        raise UnsupportedUpload("a file was submitted without a name")
    if Path(name).suffix.lower() not in ALLOWED_SUFFIXES:
        raise UnsupportedUpload(
            f"{name!r} is not one of {', '.join(sorted(ALLOWED_SUFFIXES))}"
        )
    return name


def _duplicates(names: Iterable[str]) -> List[str]:
    seen, repeated = set(), []
    for name in names:
        if name in seen:
            repeated.append(name)
        seen.add(name)
    return sorted(set(repeated))
