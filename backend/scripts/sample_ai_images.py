"""在服务器只读随机抽取 AI 图片链接，不下载图片，不请求 R2。"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import random
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session

from app.config import Settings
from app.models import AIImageCandidate, ImageFile, PodTask
from app.ai_image_storage import key_from_url


def sample_records(engine, settings, count, seed, company_id=None, *, png_only=False):
    """按唯一桶/key 做蓄水池抽样；固定任务上界，分页释放数据库连接。"""
    rng, sample, seen = random.Random(seed), [], set()
    pending_base = settings.r2_ai_pending_public_base_url
    last = 0
    with Session(engine) as db:
        upper = db.scalar(select(func.max(PodTask.id))) or 0
    while last < upper:
        with Session(engine) as db:
            stmt = select(PodTask.id, PodTask.company_id, PodTask.result_urls, PodTask.storage_context).where(
                PodTask.id > last, PodTask.id <= upper).order_by(PodTask.id).limit(500)
            if company_id is not None:
                stmt = stmt.where(PodTask.company_id == company_id)
            tasks = db.execute(stmt).all()
            if not tasks:
                break
            candidates = list(db.scalars(select(AIImageCandidate).where(
                AIImageCandidate.task_id.in_([t.id for t in tasks]))))
            files = {f.id: f for f in db.scalars(select(ImageFile).where(
                ImageFile.id.in_([c.image_file_id for c in candidates if c.image_file_id])))}
            mapping = {(c.task_id, c.run_id, c.source_url): c for c in candidates}
            for task in tasks:
                for source in task.result_urls if isinstance(task.result_urls, list) else []:
                    if not isinstance(source, str):
                        continue
                    candidate = mapping.get((task.id, (task.storage_context or {}).get('run_id'), source))
                    image = files.get(candidate.image_file_id) if candidate else None
                    if image and image.company_id != task.company_id:
                        continue
                    url = image.url if image else source
                    key = key_from_url(url, settings.r2_public_base_url) if settings.r2_public_base_url else None
                    bucket = settings.r2_bucket
                    if key:
                        if not key.startswith(('generated/', 'images/')) or f'/company/{task.company_id}/' not in f'/{key}':
                            continue
                    elif pending_base and candidate:
                        key = key_from_url(url, pending_base)
                        bucket = settings.r2_ai_pending_bucket
                        if (candidate.state in {'invalid', 'expired'} or not key or key != candidate.object_key
                                or bucket != candidate.bucket or candidate.company_id != task.company_id
                                or candidate.expires_at and candidate.expires_at <= datetime.now(timezone.utc).replace(tzinfo=None)):
                            continue
                    else:
                        continue
                    if png_only:
                        mime = image.mime_type if image else candidate.mime_type if candidate else None
                        if not key.lower().endswith('.png') or (mime and mime != 'image/png'):
                            continue
                    identity = (bucket, key)
                    if identity in seen:
                        continue
                    seen.add(identity)
                    row = dict(task_id=task.id, company_id=task.company_id, bucket=bucket, key=key,
                               url=url)
                    if len(sample) < count:
                        sample.append(row)
                    else:
                        index = rng.randrange(len(seen))
                        if index < count:
                            sample[index] = row
            last = tasks[-1].id
        print(f'已扫描至任务 {last}/{upper}，发现 {len(seen)} 个唯一图片对象', file=sys.stderr, flush=True)
    return sample, len(seen)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', default='-', help='链接 JSON 文件路径；默认输出到标准输出，可用 > 保存')
    parser.add_argument('--count', type=int, default=1000)
    parser.add_argument('--seed', type=int, default=20261118)
    parser.add_argument('--company-id', type=int)
    parser.add_argument('--png-only', action='store_true', help='只从现存的 PNG 结果图中抽样')
    parser.add_argument('--env-file', default='.env', help='读取该环境配置；进程环境变量优先')
    args = parser.parse_args(argv)
    if args.count < 1:
        parser.error('count 必须大于零')
    path = Path(args.output) if args.output != '-' else None
    if path and path.exists():
        parser.error('输出文件已存在，请换一个文件名')
    settings = Settings(_env_file=args.env_file)
    engine = create_engine(settings.database_url, pool_pre_ping=True)
    try:
        rows, population = sample_records(engine, settings, args.count, args.seed, args.company_id, png_only=args.png_only)
    finally:
        engine.dispose()
    manifest = dict(version=2, seed=args.seed, requested=args.count, population=population,
                    created_at=datetime.now(timezone.utc).isoformat(), images=rows)
    if args.png_only:
        manifest['png_only'] = True
    content = json.dumps(manifest, ensure_ascii=False, indent=2)
    if path:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open('x', encoding='utf-8') as stream:
            stream.write(content + '\n')
    else:
        print(content)
    print(f'已导出 {len(rows)}/{args.count} 张图片链接；唯一候选对象 {population}。未请求 R2，链接可用性由本机下载验证。',
          file=sys.stderr)
    return 0 if len(rows) == args.count else 1


if __name__ == '__main__':
    try:
        sys.exit(main())
    except Exception as exc:
        print(f'执行失败：{type(exc).__name__}；请检查配置、权限和输出目录。', file=sys.stderr)
        sys.exit(1)
