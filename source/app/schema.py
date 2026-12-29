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

SCHEMA_VERSION = 4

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


def _migrate_v4(conn) -> None:
    """Версия 4: справочник «Группы доступа каталога» и связь с заказчиками.

    Группа = код города/объекта (catalog_group тарифа). Заказчик может
    иметь несколько групп (многие-ко-многим). Существующие коды тарифа
    попадают в справочник автоматически; связи с заказчиками назначаются
    пользователем вручную.
    """
    conn.execute(text("""
        CREATE TABLE IF NOT EXISTS catalog_groups (
            id INTEGER PRIMARY KEY,
            code VARCHAR(100) NOT NULL UNIQUE,
            name VARCHAR(255),
            is_active BOOLEAN DEFAULT 1 NOT NULL
        )
    """))
    # Чиним NULL в is_active (таблица могла быть создана ORM без server_default)
    conn.execute(text("UPDATE catalog_groups SET is_active = 1 WHERE is_active IS NULL"))
    conn.execute(text("""
        CREATE TABLE IF NOT EXISTS zakazchik_catalog_groups (
            zakazchik_id INTEGER NOT NULL REFERENCES zakazchiki(id) ON DELETE CASCADE,
            catalog_group_id INTEGER NOT NULL REFERENCES catalog_groups(id) ON DELETE CASCADE,
            UNIQUE (zakazchik_id, catalog_group_id)
        )
    """))
    # Автозаполнение справочника кодами активного тарифа
    tarif_columns = _table_columns(conn, "tarif")
    if "catalog_group" in tarif_columns:
        conn.execute(text("""
            INSERT INTO catalog_groups (code)
            SELECT DISTINCT t.catalog_group FROM tarif t
            WHERE t.catalog_group IS NOT NULL AND TRIM(t.catalog_group) <> ''
              AND NOT EXISTS (
                  SELECT 1 FROM catalog_groups g WHERE g.code = TRIM(t.catalog_group)
              )
        """))
        # Индекс для поиска тарифа по коду группы
        conn.execute(text(
            "CREATE INDEX IF NOT EXISTS idx_tarif_catalog_group ON tarif (catalog_group)"
        ))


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
        _migrate_v4(conn)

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
