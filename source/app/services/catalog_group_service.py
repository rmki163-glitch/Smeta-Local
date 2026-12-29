"""
Сервис справочника «Группы доступа каталога» и связей с заказчиками.
"""

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.models import CatalogGroup, Tarif, Zakazchik


def get_all_groups(db: Session, include_inactive: bool = True) -> list:
    query = db.query(CatalogGroup)
    if not include_inactive:
        query = query.filter(CatalogGroup.is_active == True)  # noqa: E712
    return query.order_by(CatalogGroup.code).all()


def get_group(db: Session, group_id: int) -> CatalogGroup | None:
    return db.get(CatalogGroup, group_id)


def get_group_by_code(db: Session, code: str) -> CatalogGroup | None:
    return db.query(CatalogGroup).filter(CatalogGroup.code == code.strip()).first()


def create_group(db: Session, code: str, name: str = "") -> CatalogGroup:
    code = code.strip()
    if not code:
        raise ValueError("Код группы не может быть пустым")
    existing = get_group_by_code(db, code)
    if existing:
        raise ValueError(f"Группа с кодом «{code}» уже существует")
    group = CatalogGroup(code=code, name=(name or "").strip() or None, is_active=True)
    db.add(group)
    db.commit()
    db.refresh(group)
    return group


def rename_group(db: Session, group_id: int, name: str) -> CatalogGroup | None:
    group = get_group(db, group_id)
    if not group:
        return None
    group.name = (name or "").strip() or None
    db.commit()
    db.refresh(group)
    return group


def set_active(db: Session, group_id: int, is_active: bool) -> CatalogGroup | None:
    group = get_group(db, group_id)
    if not group:
        return None
    group.is_active = is_active
    db.commit()
    db.refresh(group)
    return group


def delete_group(db: Session, group_id: int) -> bool:
    """Удалить группу можно, только если на её код нет позиций тарифа."""
    group = get_group(db, group_id)
    if not group:
        return False
    used = (
        db.query(Tarif)
        .filter(Tarif.catalog_group == group.code)
        .count()
    )
    if used:
        raise ValueError(
            f"Группа «{group.code}» используется в {used} позициях тарифа — "
            "удаление невозможно. Можно деактивировать."
        )
    db.delete(group)
    db.commit()
    return True


def tarif_count_by_code(db: Session, code: str) -> int:
    return db.query(Tarif).filter(Tarif.catalog_group == code).count()


def groups_with_tarif_counts(db: Session) -> list:
    """Группы со счётчиком позиций тарифа по коду."""
    counts = dict(
        db.query(Tarif.catalog_group, func.count(Tarif.id))
        .group_by(Tarif.catalog_group)
        .all()
    )
    groups = get_all_groups(db)
    return [(g, counts.get(g.code, 0)) for g in groups]


def set_zakazchik_groups(db: Session, zakazchik: Zakazchik, group_ids: list) -> None:
    """Заменяет набор групп заказчика на переданный (атомарно)."""
    unique_ids = {int(gid) for gid in group_ids}
    groups = db.query(CatalogGroup).filter(CatalogGroup.id.in_(unique_ids)).all()
    zakazchik.catalog_groups = groups
    db.commit()


def zakazchik_group_codes(db: Session, zakazchik_id: int) -> list:
    """Активные коды групп заказчика (для фильтрации тарифа)."""
    zakazchik = db.get(Zakazchik, zakazchik_id)
    if not zakazchik:
        return []
    return [
        g.code for g in zakazchik.catalog_groups if g.is_active
    ]


def zakazchiks_with_groups(db: Session) -> list:
    """Заказчики, у которых есть хотя бы одна активная группа."""
    return (
        db.query(Zakazchik)
        .join(Zakazchik.catalog_groups)
        .filter(CatalogGroup.is_active == True)  # noqa: E712
        .order_by(Zakazchik.name)
        .all()
    )


def find_unlinked_group_codes(db: Session) -> list:
    """Коды групп тарифа, отсутствующие в справочнике (после импорта)."""
    result = (
        db.query(Tarif.catalog_group)
        .distinct()
        .filter(Tarif.catalog_group.isnot(None), Tarif.catalog_group != "")
        .all()
    )
    known = {g.code for g in get_all_groups(db)}
    return sorted({r[0].strip() for r in result} - known)
