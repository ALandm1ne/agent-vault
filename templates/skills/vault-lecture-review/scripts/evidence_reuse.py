# /// script
# requires-python = ">=3.11"
# dependencies = ["pypdf>=5"]
# ///
"""Find reusable content checks in existing course Findings JSON records.

Read-only: content coverage is not current platform status or task completion.
"""
import argparse
from datetime import date
import hashlib
import json
from pathlib import Path
import sys

SCHEMA = "lecture-evidence-reuse/v1"


def digest(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def load(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def validate_query(q):
    if not isinstance(q["identity"], dict) or any(not isinstance(q["identity"].get(k), str) or not q["identity"][k].strip()
            for k in ("platform", "course", "term", "lecture")):
        raise ValueError("identity requires platform, course, term and lecture")
    if q["unit"] not in {"page", "cue"} or type(q["total"]) is not int or q["total"] < 1:
        raise ValueError("unit must be page/cue and total must be a positive integer")
    if not isinstance(q["kind"], str) or not q["kind"].strip():
        raise ValueError("kind must name the actual check, e.g. action-information")
    if not Path(q["source"]).is_absolute():
        raise ValueError("source must be an absolute path")
    source = Path(q["source"])
    if q["unit"] == "cue" and source.suffix.lower() == ".tsv":
        from transcript_chunks import load_transcript
        actual_total = load_transcript(source)[0]["cue_count"]
    elif q["unit"] == "page" and source.suffix.lower() == ".pdf":
        from pypdf import PdfReader
        actual_total = len(PdfReader(source).pages)
    else:
        raise ValueError("Automatic reuse supports TSV cues or PDF pages only")
    if q["total"] != actual_total:
        raise ValueError("Requested total differs from actual source length")


def ranges(value, total):
    if not isinstance(value, list) or not value:
        raise ValueError("covered_ranges must explicitly list reviewed inclusive ranges")
    for item in value:
        if not isinstance(item, list) or len(item) != 2 or any(type(n) is not int for n in item) or not 1 <= item[0] <= item[1] <= total:
            raise ValueError("Invalid coverage range")
    return value


def make_check(q, coverage, checked_on, evidence, locator, unresolved):
    validate_query(q)
    date.fromisoformat(checked_on)
    if not locator.strip():
        raise ValueError("Evidence locator is required")
    if not isinstance(unresolved, list) or any(not isinstance(s, str) or not s.strip() for s in unresolved):
        raise ValueError("unresolved must explicitly list review gaps, or [] when none remain")
    return {"schema": SCHEMA, "identity": q["identity"], "kind": q["kind"],
        "source": {"path": str(Path(q["source"]).resolve()), "sha256": digest(q["source"])},
        "unit": q["unit"], "total": q["total"], "covered_ranges": ranges(coverage, q["total"]),
        "checked_on": checked_on, "unresolved": unresolved,
        "evidence": [{"path": str(evidence.resolve()), "sha256": digest(evidence), "locator": locator}]}


def find_reuse(root, q):
    validate_query(q)
    actual = digest(q["source"])
    accepted, rejected, covered = [], [], []
    legacy = 0
    for record in sorted(root.rglob("*Findings*.json")):
        try:
            data = load(record)
            checks = data.get("reuse_checks")
            if checks is None:
                legacy += 1
                continue
            if not isinstance(checks, list):
                raise ValueError("reuse_checks must be an array")
        except (OSError, ValueError, AttributeError) as error:
            rejected.append({"record": str(record), "reason": str(error)})
            continue
        for index, check in enumerate(checks):
            try:
                if not isinstance(check, dict):
                    raise ValueError("Check must be an object")
                if check.get("identity") != q["identity"] or check.get("kind") != q["kind"]:
                    continue
                if check.get("schema") != SCHEMA or check.get("unit") != q["unit"] or check.get("total") != q["total"]:
                    raise ValueError("Schema or coverage unit/total differs")
                source = check["source"]
                if source["sha256"] != actual or digest(source["path"]) != actual:
                    raise ValueError("Source hash changed")
                date.fromisoformat(check["checked_on"])
                if check.get("unresolved") != []:
                    raise ValueError("Check has unresolved issues or no explicit resolution state")
                if not check.get("evidence"):
                    raise ValueError("Missing evidence")
                for e in check["evidence"]:
                    if not e["locator"].strip() or digest(e["path"]) != e["sha256"]:
                        raise ValueError("Evidence missing, changed or unlocatable")
                intervals = ranges(check["covered_ranges"], q["total"])
                covered.extend(intervals)
                accepted.append({"record": str(record), "check_index": index,
                                 "checked_on": check["checked_on"], "covered_ranges": intervals})
            except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
                rejected.append({"record": str(record), "check_index": index, "reason": str(error)})
    merged = []
    for start, end in sorted(covered):
        if merged and start <= merged[-1][1] + 1:
            merged[-1][1] = max(end, merged[-1][1])
        else:
            merged.append([start, end])
    missing, cursor = [], 1
    for start, end in merged:
        if cursor < start:
            missing.append([cursor, start - 1])
        cursor = end + 1
    if cursor <= q["total"]:
        missing.append([cursor, q["total"]])
    return {"reusable_content": not missing, "source_sha256": actual, "covered_ranges": merged,
        "missing_ranges": missing, "accepted": accepted, "rejected": rejected, "legacy_records": legacy,
        "boundary": "Content evidence only; verify current task/writeback and newer notices separately"}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest="command", required=True)
    find = sub.add_parser("find")
    find.add_argument("--root", type=Path, required=True)
    draft = sub.add_parser("make-check")
    draft.add_argument("--ranges", required=True, help='JSON inclusive ranges, e.g. [[1,20]]')
    draft.add_argument("--checked-on", required=True)
    draft.add_argument("--evidence", type=Path, required=True)
    draft.add_argument("--locator", required=True)
    draft.add_argument("--unresolved", required=True, help='JSON array of review gaps; explicitly use [] only when none remain')
    for cmd in (find, draft):
        cmd.add_argument("--query", type=Path, required=True)
    a = p.parse_args()
    try:
        q = load(a.query)
        if a.command == "find" and not a.root.is_dir():
            raise ValueError("Course root does not exist")
        result = find_reuse(a.root, q) if a.command == "find" else make_check(q, json.loads(a.ranges), a.checked_on, a.evidence, a.locator, json.loads(a.unresolved))
        print(json.dumps(result, ensure_ascii=False))
        return 0
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(json.dumps({"status": "error", "message": str(error)}, ensure_ascii=False), file=sys.stderr)
        return 2


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    raise SystemExit(main())
