# /// script
# requires-python = ">=3.11"
# dependencies = [
#   "imageio-ffmpeg>=0.6",
# ]
# ///
"""Read YanheKit v1.0 and v1.1 lecture folders with one small local adapter.

The adapter is intentionally read-only for status and query.  ``frame`` writes
only the requested JPEGs under the selected lecture folder and accepts the old
teacher recording name as a compatibility fallback.
"""
from __future__ import annotations

import argparse
import csv
from bisect import bisect_right
import math
from pathlib import Path
import re
import shutil
import subprocess
import sys


VAULT = Path(__file__).resolve().parents[4]
VIEWS = {"classroom": "教室", "screen": "屏幕"}
LEGACY_VIEWS = {"classroom": "教师", "screen": "屏幕"}


def read_json(path: Path, default=None):
    if not path.is_file():
        return default
    import json

    return json.loads(path.read_text(encoding="utf-8-sig"))


def clock(seconds: float) -> str:
    milliseconds = round(seconds * 1000)
    hours, rest = divmod(milliseconds, 3_600_000)
    minutes, rest = divmod(rest, 60_000)
    whole, _ = divmod(rest, 1000)
    return f"{hours:02}:{minutes:02}:{whole:02}"


def parse_time(value: str) -> float:
    try:
        result = sum(float(part) * 60**power for power, part in enumerate(reversed(value.split(":"))))
    except ValueError as error:
        raise argparse.ArgumentTypeError(f"Invalid time: {value}") from error
    if not math.isfinite(result) or result < 0:
        raise argparse.ArgumentTypeError(f"Invalid time: {value}")
    return result


def recording(lecture: Path, view: str) -> Path:
    current = lecture / f"录播-{VIEWS[view]}.mp4"
    if current.is_file():
        return current
    if view == "classroom":
        legacy = lecture / f"录播-{LEGACY_VIEWS[view]}.mp4"
        if legacy.is_file():
            return legacy
    return current


def timeline(lecture: Path, source: str) -> Path | None:
    candidates = {
        "transcript": [lecture / ".cache/transcript.tsv", lecture / "文字稿.txt"],
        "fast-transcript": [lecture / ".cache/fast-transcript.tsv", lecture / ".cache/subtitles.tsv"],
        "subtitles": [lecture / ".cache/subtitles.tsv", lecture / ".cache/fast-transcript.tsv"],
    }[source]
    return next((path for path in candidates if path.is_file()), None)


def read_tsv(path: Path):
    if path.suffix.lower() == ".txt":
        timestamp = re.compile(r"^\[(?:(\d+):)?(\d{2}):(\d{2})\]\s*(.*)$")
        rows = []
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            match = timestamp.match(line.strip())
            if not match:
                continue
            hours = int(match[1] or 0)
            start = hours * 3600 + int(match[2]) * 60 + int(match[3])
            rows.append((float(start), match[4]))
        for index, (start, text) in enumerate(rows):
            end = rows[index + 1][0] if index + 1 < len(rows) else start + 1
            yield start, end, text
        return
    with path.open(encoding="utf-8-sig", newline="") as stream:
        for row in csv.DictReader(stream, delimiter="\t"):
            try:
                start, end = float(row["start_s"]), float(row["end_s"])
            except (KeyError, TypeError, ValueError) as error:
                raise ValueError(f"Invalid transcript row in {path}: {row}") from error
            yield start, end, row.get("text", "")


def lecture_paths(paths: list[Path], latest: int | None = None) -> list[Path]:
    found = []
    for path in paths:
        course = read_json(path / "course.json")
        if isinstance(course, dict) and isinstance(course.get("lectures"), list):
            lectures = [entry for entry in course["lectures"] if not entry.get("dropped")]
            if latest:
                lectures = lectures[-latest:]
            found.extend(path / entry["id"] for entry in lectures)
        elif path.is_dir():
            found.append(path)
        else:
            raise ValueError(f"{path} is not a course or lecture folder")
    return found


def label(lecture: Path) -> str:
    return f"{lecture.parent.name}/{lecture.name}"


def holdings(lecture: Path, entry: dict | None = None) -> str:
    entry = entry or {}
    held = []
    if "duration_s" in entry:
        held.append(clock(float(entry["duration_s"])))
    if (path := timeline(lecture, "fast-transcript")):
        held.append(f"fast transcript ({sum(1 for _ in read_tsv(path))} segments)")
    slides = read_json(lecture / "slides/index.json", [])
    if isinstance(slides, list) and slides:
        held.append(f"{len(slides)} slides")
    for view in VIEWS:
        if recording(lecture, view).is_file():
            held.append(f"{view} video")
    if timeline(lecture, "transcript"):
        held.append("transcript")
    if (lecture / "笔记.md").is_file():
        held.append("notes")
    return ", ".join(held) or "nothing saved"


