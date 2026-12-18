"""Summarize local rollout usage without loading messages, images or tool logs.

Prefer unique per-response usage. Legacy cumulative snapshots yield a lower
bound excluding the unknown first baseline and any counter resets. No prices.
"""
import argparse
import json
from pathlib import Path
import sys

FIELDS = ("input_tokens", "cached_input_tokens", "output_tokens")


def records(path):
    with path.open(encoding="utf-8") as stream:
        for line in stream:
            yield json.loads(line)


def usage_values(value):
    out = {k: value[k] for k in FIELDS}
    if any(type(n) is not int or n < 0 for n in out.values()) or out["cached_input_tokens"] > out["input_tokens"]:
        raise ValueError("Invalid token counters")
    return out


def summarize(paths, rework=None):
    calls, snapshots, issues = {}, {}, []
    threads_with_calls = set()
    observed_threads = set()
    for path in dict.fromkeys(Path(p).resolve() for p in paths):
        thread, model = None, "unknown"
        for item in records(path):
            p = item.get("payload", {})
            kind = item.get("type")
            if kind == "session_meta":
                thread = p.get("id")
                if thread:
                    observed_threads.add(thread)
            elif kind == "turn_context":
                model = p.get("model") or "unknown"
            elif kind == "token_usage_record":
                # Forked history from another thread is not this worker's usage.
                if p.get("thread_id") != thread:
                    continue
                key = p.get("response_id")
                if not key:
                    issues.append("Per-call record missing response_id")
                    continue
                value = usage_values(p["usage"])
                row = {"thread_id": thread, "model": model, **value}
                if key in calls and calls[key] != row:
                    raise ValueError(f"Conflicting usage for response_id {key}")
                calls[key] = row
                threads_with_calls.add(thread)
            elif kind == "event_msg" and p.get("type") == "token_count" and thread:
                value = (p.get("info") or {}).get("total_token_usage")
                if value:
                    snapshots.setdefault(thread, []).append((item.get("timestamp", ""), model, usage_values(value)))
    rows = list(calls.values())
    lower_bound_threads = []
    for thread, samples in snapshots.items():
        if thread in threads_with_calls:
            continue
        lower_bound_threads.append(thread)
        previous = None
        for _, model, value in sorted(samples, key=lambda x: x[0]):
            if previous is not None:
                delta = {k: value[k] - previous[k] for k in FIELDS}
                if any(v < 0 for v in delta.values()) or delta["cached_input_tokens"] > delta["input_tokens"]:
                    issues.append(f"Counter reset/inconsistent delta in {thread}; interval excluded")
                else:
                    rows.append({"thread_id": thread, "model": model, **delta})
            previous = value
    def totals(items):
        value = {k: sum(r[k] for r in items) for k in FIELDS}
        value["fresh_input_tokens"] = value["input_tokens"] - value["cached_input_tokens"]
        return value
    if rework is not None and (not isinstance(rework, dict) or any(not isinstance(v, str) or not v.strip() for v in rework.values())):
        raise ValueError("Rework annotations must map response_id to a nonempty reason")
    marked = set(rework or {}) & calls.keys()
    return {"unique_calls": len(calls), "totals": totals(rows),
        "by_model": {m: totals([r for r in rows if r["model"] == m]) for m in sorted({r['model'] for r in rows})},
        "lower_bound_threads": lower_bound_threads, "issues": issues,
        "unmetered_threads": sorted(observed_threads - threads_with_calls - snapshots.keys()),
        "rework": None if rework is None else {"annotated_calls": len(marked),
            "totals": totals([calls[k] for k in marked]), "unmatched_ids": sorted(set(rework) - calls.keys())},
        "note": "Input includes cached input; reasoning output is not added again. Rework requires explicit annotations; no fee estimate."}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("rollouts", nargs="+", type=Path)
    p.add_argument("--rework", type=Path, help="JSON map of response_id to observed rework reason")
    a = p.parse_args()
    try:
        annotations = json.loads(a.rework.read_text(encoding="utf-8-sig")) if a.rework else None
        print(json.dumps(summarize(a.rollouts, annotations), ensure_ascii=False))
        return 0
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(json.dumps({"status": "error", "message": str(error)}, ensure_ascii=False), file=sys.stderr)
        return 2


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    raise SystemExit(main())
