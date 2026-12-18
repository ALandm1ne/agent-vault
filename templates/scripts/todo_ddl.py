"""Validate structured Markdown tasks and regenerate only the DDL overview.

The Markdown course details are the sole task store. This tool checks structure
and date arithmetic; it cannot verify assignment identity or source freshness.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import difflib
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
import os
from pathlib import Path
import re
import stat
import sys
import tempfile
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


ROOT = Path(__file__).resolve().parents[2]
DEFAULT_FILE = ROOT / "To-Do-List.md"
IDENTIFIER = r"[a-z0-9]+(?:-[a-z0-9]+)*"
TASK_START = re.compile(rf"<!-- task:({IDENTIFIER}) -->")
SOURCE = re.compile(rf"<!-- source:({IDENTIFIER}) -->")
SOURCE_REFS = re.compile(r"<!-- sources: (.+) -->")
FIELDS = {"截止", "提交", "渠道截止", "提醒", "详情", "免列", "项目", "置顶"}
STATUSES = {"待提交", "已提交", "待核实"}
DATE_PATTERN = r"\d{4}-\d{2}-\d{2}"
BEGIN = b"<!-- ddl:begin -->"
END = b"<!-- ddl:end -->"


class ValidationError(ValueError):
    """Unsafe or ambiguous input; no output should be written."""


@dataclass(frozen=True)
class Deadline:
    raw: str
    start: date | None
    end: date | None
    clock: time | None = None

    def key(self) -> tuple[date, time]:
        return self.start or date.max, self.clock or time.min

    def display(self) -> str:
        return self.raw.replace("..", "—")


@dataclass(frozen=True)
class Task:
    id: str
    course: str
    title: str
    content_done: bool
    deadline: Deadline
    submissions: dict[str, str]
    channel_deadlines: dict[str, Deadline]
    sources: tuple[str, ...]
    reminder: str = ""
    exemption: str = ""
    project: str = ""
    pin: str = ""
    detail: str = ""

    def is_open(self) -> bool:
        return not self.exemption and not (
            self.content_done and all(s == "已提交" for s in self.submissions.values())
        )

    def pending_deadlines(self) -> list[tuple[str, Deadline]]:
        pending = [
            (channel, self.channel_deadlines.get(channel, self.deadline))
            for channel, status in self.submissions.items()
            if status != "已提交"
        ]
        # Submitted work with an unchecked content box still needs review.
        return sorted(pending or [("", self.deadline)], key=lambda item: item[1].key())


@dataclass(frozen=True)
class Document:
    tasks: tuple[Task, ...]
    source_ids: frozenset[str]
    body_start: int
    body_end: int
    newline: bytes


def parse_date(value: str) -> date:
    if not re.fullmatch(DATE_PATTERN, value):
        raise ValidationError(f"日期须为 YYYY-MM-DD：{value!r}")
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise ValidationError(f"无效日期：{value!r}") from exc


def parse_deadline(value: str) -> Deadline:
    if value == "待确认":
        return Deadline(value, None, None)
    if ".." in value:
        parts = value.split("..")
        if len(parts) != 2:
            raise ValidationError(f"无效日期范围：{value!r}")
        start, end = map(parse_date, parts)
        if end < start:
            raise ValidationError(f"日期范围终点早于起点：{value!r}")
        return Deadline(value, start, end)
    if not re.fullmatch(rf"{DATE_PATTERN}(?: \d{{2}}:\d{{2}})?", value):
        raise ValidationError(f"无效截止时间：{value!r}")
    day = parse_date(value[:10])
    try:
        # Some Python versions normalize ISO 24:00 to 00:00 without advancing
        # the date. Reject it so a supplied deadline cannot silently move a day.
        clock = time(int(value[11:13]), int(value[14:16])) if len(value) > 10 else None
    except ValueError as exc:
        raise ValidationError(f"无效时刻：{value!r}") from exc
    return Deadline(value, day, day, clock)


def parse_pairs(value: str, field: str) -> dict[str, str]:
    result: dict[str, str] = {}
    for pair in value.split("；"):
        if pair.count("=") != 1:
            raise ValidationError(f"{field}须使用 渠道=值，并以中文分号分隔：{value!r}")
        channel, item = (part.strip() for part in pair.split("=", 1))
        if not channel or not item or channel in result:
            raise ValidationError(f"{field}的渠道为空、重复或缺少值：{pair!r}")
        result[channel] = item
    return result


def parse_task(task_id: str, course: str, lines: list[str]) -> Task:
    lines = [line for line in lines if line.strip()]
    if not course:
        raise ValidationError(f"任务 {task_id} 前缺少三级课程标题（###）")
    if not lines:
        raise ValidationError(f"任务 {task_id} 没有正文")
    title = re.fullmatch(r"- \[([ xX])\] \*\*(.+)\*\*", lines[0])
    if not title or not title[2].strip():
        raise ValidationError(f"任务 {task_id} 须以单个加粗标题复选框开始")
    fields: dict[str, str] = {}
    sources: tuple[str, ...] | None = None
    for line in lines[1:]:
        refs = SOURCE_REFS.fullmatch(line)
        if refs:
            if sources is not None:
                raise ValidationError(f"任务 {task_id} 的 sources 重复")
            sources = tuple(part.strip() for part in refs[1].split(","))
            if not sources or any(not re.fullmatch(IDENTIFIER, item) for item in sources):
                raise ValidationError(f"任务 {task_id} 的来源 ID 无效")
            if len(set(sources)) != len(sources):
                raise ValidationError(f"任务 {task_id} 的来源引用重复")
            continue
        field = re.fullmatch(r"  - ([^：]+)：(.+)", line)
        if not field or field[1] not in FIELDS:
            raise ValidationError(f"任务 {task_id} 含无法识别的字段或正文：{line!r}")
        if field[1] in fields:
            raise ValidationError(f"任务 {task_id} 的 {field[1]} 字段重复")
        fields[field[1]] = field[2].strip()
        if not fields[field[1]]:
            raise ValidationError(f"任务 {task_id} 的 {field[1]} 字段为空")
    if not {"截止", "提交"} <= fields.keys() or sources is None:
        raise ValidationError(f"任务 {task_id} 缺少 截止、提交 或 sources")
    submissions = {} if fields["提交"] == "无需另交" else parse_pairs(fields["提交"], "提交")
    if any(status not in STATUSES for status in submissions.values()):
        raise ValidationError(f"任务 {task_id} 含未知提交状态")
    channel_deadlines = {
        channel: parse_deadline(value)
        for channel, value in parse_pairs(fields["渠道截止"], "渠道截止").items()
    } if "渠道截止" in fields else {}
    if not channel_deadlines.keys() <= submissions.keys():
        raise ValidationError(f"任务 {task_id} 的渠道截止引用了不存在的提交渠道")
    exemption = fields.get("免列", "")
    if exemption:
        evidence = re.fullmatch(rf"({DATE_PATTERN})\s+.*用户(.+)", exemption)
        if not evidence or not evidence[2].strip(" ：:；;"):
            raise ValidationError(f"任务 {task_id} 的免列须有日期、用户授权和具体原因")
        parse_date(evidence[1])
    pin = fields.get("置顶", "")
    if pin:
        evidence = re.fullmatch(rf"({DATE_PATTERN})\s+.*用户(.+)", pin)
        if not evidence or not evidence[2].strip(" ：:；;"):
            raise ValidationError(f"任务 {task_id} 的置顶须有日期、用户授权和具体原因")
        parse_date(evidence[1])
    return Task(
        task_id, course, title[2], title[1].lower() == "x",
        parse_deadline(fields["截止"]), submissions, channel_deadlines, sources,
        fields.get("提醒", ""), exemption, fields.get("项目", ""), pin,
        fields.get("详情", ""),
    )


def parse_document(data: bytes) -> Document:
    try:
        data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ValidationError("文件必须为 UTF-8（可带 BOM）") from exc
    begin = list(re.finditer(rb"(?m)^(?:\xef\xbb\xbf)?<!-- ddl:begin -->\r?\n", data))
    end = list(re.finditer(rb"(?m)^<!-- ddl:end -->(?:\r?\n|$)", data))
    if (len(begin) != 1 or len(end) != 1 or begin[0].end() > end[0].start()
            or len(re.findall(rb"<!--\s*/?ddl\b", data, re.IGNORECASE)) != 2):
        raise ValidationError("须有且仅有一组独占行的 <!-- ddl:begin --> / <!-- ddl:end -->")
    start, stop = begin[0].end(), end[0].start()
    if re.search(rb"<!--\s*/?(?:task|source|sources|schedule)\b", data[start:stop], re.IGNORECASE):
        raise ValidationError("生成区内不能保存任务、来源或日程标记；请放回课程详情")
    newline = b"\r\n" if begin[0][0].endswith(b"\r\n") else b"\n"
    outside = (data[:begin[0].start()] + b"\n" + data[end[0].end():]).decode("utf-8-sig")
    tasks: list[Task] = []
    source_ids: set[str] = set()
    task_ids: set[str] = set()
    course = ""
    current: str | None = None
    body: list[str] = []
    in_schedule = False
    in_maintenance = False
    for line in outside.splitlines():
        if line == "<!-- agent-maintained:begin -->":
            if in_maintenance:
                raise ValidationError("Agent 维护折叠区不得嵌套")
            in_maintenance = True
            continue
        if line == "<!-- agent-maintained:end -->":
            if not in_maintenance:
                raise ValidationError("Agent 维护折叠区缺少起点")
            in_maintenance = False
            continue
        if in_maintenance:
            if not line.startswith(">"):
                raise ValidationError("Agent 维护折叠区每行必须保留引用前缀")
            line = line[2:] if line.startswith("> ") else line[1:]
        if re.search(r"<!--\s*/?schedule\b", line, re.IGNORECASE):
            if current is not None:
                raise ValidationError(f"任务 {current} 内不能使用 schedule 排除区")
            if line == "<!-- schedule:begin -->":
                if in_schedule:
                    raise ValidationError("schedule 排除区不得嵌套")
                in_schedule = True
            elif line == "<!-- schedule:end -->":
                if not in_schedule:
                    raise ValidationError("发现没有起点的 schedule:end 标记")
                in_schedule = False
            else:
                raise ValidationError(f"日程排除标记格式错误：{line!r}")
            continue
        opener = TASK_START.fullmatch(line)
        if opener:
            if in_schedule:
                raise ValidationError(f"任务 {opener[1]} 不能隐藏在 schedule 排除区内")
            if current is not None or opener[1] in task_ids:
                raise ValidationError(f"任务嵌套或 ID 重复：{opener[1]}")
            current = opener[1]
            task_ids.add(current)
            body = []
        elif line == "<!-- /task -->":
            if current is None:
                raise ValidationError("发现没有起点的 /task 标记")
            tasks.append(parse_task(current, course, body))
            current = None
        elif re.search(r"<!--\s*/?task\b", line, re.IGNORECASE):
            raise ValidationError(f"任务标记格式错误：{line!r}")
        elif current is not None:
            body.append(line)
        else:
            if (not in_schedule and re.match(
                    r"^[ \t]*(?:>[ \t]*)*(?:[-+*]|\d+[.)])[ \t]+\[ \](?:[ \t]+|$)", line)):
                raise ValidationError(f"未勾选事项必须进入 task 块或明确的日程区：{line!r}")
            heading = re.fullmatch(r"### (.+)", line)
            if heading:
                course = heading[1].strip()
            matches = list(SOURCE.finditer(line))
            if len(matches) != len(re.findall(r"<!--\s*/?source\b", line, re.IGNORECASE)):
                raise ValidationError(f"来源登记标记格式错误：{line!r}")
            for match in matches:
                if match[1] in source_ids:
                    raise ValidationError(f"来源登记 ID 重复：{match[1]}")
                source_ids.add(match[1])
            if re.search(r"<!--\s*/?sources\b", line, re.IGNORECASE):
                raise ValidationError("sources 引用必须位于 task 块内")
            orphan = re.fullmatch(r"  - ([^：]+)：.*", line)
            if orphan and orphan[1] in FIELDS:
                raise ValidationError(f"任务字段在 task 块之外：{line!r}")
    if in_maintenance:
        raise ValidationError("Agent 维护折叠区缺少终点")
    if current is not None:
        raise ValidationError(f"任务 {current} 缺少 /task 结束标记")
    if in_schedule:
        raise ValidationError("schedule 排除区缺少结束标记")
    if not tasks:
        raise ValidationError("未找到结构化任务；拒绝生成空速览")
    for task in tasks:
        unknown = set(task.sources) - source_ids
        if unknown:
            raise ValidationError(f"任务 {task.id} 引用了未登记来源：{', '.join(sorted(unknown))}")
    return Document(tuple(tasks), frozenset(source_ids), start, stop, newline)


def table_escape(text: str) -> str:
    return re.sub(r"(?<!\\)\|", r"\\|", text).replace("\r\n", "\n").replace("\r", "\n").replace("\n", "<br>")


def render_row(task: Task, as_of: date) -> str:
    pending = task.pending_deadlines()
    deadline = pending[0][1].display()
    notes = ["内容已完成" if task.content_done else "内容未确认完成"]
    notes.append("；".join(f"{channel}：{status}" for channel, status in task.submissions.items()) or "无需另交")
    if any(item.end is not None and item.end < as_of for _, item in pending):
        notes.append("逾期未结")
    if task.channel_deadlines:
        notes.append("各未结渠道截止：" + "；".join(
            f"{channel} {item.display()}" if channel else item.display()
            for channel, item in pending
        ))
    if task.reminder:
        notes.append(task.reminder)
    course_label = task.course + (f" · {task.project}" if task.project else "")
    course = f"[[#{task.course}|{course_label}]]"
    return "| " + " | ".join(table_escape(cell) for cell in (
        deadline, course, task.title, "；".join(notes),
    )) + " |"


def render_table(tasks: list[Task], as_of: date) -> list[str]:
    rows = ["| 截止 | 课程 | 事项 | 状态与提醒 |", "|:---|:---|:---|:---|"]
    rows.extend(render_row(task, as_of) for task in tasks)
    if not tasks:
        rows.append("| — | — | 暂无事项 | — |")
    return rows


def render_overview(document: Document, as_of: date) -> str:
    boundary = as_of + timedelta(days=7)
    far_start = boundary + timedelta(days=1)
    tasks = sorted((t for t in document.tasks if t.is_open()), key=lambda t: (t.pending_deadlines()[0][1].key(), t.id))
    near: list[Task] = []
    far: list[Task] = []
    unknown: list[Task] = []
    pinned: list[Task] = []
    for task in tasks:
        if task.pin:
            pinned.append(task)
            continue
        first = task.pending_deadlines()[0][1]
        (unknown if first.start is None else near if first.start <= boundary else far).append(task)
    lines = [
        "", f"　　时间分组基准：{as_of}；一周内含 {boundary} 当日。此日期不代表来源已实时核查。",
        *(["", "### 置顶事项", "", *render_table(pinned, as_of)] if pinned else []),
        "", "### 日期待确认", "", *render_table(unknown, as_of), "",
        "### 日期或日期范围已明确", "", *render_table(near, as_of), "",
        f"> [!info]- 一周后的 DDL（{far_start} 起）", ">",
        *(f"> {line}" for line in render_table(far, as_of)), ">", "",
    ]
    return "\n".join(lines)


def regenerate(data: bytes, as_of: date) -> tuple[bytes, Document]:
    document = parse_document(data)
    body = render_overview(document, as_of).encode("utf-8").replace(b"\n", document.newline)
    return data[:document.body_start] + body + data[document.body_end:], document


def atomic_write(path: Path, expected: bytes, replacement: bytes) -> None:
    """Compare immediately before replace; this is not an exclusive editor lock."""
    temp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp", delete=False) as handle:
            temp_path = Path(handle.name)
            handle.write(replacement)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temp_path, stat.S_IMODE(path.stat().st_mode))
        if path.read_bytes() != expected:
            raise ValidationError("文件在读取后发生变化；已拒绝覆盖，请重新检查")
        os.replace(temp_path, path)
        temp_path = None
    finally:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)


def singapore_today() -> date:
    try:
        local_tz = ZoneInfo("Asia/Singapore")
    except ZoneInfoNotFoundError:
        local_tz = timezone(timedelta(hours=8))
    return datetime.now(local_tz).date()


def task_spans(data: bytes) -> dict[str, tuple[int, int]]:
    parse_document(data)
    pattern = rb"(?m)^(?P<quote>(?:> )?)<!-- task:(?P<id>" + IDENTIFIER.encode() + rb") -->\r?\n.*?^(?P=quote)<!-- /task -->(?:\r?\n|$)"
    return {m["id"].decode(): m.span() for m in re.finditer(pattern, data, re.DOTALL)}


def edit_task(data: bytes, task_id: str, block: bytes, *, expected_sha256: str,
              as_of: date, after_task: str | None = None, course: str | None = None) -> bytes:
    """Replace/insert one identified block; derive the overview in the same write."""
    if hashlib.sha256(data).hexdigest() != expected_sha256:
        raise ValidationError("待办版本已变化；请重读任务与证据后重试")
    original = parse_document(data)
    spans = task_spans(data)
    if not re.fullmatch(IDENTIFIER, task_id):
        raise ValidationError("无效任务 ID")
    text = block.decode("utf-8-sig").replace("\r\n", "\n").strip() + "\n"
    lines = text.splitlines()
    if lines[0] != f"<!-- task:{task_id} -->" or lines[-1] != "<!-- /task -->":
        raise ValidationError("替换文件必须仅含指定 ID 的完整任务块")
    # A standalone parse prevents nested markers, headings or arbitrary edits.
    parse_task(task_id, "validation", lines[1:-1])
    encoded = text.encode().replace(b"\n", original.newline)
    if course is not None:
        if task_id in spans or after_task is not None or not course.strip():
            raise ValidationError("course 仅用于空课程首项，不能与 after-task 同用")
        heading = rb"(?m)^(?P<quote>> )?### " + re.escape(course.strip().encode()) + rb"\r?\n"
        matches = list(re.finditer(heading, data))
        if len(matches) != 1:
            raise ValidationError("课程标题不存在或不唯一")
        anchor = matches[0]
        quote = anchor["quote"] or b""
        placeholder = re.compile(rb"(?:>?[ \t]*\r?\n)*" + quote
                                 + re.escape("　　暂未登记结构化作业任务。".encode()) + rb"(?:\r?\n|$)")
        match = placeholder.match(data, anchor.end())
        if not match or any(t.course == course.strip() for t in original.tasks):
            raise ValidationError("课程已有任务或缺少空课程占位行")
        begin = data.rfind(b"\n", 0, match.end() - 1) + 1
        end = match.end()
        anchor_start = anchor.start()
    elif task_id in spans:
        if after_task is not None:
            raise ValidationError("已有任务不能使用 after-task 移动课程位置")
        begin, end = spans[task_id]
        anchor_start = begin
    else:
        if after_task not in spans:
            raise ValidationError("新增任务须以同课程已有 after-task ID 定位")
        begin = end = spans[after_task][1]
        encoded = original.newline + encoded
        anchor_start = spans[after_task][0]
    if data[anchor_start:anchor_start + 2] == b"> ":
        encoded = b"".join(b"> " + line for line in encoded.splitlines(keepends=True))
    candidate = data[:begin] + encoded + data[end:]
    updated = parse_document(candidate)
    if tuple(t for t in original.tasks if t.id != task_id) != tuple(t for t in updated.tasks if t.id != task_id):
        raise ValidationError("修改影响了其他任务，拒绝写入")
    return regenerate(candidate, as_of)[0]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="只读校验，速览过期时退出码 1（默认）")
    mode.add_argument("--write", action="store_true", help="只重写 ddl 标记之间的速览")
    parser.add_argument("--as-of", help="时间分组基准 YYYY-MM-DD；默认新加坡日期")
    parser.add_argument("--file", type=Path, default=DEFAULT_FILE, help="Markdown 文件路径")
    parser.add_argument("--show-task", help="输出指定任务与文件 SHA256，不改文件")
    parser.add_argument("--task-id", help="替换或新增的稳定任务 ID，默认只预览差异")
    parser.add_argument("--task-file", type=Path, help="仅含该完整任务块的 UTF-8 文件")
    parser.add_argument("--expected-sha256", help="准备修改时读取的整份待办 SHA256")
    parser.add_argument("--course", help="仅新增首项：替换指定课程标题下的空任务占位行")
    parser.add_argument("--after-task", help="仅新增任务：插在同课程该任务之后")
    args = parser.parse_args(argv)
    try:
        as_of = parse_date(args.as_of) if args.as_of else singapore_today()
        original = args.file.read_bytes()
        if args.show_task:
            if args.write or args.task_id or args.task_file or args.expected_sha256 or args.after_task or args.course is not None:
                raise ValidationError("show-task 不与写入或编辑参数混用")
            spans = task_spans(original)
            if args.show_task not in spans:
                raise ValidationError("任务 ID 不存在")
            begin, end = spans[args.show_task]
            print(json.dumps({"sha256": hashlib.sha256(original).hexdigest(), "task": original[begin:end].decode("utf-8")}, ensure_ascii=False))
            return 0
        if args.task_id or args.task_file or args.expected_sha256 or args.after_task or args.course is not None:
            if not (args.task_id and args.task_file and args.expected_sha256):
                raise ValidationError("任务编辑需要 task-id、task-file 和 expected-sha256")
            replacement = edit_task(original, args.task_id, args.task_file.read_bytes(),
                                    expected_sha256=args.expected_sha256, as_of=as_of, after_task=args.after_task, course=args.course)
            if args.write:
                atomic_write(args.file, original, replacement)
                print(f"任务 {args.task_id} 与 DDL 速览已更新并校验")
            else:
                sys.stdout.writelines(difflib.unified_diff(original.decode('utf-8').splitlines(True),
                    replacement.decode('utf-8').splitlines(True), fromfile=str(args.file), tofile=str(args.file)))
            return 0
        replacement, document = regenerate(original, as_of)
        if replacement != original:
            if not args.write:
                print(f"DDL 速览需要生成：{len(document.tasks)} 条结构化任务；基准 {as_of}。使用 --write 更新速览。")
                return 1
            atomic_write(args.file, original, replacement)
        active = sum(task.is_open() for task in document.tasks)
        print(f"DDL {'生成完成' if args.write else '检查通过'}：{len(document.tasks)} 条结构化任务，{active} 条待办；基准 {as_of}。")
        return 0
    except (ValidationError, OSError, UnicodeError) as exc:
        print(f"DDL 检查失败：{exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    raise SystemExit(main())
