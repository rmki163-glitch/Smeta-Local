import os
import shutil
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import support  # noqa: F401 — задаёт DATABASE_URL до импорта приложения

from app.services import backup_service
from app.services.backup_service import BackupManager


def _make_db(path: Path, rows: int = 1) -> None:
    """Минимальная база, которую переживает ensure_schema.

    dogovor_id нужен: миграции создают индекс idx_smeta_dogovor.
    catalog_group нужен: миграция v4 заполняет справочник групп из тарифа.
    """
    con = sqlite3.connect(str(path))
    try:
        con.execute(
            "CREATE TABLE smeta (id INTEGER PRIMARY KEY, dogovor_id INTEGER, note TEXT)"
        )
        con.execute(
            "CREATE TABLE smeta_approvals (id INTEGER PRIMARY KEY, smeta_id INTEGER)"
        )
        con.execute(
            "CREATE TABLE tarif (id INTEGER PRIMARY KEY, contract_number TEXT, "
            "catalog_line TEXT, catalog_group TEXT)"
        )
        for index in range(rows):
            con.execute("INSERT INTO smeta(dogovor_id, note) VALUES (1, ?)", (f"n{index}",))
        con.commit()
    finally:
        con.close()


class BackupManagerTest(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="smeta-backup-"))
        self.db = self.dir / "smeta.db"
        _make_db(self.db)
        self.archive = self.dir / "disk" / "smeta"
        self.manager = BackupManager(self.db)
        self.manager.save_config(str(self.archive), True, True)

    def _count(self) -> int:
        con = sqlite3.connect(str(self.db))
        try:
            return con.execute("SELECT COUNT(*) FROM smeta").fetchone()[0]
        finally:
            con.close()

    def test_backup_creates_latest_and_timestamped_copy(self):
        info = self.manager.backup_now("test")
        self.assertTrue((self.archive / "smeta.db").exists())
        self.assertTrue(Path(info["snapshot"]).exists())
        self.assertTrue(Path(info["snapshot"]).name.startswith("smeta_"))
        self.assertFalse((self.archive / "smeta.db-wal").exists())

    def test_restore_replaces_local_and_keeps_safety_copy(self):
        self.manager.backup_now("test")
        con = sqlite3.connect(str(self.db))
        con.execute("INSERT INTO smeta(note) VALUES ('local')")
        con.commit()
        con.close()
        self.assertEqual(2, self._count())

        info = self.manager.restore_now()

        self.assertEqual(1, self._count())
        self.assertTrue(Path(info["safety_copy"]).exists())
        self.assertTrue(
            any((self.dir / "backups_local").glob("smeta_before_restore_*.db"))
        )

    def test_restore_migrates_old_schema_archive_to_current(self):
        con = sqlite3.connect(str(self.db))
        con.executescript(
            """
            DROP TABLE smeta_approvals;
            CREATE TABLE smeta_approvals (
                id INTEGER PRIMARY KEY,
                smeta_id INTEGER,
                approval_number TEXT,
                received_date DATE,
                approved_date DATE
            );
            INSERT INTO smeta_approvals (smeta_id, approval_number, received_date, approved_date)
                VALUES (1, '№1', '2026-01-01', '2026-01-05');
            """
        )
        con.execute("PRAGMA user_version = 2")
        con.commit()
        con.close()
        self.archive.mkdir(parents=True, exist_ok=True)
        shutil.copy2(self.db, self.archive / "smeta.db")
        # Локальную базу делаем «свежей», чтобы auto_restore не сработал сам
        future = time.time() + 60
        os.utime(self.db, (future, future))

        info = self.manager.restore_now()

        con = sqlite3.connect(str(self.db))
        try:
            version = con.execute("PRAGMA user_version").fetchone()[0]
            columns = {
                row[1] for row in con.execute("PRAGMA table_info(smeta_approvals)")
            }
            row = con.execute(
                "SELECT sent_date, received_date FROM smeta_approvals WHERE id = 1"
            ).fetchone()
        finally:
            con.close()
        self.assertEqual(4, version)
        self.assertEqual(
            {"id", "smeta_id", "approval_number", "sent_date", "received_date"},
            columns,
        )
        self.assertEqual(("2026-01-01", "2026-01-05"), tuple(row))
        self.assertFalse((self.dir / "smeta.db-wal").exists())
        self.assertEqual(str(self.archive / "smeta.db"), info["restored_from"])
        self.assertTrue(any((self.dir / "backups_local").glob("smeta_before_restore_*.db")))

    def test_restore_if_newer_skips_when_local_is_newer(self):
        self.manager.backup_now("test")
        future = time.time() + 60
        os.utime(self.db, (future, future))
        self.assertIsNone(self.manager.restore_if_newer())

    def test_restore_if_newer_loads_archive_when_it_is_newer(self):
        self.manager.backup_now("test")
        past = time.time() - 60
        os.utime(self.db, (past, past))
        info = self.manager.restore_if_newer()
        self.assertIsNotNone(info)
        self.assertEqual(1, self._count())

    def test_restore_rejects_foreign_file(self):
        self.archive.mkdir(parents=True, exist_ok=True)
        (self.archive / "smeta.db").write_bytes(b"not a database")
        with self.assertRaises(ValueError):
            self.manager.restore_now()

    def test_backup_requires_configured_folder(self):
        self.manager.save_config("")
        with self.assertRaises(ValueError):
            self.manager.backup_now("test")

    def test_backup_leaves_no_temporary_snapshot_locally(self):
        self.manager.backup_now("test")
        self.assertEqual([], list(self.dir.glob(".smeta_snapshot_*")))

    def test_backup_overwrites_read_only_archive_file(self):
        self.manager.backup_now("test")
        archive = self.archive / "smeta.db"
        os.chmod(archive, 0o444)
        try:
            info = self.manager.backup_now("test")
            self.assertTrue(archive.exists())
            self.assertEqual(str(archive), info["archive_db"])
        finally:
            os.chmod(archive, 0o666)

    def test_backup_writes_owner_marker_and_status_sees_own(self):
        self.manager.backup_now("test")
        self.assertTrue((self.archive / backup_service.MARKER_NAME).exists())
        status = self.manager.status()
        self.assertFalse(status["foreign_owner"])

    def test_foreign_owner_detected_for_another_copy(self):
        self.archive.mkdir(parents=True, exist_ok=True)
        (self.archive / backup_service.MARKER_NAME).write_text(
            " чужой-идентификатор ", encoding="utf-8"
        )
        self.assertTrue(self.manager.status()["foreign_owner"])
        self.assertTrue(self.manager.foreign_owner())

    def test_restore_reports_foreign_owner_archive(self):
        self.manager.backup_now("test")
        other_dir = Path(tempfile.mkdtemp(prefix="smeta-other-"))
        other_db = other_dir / "smeta.db"
        _make_db(other_db)
        other_manager = BackupManager(other_db)
        other_manager.save_config(str(self.archive), True, True)
        self.assertTrue(other_manager.status()["foreign_owner"])
        # Чужой маркер не мешает резервному копированию, но помечается заново
        info = other_manager.backup_now("test")
        self.assertTrue(info["archive_db"])
        self.assertFalse(other_manager.status()["foreign_owner"])

    def test_unwritable_archive_folder_reports_clear_error(self):
        with mock.patch.object(
            backup_service.shutil, "copy2", side_effect=PermissionError("denied")
        ):
            with self.assertRaises(ValueError) as ctx:
                self.manager.backup_now("test")
        self.assertIn("папку архива", str(ctx.exception))
        self.assertIn("защищён от записи", str(ctx.exception))
        self.assertEqual([], list(self.dir.glob(".smeta_snapshot_*")))
        self.assertEqual([], list(self.archive.glob("*.tmp-*")) if self.archive.exists() else [])


if __name__ == "__main__":
    unittest.main()
