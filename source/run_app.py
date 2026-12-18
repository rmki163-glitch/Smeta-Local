"""
Точка входа для упакованного приложения.
Запускает FastAPI сервер через Uvicorn.
При первом запуске на новом компьютере сам разворачивает базу данных
(копирует чистую базу с каталогом тарифа из дистрибутива) и открывает браузер.
"""

import sys
import os
import atexit
import shutil
import webbrowser
import multiprocessing

import uvicorn

# Консоль в UTF-8, чтобы кириллица не ломалась
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

# Пути: в упакованном виде ресурсы — в _MEIPASS, данные — рядом с .exe
if getattr(sys, "frozen", False):
    BASE_DIR = sys._MEIPASS
    APP_ROOT = os.path.dirname(sys.executable)
else:
    BASE_DIR = os.path.dirname(os.path.abspath(__file__))
    APP_ROOT = BASE_DIR

if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)
if APP_ROOT not in sys.path:
    sys.path.insert(0, APP_ROOT)

DB_PATH = os.path.join(APP_ROOT, "smeta.db")


def get_port():
    from app.services.runtime_settings import manager

    return manager.resolve_port()


def _seed_reference_data():
    """Заполняет базовые справочники, если они пусты.

    НДС, единицы измерения и типы работ нужны для работы форм
    (например, выбор ставки НДС в договоре). Раньше они «запекались»
    в smeta_clean.db дистрибутива; в чистой сборке clean-базы нет,
    поэтому справочники создаются кодом.
    """
    from app.db import SessionLocal
    from app.models import NdsRate, Unit, WorkType
    from app.services.reference_data import NDS_RATES, UNITS, WORK_TYPES

    db = SessionLocal()
    try:
        if db.query(NdsRate).count() == 0:
            for rate, description, valid_from in NDS_RATES:
                db.add(NdsRate(rate=rate, description=description, valid_from=valid_from))
            print("  Справочник НДС заполнен (6 ставок).")
        if db.query(Unit).count() == 0:
            for name in UNITS:
                db.add(Unit(name=name))
            print("  Справочник единиц измерения заполнен.")
        if db.query(WorkType).count() == 0:
            for code, name, description in WORK_TYPES:
                db.add(WorkType(code=code, name=name, description=description))
            print("  Справочник типов работ заполнен.")
        db.commit()
    finally:
        db.close()


def bootstrap_database():
    """При первом запуске разворачивает базу: копирует чистую базу из дистрибутива,
    создаёт недостающие таблицы и заполняет каталог тарифа из Excel-файлов."""
    if not os.path.exists(DB_PATH) and getattr(sys, "frozen", False):
        bundled = os.path.join(BASE_DIR, "smeta_clean.db")
        if os.path.exists(bundled):
            shutil.copy2(bundled, DB_PATH)
            print(f"  База данных развёрнута: {DB_PATH}")

    from app.db import Base, engine, SessionLocal
    import app.models  # noqa: F401 — регистрация всех моделей

    Base.metadata.create_all(bind=engine)

    from app.schema import ensure_schema

    version = ensure_schema(engine)
    print(f"  Схема базы данных: версия {version}")

    _seed_reference_data()

    # Каталог тарифа: при первом запуске импортируется из Excel дистрибутива
    from app.models import Tarif
    from app.services.tarif_import import ensure_tarif_imported

    db = SessionLocal()
    try:
        if db.query(Tarif).count() == 0:
            bundled_files = []
            for file_name, title in (
                ("tarif_smr.xlsx", "Тариф СМР (строительно-монтажные работы)"),
                ("tarif_inj.xlsx", "Тариф ИНЖ (инженерные работы)"),
            ):
                bundled_path = os.path.join(BASE_DIR, file_name)
                if not os.path.exists(bundled_path):
                    continue
                bundled_files.append((bundled_path, title))

            if bundled_files:
                print("  Каталог тарифа пуст — импорт из Excel-файлов дистрибутива.")
                print("  (при первом запуске это занимает около минуты)")
                ensure_tarif_imported(db, bundled_files)
            else:
                print("  ВНИМАНИЕ: тариф пуст, Excel-файлы в дистрибутив не упакованы!")
    finally:
        db.close()


