"""
Импорт каталога тарифа из Excel-файлов (tarif_smr.xlsx, tarif_inj.xlsx).

Используется при первом запуске дистрибутива (run_app.py): если база чистая,
каталог тарифа заполняется из Excel-файлов, упакованных внутрь программы.
Правила разбора повторяют scripts/import_tarif.py, но чтение файла идёт
через openpyxl (он уже входит в дистрибутив, в отличие от pandas).
"""

from pathlib import Path

import openpyxl
from sqlalchemy.orm import Session

from app.models import Tarif, NdsRate, Dogovor

# Соответствие заголовков Excel-колонок полям модели Tarif
COLUMN_MAPPING = {
    "№ каталога и строки": "catalog_line",
    "Имя поставщика": "contractor_name",
    "Отделение поставщика": "contractor_branch",
    "№ договора": "contract_number",
    "E-mail поставщика": "contractor_email",
    "Категория": "category",
    "Описание позиции": "description",
    "Код позиции LM": "lm_code",
    "Артикул поставщика": "supplier_article",
    "Услуга без артикула поставщика": "service_without_article",
    "Цена (без НДС)": "price",
    "Валюта": "currency",
    "Единица измерения": "unit",
    "Ставка НДС": "nds_rate",
    "№ поставщика": "supplier_number",
    "№ каталога": "catalog_number",
    "Описание каталога": "catalog_description",
    "Группа доступа каталога": "catalog_group",
    "Срок поставки (дн)": "delivery_days",
    "Комментарий": "comment",
    "Код ТНВЭД": "tnved_code",
    "Прослеживаемость": "traceability",
    "ОКПД2": "okpd2",
    "Страна происхождения": "country_origin",
}

# Поля, которые читаются как текст
TEXT_FIELDS = [
    "catalog_line", "contractor_name", "contractor_branch", "contract_number",
    "contractor_email", "category", "description", "lm_code", "supplier_article",
    "service_without_article", "currency", "unit", "supplier_number",
    "catalog_number", "catalog_description", "catalog_group", "comment",
    "tnved_code", "traceability", "okpd2", "country_origin",
]


def parse_nds_rate(value) -> float:
    """Преобразует ставку НДС из текста в число."""
    if value is None:
        return 7.0
    value_str = str(value).strip().lower()
    if "без ндс" in value_str or value_str == "0":
        return 0.0
    try:
        return float(value_str.replace(",", "."))
    except (ValueError, TypeError):
        return 7.0


def parse_price(value) -> float:
    """Преобразует цену из текста в число (пробелы-разделители, запятая)."""
    if value is None:
        return 0.0
    if isinstance(value, (int, float)):
        return float(value)
    value_str = str(value).strip()
    if not value_str:
        return 0.0
    value_str = value_str.replace(" ", "").replace("\xa0", "")
    if "," in value_str and "." not in value_str:
        value_str = value_str.replace(",", ".")
    try:
        return float(value_str)
    except ValueError:
        return 0.0


def _cell_str(value) -> str:
    """Читает ячейку как аккуратную строку ('' вместо None/nan)."""
    if value is None:
        return ""
    text = str(value).strip()
    if text == "nan":
        return ""
    return text


def parse_tarif_file(file_path):
    """Разбирает Excel-файл тарифа.

    file_path — путь к файлу или файловый объект (например, UploadFile.file).
    Возвращает кортеж (records, dogovor_info): список записей для модели Tarif
    и данные договоров из файла — уникальные № договора с первыми непустыми
    реквизитами (поставщик, отделение, e-mail).
    """
    if hasattr(file_path, "read"):
        file_name = getattr(file_path, "name", "Excel-файл")
    else:
        file_path = Path(file_path)
        if not file_path.exists():
            print(f"  Файл не найден, пропуск: {file_path.name}")
            return [], {}
        file_name = file_path.name

    print(f"  Чтение файла: {file_name}")
    workbook = openpyxl.load_workbook(file_path, read_only=True, data_only=True)
    sheet = workbook.active
    rows = sheet.iter_rows(values_only=True)

    headers = next(rows, None)
    if headers is None:
        workbook.close()
        print(f"  Файл пуст: {file_name}")
        return [], {}

    header_fields = []
    for header in headers:
        clean = str(header).strip() if header is not None else ""
        header_fields.append(COLUMN_MAPPING.get(clean))

    records = []
    skipped = 0
    for row in rows:
        if row is None:
            continue
        values = dict(zip(header_fields, row))

        description = _cell_str(values.get("description"))
        if not description:
            skipped += 1
            continue

        record = {field: _cell_str(values.get(field)) for field in TEXT_FIELDS}
        record["price"] = parse_price(values.get("price"))
        record["nds_rate"] = parse_nds_rate(values.get("nds_rate"))
        record["item_type"] = "material"
        record["sort_order"] = len(records) + 1

        raw_days = values.get("delivery_days")
        try:
            record["delivery_days"] = int(float(raw_days)) if raw_days not in (None, "") else 0
        except (ValueError, TypeError):
            record["delivery_days"] = 0

        records.append(record)

    workbook.close()

    print(f"    Подготовлено записей: {len(records)} (пропущено пустых: {skipped})")

    groups = {}
    for record in records:
        number = record.get("contract_number", "").strip()
        if not number:
            continue
        group = groups.setdefault(number, {})
        if "nds_rate" not in group:
            group["nds_rate"] = record.get("nds_rate")
        for field in ("contractor_name", "contractor_branch", "contractor_email"):
            if not group.get(field):
                value = record.get(field, "").strip()
                if value:
                    group[field] = value

    dogovor_info = [
        {"contract_number": number, **fields}
        for number, fields in groups.items()
    ]

    return records, dogovor_info


