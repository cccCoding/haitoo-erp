"""每五分钟发布货盘素材数量快照，模板列表只读取汇总。"""
import logging
import time
from datetime import datetime

from sqlalchemy import and_, delete, func, insert, select, text
from sqlalchemy.orm import Session

from .database import engine
from .models import Company, MaterialAsset, ProductTemplate, SupplyTemplateCount

logger = logging.getLogger(__name__)
REFRESH_SECONDS = 300
LOCK_NAME = "haitoo_supply_template_counts"


def refresh_company(db, company_id):
    """在调用方的事务内替换该公司的模板素材数量快照。"""
    started_at = datetime.utcnow()
    totals = db.execute(select(ProductTemplate.id, func.count(MaterialAsset.id)).outerjoin(
        MaterialAsset, and_(
            MaterialAsset.template_id == ProductTemplate.id,
            MaterialAsset.company_id == ProductTemplate.company_id,
            MaterialAsset.supply_listed.is_(True),
            MaterialAsset.sku.regexp_match(r"\S"), MaterialAsset.url.regexp_match(r"\S"),
        )).where(ProductTemplate.company_id == company_id).group_by(ProductTemplate.id)).all()

    db.execute(delete(SupplyTemplateCount).where(SupplyTemplateCount.company_id == company_id))
    if totals:
        db.execute(insert(SupplyTemplateCount), [dict(company_id=company_id, template_id=template_id,
            material_count=count, updated_at=started_at) for template_id, count in totals])


def run_cycle(bind=engine):
    started = time.monotonic()
    with bind.connect() as connection:
        mysql = connection.dialect.name in ("mysql", "mariadb")
        if mysql:
            connection = connection.execution_options(isolation_level="REPEATABLE READ")
            acquired = connection.scalar(text("SELECT GET_LOCK(:name, 0)"), {"name": LOCK_NAME})
            connection.commit()
            if acquired != 1:
                return
        try:
            with Session(bind=connection) as db:
                companies = db.scalars(select(Company.id)).all()
                db.rollback()
                for company_id in companies:
                    company_started = time.monotonic()
                    try:
                        with db.begin():
                            last_refresh = db.scalar(select(func.min(SupplyTemplateCount.updated_at)).where(
                                SupplyTemplateCount.company_id == company_id))
                            if last_refresh and (datetime.utcnow() - last_refresh).total_seconds() < REFRESH_SECONDS:
                                continue
                            refresh_company(db, company_id)
                        elapsed = time.monotonic() - company_started
                        logger.info("货盘素材统计完成 company_id=%s duration=%.2fs", company_id, elapsed)
                        if elapsed > REFRESH_SECONDS:
                            logger.warning("货盘素材统计耗时超过五分钟 company_id=%s", company_id)
                    except Exception:
                        logger.exception("货盘素材统计失败，保留上一轮快照 company_id=%s", company_id)
        finally:
            if mysql:
                connection.execute(text("SELECT RELEASE_LOCK(:name)"), {"name": LOCK_NAME})
                connection.commit()
    elapsed = time.monotonic() - started
    if elapsed > REFRESH_SECONDS:
        logger.warning("货盘素材统计整轮耗时超过五分钟 duration=%.2fs", elapsed)


def main():
    from .logging_config import configure_logging
    from .schema_version import assert_schema_current
    configure_logging()
    assert_schema_current(engine)
    while True:
        try:
            run_cycle()
        except Exception:
            logger.exception("货盘素材统计轮询失败")
        time.sleep(30)


if __name__ == "__main__":
    main()
