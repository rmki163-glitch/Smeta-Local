"""
Резервное копирование базы на съёмный диск (режим одного пользователя).

Рабочая база может храниться на съёмном диске: при запуске программа
забирает её на компьютер, при завершении — сохраняет обратно.
Копии снимаются через SQLite Backup API, поэтому учитывается WAL-журнал
и архивный файл всегда согласован.
"""

import hashlib
import json
import os
import shutil
import sqlite3
import time
from datetime import datetime
from pathlib import Path

from app.config import resolve_db_path

ARCHIVE_DB_NAME = "smeta.db"
BACKUP_DIR_NAME = "backups"
LOCAL_BACKUP_DIR_NAME = "backups_local"
CONFIG_NAME = "backup_settings.json"
DEFAULT_KEEP = 30
MARKER_NAME = "smeta_backup_owner.txt"


def _timestamp() -> str:
    return datetime.now().strftime("%Y-%m-%d_%H-%M-%S")


def _fmt_ts(ts: float) -> str:
    return datetime.fromtimestamp(ts).strftime("%d.%m.%Y %H:%M:%S")


def _fmt_size(size: int) -> str:
    value = float(size)
    for unit in ("Б", "КБ", "МБ", "ГБ"):
        if value < 1024 or unit == "ГБ":
            return f"{value:.0f} {unit}" if unit == "Б" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{size} Б"


