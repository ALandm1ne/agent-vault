# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""Read bounded, version-pinned chunks from YanheKit/BCut TSV transcripts.

This helper only delivers text. It never records review completion or findings.
The character budget covers rendered subtitle lines, excluding JSON metadata.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import math
from pathlib import Path
import sys


def load_transcript(path: Path) -> tuple[dict, list[str]]:
    path = path.resolve()
    if path.suffix.lower() != ".tsv":
        raise ValueError("Expected an original YanheKit/BCut .tsv transcript")
    raw = path.read_bytes()
    reader = csv.DictReader(io.StringIO(raw.decode("utf-8-sig"), newline=""), delimiter="\t", strict=True)
    fields = reader.fieldnames or []
    if len(fields) != len(set(fields)) or not {"start_s", "end_s", "text"} <= set(fields):
        raise ValueError("TSV requires start_s, end_s and text columns")
    lines = []
    previous_start = -1.0
    for cue, row in enumerate(reader, 1):
        if None in row or any(value is None for value in row.values()):
            raise ValueError(f"Malformed TSV record at cue {cue}")
        try:
            start, end = float(row["start_s"]), float(row["end_s"])
        except ValueError as error:
            raise ValueError(f"Invalid timestamp at cue {cue}") from error
        if not (math.isfinite(start) and math.isfinite(end) and 0 <= start <= end and start >= previous_start):
            raise ValueError(f"Invalid or unordered timestamp at cue {cue}")
        previous_start = start
        lines.append(f'[{cue} | {row["start_s"]}–{row["end_s"]} s] {row["text"]}\n')
    if not lines:
        raise ValueError("Transcript contains no cues")
    return {
        "source": str(path),
        "sha256": hashlib.sha256(raw).hexdigest(),
        "cue_count": len(lines),
        "rendered_chars": sum(map(len, lines)),
    }, lines


def read_chunk(path: Path, *, sha256: str, start_cue: int = 1,
               max_chars: int = 6000, context_cues: int = 2) -> dict:
    metadata, lines = load_transcript(path)
    if sha256 != metadata["sha256"]:
        raise ValueError("Source changed or hash differs; inspect it again before continuing")
    if not 1 <= start_cue <= len(lines):
        raise ValueError(f"start-cue must be between 1 and {len(lines)}")
    if max_chars < 1 or context_cues < 0:
        raise ValueError("max-chars must be positive and context-cues nonnegative")

    # Preceding cues are explicitly separate from new coverage. Following cues
    # arrive as core text in the next chunk, with this boundary repeated there.
    first = start_cue - 1
    context_start = max(0, first - context_cues)
    size = sum(map(len, lines[context_start:first]))
    end = first
    while end < len(lines) and size + len(lines[end]) <= max_chars:
        size += len(lines[end])
        end += 1
    if end == first:
        minimum = size + len(lines[first])
        raise ValueError(f"Cue plus requested context needs {minimum} characters; increase --max-chars or reduce --context-cues")
    return {
        **metadata,
        "core_cues": [start_cue, end],
        "context_cues": [context_start + 1, first] if context_start < first else None,
        "next_cue": end + 1 if end < len(lines) else None,
        "text": "".join(lines[context_start:end]),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    inspect = commands.add_parser("inspect", help="Print identity and counts without transcript text")
    inspect.add_argument("--file", required=True, type=Path)
    read = commands.add_parser("read", help="Print one bounded chunk; next_cue is a delivery cursor, not review evidence")
    read.add_argument("--file", required=True, type=Path)
    read.add_argument("--sha256", required=True)
    read.add_argument("--start-cue", type=int, default=1)
    read.add_argument("--max-chars", type=int, default=6000)
    read.add_argument("--context-cues", type=int, default=2)
    args = parser.parse_args()
    try:
        if args.command == "inspect":
            result, _ = load_transcript(args.file)
        else:
            result = read_chunk(args.file, sha256=args.sha256, start_cue=args.start_cue,
                                max_chars=args.max_chars, context_cues=args.context_cues)
        print(json.dumps(result, ensure_ascii=False))
        return 0
    except (OSError, UnicodeError, ValueError, csv.Error) as error:
        print(json.dumps({"status": "error", "message": str(error)}, ensure_ascii=False), file=sys.stderr)
        return 2


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    raise SystemExit(main())
