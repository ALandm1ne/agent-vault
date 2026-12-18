"""Task edits and usage accounting regressions; no live files are mutated."""
from datetime import date
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import todo_ddl as ddl
import token_usage
from test_todo_ddl import document, task


class TaskEditTests(unittest.TestCase):
    def setUp(self):
        self.original = document(task(), task('other'), newline='\r\n', bom=True)
        self.hash = hashlib.sha256(self.original).hexdigest()

    def edit(self, block, **kwargs):
        return ddl.edit_task(self.original, 'sample', block.encode(), expected_sha256=self.hash,
                             as_of=date(2026, 11, 2), **kwargs)

    def test_replace_preserves_others_and_regenerates(self):
        changed = self.edit(task(deadline='2026-11-04'))
        parsed = ddl.parse_document(changed)
        self.assertEqual(parsed.tasks[0].deadline.raw, '2026-11-04')
        self.assertEqual(parsed.tasks[1], ddl.parse_document(self.original).tasks[1])
        self.assertTrue(changed.startswith(b'\xef\xbb\xbf'))
        self.assertEqual(changed, ddl.regenerate(changed, date(2026, 11, 2))[0])
        old_span, new_span = ddl.task_spans(self.original)['other'], ddl.task_spans(changed)['other']
        self.assertEqual(self.original[slice(*old_span)], changed[slice(*new_span)])

    def test_insert_uses_existing_course_anchor(self):
        result = ddl.edit_task(self.original, 'new', task('new').encode(), expected_sha256=self.hash,
                              as_of=date(2026, 11, 2), after_task='sample')
        self.assertEqual([t.id for t in ddl.parse_document(result).tasks], ['sample', 'new', 'other'])

    def test_injection_missing_anchor_and_stale_version_rejected(self):
        for block in [task() + task('injected'), task().replace('<!-- /task -->', '### injected\n<!-- /task -->'),
                      task().replace('2026-10-20', '2026-99-99')]:
            with self.subTest(block=block), self.assertRaises(ddl.ValidationError):
                self.edit(block)
        with self.assertRaises(ddl.ValidationError):
            ddl.edit_task(self.original, 'sample', task().encode(), expected_sha256='bad', as_of=date.today())
        with self.assertRaises(ddl.ValidationError):
            ddl.edit_task(self.original, 'new', task('new').encode(), expected_sha256=self.hash, as_of=date.today())
        with self.assertRaises(ddl.ValidationError):
            self.edit(task(), after_task='other')

    def test_cli_preview_and_concurrent_change(self):
        with tempfile.TemporaryDirectory() as d:
            target, block = Path(d)/'todo.md', Path(d)/'block.md'
            target.write_bytes(self.original)
            block.write_text(task(deadline='2026-11-04'), encoding='utf-8')
            args = ['--file', str(target), '--task-id', 'sample', '--task-file', str(block),
                    '--expected-sha256', self.hash, '--as-of', '2026-11-02']
            with patch('sys.stdout'):
                self.assertEqual(ddl.main(args), 0)
            self.assertEqual(target.read_bytes(), self.original)
            target.write_bytes(self.original + b'new edit')
            with patch('sys.stderr'):
                self.assertEqual(ddl.main(args + ['--write']), 2)
            self.assertEqual(target.read_bytes(), self.original + b'new edit')


class UsageTests(unittest.TestCase):
    def run_records(self, rows, rework=None):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d)/'rollout.jsonl'
            p.write_text('\n'.join(json.dumps(r) for r in rows), encoding='utf-8')
            return token_usage.summarize([p, p], rework)

    def test_per_call_dedup_and_inherited_usage(self):
        row = {'type': 'token_usage_record', 'payload': {'thread_id': 'worker', 'response_id': 'a',
               'usage': {'input_tokens': 100, 'cached_input_tokens': 30, 'output_tokens': 10}}}
        inherited = json.loads(json.dumps(row))
        inherited['payload'].update(thread_id='parent', response_id='other')
        result = self.run_records([{'type': 'session_meta', 'payload': {'id': 'worker'}},
            {'type': 'turn_context', 'payload': {'model': 'test-model'}}, row, row, inherited], {'a': 'format repair'})
        self.assertEqual(result['unique_calls'], 1)
        self.assertEqual(result['totals']['fresh_input_tokens'], 70)
        self.assertEqual(result['rework']['annotated_calls'], 1)

    def test_legacy_differences_exclude_unknown_baseline_and_reset(self):
        rows = [{'type': 'session_meta', 'payload': {'id': 'worker'}}]
        for i, n in enumerate([100, 100, 140, 10, 30]):
            rows.append({'type': 'event_msg', 'timestamp': str(i), 'payload': {'type': 'token_count',
                'info': {'total_token_usage': {'input_tokens': n, 'cached_input_tokens': 0, 'output_tokens': 0}}}})
        result = self.run_records(rows)
        self.assertEqual(result['totals']['input_tokens'], 60)
        self.assertEqual(result['lower_bound_threads'], ['worker'])
        self.assertTrue(result['issues'])
        self.assertIsNone(result['rework'])

    def test_conflicting_response_counts_rejected_and_unmetered_not_reported_as_measured(self):
        meta = {'type': 'session_meta', 'payload': {'id': 'worker'}}
        self.assertEqual(self.run_records([meta])['unmetered_threads'], ['worker'])
        def row(n):
            return {'type': 'token_usage_record', 'payload': {'thread_id': 'worker', 'response_id': 'a',
                    'usage': {'input_tokens': n, 'cached_input_tokens': 0, 'output_tokens': 1}}}
        with self.assertRaises(ValueError):
            self.run_records([meta, row(10), row(20)])


if __name__ == '__main__':
    unittest.main()
