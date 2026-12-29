"""
Сервис для работы с тарифом (поиск с фильтрами)
"""

import re
from typing import List

from sqlalchemy.orm import Session
from sqlalchemy import or_, false as sqlalchemy_false

from app.models import Tarif, Zakazchik, CatalogGroup


def _contract_variants(contract_number: str) -> set:
    """Варианты написания номера договора для надёжного сопоставления с тарифом.

    Номера в справочнике и в договорах могут отличаться приписками в конце:
    «№01/846 от 21.09.2021г.» в договоре и «№01/846 от 21.09.2021» в тарифе.
    Отрезаем хвостовые «года», «г.», «г», точки и пробелы и ищем по всем вариантам.
    """
    if not contract_number:
        return set()

    def normalize(value: str) -> str:
        value = value.strip()
        value = re.sub(r"(?:\s*(?:года|г\.|г)\s*)+$", "", value, flags=re.IGNORECASE)
        return value.rstrip(" .").strip()

    variants = {contract_number.strip()}
    for value in list(variants):
        normalized = normalize(value)
        if not normalized:
            continue
        variants.add(normalized)
    return variants


def get_unique_categories(db: Session) -> list:
    """Возвращает отсортированный список уникальных категорий"""
    results = db.query(Tarif.category).distinct().all()
    return sorted([r[0] for r in results if r[0]])


def get_unique_categories_by_contract(db: Session, contract_number: str) -> list:
    """Возвращает категории ТОЛЬКО для конкретного договора"""
    variants = _contract_variants(contract_number)
    if not variants:
        return []

    results = (
        db.query(Tarif.category)
        .filter(Tarif.contract_number.in_(variants))
        .distinct()
        .all()
    )
    return sorted([r[0] for r in results if r[0]])


def search_tarif(
    db: Session,
    category: str,
    catalog_description: str = None,
    price_from: float = None,
    price_to: float = None,
    price_exact: float = None,
    limit: int = 100,
) -> list:
    """Поиск по тарифу с ограничением на 3 фильтра (без привязки к договору)"""
    query = db.query(Tarif)
    filters_count = 0

    if category and category.strip():
        query = query.filter(Tarif.category == category.strip())
        filters_count += 1

    if catalog_description and catalog_description.strip():
        search_term = f"%{catalog_description.strip()}%"
        query = query.filter(
            or_(
                Tarif.catalog_description.ilike(search_term),
                Tarif.description.ilike(search_term),
            )
        )
        filters_count += 1

    if price_exact is not None and price_exact > 0:
        query = query.filter(Tarif.price == price_exact)
        filters_count += 1
    else:
        if price_from is not None and price_from >= 0:
            query = query.filter(Tarif.price >= price_from)
            filters_count += 1
        if price_to is not None and price_to > 0:
            query = query.filter(Tarif.price <= price_to)
            filters_count += 1

    if filters_count > 3:
        raise ValueError("Можно использовать не более 3 фильтров одновременно")

    return query.order_by(Tarif.id).limit(limit).all()


def search_tarif_by_contract(
    db: Session,
    contract_number: str,
    category: str,
    catalog_description: str,
    description: str = None,
    price_from: float = None,
    price_to: float = None,
    price_exact: float = None,
    limit: int = 100,
    group_codes: list = None,
) -> List[Tarif]:
    """Поиск по тарифу с жёсткой фильтрацией по договору.

    group_codes — активные коды групп доступа заказчика сметы. Если заданы,
    дополнительно фильтруем: catalog_group IN (коды). Если не заданы —
    показываем все позиции договора (заказчику группы ещё не назначены).
    """
    query = db.query(Tarif)

    variants = _contract_variants(contract_number)
    if variants:
        query = query.filter(Tarif.contract_number.in_(variants))
    else:
        query = query.filter(sqlalchemy_false())

    if group_codes:
        query = query.filter(Tarif.catalog_group.in_(group_codes))

    if category and category.strip():
        query = query.filter(Tarif.category == category.strip())
    if catalog_description and catalog_description.strip():
        query = query.filter(
            Tarif.catalog_description.ilike(f"%{catalog_description.strip()}%")
        )
    if description and description.strip():
        query = query.filter(Tarif.description.ilike(f"%{description.strip()}%"))
    if price_from is not None:
        query = query.filter(Tarif.price >= price_from)
    if price_to is not None:
        query = query.filter(Tarif.price <= price_to)
    if price_exact is not None:
        query = query.filter(Tarif.price == price_exact)

    return query.order_by(Tarif.id).limit(limit).all()


def zakazchik_group_codes(db: Session, zakazchik_id: int) -> List[str]:
    """Активные коды групп доступа заказчика."""
    zakazchik = db.get(Zakazchik, zakazchik_id)
    if not zakazchik:
        return []
    return [g.code for g in zakazchik.catalog_groups if g.is_active]


def search_tarif_by_zakazchik(
    db: Session,
    zakazchik_id: int,
    category: str = None,
    contract_number: str = None,
    catalog_description: str = None,
    description: str = None,
    lm_code: str = None,
    catalog_line: str = None,
    price_from: float = None,
    price_to: float = None,
    nds_rate: float = None,
    limit: int = 500,
) -> List[Tarif]:
    """Все расценки заказчика: catalog_group входит в любую из его групп.

    У заказчика без групп — пустой результат (вызывающий код решает,
    что показать).
    """
    from sqlalchemy import cast, Float

    codes = zakazchik_group_codes(db, zakazchik_id)
    if not codes:
        return []

    query = db.query(Tarif).filter(Tarif.catalog_group.in_(codes))
    if category and category.strip():
        query = query.filter(Tarif.category == category.strip())
    if contract_number and contract_number.strip():
        if contract_number.strip() == "__none__":
            query = query.filter(
                (Tarif.contract_number.is_(None)) | (Tarif.contract_number == "")
            )
        else:
            query = query.filter(Tarif.contract_number == contract_number.strip())
    if catalog_description and catalog_description.strip():
        query = query.filter(
            Tarif.catalog_description.ilike(f"%{catalog_description.strip()}%")
        )
    if description and description.strip():
        query = query.filter(Tarif.description.ilike(f"%{description.strip()}%"))
    if lm_code and lm_code.strip():
        query = query.filter(Tarif.lm_code.ilike(f"%{lm_code.strip()}%"))
    if catalog_line and catalog_line.strip():
        query = query.filter(Tarif.catalog_line.like(f"%{catalog_line.strip()}%"))
    if price_from is not None:
        query = query.filter(Tarif.price >= price_from)
    if price_to is not None:
        query = query.filter(Tarif.price <= price_to)
    if nds_rate is not None:
        query = query.filter(cast(Tarif.nds_rate, Float) == nds_rate)

    return (
        query.order_by(
            Tarif.catalog_group,
            Tarif.contract_number,
            Tarif.category,
            Tarif.description,
            Tarif.catalog_line,
        )
        .limit(limit)
        .all()
    )
