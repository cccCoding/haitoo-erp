"""在本机将链接或本地图片转换为 WebP 或 JPG，对比转换前后的大小。"""
from __future__ import annotations

import argparse
from contextlib import nullcontext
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


class UnexpectedInputFormat(ValueError):
    """解码出的源文件格式与实验要求不符。"""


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


def convert_one(source, target, quality=90, method=4, *, target_format='webp', png_only=False):
    started = time.monotonic()
    with Image.open(source) as image:
        if getattr(image, 'n_frames', 1) != 1:
            raise ValueError('不支持多帧图片')
        original_format = image.format
        if png_only and original_format != 'PNG':
            raise UnexpectedInputFormat('输入图片必须为 PNG')
        icc = image.info.get('icc_profile')
        image = ImageOps.exif_transpose(image)
        image = image.convert('RGBA' if image.mode in {'RGBA', 'LA'} or 'transparency' in image.info else 'RGB')
        size = image.size
        if target_format == 'jpg':
            if image.mode == 'RGBA':
                background = Image.new('RGB', size, 'white')
                background.paste(image, mask=image.getchannel('A'))
                image = background
            options = dict(format='JPEG', quality=quality, subsampling=0, optimize=True)
        else:
            options = dict(format='WEBP', quality=quality, method=method)
        if icc:
            options['icc_profile'] = icc
        image.save(target, **options)
    with Image.open(target) as check:
        check.load()
        if check.format != options['format'] or check.size != size:
            raise ValueError('转换结果验证失败')
    before, after = source.stat().st_size, target.stat().st_size
    return dict(format=original_format, width=size[0], height=size[1], original_bytes=before,
                saved_bytes=before-after, reduction_percent=round((1-after/before)*100, 4),
                encode_seconds=round(time.monotonic()-started, 4), **{f'{target_format}_bytes': after})


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    inputs = parser.add_mutually_exclusive_group(required=True)
    inputs.add_argument('--input', type=Path, help='服务器导出的 JSON 或每行一个链接的文本文件')
    inputs.add_argument('--local-files', type=Path, nargs='+', help='直接比较本地原图，无需下载')
    parser.add_argument('--format', choices=('webp', 'jpg'), default='webp', help='输出格式，默认 webp')
    parser.add_argument('--png-only', action='store_true', help='只转换内容实际为 PNG 的输入图')
    parser.add_argument('--output', type=Path, help='输出目录，默认 output/ai-<格式>-benchmark')
    parser.add_argument('--resume', action='store_true', help='复用已有下载缓存并重新生成对比报告')
    parser.add_argument('--quality', type=int, default=90)
    parser.add_argument('--method', type=int, choices=range(7), default=4, help='WebP 编码耗时等级 0～6，默认 4')
    args = parser.parse_args(argv)
    if not 0 <= args.quality <= 100:
        parser.error('quality 必须在 0～100 之间')
    target_format = args.format
    format_label = {'webp': 'WebP', 'jpg': 'JPG'}[target_format]
    size_field = f'{target_format}_bytes'
    if not features.check(target_format):
        parser.error(f'当前 Pillow 未启用 {format_label} 编码')
    encoding = dict(quality=args.quality)
    if target_format == 'webp':
        encoding['method'] = args.method
    else:
        encoding.update(format='jpg', subsampling='4:4:4', optimize=True)
    if args.local_files:
        paths = [path.resolve() for path in args.local_files]
        if len(set(paths)) != len(paths):
            parser.error('本地图片路径不能重复')
        manifest = dict(requested=len(paths), images=[dict(path=path) for path in paths])
        run = dict(files=[str(path) for path in paths])
    else:
        manifest = load_links(args.input)
        run = dict(urls=[item['url'] for item in manifest['images']])
    png_only = args.png_only or manifest.get('png_only') is True
    if png_only:
        encoding['png_only'] = True
    run.update(encoding)
    output = (args.output or Path(f'output/ai-{target_format}-benchmark')).resolve()
    if args.resume:
        if json.loads((output / 'run.json').read_text(encoding='utf-8')) != run:
            parser.error('输入或编码参数与原实验不一致，请换一个输出目录')
    elif output.exists() and any(output.iterdir()):
        parser.error('输出目录非空，请换目录或使用 --resume')
    output.mkdir(parents=True, exist_ok=True)
    (output / 'run.json').write_text(json.dumps(run, ensure_ascii=False, indent=2), encoding='utf-8')
    if args.input:
        (output / 'originals').mkdir(exist_ok=True)
    (output / target_format).mkdir(exist_ok=True)
    rows = []
    downloader = (httpx.Client(timeout=httpx.Timeout(120, connect=20), follow_redirects=True,
                               headers={'Accept-Encoding': 'identity'}) if args.input else nullcontext())
    with downloader as client:
        for i, item in enumerate(manifest['images'], 1):
            target = output / target_format / f'{i:04d}.{target_format}'
            row = dict(status='failed', error='')
            if client is None:
                source = item['path']
                row.update(source_path=str(source), stage='convert')
            else:
                suffix = Path(urlsplit(item['url']).path).suffix.lower()
                if suffix not in {'.png', '.jpg', '.jpeg', '.webp', '.avif'}:
                    suffix = '.image'
                source = output / 'originals' / f'{i:04d}{suffix}'
                row.update(url=item['url'], stage='download')
            row['file'] = source.name
            try:
                if client is not None:
                    download_one(client, item['url'], source)
                    row['stage'] = 'convert'
                row.update(convert_one(source, target, args.quality, args.method,
                                       target_format=target_format, png_only=png_only),
                           status='ok', stage='done')
            except Exception as exc:
                target.unlink(missing_ok=True)
                row['error'] = type(exc).__name__
            rows.append(row)
            print(f'[{i}/{len(manifest["images"])}] {row["status"]} ({row["stage"]})', file=sys.stderr, flush=True)
    fields = ['file', 'url' if args.input else 'source_path', 'status', 'stage', 'error', 'format', 'width',
              'height', 'original_bytes', size_field,
              'saved_bytes', 'reduction_percent', 'encode_seconds']
    with (output / 'comparison.csv').open('w', encoding='utf-8-sig', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)
    ok = [r for r in rows if r['status'] == 'ok']
    summary = dict(**encoding, pillow_version=Image.__version__, sampled=len(rows), requested=manifest['requested'],
                   successful=len(ok), failed=len(rows)-len(ok))
    summary[f'{target_format}_version'] = features.version(target_format)
    if ok:
        before = sum(r['original_bytes'] for r in ok)
        ordered = sorted(r[size_field] for r in ok)
        after = sum(ordered)
        summary.update(original_bytes=before, saved_bytes=before-after,
                       reduction_percent=round((1-after/before)*100, 4),
                       original_average_bytes=before/len(ok),
                       not_smaller=sum(r[size_field] >= r['original_bytes'] for r in ok),
                       encode_seconds=sum(r['encode_seconds'] for r in ok))
        summary[size_field] = after
        summary[f'{target_format}_average_bytes'] = after/len(ok)
        summary[f'{target_format}_median_bytes'] = statistics.median(ordered)
        summary[f'{target_format}_p95_bytes'] = ordered[max(0, (95*len(ok)+99)//100-1)]
        print(f'成功 {len(ok)} 张：原图合计 {before/1024**2:.2f} MiB → {format_label} {after/1024**2:.2f} MiB')
        direction = '减少' if after <= before else '增加'
        print(f'平均每张 {before/len(ok)/1024:.2f} KiB → {after/len(ok)/1024:.2f} KiB；'
              f'总量{direction} {abs(summary["reduction_percent"]):.2f}%')
        print(f'未变小 {summary["not_smaller"]} 张；失败 {summary["failed"]} 张（失败不参与大小统计）')
    (output / 'summary.json').write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding='utf-8')
    print(f'结果目录：{output.resolve()}')
    return 0 if len(ok) == manifest['requested'] else 1


if __name__ == '__main__':
    sys.exit(main())
