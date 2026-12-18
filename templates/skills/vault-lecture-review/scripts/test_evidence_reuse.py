import json
from pathlib import Path
import tempfile
import unittest

import evidence_reuse as app


class EvidenceReuseTests(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root = Path(t.name)
        self.source, self.evidence = self.root/'source.tsv', self.root/'evidence.md'
        self.source.write_text('start_s\tend_s\ttext\n' + ''.join(f'{i}\t{i+1}\toriginal\n' for i in range(10)), encoding='utf-8')
        self.evidence.write_text('actual check', encoding='utf-8')
        self.q = {'identity': {'platform': 'x', 'course': 'c', 'term': '2026-2027-1', 'lecture': '2026-10-30'},
                  'source': str(self.source), 'unit': 'cue', 'total': 10, 'kind': 'action-information'}

    def save(self, spans):
        check = app.make_check(self.q, spans, '2026-11-02', self.evidence, 'lines 1-2', [])
        (self.root/'Homework Findings 核查.json').write_text(json.dumps({'reuse_checks': [check]}), encoding='utf-8')

    def test_partial_overlap_merges_without_hiding_gaps(self):
        self.save([[1, 3], [3, 5], [8, 10]])
        result = app.find_reuse(self.root, self.q)
        self.assertFalse(result['reusable_content'])
        self.assertEqual(result['missing_ranges'], [[6, 7]])
        self.save([[1, 10]])
        self.assertTrue(app.find_reuse(self.root, self.q)['reusable_content'])

    def test_changed_evidence_source_or_identity_cannot_be_reused(self):
        self.save([[1, 10]])
        self.evidence.write_text('changed', encoding='utf-8')
        self.assertFalse(app.find_reuse(self.root, self.q)['reusable_content'])
        self.save([[1, 10]])
        self.source.write_text(self.source.read_text(encoding='utf-8').replace('original', 'changed'), encoding='utf-8')
        self.assertFalse(app.find_reuse(self.root, self.q)['reusable_content'])
        self.save([[1, 10]])
        self.q['identity']['course'] = 'different'
        self.assertFalse(app.find_reuse(self.root, self.q)['reusable_content'])

    def test_legacy_record_is_not_promoted(self):
        (self.root/'Homework Findings old.json').write_text('{"status":"complete"}', encoding='utf-8')
        result = app.find_reuse(self.root, self.q)
        self.assertEqual(result['legacy_records'], 1)
        self.assertEqual(result['missing_ranges'], [[1, 10]])
        with self.assertRaises(ValueError):
            self.save([[0, 10]])

    def test_actual_source_length_and_unresolved_gaps_are_checked(self):
        self.q['total'] = 9
        with self.assertRaises(ValueError):
            self.save([[1, 9]])
        self.q['total'] = 10
        check = app.make_check(self.q, [[1, 10]], '2026-11-02', self.evidence, 'line 1', ['unclear coverage'])
        (self.root/'Homework Findings gap.json').write_text(json.dumps({'reuse_checks': [check]}), encoding='utf-8')
        self.assertFalse(app.find_reuse(self.root, self.q)['reusable_content'])


if __name__ == '__main__':
    unittest.main()
