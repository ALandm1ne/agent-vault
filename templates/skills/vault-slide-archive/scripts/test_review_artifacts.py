import hashlib
from pathlib import Path
import tempfile
import unittest

try:
    from PIL import Image
    from pypdf import PdfWriter
    import pymupdf
except ModuleNotFoundError:
    Image = None
from lecture_assets import read_json, write_json
import review_dispatch
import review_artifacts as app


class DispatchEvidenceTests(unittest.TestCase):
    def test_validate_request_and_optional_receipt(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            manifest, request, receipt = root / "manifest.json", root / "request.json", root / "receipt.json"
            data = dict(requested_model="fixture-model", dispatch_id="one", manifest=str(manifest))
            report = dict(data, effective_model="fixture-model")
            write_json(request, data)
            app.check_dispatch(report, manifest, request, None)
            write_json(receipt, report)
            app.check_dispatch(report, manifest, request, receipt)
            for key in ("requested_model", "manifest", "dispatch_id", "effective_model"):
                with self.subTest(key=key), self.assertRaises(ValueError):
                    write_json(receipt, {**report, key: "other"})
                    app.check_dispatch(report, manifest, request, receipt)
            for key in data:
                with self.subTest(key=key), self.assertRaises(ValueError):
                    write_json(request, {**data, key: "other"})
                    app.check_dispatch(report, manifest, request, None)
            with self.assertRaises(ValueError):
                app.check_dispatch(report, manifest, None, receipt)

    def test_large_pdf_warning_threshold(self):
        self.assertFalse(app.size_warnings(49_999_999))
        self.assertIn("50 MB", app.size_warnings(50_000_000)[0])


requires_pdf = unittest.skipUnless(Image, "Install Pillow, PyMuPDF and pypdf for PDF package tests")


class ReviewArtifactTests(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root = Path(t.name).resolve()
        (self.root/'slides').mkdir()
        (self.root/'source').mkdir()
        if Image:
            Image.new('RGB', (18, 12), 'blue').save(self.root/'slides/00001.jpg')
        else:
            (self.root/'slides/00001.jpg').write_bytes(b"candidate")
        write_json(self.root/'slides/index.json', [{'file': '00001.jpg', 'time_s': 0}])
        write_json(self.root/'source/timeline.json', {'events': []})
        write_json(self.root/'source-map.json', {'assets': [{'file': '00001.jpg', 'time_s': 0,
            'source_file': 'source.jpg', 'sha256': hashlib.sha256((self.root/'slides/00001.jpg').read_bytes()).hexdigest()}]})
        self.m = review_dispatch.build_manifest(self.root, contact_sheets=None if Image else [])
        self.path = Path(self.m['manifest'])
        app.initialize(self.path, 'fixture-model', 'dispatch-1')

    def complete_fixture(self):
        review = read_json(self.m['review_json'])
        review['kept'] = ['00001.jpg']
        review['question_pages'] = []
        review['visual_review'] = {'reviewer': 'fixture-reviewer', 'status': 'complete',
            'checks': [{'kind': k, 'evidence': ['fixture'], 'result': 'fixture'} for k in ('merges','boundaries','formulas')],
            'source_coverage': {'status': 'checked', 'evidence': ['fixture'], 'unresolved': []}}
        write_json(self.m['review_json'], review)
        report = read_json(self.m['report'])
        report.update(status='pass', effective_model='fixture-model', kept_count=1, pdf_pages=1, blocking_findings=[])
        write_json(self.m['report'], report)
        app.compose(self.path)

    def test_mismatched_request_fails_before_artifact_checks_finish(self):
        request = self.root / 'request.json'
        write_json(request, dict(dispatch_id='other', requested_model='fixture-model', manifest=str(self.path)))
        report = read_json(self.m['report'])
        report.update(status='pass', effective_model='fixture-model', kept_count=1, pdf_pages=1, blocking_findings=[])
        write_json(self.m['report'], report)
        Path(self.m['output_pdf']).touch()
        with self.assertRaisesRegex(ValueError, 'dispatch_id'):
            app.validate_package(self.path, dispatch_request=request)

    def test_draft_is_not_ready_and_cannot_overwrite_reviewer_work(self):
        with self.assertRaises(ValueError):
            app.validate_package(self.path)
        with self.assertRaises(ValueError):
            app.initialize(self.path, 'fixture-model', 'dispatch-1')

    @requires_pdf
    def test_package_dispatch_and_receipt(self):
        self.complete_fixture()
        request, receipt = self.root / "request.json", self.root / "receipt.json"
        data = dict(dispatch_id="dispatch-1", requested_model="fixture-model", manifest=str(self.path))
        write_json(request, data)
        self.assertTrue(app.validate_package(self.path, dispatch_request=request)["ready"])
        write_json(receipt, dict(data, effective_model="other-model"))
        with self.assertRaisesRegex(ValueError, "effective_model"):
            app.validate_package(self.path, dispatch_request=request, receipt=receipt)

    @requires_pdf
    def test_mapping_is_generated_in_kept_order_and_idempotent(self):
        self.complete_fixture()
        mapping = self.root/'output/page-map.json'
        self.assertTrue(app.validate_package(self.path, mapping)['ready'])
        first = mapping.read_bytes()
        app.validate_package(self.path, mapping)
        self.assertEqual(first, mapping.read_bytes())
        self.assertEqual(read_json(mapping)['pages'][0]['pdf_page'], 1)
        self.assertEqual(read_json(mapping)['pages'][0]['source_file'], 'source.jpg')

    @requires_pdf
    def test_pdf_mismatch_or_changed_image_blocks_map(self):
        self.complete_fixture()
        report = read_json(self.m['report'])
        report['pdf_pages'] = 2
        write_json(self.m['report'], report)
        with self.assertRaises(ValueError):
            app.validate_package(self.path, self.root/'output/map.json')
        self.assertFalse((self.root/'output/map.json').exists())
        self.complete_fixture()
        (self.root/'slides/00001.jpg').write_bytes(b'changed')
        with self.assertRaises(ValueError):
            app.validate_package(self.path)

    @requires_pdf
    def test_map_cannot_overwrite_source_or_conflicting_map(self):
        self.complete_fixture()
        with self.assertRaises(ValueError):
            app.validate_package(self.path, Path(self.m['report']))
        mapping = self.root/'output/map.json'
        write_json(mapping, {'wrong': True})
        with self.assertRaises(ValueError):
            app.validate_package(self.path, mapping)
        self.assertEqual(read_json(mapping), {'wrong': True})

    @requires_pdf
    def test_legacy_manifest_keeps_existing_v1_map_byte_for_byte(self):
        self.complete_fixture()
        legacy = read_json(self.path)
        legacy.pop('page_selection')
        write_json(self.path, legacy)
        review = read_json(self.m['review_json'])
        review.pop('question_pages')
        write_json(self.m['review_json'], review)
        mapping = self.root/'output/old-map.json'
        row = read_json(self.root/'source-map.json')['assets'][0]
        write_json(mapping, {'schema_version': 1, 'pdf': '课件.pdf', 'source_workspace': legacy['workspace'],
                    'pages': [{**row, 'pdf_page': 1, 'pdf_file': '课件.pdf'}]})
        original = mapping.read_bytes()
        self.assertTrue(app.validate_package(self.path, mapping)['ready'])
        self.assertEqual(original, mapping.read_bytes())

    @requires_pdf
    def test_wrong_actual_page_even_with_correct_count_is_rejected(self):
        self.complete_fixture()
        writer = PdfWriter()
        writer.add_blank_page(width=100, height=100)
        writer.write(self.m['output_pdf'])
        with self.assertRaisesRegex(ValueError, 'selected frame'):
            app.validate_package(self.path)

    @requires_pdf
    def test_archive_name_is_used_consistently(self):
        self.complete_fixture()
        mapping = self.root/'output/map.json'
        app.validate_package(self.path, mapping, 'Lecture 课件.pdf')
        result = read_json(mapping)
        self.assertEqual(result['pdf'], 'Lecture 课件.pdf')
        self.assertTrue(all(p['pdf_file'] == result['pdf'] for p in result['pages']))
        with self.assertRaises(ValueError):
            app.validate_package(self.path, archive_name='../escape.pdf')


if __name__ == '__main__':
    unittest.main()
