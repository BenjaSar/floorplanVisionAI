"""UploadStore: the only place a caller-supplied name is handled.

Run against the real filesystem under tmp_path -- the store starts no process,
so a fake would only test itself.
"""

import io
from pathlib import Path

import pytest

from floorplan_service.uploads import (
    ALLOWED_SUFFIXES,
    EmptyUpload,
    UnsupportedUpload,
    UploadStore,
)


@pytest.fixture
def input_root(tmp_path) -> Path:
    root = tmp_path / "inputs"
    root.mkdir()
    return root


def submission(*names):
    return [(name, io.BytesIO(name.encode())) for name in names]


def test_an_upload_is_stored_under_a_server_chosen_name(input_root):
    upload = UploadStore(input_root).create(submission("plan.pdf"))

    stored = input_root / upload.input
    assert stored.is_dir() and upload.files == ["plan.pdf"]
    assert (stored / "plan.pdf").read_bytes() == b"plan.pdf"


def test_two_uploads_never_share_a_directory(input_root):
    store = UploadStore(input_root)
    first = store.create(submission("plan.pdf"))
    second = store.create(submission("plan.pdf"))

    assert first.input != second.input
    assert sorted(p.name for p in input_root.iterdir()) == sorted([first.input, second.input])


def test_every_type_the_pipeline_reads_is_accepted(input_root):
    names = [f"sheet{suffix}" for suffix in sorted(ALLOWED_SUFFIXES)]

    upload = UploadStore(input_root).create(submission(*names))

    assert upload.files == names


def test_the_suffix_check_ignores_case(input_root):
    upload = UploadStore(input_root).create(submission("PLAN.PDF"))

    assert upload.files == ["PLAN.PDF"]


def test_a_type_the_pipeline_cannot_read_is_refused_before_gpu_time_is_spent(input_root):
    with pytest.raises(UnsupportedUpload):
        UploadStore(input_root).create(submission("payload.exe"))

    assert list(input_root.iterdir()) == []


def test_one_bad_file_refuses_the_whole_batch_and_writes_nothing(input_root):
    """A half-written directory is a directory a job would happily run."""
    with pytest.raises(UnsupportedUpload):
        UploadStore(input_root).create(submission("good.pdf", "bad.exe"))

    assert list(input_root.iterdir()) == []


def test_a_traversing_filename_keeps_only_its_basename(input_root):
    upload = UploadStore(input_root).create(submission("../../etc/passwd.pdf"))

    stored = input_root / upload.input
    assert upload.files == ["passwd.pdf"]
    assert (stored / "passwd.pdf").is_file()
    assert not (input_root.parent / "etc").exists()


def test_an_absolute_filename_keeps_only_its_basename(input_root):
    upload = UploadStore(input_root).create(submission("/etc/plan.pdf"))

    assert upload.files == ["plan.pdf"]
    assert (input_root / upload.input / "plan.pdf").is_file()


def test_a_nameless_file_is_refused(input_root):
    with pytest.raises(UnsupportedUpload):
        UploadStore(input_root).create([("", io.BytesIO(b""))])

    assert list(input_root.iterdir()) == []


def test_two_files_of_the_same_name_are_refused_rather_than_silently_merged(input_root):
    with pytest.raises(UnsupportedUpload):
        UploadStore(input_root).create(submission("plan.pdf", "plan.pdf"))

    assert list(input_root.iterdir()) == []


def test_an_upload_with_no_file_is_refused(input_root):
    with pytest.raises(EmptyUpload):
        UploadStore(input_root).create([])

    assert list(input_root.iterdir()) == []
