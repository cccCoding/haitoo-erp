"""离线验证抽样、断点下载及 WebP 和 JPG 体积对比。"""
import csv
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from datetime import datetime, timedelta
from unittest.mock import patch

import httpx
from PIL import Image
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.config import Settings
from app.database import Base
from app.models import AIImageCandidate, ImageFile, PodTask
from scripts.sample_ai_images import sample_records, main as export
from scripts.compare_ai_webp import download_one, load_links, main as compare


class BenchmarkTests(unittest.TestCase):
    def test_direct_candidates_prefer_formal_and_skip_expired(self):
        engine = create_engine('sqlite://')
        Base.metadata.create_all(engine)
        with Session(engine) as db:
            task = PodTask(company_id=1, template_id=1, created_by=1,
                           storage_context={'run_id': 'run'}, result_urls=[f'https://pending.example/{i}.png' for i in range(3)])
            image = ImageFile(company_id=1, object_key='images/company/1/a.png',
                              url='https://images.example/images/company/1/a.png', mime_type='image/png',
                              size_bytes=100, source_type='grsai_generated', source_ref='1')
            db.add_all([task, image])
            db.flush()
            for i in range(3):
                db.add(AIImageCandidate(company_id=1, task_id=task.id, run_id='run', position=i,
                    source_url=f'https://pending.example/{i}.png', url_hash=str(i), bucket='pending',
                    object_key=f'{i}.png', image_file_id=image.id if i == 0 else None,
                    expires_at=datetime.utcnow()+timedelta(days=-1 if i == 2 else 1)))
            db.commit()
        settings = Settings(_env_file=None, r2_public_base_url='https://images.example', r2_bucket='images',
                            r2_ai_pending_public_base_url='https://pending.example', r2_ai_pending_bucket='pending')
        rows, total = sample_records(engine, settings, 10, 1)
        self.assertEqual(total, 2)
        self.assertEqual({(r['bucket'], r['key']) for r in rows},
                         {('images', 'images/company/1/a.png'), ('pending', '1.png')})
        self.assertEqual({r['url'] for r in rows},
                         {'https://images.example/images/company/1/a.png', 'https://pending.example/1.png'})
        engine.dispose()

    def test_sampling_deduplicates_and_is_reproducible(self):
        engine = create_engine('sqlite://')
        Base.metadata.create_all(engine)
        base = 'https://images.example'
        urls = [f'{base}/generated/task/company/1/{i}.png' for i in range(30)]
        with Session(engine) as db:
            db.add(PodTask(company_id=1, template_id=1, created_by=1, result_urls=urls + urls))
            db.add(PodTask(company_id=1, template_id=1, created_by=1,
                           result_urls=[urls[0], 'https://outside.example/a.png',
                                        f'{base}/generated/task/company/2/wrong.png']))
            db.commit()
        settings = Settings(_env_file=None, r2_public_base_url=base, r2_bucket='images')
        first, population = sample_records(engine, settings, 10, 123)
        second, _ = sample_records(engine, settings, 10, 123)
        self.assertEqual(first, second)
        self.assertEqual(population, 30)
        self.assertEqual(len(first), 10)
        self.assertEqual(sample_records(engine, settings, 10, 123, company_id=2), ([], 0))
        with Session(engine) as db:
            db.add(PodTask(company_id=1, template_id=1, created_by=1,
                           result_urls=[f'{base}/generated/task/company/1/result.webp']))
            db.commit()
        self.assertEqual(sample_records(engine, settings, 10, 123)[1], 31)
        self.assertEqual(sample_records(engine, settings, 10, 123, png_only=True), (first, 30))
        engine.dispose()

    def test_download_and_resume_use_hash(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            calls = []
            def handle(request):
                calls.append(request.url)
                return httpx.Response(200, content=b'abc')
            client = httpx.Client(transport=httpx.MockTransport(handle))
            target = root / 'a.png'
            download_one(client, 'https://images.example/a.png', target)
            self.assertEqual(target.with_suffix('.png.sha256').read_text(), hashlib.sha256(b'abc').hexdigest())
            download_one(client, 'https://images.example/a.png', target)
            self.assertEqual(len(calls), 1)
            (root / 'a.png').write_bytes(b'broken')
            download_one(client, 'https://images.example/a.png', target)
            self.assertEqual(len(calls), 2)
            client.close()

    def test_comparison_checks_alpha_dimensions_and_failure_denominator(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source = root / 'a.png'
            Image.new('RGBA', (64, 80), (100, 120, 130, 90)).save(source)
            manifest = dict(requested=2, images=[dict(url='https://images.example/a.png'),
                                                dict(url='https://images.example/broken.png')])
            links = root / 'links.json'
            links.write_text(json.dumps(manifest))
            result = root / 'result'
            def handle(request):
                return httpx.Response(200, content=source.read_bytes() if request.url.path == '/a.png' else b'not an image')
            with patch('scripts.compare_ai_webp.httpx.Client', return_value=httpx.Client(transport=httpx.MockTransport(handle))):
                self.assertEqual(compare(['--input', str(links), '--output', str(result)]), 1)
            summary = json.loads((result / 'summary.json').read_text())
            self.assertEqual(summary['successful'], 1)
            self.assertEqual(summary['failed'], 1)
            self.assertEqual(summary['original_bytes'], source.stat().st_size)
            with Image.open(result / 'webp' / '0001.webp') as image:
                self.assertEqual(image.size, (64, 80))
                self.assertEqual(image.mode, 'RGBA')
                self.assertEqual(image.getpixel((0, 0))[3], 90)
            self.assertTrue((result / 'comparison.csv').is_file())

    def test_local_jpg_comparison_reports_real_size_and_flattens_transparency(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source = root / 'transparent.png'
            Image.new('RGBA', (64, 80), (100, 120, 130, 0)).save(source)
            result = root / 'result'
            with patch('scripts.compare_ai_webp.httpx.Client') as client:
                self.assertEqual(compare(['--local-files', str(source), '--format', 'jpg', '--output', str(result)]), 0)
                client.assert_not_called()

            target = result / 'jpg' / '0001.jpg'
            with Image.open(target) as image:
                self.assertEqual((image.format, image.mode, image.size), ('JPEG', 'RGB', (64, 80)))
                self.assertEqual(image.getpixel((0, 0)), (255, 255, 255))
            with (result / 'comparison.csv').open(encoding='utf-8-sig', newline='') as stream:
                row = next(csv.DictReader(stream))
            summary = json.loads((result / 'summary.json').read_text())
            self.assertEqual(row['source_path'], str(source.resolve()))
            self.assertEqual(int(row['jpg_bytes']), target.stat().st_size)
            self.assertEqual(summary['jpg_average_bytes'], target.stat().st_size)
            self.assertEqual(summary['original_bytes'], source.stat().st_size)

    def test_png_manifest_excludes_mislabeled_webp_from_jpg_comparison(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source = root / 'valid.png'
            webp = root / 'mislabeled.png'
            with Image.new('RGB', (64, 80), 'red') as image:
                image.save(source)
                image.save(webp, format='WEBP')
            links = root / 'links.json'
            links.write_text(json.dumps(dict(png_only=True, images=[
                dict(url=f'https://images.example/{file.name}') for file in (source, webp)
            ])))
            result = root / 'result'

            def handle(request):
                return httpx.Response(200, content=(root / request.url.path.lstrip('/')).read_bytes())

            with patch('scripts.compare_ai_webp.httpx.Client', return_value=httpx.Client(transport=httpx.MockTransport(handle))):
                self.assertEqual(compare(['--input', str(links), '--format', 'jpg', '--output', str(result)]), 1)
            self.assertEqual([file.name for file in (result / 'jpg').iterdir()], ['0001.jpg'])
            summary = json.loads((result / 'summary.json').read_text())
            self.assertEqual((summary['successful'], summary['failed']), (1, 1))
            self.assertEqual(summary['original_bytes'], source.stat().st_size)
            with (result / 'comparison.csv').open(encoding='utf-8-sig', newline='') as stream:
                self.assertEqual(list(csv.DictReader(stream))[1]['error'], 'UnexpectedInputFormat')

    def test_export_only_writes_links(self):
        with tempfile.TemporaryDirectory() as folder:
            output = Path(folder) / 'links.json'
            with patch('scripts.sample_ai_images.create_engine') as engine, patch(
                    'scripts.sample_ai_images.sample_records', return_value=([dict(url='https://images.example/a.png')], 1)):
                self.assertEqual(export(['--output', str(output), '--count', '1']), 0)
                engine.return_value.dispose.assert_called_once()
            self.assertEqual(load_links(output)['images'][0]['url'], 'https://images.example/a.png')
            text = Path(folder) / 'links.txt'
            text.write_text('https://images.example/a.png\n\nhttps://images.example/b.png\n')
            self.assertEqual(load_links(text)['requested'], 2)


if __name__ == '__main__':
    unittest.main()
