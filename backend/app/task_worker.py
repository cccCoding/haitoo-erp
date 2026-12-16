"""提交或结果数据库 Worker 的命令行入口。"""
import argparse
import asyncio
import logging
import signal
from datetime import datetime, timezone

from .database import engine
from .logging_config import configure_logging
from .schema_version import assert_schema_current
from .task_jobs import queue_interval, run_cycle
from .product_library_rankings import cleanup_expired_snapshots, recover_interrupted_tasks, run_ranking_task_cycle


async def run_forever(kind: str) -> None:
    if kind == "tk-collection":
        from .tk_collection_worker import process_next
        while True:
            try:
                if await asyncio.to_thread(process_next):
                    continue
            except Exception:
                logging.getLogger(__name__).exception("商品采集队列异常")
            await asyncio.sleep(2)
    if kind in {"image-prepare", "image-convert", "result"}:
        if kind == "image-prepare":
            from .image_prepare_worker import run_worker
        elif kind == "image-convert":
            from .image_convert_worker import run_worker
        else:
            from .result_worker import run_result_worker as run_worker
        current = asyncio.current_task()
        loop = asyncio.get_running_loop()
        loop.add_signal_handler(signal.SIGTERM, current.cancel)
        try:
            await run_worker()
        finally:
            loop.remove_signal_handler(signal.SIGTERM)
        return
    if kind == "product-library-rankings":
        recover_interrupted_tasks()
        cleanup_expired_snapshots()
        last_cleanup = datetime.now(timezone.utc)
    while True:
        if kind == "product-library-rankings":
            if (datetime.now(timezone.utc) - last_cleanup).total_seconds() >= 3600:
                cleanup_expired_snapshots()
                last_cleanup = datetime.now(timezone.utc)
            if not run_ranking_task_cycle():
                await asyncio.sleep(5)
            continue
        processed = await run_cycle(kind)
        if processed == 0:
            await asyncio.sleep(queue_interval(kind))


def main() -> None:
    parser = argparse.ArgumentParser(description="Haitoro 印花任务数据库 Worker")
    parser.add_argument("kind", choices=("tk-collection", "submit", "result", "product-library-rankings", "image-prepare", "image-convert"))
    args = parser.parse_args()
    configure_logging()
    assert_schema_current(engine)
    logging.getLogger(__name__).info("任务 Worker 启动 | kind=%s", args.kind)
    try:
        asyncio.run(run_forever(args.kind))
    except (asyncio.CancelledError, KeyboardInterrupt):
        logging.getLogger(__name__).info("任务 Worker 已停止 | kind=%s", args.kind)


if __name__ == "__main__":
    main()