def _record_key(number, line, description, unit) -> tuple:
    """Ключ уникальности позиции: договор + строка каталога.

    Если номер строки пуст, опираемся на договор + описание + единицу измерения.
    """
    if line:
        return ("line", number, line)
    return ("text", number, (description or "").strip().lower(), (unit or "").strip())


def _existing_keys(db: Session) -> set:
    keys = set()
    rows = db.query(
        Tarif.contract_number, Tarif.catalog_line, Tarif.description, Tarif.unit
    ).all()
    for number, line, description, unit in rows:
        keys.add(_record_key(
            (number or "").strip(), (line or "").strip(), description, unit
        ))
    return keys


def import_tarif_records(db: Session, records: list, batch_size: int = 500) -> int:
    """Добавляет подготовленные записи в каталог тарифа. Возвращает число позиций.

    Повторяющиеся позиции (договор + № каталога и строки) пропускаются:
    на паре этих колонок держится уникальный индекс ux_tarif_contract_line.
    """
    if not records:
        return 0

    existing = _existing_keys(db)
    unique_records = []
    skipped = 0
    for record in records:
        number = str(record.get("contract_number") or "").strip()
        line = str(record.get("catalog_line") or "").strip()
        key = _record_key(number, line, record.get("description"), record.get("unit"))
        if key in existing:
            skipped += 1
            continue
        existing.add(key)
        if not line:
            # Пустой номер строки храним как NULL: уникальный индекс SQLite
            # считает NULL-ы разными, поэтому такие позиции не конфликтуют.
            record["catalog_line"] = None
        unique_records.append(record)

    imported = 0
    for i in range(0, len(unique_records), batch_size):
        batch = unique_records[i:i + batch_size]
        db.bulk_insert_mappings(Tarif, batch)
        db.commit()
        imported += len(batch)
        print(f"    Импортировано: {imported} из {len(unique_records)}")
    if skipped:
        print(f"    Пропущено дублей: {skipped}")
    return imported


def create_dogovory_from_import(db: Session, dogovor_info: list, nds_rate_id: int = None) -> tuple:
    """Создаёт договоры из данных расценок (один на уникальный № договора).

    nds_rate_id — ставка из формы; если не задана (первый запуск), подбирается
    по ставке НДС из строк файла. Возвращает (список созданных номеров,
    число пропущенных уже существующих).
    """
    created, existed = [], 0
    for info in dogovor_info:
        number = info.get("contract_number", "").strip()
        if db.query(Dogovor).filter(Dogovor.number == number).first():
            existed += 1
            continue
        rate_id = nds_rate_id
        if rate_id is None:
            nds = db.query(NdsRate).filter(NdsRate.rate == info.get("nds_rate")).first()
            nds = nds or db.query(NdsRate).first()
            if nds is None:
                continue
            rate_id = nds.id
        db.add(Dogovor(
            number=number,
            contractor_name=info.get("contractor_name", ""),
            contractor_branch=info.get("contractor_branch", ""),
            contractor_email=info.get("contractor_email", ""),
            nds_rate_id=rate_id,
        ))
        created.append(number)
    db.commit()
    return created, existed


def import_tarif_file(db: Session, file_path, name: str = "", batch_size: int = 500) -> int:
    """Импортирует один Excel-файл тарифа и создаёт договоры из расценок."""
    if name:
        print(f"  Источник: {name}")
    records, dogovor_info = parse_tarif_file(file_path)
    imported = import_tarif_records(db, records, batch_size)
    if dogovor_info:
        created, existed = create_dogovory_from_import(db, dogovor_info)
        if created:
            print(f"    Создано договоров: {len(created)} (пропущено существующих: {existed})")
    return imported


def ensure_tarif_imported(db: Session, files: list) -> int:
    """Заполняет тариф из Excel-файлов, только если он пуст.

    files — список пар (путь, название). Возвращает число добавленных позиций.
    """
    if db.query(Tarif).count() > 0:
        return 0

    total = 0
    for file_path, name in files:
        total += import_tarif_file(db, file_path, name)

    if total:
        print(f"  Каталог тарифа загружен: {total} позиций")
    return total
