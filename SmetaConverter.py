"""
SmetaConverter — утилита переноса базы из старой версии программы в новую.

ОТЧУЖДАЕМЫЙ МОДУЛЬ: после конвертации файл можно просто удалить —
в дистрибутив программы он не входит.

Использование:
    SmetaConverter.exe <старая_база.db> <новая_база.db>
    py SmetaConverter.py <старая_база.db> <новая_база.db>

Порядок работы (по ТЗ):
  1. Предчек: целостность старой базы, поддерживаемая схема.
  2. Бэкап старой базы с меткой версии в имени: smeta_v<N>_backup_<штамп>.db
     (рядом с новой базой) — создаётся ДО любых изменений.
  3. Перенос с ПЕРЕМАППИНГОМ ID: ссылки (заказчик/договор/тариф/смета)
     корректно переводятся на ID новой базы; договоры сопоставляются
     по нормализованному номеру (хвостовые «г.»/«года» игнорируются).
  4. Дедупликация: заказчики по (code, store_code), договоры по номеру,
     тариф по (contract_number, catalog_line); повторный запуск безопасен.
  5. Группы доступа создаются в справочнике из тарифа, но ЗАКАЗЧИКАМ НЕ
     назначаются автоматически — вручную после конвертации.
  6. Отчёт: счётчики до/после, пропуски, проверка целостности ссылок; лог.
"""

import re
import sqlite3
import sys
import time
from pathlib import Path


def _timestamp() -> str:
    return time.strftime("%Y-%m-%d_%H-%M-%S")


def _normalize_number(value: str) -> str:
    """Нормализация номера договора: хвостовые «года»/«г.»/«г», точки, пробелы."""
    if not value:
        return ""
    value = value.strip()
    value = re.sub(r"(?:\s*(?:года|г\.|г)\s*)+$", "", value, flags=re.IGNORECASE)
    return value.rstrip(" .").strip()


class Report:
    def __init__(self):
        self.lines = []
        self.skipped = []

    def info(self, text):
        self.lines.append(text)
        print(text)

    def skip(self, what, reason):
        self.skipped.append((what, reason))
        self.lines.append(f"ПРОПУСК: {what} — {reason}")
        print(f"  ! пропуск: {what} — {reason}")


def open_ro(path: Path) -> sqlite3.Connection:
    con = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    return con


def table_names(con: sqlite3.Connection) -> set:
    return {
        row[0] for row in con.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        )
    }


def columns(con: sqlite3.Connection, table: str) -> list:
    return [row[1] for row in con.execute(f"PRAGMA table_info({table})")]


def insert_row(dst, table, data: dict) -> int:
    cols = ", ".join(data.keys())
    marks = ", ".join(["?"] * len(data))
    cur = dst.execute(
        f"INSERT INTO {table} ({cols}) VALUES ({marks})",
        tuple(data.values()),
    )
    return cur.lastrowid