class BackupManager:
    def __init__(self, db_path: Path):
        self.db_path = Path(db_path)
        self.config_path = self.db_path.parent / CONFIG_NAME
        self.local_backups = self.db_path.parent / LOCAL_BACKUP_DIR_NAME

    # ---------- настройки ----------
    def load_config(self) -> dict:
        cfg = {"archive_dir": "", "auto_restore": True, "auto_backup": True, "keep": DEFAULT_KEEP}
        try:
            data = json.loads(self.config_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        if isinstance(data, dict):
            for key in cfg:
                if key in data:
                    cfg[key] = data[key]
        cfg["archive_dir"] = str(cfg.get("archive_dir") or "").strip()
        try:
            cfg["keep"] = max(1, int(cfg["keep"]))
        except (TypeError, ValueError):
            cfg["keep"] = DEFAULT_KEEP
        return cfg

    def save_config(self, archive_dir=None, auto_restore=None, auto_backup=None) -> dict:
        cfg = self.load_config()
        if archive_dir is not None:
            cfg["archive_dir"] = str(archive_dir).strip()
        if auto_restore is not None:
            cfg["auto_restore"] = bool(auto_restore)
        if auto_backup is not None:
            cfg["auto_backup"] = bool(auto_backup)
        tmp = self.config_path.with_name(CONFIG_NAME + ".tmp")
        tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, self.config_path)
        return cfg

    def archive_dir(self, cfg: dict = None) -> Path | None:
        cfg = cfg or self.load_config()
        raw = cfg.get("archive_dir") or ""
        return Path(raw) if raw else None

    def archive_db(self, cfg: dict = None) -> Path | None:
        directory = self.archive_dir(cfg)
        return directory / ARCHIVE_DB_NAME if directory else None

    # ---------- маркер копии ----------
    def _instance_id(self) -> str:
        """Стабильный идентификатор копии: хеш папки установки (где база)."""
        raw = str(self.db_path.resolve().parent).lower()
        return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]

    def write_owner_marker(self, cfg: dict = None) -> None:
        """Ставит маркер «эта копия сохраняет сюда» в папке архива."""
        directory = self.archive_dir(cfg)
        if directory is None:
            return
        try:
            directory.mkdir(parents=True, exist_ok=True)
            (directory / MARKER_NAME).write_text(
                self._instance_id(), encoding="utf-8"
            )
        except OSError:
            pass

    def foreign_owner(self, cfg: dict = None) -> bool:
        """True, если папка архива помечена другой копией программы."""
        directory = self.archive_dir(cfg)
        if directory is None:
            return False
        marker = directory / MARKER_NAME
        if not marker.exists():
            return False
        try:
            other = marker.read_text(encoding="utf-8").strip()
        except OSError:
            return False
        return bool(other) and other != self._instance_id()

    # ---------- состояние ----------
    def status(self) -> dict:
        cfg = self.load_config()
        directory = self.archive_dir(cfg)
        archive = self.archive_db(cfg)
        backup_dir = directory / BACKUP_DIR_NAME if directory else None

        def info(path: Path | None) -> dict:
            if path and path.exists():
                st = path.stat()
                return {
                    "exists": True,
                    "path": str(path),
                    "size": st.st_size,
                    "size_human": _fmt_size(st.st_size),
                    "mtime": _fmt_ts(st.st_mtime),
                }
            return {
                "exists": False,
                "path": str(path) if path else "",
                "size": 0,
                "size_human": "—",
                "mtime": "",
            }

        backups = []
        if backup_dir and backup_dir.exists():
            backups = sorted(
                backup_dir.glob("smeta_*.db"),
                key=lambda p: p.stat().st_mtime,
                reverse=True,
            )

        return {
            "configured": bool(directory),
            "archive_dir": str(directory) if directory else "",
            "available": bool(directory and directory.exists()),
            "foreign_owner": self.foreign_owner(cfg),
            "local": info(self.db_path),
            "archive": info(archive),
            "backups_count": len(backups),
            "last_backup": backups[0].name if backups else "",
            "last_backup_time": _fmt_ts(backups[0].stat().st_mtime) if backups else "",
            "config": cfg,
        }

    # ---------- копирование ----------
    def _local_snapshot(self) -> Path:
        """Снимает согласованную копию базы во временный файл рядом с базой.

        Хранилище архива может быть сетевым или съёмным диском, на котором
        SQLite не всегда может создать файл. Поэтому копию снимаем локально,
        а на диск переносим обычным копированием.
        """
        if not self.db_path.exists():
            raise FileNotFoundError(f"База не найдена: {self.db_path}")
        tmp = self.db_path.parent / f".smeta_snapshot_{os.getpid()}_{time.time_ns()}.db"
        try:
            src = sqlite3.connect(str(self.db_path))
            try:
                dst = sqlite3.connect(str(tmp))
                try:
                    src.backup(dst)
                    # Архивный файл должен быть самодостаточным, без зависимости от -wal
                    dst.execute("PRAGMA journal_mode=DELETE")
                    dst.commit()
                finally:
                    dst.close()
            finally:
                src.close()
        except sqlite3.Error as exc:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
            raise ValueError(f"Не удалось прочитать локальную базу: {exc}") from exc
        return tmp

    def _copy_snapshot(self, local_snapshot: Path, target: Path) -> None:
        tmp = target.with_name(target.name + f".tmp-{os.getpid()}")
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(local_snapshot, tmp)
            if target.exists():
                # Снять атрибут «только чтение», иначе os.replace не перезапишет файл
                try:
                    os.chmod(target, 0o666)
                except OSError:
                    pass
            os.replace(tmp, target)
        except OSError as exc:
            raise ValueError(
                f"Не удалось записать в папку архива «{target.parent}»: {exc}. "
                "Проверьте, что диск подключён и не защищён от записи."
            ) from exc
        finally:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass

    def _snapshot(self, target: Path) -> None:
        """Создаёт согласованную копию базы в target."""
        local = self._local_snapshot()
        try:
            self._copy_snapshot(local, target)
        finally:
            try:
                local.unlink(missing_ok=True)
            except OSError:
                pass

    def _cleanup(self, directory: Path, keep: int) -> None:
        files = sorted(
            directory.glob("smeta_*.db"),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        for old in files[keep:]:
            try:
                old.unlink()
            except OSError:
                pass

    def backup_now(self, reason: str = "manual") -> dict:
        cfg = self.load_config()
        directory = self.archive_dir(cfg)
        if directory is None:
            raise ValueError("Папка архива не указана")
        try:
            directory.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise ValueError(f"Папка архива недоступна: {directory}") from exc

        archive = directory / ARCHIVE_DB_NAME
        snapshot = directory / BACKUP_DIR_NAME / f"smeta_{_timestamp()}_{reason}.db"

        local = self._local_snapshot()
        try:
            self._copy_snapshot(local, archive)
            self._copy_snapshot(local, snapshot)
            self._cleanup(snapshot.parent, cfg["keep"])
        finally:
            try:
                local.unlink(missing_ok=True)
            except OSError:
                pass

        st = archive.stat()
        self.write_owner_marker(cfg)
        return {
            "archive_db": str(archive),
            "snapshot": str(snapshot),
            "size": st.st_size,
            "mtime": _fmt_ts(st.st_mtime),
        }

    # ---------- восстановление ----------
    @staticmethod
    def _validate_db(path: Path) -> None:
        if not path.exists():
            raise ValueError(f"Файл базы не найден: {path}")
        try:
            con = sqlite3.connect(str(path))
            try:
                check = con.execute("PRAGMA integrity_check").fetchone()
                tables = {
                    row[0]
                    for row in con.execute("SELECT name FROM sqlite_master WHERE type='table'")
                }
            finally:
                con.close()
        except sqlite3.DatabaseError as exc:
            raise ValueError(f"Файл не является базой SQLite: {exc}") from exc
        if not check or check[0] != "ok":
            raise ValueError("Файл базы повреждён")
        if "smeta" not in tables:
            raise ValueError("В файле нет данных программы (таблицы smeta)")

    @staticmethod
    def _dispose_engine() -> None:
        try:
            from app.db import engine

            engine.dispose()
        except Exception:
            pass

    def _cleanup_local(self, keep: int = 10) -> None:
        files = sorted(
            self.local_backups.glob("smeta_before_restore_*.db"),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        for old in files[keep:]:
            try:
                old.unlink()
            except OSError:
                pass

    @staticmethod
    def _migrate_restored(target: Path) -> None:
        """Доводит загруженную базу до текущей схемы.

        Архив мог быть снят старой версией программы: досоздаём таблицы
        и применяем миграции на временном файле, пока рабочая база ещё
        не тронута. Затем WAL сливается в основной файл, чтобы миграции
        не остались в журнале, который удаляется перед подменой базы.
        """
        from sqlalchemy import create_engine

        from app.db import Base
        import app.models  # noqa: F401 — регистрация всех моделей
        from app.schema import ensure_schema

        engine = create_engine(f"sqlite:///{target.as_posix()}")
        try:
            Base.metadata.create_all(bind=engine)
            ensure_schema(engine)
        finally:
            engine.dispose()
        con = sqlite3.connect(str(target))
        try:
            con.execute("PRAGMA journal_mode=DELETE")
            con.commit()
        finally:
            con.close()

    def _checkpoint_live(self) -> None:
        """Сливает WAL рабочей базы в основной файл (по возможности).

        Нужно сделать до подмены файла: если os.replace не удастся,
        все данные должны остаться в самом smeta.db, а не в журнале.
        """
        if not self.db_path.exists():
            return
        try:
            con = sqlite3.connect(str(self.db_path))
            try:
                con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            finally:
                con.close()
        except sqlite3.Error:
            pass

    def restore_now(self, cfg: dict = None) -> dict:
        cfg = cfg or self.load_config()
        archive = self.archive_db(cfg)
        if archive is None:
            raise ValueError("Папка архива не указана")
        self._validate_db(archive)

        safety = None
        if self.db_path.exists():
            safety = self.local_backups / f"smeta_before_restore_{_timestamp()}.db"
            self._snapshot(safety)
            self._cleanup_local()

        self._checkpoint_live()
        self._dispose_engine()
        tmp = self.db_path.with_name(self.db_path.name + f".restore-{os.getpid()}")
        shutil.copy2(archive, tmp)
        try:
            self._migrate_restored(tmp)
        except Exception:
            for suffix in ("-wal", "-shm"):
                Path(str(tmp) + suffix).unlink(missing_ok=True)
            tmp.unlink(missing_ok=True)
            raise
        for suffix in ("-wal", "-shm"):
            Path(str(tmp) + suffix).unlink(missing_ok=True)

        for suffix in ("-wal", "-shm"):
            Path(str(self.db_path) + suffix).unlink(missing_ok=True)
        os.replace(tmp, self.db_path)

        st = self.db_path.stat()
        return {
            "restored_from": str(archive),
            "safety_copy": str(safety) if safety else "",
            "size": st.st_size,
            "mtime": _fmt_ts(st.st_mtime),
        }

    def restore_if_newer(self) -> dict | None:
        """Загружает базу с диска, только если она новее локальной."""
        cfg = self.load_config()
        if not cfg.get("auto_restore", True):
            return None
        archive = self.archive_db(cfg)
        if archive is None or not archive.exists():
            return None
        if self.db_path.exists() and self.db_path.stat().st_mtime >= archive.stat().st_mtime:
            return None
        return self.restore_now(cfg)


manager = BackupManager(resolve_db_path())