def status(paths: list[Path]):
    courses = paths or [path for path in sorted(Path(".").iterdir()) if (path / "course.json").is_file()]
    if not courses:
        raise ValueError("No course folders here; run `add` first")
    for course_path in courses:
        course = read_json(course_path / "course.json")
        if not isinstance(course, dict) or not isinstance(course.get("lectures"), list):
            raise ValueError(f"{course_path} is not a course folder")
        print(f"{course_path.name}: {course.get('term', '')}, {course.get('teacher', '')}, {len(course['lectures'])} lectures")
        active = [course_path / e["id"] for e in course["lectures"] if not e.get("dropped")]
        missing = sum(timeline(p, "fast-transcript") is None for p in active)
        print(f"Subtitle coverage: {len(active)-missing}/{len(active)} lectures, missing: {missing}")
        for entry in course["lectures"]:
            lecture = course_path / entry["id"]
            print(f"{label(lecture)}: {holdings(lecture, entry)}")


def slide_lines(lecture: Path, begin: float, shown: int):
    entries = read_json(lecture / "slides/index.json", [])
    if not isinstance(entries, list):
        return None, shown
    if any(not isinstance(row, dict) or row.get("time_s") in (None, "") for row in entries):
        return None, shown
    times = [float(row["time_s"]) for row in entries]
    current = bisect_right(times, begin) - 1
    if current > shown:
        return f"slides/{entries[current]['file']}", current
    return None, shown


def query(paths: list[Path], source: str, pattern: re.Pattern | None, start: float, end: float, latest: int | None):
    found = lecture_paths(paths, latest)
    matches = []
    missing = 0
    for lecture in found:
        path = timeline(lecture, source)
        if not path:
            missing += 1
            continue
        lines, shown = [], -1
        for begin, finish, text in read_tsv(path):
            if finish < start or begin > end or (pattern and not pattern.search(text)):
                continue
            slide, shown = slide_lines(lecture, begin, shown)
            if slide:
                lines.append(slide)
            lines.append(f"[{clock(begin)}] {text}")
        if lines:
            matches.append((lecture, lines))
    for number, (lecture, lines) in enumerate(matches):
        if number:
            print()
        print(label(lecture), *lines, sep="\n")
    if not matches:
        print(f"No matching segments in {len(found)} lecture(s)")
    print(f"{source} coverage: {len(found)-missing}/{len(found)} lectures, missing: {missing}")
    return missing


def ffmpeg_path() -> str:
    try:
        from imageio_ffmpeg import get_ffmpeg_exe

        return get_ffmpeg_exe()
    except ImportError:
        path = shutil.which("ffmpeg")
        if path:
            return path
        raise RuntimeError("ffmpeg is unavailable; run this script with uv")


def frame(lecture: Path, times: list[float], view: str):
    video = recording(lecture, view)
    if not video.is_file():
        old_name = f"录播-{LEGACY_VIEWS[view]}.mp4" if view == "classroom" else f"录播-{VIEWS[view]}.mp4"
        raise ValueError(f"{label(lecture)} has no {view} recording; checked 录播-{VIEWS[view]}.mp4 and {old_name}")
    output = (lecture / "frames").resolve()
    if output.is_relative_to(VAULT) or VAULT.is_relative_to(output) or output.parent != lecture.resolve():
        raise ValueError("Frame output must be outside the vault under the lecture directory")
    output.mkdir(parents=True, exist_ok=True)
    binary = ffmpeg_path()
    for value in times:
        ms = round(value * 1000) % 1000
        fraction = f".{ms:03}" if ms else ""
        path = output / f"{VIEWS[view]}-{clock(value).replace(':', '-')}{fraction}.jpg"
        part = path.with_name(path.stem + ".part" + path.suffix)
        if part.is_symlink():
            raise ValueError("Frame temporary output cannot be a link")
        subprocess.run(
            [binary, "-v", "error", "-y", "-ss", f"{value:.3f}", "-i", str(video),
             "-frames:v", "1", "-q:v", "2", "-update", "1", str(part)],
            check=True,
        )
        part.replace(path)
        print(f"{label(lecture)}: {path.relative_to(lecture.resolve()).as_posix()}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    state = commands.add_parser("status")
    state.add_argument("paths", nargs="*", type=Path)
    find = commands.add_parser("query")
    find.add_argument("paths", nargs="+", type=Path)
    find.add_argument("--latest", type=int)
    find.add_argument("--source", choices=("transcript", "fast-transcript", "subtitles"), default="transcript")
    find.add_argument("--fast-transcript", action="store_true")
    find.add_argument("-m", "--match", type=lambda value: re.compile(value, re.IGNORECASE))
    find.add_argument("--start", type=parse_time, default=0)
    find.add_argument("--end", type=parse_time, default=math.inf)
    snap = commands.add_parser("frame")
    snap.add_argument("lecture", type=Path)
    snap.add_argument("times", nargs="+", type=parse_time)
    snap.add_argument("--view", choices=tuple(VIEWS), default="classroom")
    args = parser.parse_args()
    if args.command == "status":
        status(args.paths)
    elif args.command == "query":
        source = "fast-transcript" if args.fast_transcript else args.source
        query(args.paths, source, args.match, args.start, args.end, args.latest)
    else:
        frame(args.lecture.resolve(), args.times, args.view)
    return 0


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    try:
        raise SystemExit(main())
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        print(str(error), file=sys.stderr)
        raise SystemExit(2) from None
