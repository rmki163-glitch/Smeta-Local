"""
Вспомогательные функции форматирования (используются как фильтры Jinja2).
"""

from datetime import date, datetime
from typing import Any


def format_price(value: Any) -> str:
    """Цена с разделителем тысяч: 1500 -> '1 500.00'"""
    if value is None:
        return "0.00"
    try:
        return f"{float(value):,.2f}".replace(",", " ")
    except (TypeError, ValueError):
        return str(value)


def format_date(value: Any) -> str:
    """Дата в привычном формате: 2021-09-21 -> '21.09.2021'"""
    if isinstance(value, (date, datetime)):
        return value.strftime("%d.%m.%Y")
    if value is None:
        return ""
    return str(value)


def nds_rate_int(value: Any) -> int:
    """Ставка НДС целым числом: Decimal('7.00')/'7.0'/'7%' -> 7.

    Единый стандарт вывода ставки: целые числа (5, 7, 20), 0 — без НДС.
    """
    if value is None:
        return 0
    if isinstance(value, str):
        text = value.strip().rstrip("%").replace(",", ".")
    else:
        text = str(value).strip().rstrip("%").replace(",", ".")
    try:
        return int(float(text))
    except (TypeError, ValueError):
        return 0


def format_nds(value: Any) -> str:
    """Ставка НДС: 20 -> '20%', 0 -> 'Без НДС' (целые числа + знак %)."""
    if value is None:
        return "—"
    try:
        rate = nds_rate_int(value)
        if rate == 0:
            return "Без НДС"
        return f"{rate}%"
    except (TypeError, ValueError):
        return str(value)