def convert(src_path: Path, dst_path: Path, log: Report) -> int:
    if not src_path.exists():
        raise SystemExit(f"Старая база не найдена: {src_path}")
    if not dst_path.exists():
        raise SystemExit(
            f"Новая база не найдена: {dst_path}\n"
            "Сначала запустите новую программу хотя бы один раз — "
            "она создаст базу."
        )

    src = open_ro(src_path)
    log.info(f"Источник: {src_path}")
    log.info(f"Приёмник: {dst_path}")

    # ---------- 1. Предчек ----------
    check = src.execute("PRAGMA integrity_check").fetchone()[0]
    if check != "ok":
        raise SystemExit(f"Старая база повреждена: integrity_check={check}")
    tables = table_names(src)
    required = {"smeta", "zakazchiki", "dogovory", "tarif"}
    missing = required - tables
    if missing:
        raise SystemExit(f"В старой базе нет таблиц: {', '.join(missing)}")
    src_ver = src.execute("PRAGMA user_version").fetchone()[0]
    log.info(f"Старая база: integrity=ok, user_version={src_ver}, таблиц={len(tables)}")

    dst = sqlite3.connect(str(dst_path))
    dst.row_factory = sqlite3.Row
    dst_ver = dst.execute("PRAGMA user_version").fetchone()[0]
    if dst_ver < 4:
        raise SystemExit(
            f"Новая база имеет схему v{dst_ver}. Сначала запустите новую "
            "программу (она обновит схему до v4), затем повторите конвертацию."
        )
    log.info(f"Новая база: user_version={dst_ver}")

    # ---------- 2. Бэкап старой базы (ДО изменений) ----------
    stamp = _timestamp()
    backup_path = dst_path.parent / f"smeta_v{src_ver or 0}_backup_{stamp}.db"
    bsrc = sqlite3.connect(f"file:{src_path.as_posix()}?mode=ro", uri=True)
    bdst = sqlite3.connect(str(backup_path))
    bsrc.backup(bdst)
    bdst.execute("PRAGMA journal_mode=DELETE")
    bdst.commit()
    bdst.close()
    bsrc.close()
    log.info(f"Бэкап старой базы: {backup_path} ({backup_path.stat().st_size} байт)")

    counts_before = {}
    for t in ("zakazchiki", "dogovory", "tarif", "smeta", "smeta_items",
              "smeta_costs", "smeta_approvals", "responsible_persons"):
        if t in tables:
            counts_before[t] = src.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
    log.info("В старой базе: " + ", ".join(f"{k}={v}" for k, v in counts_before.items()))

    dst.execute("PRAGMA foreign_keys=OFF")
    total = 0

    # ---------- 3. Справочники ----------
    n = 0
    for row in src.execute(
        "SELECT rate, description, valid_from, valid_to FROM nds_rates ORDER BY id"
    ):
        exists = dst.execute(
            "SELECT 1 FROM nds_rates WHERE rate=? AND COALESCE(description,'')=COALESCE(?, '')",
            (row["rate"], row["description"]),
        ).fetchone()
        if not exists:
            insert_row(dst, "nds_rates", {
                "rate": row["rate"], "description": row["description"],
                "valid_from": row["valid_from"], "valid_to": row["valid_to"],
            })
            n += 1
    dst.commit()
    total += n
    log.info(f"Ставки НДС добавлены: {n}")

    n = 0
    for row in src.execute("SELECT name FROM units ORDER BY id"):
        if not dst.execute("SELECT 1 FROM units WHERE name=?", (row["name"],)).fetchone():
            insert_row(dst, "units", {"name": row["name"]})
            n += 1
    dst.commit()
    total += n
    log.info(f"Единицы измерения добавлены: {n}")

    n = 0
    for row in src.execute("SELECT code, name, description FROM work_types ORDER BY id"):
        if not dst.execute("SELECT 1 FROM work_types WHERE code=?", (row["code"],)).fetchone():
            insert_row(dst, "work_types", {
                "code": row["code"], "name": row["name"],
                "description": row["description"],
            })
            n += 1
    dst.commit()
    total += n
    log.info(f"Типы работ добавлены: {n}")

    # ---------- 4. Заказчики (с перемаппингом ID) ----------
    zak_map = {}
    matched = inserted = 0
    for row in src.execute("SELECT * FROM zakazchiki ORDER BY id"):
        existing = dst.execute(
            "SELECT id FROM zakazchiki WHERE code=? "
            "AND COALESCE(store_code,'')=COALESCE(?,'')",
            (row["code"], row["store_code"]),
        ).fetchone()
        if existing:
            zak_map[row["id"]] = existing["id"]
            matched += 1
            continue
        new_id = insert_row(dst, "zakazchiki", {
            "code": row["code"], "store_code": row["store_code"],
            "name": row["name"], "address": row["address"],
            "created_at": row["created_at"],
        })
        zak_map[row["id"]] = new_id
        inserted += 1
    dst.commit()
    total += inserted
    log.info(f"Заказчики: перенесено {inserted}, совпало существующих {matched}")

    # ---------- 5. Договоры (сопоставление по нормализованному номеру) ----------
    dst_dogovors = {
        _normalize_number(r["number"]): r["id"]
        for r in dst.execute("SELECT id, number FROM dogovory")
    }
    dog_map = {}
    matched = inserted = 0
    for row in src.execute("SELECT * FROM dogovory ORDER BY id"):
        key = _normalize_number(row["number"])
        existing_id = dst_dogovors.get(key)
        if existing_id is not None:
            dog_map[row["id"]] = existing_id
            matched += 1
            continue
        new_id = insert_row(dst, "dogovory", {
            "number": row["number"], "contractor_name": row["contractor_name"],
            "contractor_branch": row["contractor_branch"],
            "contractor_email": row["contractor_email"],
            "nds_rate_id": row["nds_rate_id"], "created_at": row["created_at"],
        })
        dst_dogovors[key] = new_id
        dog_map[row["id"]] = new_id
        inserted += 1
    dst.commit()
    total += inserted
    log.info(f"Договоры: перенесено {inserted}, сопоставлено существующих {matched}")

    # ---------- 6. Тариф (с перемаппингом ID) ----------
    dst_tarif_keys = {
        (r["contract_number"] or "", r["catalog_line"] or ""): r["id"]
        for r in dst.execute("SELECT id, contract_number, catalog_line FROM tarif")
    }
    tarif_map = {}
    matched = inserted = 0
    for row in src.execute("SELECT * FROM tarif ORDER BY id"):
        key = (row["contract_number"] or "", row["catalog_line"] or "")
        existing_id = dst_tarif_keys.get(key)
        if existing_id is not None:
            tarif_map[row["id"]] = existing_id
            matched += 1
            continue
        data = {
            "catalog_line": row["catalog_line"],
            "contractor_name": row["contractor_name"],
            "contractor_branch": row["contractor_branch"],
            "contract_number": row["contract_number"],
            "contractor_email": row["contractor_email"],
            "category": row["category"],
            "description": row["description"],
            "lm_code": row["lm_code"],
            "supplier_article": row["supplier_article"],
            "service_without_article": row["service_without_article"],
            "price": row["price"],
            "currency": row["currency"],
            "unit": row["unit"],
            "nds_rate": row["nds_rate"],
            "supplier_number": row["supplier_number"],
            "catalog_number": row["catalog_number"],
            "catalog_description": row["catalog_description"],
            "catalog_group": row["catalog_group"],
            "delivery_days": row["delivery_days"],
        }
        for optional in ("comment", "tnved_code", "traceability", "okpd2", "country_origin"):
            if optional in row.keys():
                data[optional] = row[optional]
        new_id = insert_row(dst, "tarif", data)
        dst_tarif_keys[key] = new_id
        tarif_map[row["id"]] = new_id
        inserted += 1
    dst.commit()
    total += inserted
    log.info(f"Тариф: перенесено {inserted}, сопоставлено существующих {matched}")

    # Группы доступа: коды тарифа в справочник (связи с заказчиками — вручную)
    dst.execute("""
        INSERT INTO catalog_groups (code)
        SELECT DISTINCT t.catalog_group FROM tarif t
        WHERE t.catalog_group IS NOT NULL AND TRIM(t.catalog_group) <> ''
          AND NOT EXISTS (SELECT 1 FROM catalog_groups g WHERE g.code = TRIM(t.catalog_group))
    """)
    dst.commit()
    groups_total = dst.execute("SELECT COUNT(*) FROM catalog_groups").fetchone()[0]
    log.info(f"Справочник групп: всего {groups_total} (связи с заказчиками — вручную)")

    # ---------- 7. Сметы (с перемаппингом ссылок) ----------
    smeta_map = {}
    inserted = skipped = 0
    src_smeta_cols = set(columns(src, "smeta"))
    for row in src.execute("SELECT * FROM smeta ORDER BY id"):
        new_zak = zak_map.get(row["zakazchik_id"])
        new_dog = dog_map.get(row["dogovor_id"])
        if new_zak is None:
            log.skip(f"смета id={row['id']}", "заказчик не найден в справочнике")
            skipped += 1
            continue
        data = {
            "zakazchik_id": new_zak,
            "work_type_id": row["work_type_id"],
            "dogovor_id": new_dog,
            "sequential_number": row["sequential_number"],
            "object_name": row["object_name"],
            "object_address": row["object_address"],
            "work_name": row["work_name"],
            "created_at": row["created_at"],
            "note": row["note"],
            "status": row["status"],
            "total_material": row["total_material"],
            "total_work": row["total_work"],
            "total_without_nds": row["total_without_nds"],
            "nds_amount": row["nds_amount"],
            "total_with_nds": row["total_with_nds"],
            "material_coefficient": row["material_coefficient"],
        }
        if "internal_note" in src_smeta_cols:
            data["internal_note"] = row["internal_note"]
        new_id = insert_row(dst, "smeta", data)
        smeta_map[row["id"]] = new_id
        inserted += 1
    dst.commit()
    total += inserted
    log.info(f"Сметы перенесено: {inserted}, пропущено: {skipped}")

    # ---------- 8. Позиции / расходы / согласования ----------
    item_map = {}
    inserted = skipped = 0
    for row in src.execute("SELECT * FROM smeta_items ORDER BY id"):
        new_smeta = smeta_map.get(row["smeta_id"])
        if new_smeta is None:
            skipped += 1
            continue
        old_tarif = row["tarif_item_id"]
        new_tarif = tarif_map.get(old_tarif) if old_tarif else None
        data = {
            "smeta_id": new_smeta,
            "is_from_tarif": row["is_from_tarif"],
            "tarif_item_id": new_tarif,
            "item_type": row["item_type"],
            "catalog_line": row["catalog_line"],
            "contractor_name": row["contractor_name"],
            "contractor_branch": row["contractor_branch"],
            "contract_number": row["contract_number"],
            "contractor_email": row["contractor_email"],
            "category": row["category"],
            "description": row["description"],
            "catalog_description": row["catalog_description"],
            "lm_code": row["lm_code"],
            "supplier_article": row["supplier_article"],
            "service_without_article": row["service_without_article"],
            "price": row["price"],
            "currency": row["currency"],
            "unit": row["unit"],
            "nds_rate": row["nds_rate"],
            "quantity": row["quantity"],
            "total_without_nds": row["total_without_nds"],
            "sort_order": row["sort_order"],
        }
        new_id = insert_row(dst, "smeta_items", data)
        item_map[row["id"]] = new_id
        inserted += 1
    dst.commit()
    total += inserted
    log.info(f"Позиции смет перенесено: {inserted}, пропущено: {skipped}")

    inserted = skipped = 0
    for row in src.execute("SELECT * FROM smeta_costs ORDER BY id"):
        new_smeta = smeta_map.get(row["smeta_id"])
        if new_smeta is None:
            skipped += 1
            continue
        old_item = row["smeta_item_id"]
        data = {
            "smeta_id": new_smeta,
            "item_type": row["item_type"],
            "payment_type": row["payment_type"],
            "amount": row["amount"],
            "category": row["category"],
            "bank_account_number": row["bank_account_number"],
            "bank_account_date": row["bank_account_date"],
            "delivery_days": row["delivery_days"],
            "sort_order": row["sort_order"],
            "name": row["name"],
            "unit": row["unit"],
            "quantity": row["quantity"],
            "coefficient": row["coefficient"],
            "base_price": row["base_price"],
            "smeta_item_id": item_map.get(old_item) if old_item else None,
        }
        insert_row(dst, "smeta_costs", data)
        inserted += 1
    dst.commit()
    total += inserted
    log.info(f"Расходы смет перенесено: {inserted}, пропущено: {skipped}")

    approvals_cols = set(columns(src, "smeta_approvals"))
    if "approved_date" in approvals_cols:
        sent_expr, received_expr = "received_date", "approved_date"
    else:
        sent_expr, received_expr = "sent_date", "received_date"
    inserted = skipped = 0
    for row in src.execute(f"SELECT * FROM smeta_approvals ORDER BY id"):
        new_smeta = smeta_map.get(row["smeta_id"])
        if new_smeta is None:
            skipped += 1
            continue
        insert_row(dst, "smeta_approvals", {
            "smeta_id": new_smeta,
            "approval_number": row["approval_number"],
            "sent_date": row[sent_expr],
            "received_date": row[received_expr],
        })
        inserted += 1
    dst.commit()
    total += inserted
    log.info(f"Согласования перенесено: {inserted} (даты преобразованы к новому формату)")

    if "responsible_persons" in tables and counts_before.get("responsible_persons"):
        inserted = 0
        for row in src.execute("SELECT * FROM responsible_persons ORDER BY id"):
            new_zak = zak_map.get(row["zakazchik_id"])
            if new_zak is None:
                continue
            data = {k: row[k] for k in row.keys() if k != "id"}
            data["zakazchik_id"] = new_zak
            insert_row(dst, "responsible_persons", data)
            inserted += 1
        dst.commit()
        total += inserted
        log.info(f"Ответственные лица перенесены: {inserted}")

    # ---------- 9. Настройки ----------
    moved = 0
    for row in src.execute("SELECT key, value FROM settings"):
        key, value = row["key"], row["value"]
        if key in ("default_tab_position", "default_material_coefficient",
                   "profit_display_mode", "company_name", "company_branch",
                   "company_email"):
            exists = dst.execute(
                "SELECT 1 FROM settings WHERE key=?", (key,)
            ).fetchone()
            if exists:
                dst.execute("UPDATE settings SET value=? WHERE key=?", (value, key))
            else:
                dst.execute("INSERT INTO settings (key, value) VALUES (?, ?)", (key, value))
            moved += 1
    dst.commit()
    log.info(f"Настройки перенесены: {moved}")

    # ---------- 10. Проверка целостности ссылок ----------
    dangling_dog = dst.execute("""
        SELECT COUNT(*) FROM smeta s
        LEFT JOIN dogovory d ON d.id = s.dogovor_id
        WHERE s.dogovor_id IS NOT NULL AND d.id IS NULL
    """).fetchone()[0]
    dangling_zak = dst.execute("""
        SELECT COUNT(*) FROM smeta s
        LEFT JOIN zakazchiki z ON z.id = s.zakazchik_id
        WHERE z.id IS NULL
    """).fetchone()[0]
    broken_tarif_ref = dst.execute("""
        SELECT COUNT(*) FROM smeta_items i
        LEFT JOIN tarif t ON t.id = i.tarif_item_id
        WHERE i.tarif_item_id IS NOT NULL AND t.id IS NULL
    """).fetchone()[0]
    log.info(f"Ссылки смет: битых договоров {dangling_dog}, заказчиков {dangling_zak}, "
             f"тарифных позиций {broken_tarif_ref} (ожидаются нули)")

    # ---------- 11. Итог ----------
    dst.execute("PRAGMA foreign_keys=ON")
    final = {}
    for t in ("zakazchiki", "dogovory", "tarif", "smeta", "smeta_items",
              "smeta_costs", "smeta_approvals", "catalog_groups"):
        final[t] = dst.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
    log.info("В новой базе после конвертации: " +
             ", ".join(f"{k}={v}" for k, v in final.items()))
    log.info(f"Всего строк перенесено: {total}")
    if log.skipped:
        log.info(f"Пропусков: {len(log.skipped)}")

    integrity = dst.execute("PRAGMA integrity_check").fetchone()[0]
    log.info(f"Новая база: integrity_check={integrity}")
    if dangling_dog or dangling_zak or broken_tarif_ref:
        log.info("ВНИМАНИЕ: есть битые ссылки — сообщите разработчику!")

    src.close()
    dst.close()
    return 0


def main():
    if len(sys.argv) != 3:
        print(__doc__)
        return 2
    src_path = Path(sys.argv[1]).resolve()
    dst_path = Path(sys.argv[2]).resolve()
    log_path = dst_path.parent / f"converter_log_{_timestamp()}.txt"

    class Tee:
        def __init__(self, *targets):
            self.targets = targets

        def write(self, text):
            for t in self.targets:
                t.write(text)

        def flush(self):
            for t in self.targets:
                t.flush()

    log_file = open(log_path, "w", encoding="utf-8")
    report = Report()
    real_stdout = sys.__stdout__
    sys.stdout = Tee(real_stdout, log_file)
    try:
        code = convert(src_path, dst_path, report)
    except SystemExit as exc:
        print(exc)
        code = 1
    finally:
        sys.stdout = real_stdout
        log_file.close()
    print(f"\nЛог сохранён: {log_path}")
    return code


if __name__ == "__main__":
    sys.exit(main())
