"""Integration checks for compact screenshot archives; policy judgments are separate visual tests."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

try:
    from PIL import Image
    import pymupdf
    import pypdf
except ModuleNotFoundError:
    Image = None
import lecture_assets as assets
import review_dispatch as routing
import review_artifacts as artifacts


requires_pdf = unittest.skipUnless(Image, "Install Pillow, PyMuPDF and pypdf for PDF rendering tests")


class CompactArchiveTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        src = self.root / 'input' / 'slides'
        src.mkdir(parents=True)
        # An explicitly ordered, untimed platform index; lexical filename order is different.
        self.originals = ['z.png', 'a.png', 'y.png', 'b.png', 'x.png', 'c.png']
        for i, name in enumerate(self.originals):
            if Image:
                Image.new('RGB', (45, 24), (25*i, 201, 5*i)).save(src / name)
            else:
                (src / name).write_bytes(name.encode())
        assets.write_json(src/'index.json', [{'file': n} for n in self.originals])
        prepared = assets.prepare(src.parent, self.root/'work', 'yanhekit-platform')
        self.workspace = Path(prepared['workspace'])
        self.m = routing.build_manifest(self.workspace, contact_sheets=None if Image else [])
        self.manifest = Path(self.m['manifest'])
        artifacts.initialize(self.manifest, 'fixture-model')
        self.names = [a['file'] for a in assets.read_json(self.m['source_map'])['assets']]
        a, b, c, d, e, f = self.names
        self.review = assets.read_json(self.m['review_json'])
        self.review.update(kept=[b, c, e], question_pages=[c], removed=[
            {'file': f, 'kind': 'covered', 'covered_by': e, 'reason': 'Obscured end frame'},
            {'file': a, 'kind': 'covered', 'covered_by': b, 'reason': 'Earlier lines are present'},
            {'file': d, 'kind': 'non_slide', 'reason': 'Desktop only'}])
        visual = self.review['visual_review']
        visual.update(reviewer='synthetic fixture', status='complete',
                      source_coverage={'status':'checked', 'evidence':['fixture'], 'unresolved':[]})
        for check in visual['checks']:
            check.update(evidence=['fixture'], result='fixture')
        assets.write_json(self.m['review_json'], self.review)
        report = assets.read_json(self.m['report'])
        report.update(status='pass', effective_model='fixture-model', kept_count=3, removed_count=3,
                      pdf_pages=3, blocking_findings=[])
        assets.write_json(self.m['report'], report)

    @requires_pdf
    def test_untimed_prepare_to_actual_pdf_and_reverse_mapping(self):
        self.assertIsNone(self.m['timeline'])
        self.assertIsNone(self.m['slides_index'])
        self.assertFalse((self.workspace/'slides/index.json').exists())
        sources = assets.read_json(self.m['source_map'])
        self.assertEqual([a['source_file'] for a in sources['assets']], ['slides/'+n for n in self.originals])
        self.assertTrue(all(a['time_s'] is None for a in sources['assets']))
        artifacts.compose(self.manifest)
        target = Path(self.m['output_pdf']).with_name('page-map.json')
        result = artifacts.validate_package(self.manifest, target)
        self.assertEqual(result['spot_checks'], {'largest_merge_page':1, 'clean_question_page':2})
        a,b,c,d,e,f = self.names
        pages = assets.read_json(target)['pages']
        self.assertEqual([p['represented_files'] for p in pages], [[a,b],[c],[e,f]])
        self.assertEqual([p['file'] for p in pages], [b,c,e])
        self.assertTrue(all(p['time_s'] is None for p in pages))
        self.assertFalse((self.workspace/'source/timeline.json').exists())

    def test_clean_pages_must_be_distinct_and_kept(self):
        for bad in ([self.names[0]], [self.names[1]]*2, None):
            with self.subTest(bad=bad):
                assets.write_json(self.m['review_json'], dict(self.review, question_pages=bad))
                with self.assertRaisesRegex(ValueError, 'question_pages'):
                    artifacts.compose(self.manifest)

    def test_wrong_kept_order_and_noncontiguous_groups_are_rejected(self):
        r = dict(self.review, kept=self.review['kept'][::-1])
        assets.write_json(self.m['review_json'], r)
        with self.assertRaisesRegex(ValueError, 'source-map order'):
            artifacts.compose(self.manifest)
        self.review['removed'][0]['covered_by'] = self.names[1]
        assets.write_json(self.m['review_json'], self.review)
        with self.assertRaisesRegex(ValueError, 'Non-contiguous'):
            artifacts.compose(self.manifest)

    @requires_pdf
    def test_actual_pdf_pages_swapped_with_correct_count_are_rejected(self):
        artifacts.compose(self.manifest)
        pdf = Path(self.m['output_pdf'])
        with pymupdf.open(pdf) as old, pymupdf.open() as new:
            for i in [1,0,2]:
                new.insert_pdf(old, from_page=i, to_page=i)
            swapped = new.tobytes()
        pdf.write_bytes(swapped)
        with self.assertRaisesRegex(ValueError, 'PDF page 1'):
            artifacts.validate_package(self.manifest)
        with self.assertRaisesRegex(ValueError, 'PDF page 1'):
            artifacts.compose(self.manifest)
        self.assertEqual(pdf.read_bytes(), swapped)

    @requires_pdf
    def test_ordered_pdf_works_with_transparent_and_webp_screenshots(self):
        from compact_pdf import compose_pdf, verify_pages
        paths = [self.root/'alpha.png', self.root/'picture.webp']
        Image.new('RGBA', (60,40), (51,22,98,128)).save(paths[0])
        Image.new('RGB', (77,31), 'lime').save(paths[1], lossless=True)
        pdf = self.root/'images.pdf'
        compose_pdf(pdf, paths)
        verify_pages(pdf, paths)

    @requires_pdf
    def test_overlay_on_otherwise_correct_image_blocks_validation(self):
        artifacts.compose(self.manifest)
        pdf = Path(self.m['output_pdf'])
        with pymupdf.open(pdf) as doc:
            page = doc[0]
            page.draw_rect(page.rect, color=None, fill=(1,1,1))
            altered = doc.tobytes()
        pdf.write_bytes(altered)
        with self.assertRaisesRegex(ValueError, 'PDF page 1'):
            artifacts.validate_package(self.manifest)


if __name__ == '__main__':
    unittest.main()
