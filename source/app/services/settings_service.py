"""
Сервис настроек системы (таблица settings, key-value).
"""

from sqlalchemy.orm import Session

from app.models.setting import Setting

DEFAULTS = {
    "default_tab_position": "top",
    "default_material_coefficient": "1.6",
    "profit_display_mode": "embedded",
    "company_name": "ВЭК СЕРВИС",
    "company_branch": "4074177000",
    "company_email": "mohovm@vekservis.ru",
    "contractor_margin_percent": "30",
}
ALLOWED_TAB_POSITIONS = ("top", "bottom", "left", "right")
ALLOWED_PROFIT_MODES = ("embedded", "modal")


def get_setting(db: Session, key: str, default: str = "") -> str:
    """Получить значение настройки; при отсутствии — из DEFAULTS или default."""
    row = db.get(Setting, key)
    if row and row.value is not None:
        return row.value
    return DEFAULTS.get(key, default)


def set_setting(db: Session, key: str, value: str) -> bool:
    """Сохранить настройку. Возвращает False, если ключ неизвестен."""
    if key not in DEFAULTS:
        return False
    row = db.get(Setting, key)
    if row:
        row.value = value
    else:
        row = Setting(key=key, value=value)
        db.add(row)
    db.commit()
    return True
