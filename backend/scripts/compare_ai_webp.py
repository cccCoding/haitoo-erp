"""在本机读取链接文件，下载原图并转换为 WebP，对比大小；无需生产凭据。"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
from pathlib import Path
import statistics
import sys
import time
from urllib.parse import urlsplit

import httpx
from PIL import Image, ImageOps, features

MAX_BYTES = 32 * 1024 * 1024


def download_one(client, url, target):
    parsed = urlsplit(url)
    if parsed.scheme != 'https' or not parsed.netloc or parsed.username or parsed.password:
        raise ValueError('图片链接必须为无凭据的 HTTPS 地址')
    checksum = target.with_suffix(target.suffix + '.sha256')
    if target.is_file() and checksum.is_file():
        if hashlib.sha256(target.read_bytes()).hexdigest() == checksum.read_text().strip():
            return
    temporary = target.with_suffix('.part')
    for attempt in range(3):
        try:
            digest, total = hashlib.sha256(), 0
            with client.stream('GET', url) as response:
                response.raise_for_status()
                expected = response.headers.get('content-length')
                if expected and int(expected) > MAX_BYTES:
                    raise ValueError('图片超过 32 MiB 限制')
                with temporary.open('wb') as stream:
                    for chunk in response.iter_bytes():
                        total += len(chunk)
                        if total > MAX_BYTES:
                            raise ValueError('图片超过 32 MiB 限制')
                        digest.update(chunk)
                        stream.write(chunk)
                if total == 0:
                    raise ValueError('图片为空')
            temporary.replace(target)
            checksum.write_text(digest.hexdigest(), encoding='ascii')
            return
        except (httpx.TransportError, httpx.HTTPStatusError):
            if attempt == 2:
                raise
            time.sleep(attempt + 1)
        finally:
            temporary.unlink(missing_ok=True)


def load_links(path):
    content = path.read_text(encoding='utf-8-sig')
    try:
        manifest = json.loads(content)
    except json.JSONDecodeError:
        urls = [line.strip() for line in content.splitlines() if line.strip()]
        manifest = dict(requested=len(urls), images=[dict(url=url) for url in urls])
    if not isinstance(manifest, dict) or not isinstance(manifest.get('images'), list) or not manifest['images']:
        raise ValueError('链接文件必须是导出的 JSON，或每行一个 HTTPS 链接的文本文件')
    urls = [item['url'] for item in manifest['images']]
    if any(not isinstance(url, str) for url in urls) or len(set(urls)) != len(urls):
        raise ValueError('链接必须为字符串且不能重复')
    manifest.setdefault('requested', len(urls))
    return manifest


def convert_one(source, target, quality=90, method=4):
    started = time.monotonic()
    with Image.open(source) as image:
        if getattr(image, 'n_frames', 1) != 1:
            raise ValueError('不支持多帧图片')
        original_format = image.format
        icc = image.info.get('icc_profile')
        image = ImageOps.exif_transpose(image)
        image = image.convert('RGBA' if image.mode in {'RGBA', 'LA'} or 'transparency' in image.info else 'RGB')
        size = image.size
        options = dict(format='WEBP', quality=quality, method=method)
        if icc:
            options['icc_profile'] = icc
        image.save(target, **options)
    with Image.open(target) as check:
        check.load()
        if check.format != 'WEBP' or check.size != size:
            raise ValueError('转换结果验证失败')
    before, after = source.stat().st_size, target.stat().st_size
    return dict(format=original_format, width=size[0], height=size[1], original_bytes=before,
                webp_bytes=after, saved_bytes=before-after, reduction_percent=round((1-after/before)*100, 4),
                encode_seconds=round(time.monotonic()-started, 4))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--input', type=Path, required=True, help='服务器导出的 JSON 或每行一个链接的文本文件')
    parser.add_argument('--output', type=Path, default=Path('output/ai-webp-benchmark'))
    parser.add_argument('--resume', action='store_true', help='复用原图缓存，重试下载并重新生成对比报告')
    parser.add_argument('--quality', type=int, default=90)
    parser.add_argument('--method', type=int, choices=range(7), default=4, help='编码耗时等级 0～6，默认 4')
    args = parser.parse_args(argv)
    if not 0 <= args.quality <= 100:
        parser.error('quality 必须在 0～100 之间')
    if not features.check('webp'):
        parser.error('当前 Pillow 未启用 WebP 编码')
    manifest = load_links(args.input)
    output = args.output.resolve()
    run = dict(urls=[item['url'] for item in manifest['images']], quality=args.quality, method=args.method)
    if args.resume:
        if json.loads((output / 'run.json').read_text(encoding='utf-8')) != run:
            parser.error('链接或编码参数与原实验不一致，请换一个输出目录')
    elif output.exists() and any(output.iterdir()):
        parser.error('输出目录非空，请换目录或使用 --resume')
    output.mkdir(parents=True, exist_ok=True)
    (output / 'run.json').write_text(json.dumps(run, ensure_ascii=False, indent=2), encoding='utf-8')
    (output / 'originals').mkdir(exist_ok=True)
    (output / 'webp').mkdir(exist_ok=True)
    rows = []
    with httpx.Client(timeout=httpx.Timeout(120, connect=20), follow_redirects=True, headers={'Accept-Encoding': 'identity'}) as client:
        for i, item in enumerate(manifest['images'], 1):
            suffix = Path(urlsplit(item['url']).path).suffix.lower()
            if suffix not in {'.png', '.jpg', '.jpeg', '.webp', '.avif'}:
                suffix = '.image'
            source = output / 'originals' / f'{i:04d}{suffix}'
            target = output / 'webp' / f'{i:04d}.webp'
            row = dict(file=source.name, url=item['url'], status='failed', error='', stage='download')
            try:
                download_one(client, item['url'], source)
                row['stage'] = 'convert'
                row.update(convert_one(source, target, args.quality, args.method), status='ok', stage='done')
            except Exception as exc:
                target.unlink(missing_ok=True)
                row['error'] = type(exc).__name__
            rows.append(row)
            print(f'[{i}/{len(manifest["images"])}] {row["status"]} ({row["stage"]})', file=sys.stderr, flush=True)
    fields = ['file', 'url', 'status', 'stage', 'error', 'format', 'width', 'height', 'original_bytes', 'webp_bytes',
              'saved_bytes', 'reduction_percent', 'encode_seconds']
    with (output / 'comparison.csv').open('w', encoding='utf-8-sig', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)
    ok = [r for r in rows if r['status'] == 'ok']
    summary = dict(quality=args.quality, method=args.method, pillow_version=Image.__version__,
                   webp_version=features.version('webp'), sampled=len(rows), requested=manifest['requested'],
                   successful=len(ok), failed=len(rows)-len(ok))
    if ok:
        before = sum(r['original_bytes'] for r in ok)
        after = sum(r['webp_bytes'] for r in ok)
        ordered = sorted(r['webp_bytes'] for r in ok)
        summary.update(original_bytes=before, webp_bytes=after, saved_bytes=before-after,
                       reduction_percent=round((1-after/before)*100, 4),
                       original_average_bytes=before/len(ok), webp_average_bytes=after/len(ok),
                       webp_median_bytes=statistics.median(ordered),
                       webp_p95_bytes=ordered[max(0, (95*len(ok)+99)//100-1)],
                       not_smaller=sum(r['webp_bytes'] >= r['original_bytes'] for r in ok),
                       encode_seconds=sum(r['encode_seconds'] for r in ok))
        print(f'成功 {len(ok)} 张：原图合计 {before/1024**2:.2f} MiB → WebP {after/1024**2:.2f} MiB')
        print(f'平均每张 {before/len(ok)/1024:.2f} KiB → {after/len(ok)/1024:.2f} KiB；总量减少 {summary["reduction_percent"]:.2f}%')
        print(f'未变小 {summary["not_smaller"]} 张；失败 {summary["failed"]} 张（失败不参与大小统计）')
    (output / 'summary.json').write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding='utf-8')
    print(f'结果目录：{output.resolve()}')
    return 0 if len(ok) == manifest['requested'] else 1


if __name__ == '__main__':
    sys.exit(main())
