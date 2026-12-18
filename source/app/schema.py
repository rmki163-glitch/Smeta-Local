"""
Версионирование схемы SQLite через PRAGMA user_version.

Миграции идемпотентны: на существующей базе досоздаются только недостающие
индексы, повторный запуск ничего не меняет. Новые версии оформляются
отдельным блоком в ensure_schema с увеличением SCHEMA_VERSION.
"""

import logging

from sqlalchemy import text
from sqlalchemy.engine import Engine

logger = logging.getLogger(__name__)

SCHEMA_VERSION = 3

_INDEXES_V1 = (
    "CREATE INDEX IF NOT EXISTS idx_smeta_item_order ON smeta_items (smeta_id, sort_order)",
    "CREATE INDEX IF NOT EXISTS idx_smeta_cost_smeta ON smeta_costs (smeta_id)",
    "CREATE INDEX IF NOT EXISTS idx_smeta_approval_smeta ON smeta_approvals (smeta_id)",
    "CREATE INDEX IF NOT EXISTS idx_smeta_dogovor ON smeta (dogovor_id)",
    "CREATE INDEX IF NOT EXISTS idx_tarif_contract ON tarif (contract_number)",
)

_UNIQUE_TARIF_SQL = (
    "CREATE UNIQUE INDEX IF NOT EXISTS ux_tarif_contract_line "
    "ON tarif (contract_number, catalog_line)"
)


def get_schema_version(conn) -> int:
    return int(conn.execute(text("PRAGMA user_version")).scalar() or 0)


def _has_duplicate_tarif_rows(conn) -> bool:
    row = conn.execute(text(
        "SELECT 1 FROM tarif "
        "GROUP BY contract_number, catalog_line "
        "HAVING COUNT(*) > 1 LIMIT 1"
    )).first()
    return row is not None


def _table_columns(conn, table: str) -> set:
    return {
        row[1]
        for row in conn.execute(text(f"PRAGMA table_info({table})")).fetchall()
    }


def _migrate_v2(conn) -> None:
    """Версия 2: внутренняя заметка сметы, не выводимая на печать.

    Колонка создаётся только если её нет: на свежей базе её уже
    создал create_all, на старой — добавляем через ALTER TABLE.
    """
    if "internal_note" not in _table_columns(conn, "smeta"):
        conn.execute(text(
            "ALTER TABLE smeta ADD COLUMN internal_note TEXT"
        ))
        logger.info("Добавлена колонка smeta.internal_note")


def _migrate_v3(conn) -> None:
    """Версия 3: переименование дат согласования.

    received_date -> sent_date (дата отправки на согласование),
    approved_date -> received_date (дата получения согласования).
    Данные сохраняются. Порядок важен: сначала освобождается имя
    received_date, затем в него переименовывается approved_date.
    """
    columns = _table_columns(conn, "smeta_approvals")
    if "approved_date" not in columns:
        return
    if "sent_date" not in columns:
        conn.execute(text(
            "ALTER TABLE smeta_approvals RENAME COLUMN received_date TO sent_date"
        ))
        logger.info("Переименована колонка smeta_approvals.received_date -> sent_date")
    conn.execute(text(
        "ALTER TABLE smeta_approvals RENAME COLUMN approved_date TO received_date"
    ))
    logger.info("Переименована колонка smeta_approvals.approved_date -> received_date")


def ensure_schema(engine: Engine) -> int:
    """Доводит схему базы до SCHEMA_VERSION. Возвращает итоговую версию."""
    with engine.begin() as conn:
        version = get_schema_version(conn)
        if version >= SCHEMA_VERSION:
            return version

        for sql in _INDEXES_V1:
            conn.execute(text(sql))

        _migrate_v2(conn)
        _migrate_v3(conn)

        if _has_duplicate_tarif_rows(conn):
            logger.warning(
                "В каталоге тарифа есть дубли (договор, № строки) — "
                "уникальный индекс не создан, используется обычный"
            )
            conn.execute(text(
                "CREATE INDEX IF NOT EXISTS idx_tarif_contract_line "
                "ON tarif (contract_number, catalog_line)"
            ))
        else:
            conn.execute(text(_UNIQUE_TARIF_SQL))

        conn.execute(text(f"PRAGMA user_version = {SCHEMA_VERSION}"))
        logger.info("Схема БД обновлена до версии %s", SCHEMA_VERSION)
        return SCHEMA_VERSION
