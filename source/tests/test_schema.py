import sqlite3
import tempfile
import unittest
from pathlib import Path

from sqlalchemy import create_engine, text

from app.schema import SCHEMA_VERSION, ensure_schema


def _temp_db(name):
    return Path(tempfile.mkdtemp(prefix="smeta-schema-")) / name


class SchemaMigrationTest(unittest.TestCase):
    def test_legacy_database_is_upgraded_once(self):
        db_path = _temp_db("legacy.db")
        con = sqlite3.connect(db_path)
        con.executescript(
            """
            CREATE TABLE smeta (id INTEGER PRIMARY KEY, dogovor_id INTEGER);
            CREATE TABLE smeta_items (id INTEGER PRIMARY KEY, smeta_id INTEGER, sort_order INTEGER);
            CREATE TABLE smeta_costs (id INTEGER PRIMARY KEY, smeta_id INTEGER);
            CREATE TABLE smeta_approvals (id INTEGER PRIMARY KEY, smeta_id INTEGER);
            CREATE TABLE tarif (id INTEGER PRIMARY KEY, contract_number TEXT, catalog_line TEXT);
            INSERT INTO tarif (contract_number, catalog_line) VALUES ('№1', 'T-1');
            """
        )
        con.commit()
        con.close()

        engine = create_engine(f"sqlite:///{db_path.as_posix()}")
        self.assertEqual(SCHEMA_VERSION, ensure_schema(engine))
        self.assertEqual(SCHEMA_VERSION, ensure_schema(engine))

        with engine.connect() as conn:
            version = conn.execute(text("PRAGMA user_version")).scalar()
            indexes = {
                row[0]
                for row in conn.execute(text("SELECT name FROM sqlite_master WHERE type='index'"))
            }
            columns = {
                row[1]
                for row in conn.execute(text("PRAGMA table_info(smeta)")).fetchall()
            }
        engine.dispose()

        self.assertEqual(SCHEMA_VERSION, version)
        self.assertIn("ux_tarif_contract_line", indexes)
        self.assertIn("idx_smeta_item_order", indexes)
        self.assertIn("idx_smeta_cost_smeta", indexes)
        self.assertIn("idx_smeta_approval_smeta", indexes)
        self.assertIn("idx_smeta_dogovor", indexes)
        self.assertIn("internal_note", columns)

    def test_duplicate_tarif_rows_fall_back_to_regular_index(self):
        db_path = _temp_db("duplicates.db")
        con = sqlite3.connect(db_path)
        con.executescript(
            """
            CREATE TABLE smeta (id INTEGER PRIMARY KEY, dogovor_id INTEGER);
            CREATE TABLE smeta_items (id INTEGER PRIMARY KEY, smeta_id INTEGER, sort_order INTEGER);
            CREATE TABLE smeta_costs (id INTEGER PRIMARY KEY, smeta_id INTEGER);
            CREATE TABLE smeta_approvals (id INTEGER PRIMARY KEY, smeta_id INTEGER);
            CREATE TABLE tarif (id INTEGER PRIMARY KEY, contract_number TEXT, catalog_line TEXT);
            INSERT INTO tarif (contract_number, catalog_line) VALUES ('№1', 'T-1');
            INSERT INTO tarif (contract_number, catalog_line) VALUES ('№1', 'T-1');
            """
        )
        con.commit()
        con.close()

        engine = create_engine(f"sqlite:///{db_path.as_posix()}")
        ensure_schema(engine)

        with engine.connect() as conn:
            indexes = {
                row[0]
                for row in conn.execute(text("SELECT name FROM sqlite_master WHERE type='index'"))
            }
        engine.dispose()

        self.assertNotIn("ux_tarif_contract_line", indexes)
        self.assertIn("idx_tarif_contract_line", indexes)

    def test_v2_approval_columns_are_renamed_with_data(self):
        db_path = _temp_db("legacy_v2.db")
        con = sqlite3.connect(db_path)
        con.executescript(
            """
            CREATE TABLE smeta (id INTEGER PRIMARY KEY, dogovor_id INTEGER, internal_note TEXT);
            CREATE TABLE smeta_items (id INTEGER PRIMARY KEY, smeta_id INTEGER, sort_order INTEGER);
            CREATE TABLE smeta_costs (id INTEGER PRIMARY KEY, smeta_id INTEGER);
            CREATE TABLE smeta_approvals (
                id INTEGER PRIMARY KEY,
                smeta_id INTEGER,
                approval_number TEXT,
                received_date DATE,
                approved_date DATE
            );
            CREATE TABLE tarif (id INTEGER PRIMARY KEY, contract_number TEXT, catalog_line TEXT);
            INSERT INTO smeta_approvals (smeta_id, approval_number, received_date, approved_date)
                VALUES (1, '№1', '2026-01-01', '2026-01-05');
            """
        )
        con.commit()
        con.execute("PRAGMA user_version = 2")
        con.close()

        engine = create_engine(f"sqlite:///{db_path.as_posix()}")
        self.assertEqual(SCHEMA_VERSION, ensure_schema(engine))

        with engine.connect() as conn:
            version = conn.execute(text("PRAGMA user_version")).scalar()
            columns = {
                row[1]
                for row in conn.execute(text("PRAGMA table_info(smeta_approvals)")).fetchall()
            }
            row = conn.execute(text(
                "SELECT sent_date, received_date FROM smeta_approvals WHERE id = 1"
            )).fetchone()
        engine.dispose()

        self.assertEqual(SCHEMA_VERSION, version)
        self.assertIn("sent_date", columns)
        self.assertIn("received_date", columns)
        self.assertNotIn("approved_date", columns)
        self.assertEqual(("2026-01-01", "2026-01-05"), tuple(row))


if __name__ == "__main__":
    unittest.main()
