"""The ffmpeg invocation a cut becomes. The binary itself is not run here."""

import json
import shutil

import pytest

from demo import compose
from demo.timeline import Marks, plan

FONT = compose.Path("/fonts/Sans.ttf")
LONG = plan(Marks(wait_start=30, wait_end=2430, end=2490), 180)
SHORT = plan(Marks(wait_start=30, wait_end=60, end=90), 180)


def test_filter_values_are_escaped_for_both_levels_ffmpeg_parses():
    assert compose.escape("/a b/c:d") == r"/a b/c\\:d"
    assert compose.escape("x,y;z[0]") == r"x\,y\;z\[0\]"
    assert compose.escape("it's") == r"it\\\'s"


def test_the_wait_is_trimmed_at_its_marks_and_sped_up_by_the_plan():
    graph = compose.filtergraph(LONG, FONT)
    assert "trim=start=0:end=30" in graph
    assert "trim=start=30:end=2430,setpts=(PTS-STARTPTS)/27" in graph
    assert "trim=start=2430:end=2490" in graph
    assert "concat=n=3:v=1:a=0" in graph


def test_a_sped_up_wait_is_labelled_with_its_factor():
    graph = compose.filtergraph(LONG, FONT)
    assert f"text={compose.speed_label(27)}" in graph and "fontfile=/fonts/Sans.ttf" in graph


def test_a_wait_played_in_real_time_carries_no_label():
    assert "drawtext" not in compose.filtergraph(SHORT, FONT)


def test_the_output_is_h264_at_1080p_and_the_last_argument_is_the_file():
    argv = compose.command("ffmpeg", compose.Path("in.webm"), compose.Path("out.mp4"), LONG, FONT)
    assert argv[argv.index("-i") + 1] == "in.webm"
    assert argv[argv.index("-c:v") + 1] == "libx264"
    assert f"scale={compose.WIDTH}:{compose.HEIGHT}" in argv[argv.index("-filter_complex") + 1]
    assert (compose.WIDTH, compose.HEIGHT) == (1920, 1080)
    assert argv[-1] == "out.mp4"


@pytest.fixture
def recording(tmp_path):
    (tmp_path / "rec.webm").write_bytes(b"webm")
    (tmp_path / "font.ttf").write_bytes(b"ttf")
    marks = tmp_path / "rec.marks.json"
    marks.write_text(json.dumps({"video": "rec.webm", "outcome": "finished",
                                 "wait_start": 30, "wait_end": 2430, "end": 2490}))
    return tmp_path, marks


def test_the_recording_is_found_beside_its_marks(recording):
    directory, marks = recording
    video, read = compose.read_marks(marks)
    assert video == directory / "rec.webm" and read == Marks(30, 2430, 2490)


def test_compose_returns_what_ffmpeg_returned(recording):
    directory, marks = recording
    status = compose.main(["--marks", str(marks), "--out", str(directory / "out.mp4"),
                           "--font", str(directory / "font.ttf"),
                           "--ffmpeg", shutil.which("false")])
    assert status == 1


def test_a_missing_font_stops_before_ffmpeg_starts(recording):
    directory, marks = recording
    with pytest.raises(SystemExit):
        compose.main(["--marks", str(marks), "--out", str(directory / "o.mp4"),
                      "--font", str(directory / "absent.ttf"), "--ffmpeg", shutil.which("true")])


def test_a_recording_that_cannot_fit_stops_with_a_usage_error(recording):
    directory, marks = recording
    with pytest.raises(SystemExit) as stopped:
        compose.main(["--marks", str(marks), "--out", str(directory / "o.mp4"),
                      "--font", str(directory / "font.ttf"), "--max-seconds", "60",
                      "--ffmpeg", shutil.which("true")])
    assert stopped.value.code == 2


def test_a_marks_file_naming_a_missing_recording_stops_before_ffmpeg_starts(recording):
    directory, marks = recording
    (directory / "rec.webm").unlink()
    with pytest.raises(SystemExit):
        compose.main(["--marks", str(marks), "--out", str(directory / "o.mp4"),
                      "--font", str(directory / "font.ttf"), "--ffmpeg", shutil.which("true")])
