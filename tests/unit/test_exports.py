"""The download: the run's own annotation files, packed, never rewritten."""

import zipfile

import pytest

from floorplan_service import exports
from floorplan_service.exports import NothingToExport
from floorplan_service.run_layout import ANNOTATIONS_DIR, COCO_DIR, IMAGES_DIR


@pytest.fixture
def run(tmp_path):
    run_dir, workdir = tmp_path / "job" / "run", tmp_path / "job"
    for name in (ANNOTATIONS_DIR, COCO_DIR, IMAGES_DIR):
        (run_dir / name).mkdir(parents=True)
    (run_dir / ANNOTATIONS_DIR / "p0.json").write_text('{"roomsRecognized": []}')
    (run_dir / COCO_DIR / "test.json").write_text('{"images": []}')
    (run_dir / IMAGES_DIR / "p0.png").write_bytes(b"\x89PNG")
    return run_dir, workdir


def test_the_archive_holds_the_annotations_and_coco_splits_byte_for_byte(run):
    run_dir, workdir = run
    with zipfile.ZipFile(exports.archive(run_dir, workdir)) as bundle:
        assert sorted(bundle.namelist()) == sorted([f"{ANNOTATIONS_DIR}/p0.json", f"{COCO_DIR}/test.json"])
        assert bundle.read(f"{COCO_DIR}/test.json") == b'{"images": []}'


def test_page_images_are_not_part_of_the_download(run):
    run_dir, workdir = run
    with zipfile.ZipFile(exports.archive(run_dir, workdir)) as bundle:
        assert not any(name.startswith(IMAGES_DIR) for name in bundle.namelist())


def test_the_archive_is_built_once_and_reused(run):
    run_dir, workdir = run
    first = exports.archive(run_dir, workdir)
    built = first.stat().st_mtime_ns
    (run_dir / COCO_DIR / "late.json").write_text("{}")
    assert exports.archive(run_dir, workdir) == first and first.stat().st_mtime_ns == built


def test_no_partial_file_is_left_beside_the_archive(run):
    run_dir, workdir = run
    exports.archive(run_dir, workdir)
    assert [path.name for path in workdir.iterdir() if path.is_file()] == [exports.ARCHIVE_FILE]


def test_a_link_inside_the_run_is_not_followed_into_the_archive(run, tmp_path):
    run_dir, workdir = run
    secret = tmp_path / "secret.txt"
    secret.write_text("host file")
    (run_dir / COCO_DIR / "link.json").symlink_to(secret)
    with zipfile.ZipFile(exports.archive(run_dir, workdir)) as bundle:
        assert f"{COCO_DIR}/link.json" not in bundle.namelist()


def test_a_run_that_wrote_no_annotations_has_nothing_to_export(tmp_path):
    with pytest.raises(NothingToExport):
        exports.archive(tmp_path / "run", tmp_path)
    assert not (tmp_path / exports.ARCHIVE_FILE).exists()
