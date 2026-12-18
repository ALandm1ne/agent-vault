import csv
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import transcript_chunks as app


class TranscriptChunkTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="transcript-chunks-")
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / "transcript.tsv"
        self.write_rows([(i * 2, i * 2 + 1.5, f"字幕{i}：下周提交") for i in range(12)])

    def write_rows(self, rows):
        with self.path.open("w", encoding="utf-8-sig", newline="") as stream:
            writer = csv.writer(stream, delimiter="\t")
            writer.writerow(["start_s", "end_s", "text"])
            writer.writerows(rows)

    def test_chunks_cover_each_core_cue_once_with_exact_boundary_context(self):
        metadata, lines = app.load_transcript(self.path)
        cursor = 1
        seen = []
        while cursor is not None:
            chunk = app.read_chunk(self.path, sha256=metadata["sha256"], start_cue=cursor, max_chars=160)
            begin, end = chunk["core_cues"]
            seen.extend(range(begin, end + 1))
            context = chunk["context_cues"]
            output_start = context[0] if context else begin
            self.assertEqual(chunk["text"], "".join(lines[output_start - 1:end]))
            self.assertLessEqual(len(chunk["text"]), 160)
            self.assertEqual(context, [max(1, begin - 2), begin - 1] if begin > 1 else None)
            cursor = chunk["next_cue"]
        self.assertEqual(seen, list(range(1, 13)))

    def test_changed_source_rejects_resume(self):
        metadata, _ = app.load_transcript(self.path)
        self.write_rows([(0, 1, "变更内容")])
        with self.assertRaisesRegex(ValueError, "Source changed"):
            app.read_chunk(self.path, sha256=metadata["sha256"])

    def test_long_cue_is_not_silently_truncated(self):
        self.write_rows([(0, 1, "长文本" * 100)])
        metadata, lines = app.load_transcript(self.path)
        with self.assertRaisesRegex(ValueError, "increase --max-chars"):
            app.read_chunk(self.path, sha256=metadata["sha256"], max_chars=20)
        chunk = app.read_chunk(self.path, sha256=metadata["sha256"], max_chars=len(lines[0]))
        self.assertEqual(chunk["text"], lines[0])
        self.assertIsNone(chunk["next_cue"])

    def test_preserves_multiline_text_and_fractional_times(self):
        self.write_rows([("0.125", "1.750", "第一行\n第二行\t保留")])
        metadata, _ = app.load_transcript(self.path)
        chunk = app.read_chunk(self.path, sha256=metadata["sha256"])
        self.assertEqual(chunk["text"], "[1 | 0.125–1.750 s] 第一行\n第二行\t保留\n")

    def test_invalid_input_never_becomes_empty_success(self):
        for content in ["start_s\tend_s\ttext\n", "wrong\theader\n",
                        "start_s\tend_s\ttext\ttext\n0\t1\tx\ty\n",
                        "start_s\tend_s\ttext\n0\t1\n",
                        "start_s\tend_s\ttext\nnan\t1\tx\n",
                        "start_s\tend_s\ttext\n2\t1\tx\n",
                        "start_s\tend_s\ttext\n2\t3\tx\n0\t1\ty\n"]:
            with self.subTest(content=content):
                self.path.write_text(content, encoding="utf-8")
                with self.assertRaises(ValueError):
                    app.load_transcript(self.path)

    def test_cli_inspect_is_compact_and_read_errors_do_not_emit_text(self):
        command = [sys.executable, "-B", "-X", "utf8", str(Path(app.__file__))]
        metadata = json.loads(subprocess.check_output(command + ["inspect", "--file", str(self.path)], encoding="utf-8"))
        self.assertEqual(metadata["cue_count"], 12)
        self.assertNotIn("text", metadata)
        chunk = json.loads(subprocess.check_output(command + ["read", "--file", str(self.path),
                           "--sha256", metadata["sha256"], "--max-chars", "160"], encoding="utf-8"))
        self.assertLessEqual(len(chunk["text"]), 160)
        error = subprocess.run(command + ["read", "--file", str(self.path), "--sha256", "wrong"],
                               capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(error.returncode, 2)
        self.assertEqual(error.stdout, "")
        self.assertEqual(json.loads(error.stderr)["status"], "error")


if __name__ == "__main__":
    unittest.main()
