"""Behavior checks for DDL generation, using temporary Markdown files only."""
from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
from datetime import date
import io
import hashlib
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import todo_ddl as ddl


AS_OF = date(2026, 10, 16)


def task(task_id="sample", title="作业", deadline="2026-10-20", *,
         done=False, submissions="线上=待提交", extra="", source="course"):
    return (
        f"<!-- task:{task_id} -->\n"
        f"- [{'x' if done else ' '}] **{title}**\n"
        f"  - 截止：{deadline}\n"
        f"  - 提交：{submissions}\n"
        f"{extra}"
        f"<!-- sources: {source} -->\n"
        "<!-- /task -->\n"
    )


def document(*tasks, extra="", source="<!-- source:course -->", newline="\n", bom=False):
    text = (
        "# 我的待办\n前言保留。\n"
        "<!-- ddl:begin -->\n旧速览\n<!-- ddl:end -->\n"
        f"{source}\n### 测试课程\n{''.join(tasks or [task()])}{extra}尾注原样保留。\n"
    )
    return (b"\xef\xbb\xbf" if bom else b"") + text.replace("\n", newline).encode("utf-8")


def overview(data):
    parsed = ddl.parse_document(data)
    return ddl.render_overview(parsed, AS_OF)


class FirstTaskTests(unittest.TestCase):
    def test_insert_into_folded_empty_course_by_title(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            path, block = folder / "todo.md", folder / "task.md"
            original = document(extra="<!-- agent-maintained:begin -->\n> ### 示例 [A]\n>\n"
                                "> 　　暂未登记结构化作业任务。\n<!-- agent-maintained:end -->\n", newline="\r\n", bom=True)
            path.write_bytes(original)
            block.write_bytes(task("first").encode())
            args = ["--file", str(path), "--task-id", "first", "--task-file", str(block), "--expected-sha256",
                    hashlib.sha256(original).hexdigest(), "--course", "示例 [A]", "--as-of", str(AS_OF), "--write"]
            with redirect_stdout(io.StringIO()):
                self.assertEqual(ddl.main(args), 0)
            result = path.read_bytes()
            self.assertTrue(result.startswith(b"\xef\xbb\xbf"))
            self.assertIn(b"> <!-- task:first -->\r\n", result)
            self.assertNotIn("暂未登记".encode(), result)
            self.assertEqual(ddl.parse_document(result).tasks[-1].course, "示例 [A]")
            self.assertEqual(result, ddl.regenerate(result, AS_OF)[0])

    def test_course_must_be_unique_empty_and_new(self):
        for title in ("不存在", "测试课程"):
            data = document()
            with self.assertRaises(ddl.ValidationError):
                ddl.edit_task(data, "new", task("new").encode(), course=title,
                              expected_sha256=hashlib.sha256(data).hexdigest(), as_of=AS_OF)


class RenderingTests(unittest.TestCase):
    def test_pinned_tasks_precede_date_groups_without_duplicates(self):
        pin = "  - 置顶：2026-10-16 用户要求优先处理\n"
        rendered = overview(document(
            task("normal", "普通逾期", "2026-10-01"),
            task("unknown-pin", "未知置顶", "待确认", extra=pin),
            task("far-pin", "远期置顶", "2026-12-01", extra=pin),
        ))
        top, rest = rendered.split("### 日期待确认", 1)
        self.assertIn("### 置顶事项", top)
        for title in ("未知置顶", "远期置顶"):
            self.assertEqual(rendered.count(title), 1)
            self.assertIn(title, top)
        self.assertNotIn("普通逾期", top)
        self.assertIn("普通逾期", rest)

    def test_pin_does_not_reopen_completed_or_exempt_tasks(self):
        pin = "  - 置顶：2026-10-16 用户要求优先处理\n"
        rendered = overview(document(
            task("closed-pin", "已完成置顶", done=True, submissions="线上=已提交", extra=pin),
            task("exempt-pin", "免列置顶", extra=pin + "  - 免列：2026-10-16 用户要求移除\n"),
        ))
        self.assertNotIn("### 置顶事项", rendered)
        self.assertNotIn("已完成置顶", rendered)
        self.assertNotIn("免列置顶", rendered)

    def test_pin_requires_dated_user_reason(self):
        for value in ("是", "2026-10-16 自动置顶", "2026-02-30 用户要求置顶"):
            with self.subTest(value=value), self.assertRaises(ddl.ValidationError):
                overview(document(task(extra=f"  - 置顶：{value}\n")))

    def test_seven_day_boundary_and_caption_use_same_date(self):
        rendered = overview(document(
            task("near", "边界当天", "2026-10-23"),
            task("far", "边界次日", "2026-10-24"),
        ))
        near, far = rendered.split("一周后的 DDL", 1)
        self.assertIn("边界当天", near)
        self.assertNotIn("边界次日", near)
        self.assertIn("2026-10-24 起", far)
        self.assertIn("边界次日", far)
        self.assertIn("一周内含 2026-10-23 当日", rendered)

    def test_crossing_interval_is_near_and_sorts_by_start(self):
        rendered = overview(document(
            task("later", "单日任务", "2026-10-23"),
            task("range", "跨界任务", "2026-10-22..2026-11-03"),
        ))
        near = rendered.split("一周后的 DDL", 1)[0]
        self.assertIn("2026-10-22—2026-11-03", near)
        self.assertLess(near.index("跨界任务"), near.index("单日任务"))

    def test_far_table_belongs_to_native_collapsed_callout(self):
        rendered = overview(document(
            task("near", "近期任务", "2026-10-23"),
            task("far", "远期任务", "2026-10-24"),
            task("unknown", "未知任务", "待确认"),
        ))
        unknown, dated = rendered.split("### 日期或日期范围已明确", 1)
        before, folded = dated.split("> [!info]- 一周后的 DDL（2026-10-24 起）\n", 1)
        self.assertIn("未知任务", unknown)
        self.assertNotIn("未知任务", before)
        self.assertIn("近期任务", before)
        self.assertIn("远期任务", folded)
        self.assertTrue(all(line == ">" or line.startswith("> |") for line in folded.splitlines()))
        self.assertIn("> | 截止 | 课程 | 事项 | 状态与提醒 |", folded)
        self.assertNotIn("<details>", rendered)
        self.assertNotIn("<summary>", rendered)

    def test_unknown_dates_are_listed_before_dated_section(self):
        rendered = overview(document(
            task("date", "只知日期"), task("unknown", "未知", "待确认"),
        ))
        self.assertLess(rendered.index("### 日期待确认"), rendered.index("### 日期或日期范围已明确"))
        unknown, known = rendered.split("### 日期或日期范围已明确", 1)
        self.assertNotIn("只知日期", unknown)
        self.assertIn("| 待确认 |", unknown)
        self.assertIn("只知日期", known)
        self.assertNotIn("| 待确认 |", known)
        self.assertNotIn("23:59", rendered)
        self.assertNotIn("00:00", rendered)

    def test_checked_content_with_unsubmitted_channel_stays(self):
        rendered = overview(document(task(done=True, submissions="线上=已提交；纸质=待提交")))
        self.assertIn("作业", rendered)
        self.assertIn("内容已完成；线上：已提交；纸质：待提交", rendered)

    def test_only_content_done_and_all_submitted_disappears(self):
        rendered = overview(document(
            task("closed", "已全部完成", done=True, submissions="线上=已提交；纸质=已提交"),
            task("unchecked", "内容待核实", submissions="线上=已提交"),
        ))
        self.assertNotIn("已全部完成", rendered)
        self.assertIn("内容待核实", rendered)
        self.assertIn("2026-10-20", rendered)

    def test_earliest_unfinished_channel_controls_group_and_retains_unknown(self):
        rendered = overview(document(task(
            deadline="待确认", submissions="线上=已提交；纸质=待提交；补充=待核实",
            extra="  - 渠道截止：线上=2026-10-17 15:59；纸质=2026-10-31；补充=待确认\n",
        )))
        near, far = rendered.split("一周后的 DDL", 1)
        self.assertNotIn("作业", near)
        self.assertIn("| 2026-10-31 |", far)
        self.assertIn("各未结渠道截止：纸质 2026-10-31；补充 待确认", far)
        self.assertNotIn("2026-10-17", far)

    def test_earliest_of_two_pending_channels_sorts_first(self):
        rendered = overview(document(
            task("single", "单渠道", "2026-10-22"),
            task("multiple", "多渠道", "2026-11-05", submissions="线上=待提交；纸质=待提交",
                 extra="  - 渠道截止：线上=2026-10-21 15:59；纸质=2026-10-28\n"),
        ))
        self.assertLess(rendered.index("多渠道"), rendered.index("单渠道"))
        self.assertIn("线上 2026-10-21 15:59；纸质 2026-10-28", rendered)

    def test_review_is_independent_of_closed_homework(self):
        rendered = overview(document(
            task("homework", "原作业", done=True, submissions="线上=已提交"),
            task("review", "独立互评", "2026-10-25 15:30", submissions="无需另交",
                 extra="  - 提醒：2026-10-18 16:30 开放\n"),
            task("finished-review", "已完成互评", done=True, submissions="无需另交"),
        ))
        self.assertNotIn("原作业", rendered)
        self.assertIn("| 2026-10-25 15:30 |", rendered)
        self.assertIn("独立互评", rendered)
        self.assertIn("2026-10-18 16:30 开放", rendered)
        self.assertNotIn("已完成互评", rendered)

    def test_overdue_stays_but_dated_user_exemption_is_respected(self):
        rendered = overview(document(
            task("late", "逾期任务", "2026-10-01"),
            task("exempt", "授权免列任务", "2026-10-01",
                 extra="  - 免列：2026-10-15 用户要求不再补列该历史任务\n"),
        ))
        self.assertIn("逾期任务", rendered)
        self.assertIn("逾期未结", rendered)
        self.assertNotIn("授权免列任务", rendered)

    def test_project_changes_course_label_without_changing_anchor_or_title(self):
        data = document(task(title="完成并提交光的偏振实验报告", extra="  - 项目：光的偏振\n"))
        data = data.replace("### 测试课程".encode(), "### 大学物理实验Ⅱ".encode())
        rendered = overview(data)
        self.assertIn(r"[[#大学物理实验Ⅱ\|大学物理实验Ⅱ · 光的偏振]]", rendered)
        self.assertIn("完成并提交光的偏振实验报告", rendered)

    def test_markdown_pipes_are_escaped_only_once(self):
        rendered = overview(document(task(title=r"比较 A|B 与 [[note\|引用]]")))
        self.assertIn(r"比较 A\|B 与 [[note\|引用]]", rendered)
        self.assertNotIn(r"note\\|", rendered)

    def test_detail_field_is_accepted_and_omitted_from_overview(self):
        rendered = overview(document(task(
            extra="  - 提醒：确认作业：课程群\n  - 详情：长追溯证据与页码链接，不进速览\n",
        )))
        self.assertIn("确认作业：课程群", rendered)
        self.assertNotIn("长追溯证据与页码链接", rendered)


class ValidationTests(unittest.TestCase):
    def test_unstructured_unchecked_items_are_rejected(self):
        for item in ("- [ ] 漏项", "  - [ ] 子项", "> - [ ] 折叠项", "> > - [ ] 嵌套引用", "* [ ] 任务", "1. [ ] 任务"):
            with self.subTest(item=item), self.assertRaises(ddl.ValidationError):
                ddl.parse_document(document(extra=item + "\n"))

    def test_history_and_multiple_balanced_schedule_sections_are_allowed(self):
        parsed = ddl.parse_document(document(extra=(
            "- [x] 历史任务\n> - [X] 历史折叠任务\n"
            "<!-- schedule:begin -->\n- [ ] 到课\n<!-- schedule:end -->\n"
            "<!-- schedule:begin -->\n> - [ ] 考试\n<!-- schedule:end -->\n"
        )))
        self.assertEqual([item.id for item in parsed.tasks], ["sample"])

    def test_invalid_schedule_sections_fail(self):
        for extra in (
            "<!-- schedule:begin -->\n",
            "<!-- schedule:end -->\n",
            "<!-- schedule:begin -->\n<!-- schedule:begin -->\n<!-- schedule:end -->\n<!-- schedule:end -->\n",
            "<!-- schedule:begin -->\n" + task("hidden") + "<!-- schedule:end -->\n",
            " <!-- schedule:begin -->\n",
            "<!-- SCHEDULE:begin -->\n",
            "<!-- schedule:begn -->\n",
        ):
            with self.subTest(extra=extra), self.assertRaises(ddl.ValidationError):
                ddl.parse_document(document(extra=extra))
        with self.assertRaises(ddl.ValidationError):
            ddl.parse_document(document(task(extra="<!-- schedule:begin -->\n<!-- schedule:end -->\n")))

    def test_invalid_dates_are_not_silently_sorted(self):
        for value in ("2026-02-30", "2026-1-01", "2026-10-01 24:00", "2026-10-01 15:99",
                      "2026-10-02..2026-10-01", "2026-10-01..待确认", "2026-10-01..2026-10-02..2026-10-03", "明天", "2026-10-01 00:00:00"):
            with self.subTest(value=value), self.assertRaises(ddl.ValidationError):
                ddl.parse_document(document(task(deadline=value)))

    def test_invalid_fields_and_submissions_fail(self):
        invalid = (
            task(extra="  - 完成：已完成\n"), task(extra="  - 截止：2026-10-21\n"),
            task(extra="  - 提醒：   \n"), task(extra="  - 详情：   \n"), task(extra="  - 项目：   \n"),
            task(extra="  - 渠道截止：纸质=2026-10-21\n"), task(submissions="线上=完成"),
            task(submissions="线上=待提交；线上=已提交"), task(submissions="线上:待提交"),
            task(submissions="无需另交；线上=待提交"), task(submissions="线上="),
            task(extra="  - 渠道截止：线上=2026-02-30\n"),
            task().replace("  - 截止：2026-10-20\n", ""),
            task().replace("  - 提交：线上=待提交\n", ""),
            task().replace("- [ ] **作业**", "- [ ] 作业"),
            task().replace("<!-- /task -->", "- [ ] **隐含子任务**\n<!-- /task -->"),
        )
        for block in invalid:
            with self.subTest(block=block), self.assertRaises(ddl.ValidationError):
                ddl.parse_document(document(block))

    def test_exemption_requires_valid_date_user_and_reason(self):
        for exemption in ("用户要求不再显示", "2026-10-15 自动隐藏", "2026-10-15 用户", "2026-02-30 用户要求不再列出"):
            with self.subTest(exemption=exemption), self.assertRaises(ddl.ValidationError):
                ddl.parse_document(document(task(extra=f"  - 免列：{exemption}\n")))

    def test_source_registry_and_references_are_strict(self):
        invalid = (
            document(task(source="unknown")), document(task(source="course,course")),
            document(task(source="Not-Valid")), document(task(source="course,")),
            document(source="<!-- source:course --> <!-- source:course -->"),
            document(source="<!-- source:Course -->"), document(source="<!-- SOURCE:course -->"),
            document(extra="<!-- sources: course -->\n"),
            document(task().replace("<!-- sources: course -->\n", "")),
            document(task().replace("<!-- /task -->", "<!-- sources: course -->\n<!-- /task -->")),
        )
        for data in invalid:
            with self.subTest(data=data), self.assertRaises(ddl.ValidationError):
                ddl.parse_document(data)

    def test_task_and_overview_markers_are_strict(self):
        sample = document()
        invalid = (
            document(task(), task()), document(task(task_id="Bad-ID")),
            document(task().replace("<!-- /task -->", "")),
            document(extra="<!-- /task -->\n"),
            document(task().replace("<!-- /task -->", task("nested") + "<!-- /task -->")),
            document(extra="<!-- TASK:missed -->\n"),
            sample.replace(b"<!-- ddl:begin -->", b"<!-- ddl:begin -->\n<!-- ddl:begin -->"),
            sample.replace(b"<!-- ddl:end -->", b""),
            sample.replace(b"<!-- ddl:end -->", b" <!-- ddl:end -->"),
            sample + b"<!-- DDL:begin -->\n",
            document("").replace("### 测试课程".encode(), b""),
            sample.replace("### 测试课程".encode(), b""),
        )
        for data in invalid:
            with self.subTest(data=data), self.assertRaises(ddl.ValidationError):
                ddl.parse_document(data)

    def test_task_cannot_be_silently_deleted_from_generated_area(self):
        data = document().replace("旧速览".encode(), task("misplaced").encode())
        with self.assertRaisesRegex(ddl.ValidationError, "生成区内"):
            ddl.regenerate(data, AS_OF)


class FileSafetyTests(unittest.TestCase):
    def call_main(self, args):
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            return ddl.main(args)

    def test_regeneration_is_idempotent_and_preserves_external_bytes(self):
        for newline, bom in (("\n", False), ("\r\n", True)):
            with self.subTest(newline=newline, bom=bom):
                data = document(newline=newline, bom=bom)
                updated, parsed = ddl.regenerate(data, AS_OF)
                reparsed = ddl.parse_document(updated)
                self.assertEqual(updated[:reparsed.body_start], data[:parsed.body_start])
                self.assertEqual(updated[reparsed.body_end:], data[parsed.body_end:])
                self.assertEqual(ddl.regenerate(updated, AS_OF)[0], updated)
                self.assertEqual(updated.startswith(b"\xef\xbb\xbf"), bom)
                if newline == "\r\n":
                    self.assertNotIn(b"\n", updated.replace(b"\r\n", b""))

    def test_bom_at_overview_start_is_preserved(self):
        data = document(bom=True)
        data = b"\xef\xbb\xbf" + data[data.index(b"<!-- ddl:begin -->"):]
        updated, _ = ddl.regenerate(data, AS_OF)
        self.assertTrue(updated.startswith(b"\xef\xbb\xbf<!-- ddl:begin -->"))

    def test_check_is_read_only_and_write_then_check_passes(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "todo.md"
            original = document(bom=True, newline="\r\n")
            path.write_bytes(original)
            common = ["--file", str(path), "--as-of", AS_OF.isoformat()]
            self.assertEqual(self.call_main(common + ["--check"]), 1)
            self.assertEqual(path.read_bytes(), original)
            self.assertEqual(self.call_main(common + ["--write"]), 0)
            generated = path.read_bytes()
            self.assertNotEqual(generated, original)
            self.assertEqual(self.call_main(common), 0)
            self.assertEqual(path.read_bytes(), generated)
            with patch.object(ddl, "atomic_write", side_effect=AssertionError("unnecessary write")):
                self.assertEqual(self.call_main(common + ["--write"]), 0)
            self.assertEqual(path.read_bytes(), generated)

    def test_invalid_input_write_does_not_touch_file(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "todo.md"
            original = document(extra="- [ ] 未登记新任务\n")
            path.write_bytes(original)
            self.assertEqual(self.call_main(["--file", str(path), "--write"]), 2)
            self.assertEqual(path.read_bytes(), original)

    def test_concurrent_edit_is_rejected_and_temp_file_removed(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "todo.md"
            original = document()
            replacement, _ = ddl.regenerate(original, AS_OF)
            path.write_bytes(original)
            concurrent = original + "人类刚补充的内容。\n".encode()
            chmod = ddl.os.chmod

            def edit_while_preparing(temp_path, mode):
                chmod(temp_path, mode)
                path.write_bytes(concurrent)

            with patch.object(ddl.os, "chmod", side_effect=edit_while_preparing):
                with self.assertRaisesRegex(ddl.ValidationError, "发生变化"):
                    ddl.atomic_write(path, original, replacement)
            self.assertEqual(path.read_bytes(), concurrent)
            self.assertEqual(list(Path(folder).iterdir()), [path])




class FoldedMaintenanceTests(unittest.TestCase):
    def folded(self, raw):
        prefix, body = raw.split(b"### ", 1)
        return (prefix + b"<!-- agent-maintained:begin -->\n> [!info]- Agent\n>\n"
                + b"".join(b"> " + line for line in (b"### " + body).splitlines(keepends=True))
                + b"<!-- agent-maintained:end -->\n")

    def test_folding_preserves_tasks_schedule_and_overview(self):
        raw = document(task(), extra="<!-- schedule:begin -->\n- [ ] 实验预约\n<!-- schedule:end -->\n")
        folded = self.folded(raw)
        self.assertEqual(ddl.parse_document(raw).tasks, ddl.parse_document(folded).tasks)
        self.assertEqual(overview(raw), overview(folded))
        rendered, _ = ddl.regenerate(folded, AS_OF)
        self.assertEqual(rendered, ddl.regenerate(rendered, AS_OF)[0])
        self.assertEqual(folded.split(b"<!-- ddl:end -->")[1], rendered.split(b"<!-- ddl:end -->")[1])

    def test_edit_and_insert_preserve_fold_and_other_tasks(self):
        import hashlib
        raw = self.folded(document(task(), task("other")))
        for new_id, after in (("sample", None), ("added", "sample")):
            with self.subTest(new_id=new_id):
                result = ddl.edit_task(raw, new_id, task(new_id, "更新题目").encode(),
                                       expected_sha256=hashlib.sha256(raw).hexdigest(),
                                       as_of=AS_OF, after_task=after)
                parsed = ddl.parse_document(result)
                self.assertEqual(next(t for t in parsed.tasks if t.id == new_id).course, "测试课程")
                self.assertEqual(next(t for t in parsed.tasks if t.id == "other"),
                                 next(t for t in ddl.parse_document(raw).tasks if t.id == "other"))
                start, end = ddl.task_spans(result)[new_id]
                self.assertTrue(all(line.startswith(b"> ") for line in result[start:end].splitlines()))

    def test_unclosed_or_broken_fold_is_rejected(self):
        raw = self.folded(document())
        for broken in (raw.replace(b"<!-- agent-maintained:end -->", b""),
                       raw.replace(b"> <!-- task:sample -->", b"<!-- task:sample -->")):
            with self.assertRaises(ddl.ValidationError):
                ddl.parse_document(broken)


if __name__ == "__main__":
    unittest.main(verbosity=2)
