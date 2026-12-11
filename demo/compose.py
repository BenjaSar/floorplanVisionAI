"""Cut a recording to its plan: real time, then the sped-up wait, then real time.

    python -m demo.compose --marks out/demo.marks.json --font /path/to/font.ttf \
        --out out/demo.mp4

The wait carries a "×N" label for as long as it plays, so a viewer is never
shown a sped-up run as if it were real time.
"""

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import List

from .timeline import DoesNotFit, Marks, Plan, plan

DEFAULT_MAX_SECONDS = 180  # the length asked for the demo: 3:00
WIDTH, HEIGHT, FPS = 1920, 1080, 30
LABEL_SIZE = 64
LABEL_MARGIN = 40


def escape(value: str) -> str:
    """A filter option value, escaped for both levels ffmpeg parses it at.

    First as an option value (`\\ ' :` are special), then as part of the
    filtergraph (`\\ ' [ ] , ;` are special) -- ffmpeg-filters(1), "Notes on
    filtergraph escaping".
    """
    option = re.sub(r"([\\':])", r"\\\1", value)
    return re.sub(r"([\\'\[\],;])", r"\\\1", option)


def speed_label(speed: int) -> str:
    return f"×{speed}"


def filtergraph(cut: Plan, font: Path) -> str:
    marks = cut.marks
    wait = f"setpts=(PTS-STARTPTS)/{cut.speed}"
    if cut.speed > 1:
        wait += (
            f",drawtext=fontfile={escape(str(font))}:text={escape(speed_label(cut.speed))}"
            f":fontsize={LABEL_SIZE}:fontcolor=white:box=1:boxcolor=black@0.6:boxborderw=16"
            f":x=w-tw-{LABEL_MARGIN}:y={LABEL_MARGIN}"
        )
    return ";".join([
        f"[0:v]trim=start=0:end={marks.wait_start},setpts=PTS-STARTPTS[before]",
        f"[0:v]trim=start={marks.wait_start}:end={marks.wait_end},{wait}[wait]",
        f"[0:v]trim=start={marks.wait_end}:end={marks.end},setpts=PTS-STARTPTS[after]",
        f"[before][wait][after]concat=n=3:v=1:a=0,"
        f"scale={WIDTH}:{HEIGHT},fps={FPS},format=yuv420p[out]",
    ])


def command(ffmpeg: str, video: Path, out: Path, cut: Plan, font: Path) -> List[str]:
    return [
        ffmpeg, "-hide_banner", "-loglevel", "warning", "-y",
        "-i", str(video),
        "-filter_complex", filtergraph(cut, font),
        "-map", "[out]",
        "-c:v", "libx264", "-preset", "medium", "-crf", "18",
        "-movflags", "+faststart",
        str(out),
    ]


def read_marks(path: Path) -> tuple:
    """The recording a marks file names, resolved beside it, and its marks."""
    record = json.loads(Path(path).read_text())
    marks = Marks(**{key: float(record[key]) for key in ("wait_start", "wait_end", "end")})
    return Path(path).parent / record["video"], marks


def default_ffmpeg() -> str:
    import imageio_ffmpeg

    return imageio_ffmpeg.get_ffmpeg_exe()


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--marks", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--font", type=Path, required=True,
                        help="a TrueType font for the speed label (ffmpeg's drawtext needs a file)")
    parser.add_argument("--max-seconds", type=float, default=DEFAULT_MAX_SECONDS)
    parser.add_argument("--ffmpeg", help="ffmpeg binary; defaults to imageio-ffmpeg's")
    args = parser.parse_args(argv)

    if not args.font.is_file():
        parser.error(f"no font file at {args.font}")
    video, marks = read_marks(args.marks)
    if not video.is_file():
        parser.error(f"the marks file names {video}, which does not exist")
    try:
        cut = plan(marks, args.max_seconds)
    except DoesNotFit as exc:
        parser.error(str(exc))
    print(f"speed ×{cut.speed}, cut length {cut.duration:.1f} s", file=sys.stderr)
    return subprocess.run(command(args.ffmpeg or default_ffmpeg(), video, args.out, cut,
                                  args.font)).returncode


if __name__ == "__main__":
    sys.exit(main())
