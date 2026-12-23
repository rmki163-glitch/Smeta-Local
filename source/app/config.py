"""
Общие настройки, конфигурация путей приложения и фильтры отображения.
Поддерживает как режим разработки, так и упакованный .exe (PyInstaller).
"""

import os
import sys
from pathlib import Path

from fastapi.templating import Jinja2Templates


if getattr(sys, "frozen", False):
    # Упакованный режим (.exe, PyInstaller): ресурсы лежат во временном каталоге _MEIPASS
    BASE_DIR = Path(sys._MEIPASS)

    # Данные пользователя (БД, экспорты) — рядом с исполняемым файлом
    DATA_DIR = Path(sys.executable).parent
else:
    BASE_DIR = Path(__file__).resolve().parent.parent
    DATA_DIR = BASE_DIR

APP_NAME = "Система учёта смет"
APP_VERSION = "1.0.0"
DEBUG = os.getenv("DEBUG", "True").lower() in ("true", "1", "yes")

# Шаблоны и статика
TEMPLATES_DIR = BASE_DIR / "app" / "templates"
STATIC_DIR = BASE_DIR / "static"

TEMPLATES_DIR.mkdir(parents=True, exist_ok=True)
STATIC_DIR.mkdir(parents=True, exist_ok=True)

# Шаблон Excel для экспорта смет. В упакованном виде лежит рядом с ресурсами,
# в режиме разработки — в каталоге resources.
EXCEL_TEMPLATE_PATH = BASE_DIR / "smeta_template.xlsx"
if not EXCEL_TEMPLATE_PATH.exists():
    _dev_template = BASE_DIR / "resources" / "smeta_template.xlsx"
    if _dev_template.exists():
        EXCEL_TEMPLATE_PATH = _dev_template

# База данных
DB_PATH = DATA_DIR / "smeta.db"
DATABASE_URL = os.getenv("DATABASE_URL", f"sqlite:///{DB_PATH}")


def resolve_db_path() -> Path:
    """Путь к файлу SQLite с учётом переменной DATABASE_URL."""
    if DATABASE_URL.startswith("sqlite:///"):
        raw = DATABASE_URL[len("sqlite:///"):]
        if raw and raw != ":memory:":
            return Path(raw)
    return DB_PATH

# Каталог для экспортированных файлов
EXPORTS_DIR = DATA_DIR / "exports"
EXPORTS_DIR.mkdir(parents=True, exist_ok=True)

# Jinja2-шаблоны FastAPI
templates = Jinja2Templates(directory=str(TEMPLATES_DIR))

# Фильтры отображения
try:
    from app.formatting import format_price, format_date, format_nds, nds_rate_int

    templates.env.filters["format_price"] = format_price
    templates.env.filters["format_date"] = format_date
    templates.env.filters["format_nds"] = format_nds
    templates.env.filters["nds_rate_int"] = nds_rate_int
except ImportError:
    pass


def get_project_root() -> Path:
    """Возвращает корневую директорию проекта (для использования в сервисах)."""
    return BASE_DIR


def get_data_dir() -> Path:
    """Возвращает директорию для данных (БД, экспорты)."""
    return DATA_DIR