def run_backup_cli(quiet=False):
    """Режим --backup: сохранить базу в архив и выйти, не запуская сервер."""
    from app.services.backup_service import manager

    if manager.archive_dir() is None:
        if not quiet:
            print("  Папка архива не настроена — сохранять некуда.")
        return 0
    try:
        info = manager.backup_now("exit")
    except Exception as exc:
        print(f"  ВНИМАНИЕ: архив не сохранён: {exc}")
        return 1
    if not quiet:
        print(f"  Архив сохранён: {info['archive_db']}")
    return 0


def restore_from_disk_if_needed():
    """Перед работой забирает базу с диска, если она там новее локальной."""
    from app.services.backup_service import manager

    cfg = manager.load_config()
    if not cfg.get("archive_dir"):
        return
    try:
        info = manager.restore_if_newer()
    except Exception as exc:
        print(f"  ВНИМАНИЕ: не удалось загрузить базу с диска: {exc}")
        return
    if info:
        print(f"  База загружена с диска: {info['restored_from']}")
        print(f"  Предыдущая локальная база сохранена: {info['safety_copy'] or '—'}")
    else:
        print("  База на диске не новее локальной — работаем с локальной.")


_backup_on_exit_done = False


def save_archive_on_exit():
    """После работы сохраняет базу обратно в папку архива на диске."""
    global _backup_on_exit_done
    if _backup_on_exit_done:
        return
    _backup_on_exit_done = True

    from app.services.backup_service import manager

    cfg = manager.load_config()
    if not cfg.get("archive_dir") or not cfg.get("auto_backup", True):
        return
    try:
        info = manager.backup_now("exit")
        print()
        print(f"  База сохранена в архив: {info['archive_db']}")
        print(f"  Копия: {info['snapshot']}")
    except Exception as exc:
        print()
        print(f"  ВНИМАНИЕ: не удалось сохранить базу в архив: {exc}")


def open_browser_when_ready(port):
    """Открывает браузер, как только сервер начнёт отвечать
    (при первом запуске импорт тарифа может занять около минуты)."""
    import time
    import urllib.request
    from threading import Thread

    def worker():
        url = f"http://127.0.0.1:{port}/api/health"
        deadline = time.time() + 600
        while time.time() < deadline:
            try:
                urllib.request.urlopen(url, timeout=1)
                webbrowser.open(f"http://127.0.0.1:{port}")
                return
            except Exception:
                time.sleep(0.5)

    Thread(target=worker, daemon=True).start()


def main():
    argv = sys.argv[1:]
    if "--backup" in argv:
        sys.exit(run_backup_cli(quiet="--quiet" in argv))

    port = get_port()

    print("============================================================")
    print("  Система учёта смет - запуск...")
    print("============================================================")
    print(f"  База данных: {DB_PATH}")
    print(f"  Откройте браузер: http://127.0.0.1:{port}")
    print("============================================================")
    print()

    # До открытия базы: забрать свежую копию с диска
    restore_from_disk_if_needed()

    bootstrap_database()

    from app.services.backup_service import manager

    cfg = manager.load_config()
    if cfg.get("archive_dir"):
        print(f"  Папка архива: {cfg['archive_dir']}")
        print(f"  Сохранение при выходе: {'вкл' if cfg.get('auto_backup', True) else 'выкл'}")
    else:
        print("  Папка архива не настроена (раздел «Утилиты»).")

    atexit.register(save_archive_on_exit)

    # Запуск браузера в фоне, как только сервер ответит
    open_browser_when_ready(port)

    from app.main import app  # noqa: E402

    try:
        uvicorn.run(app, host="127.0.0.1", port=port, log_level="info")
    finally:
        save_archive_on_exit()


if __name__ == "__main__":
    multiprocessing.freeze_support()
    main()
