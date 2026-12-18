"""Тесты автозаполнения справочников при первом запуске."""

import os
import tempfile
import unittest
from pathlib import Path


class ReferenceDataTest(unittest.TestCase):
    def test_seed_fills_empty_reference_tables(self):
        tmp = Path(tempfile.mkdtemp(prefix="smeta-refdata-"))
        db_path = tmp / "ref.db"
        os.environ["DATABASE_URL"] = f"sqlite:///{db_path.as_posix()}"

        from sqlalchemy import create_engine

        from app.db import Base, sessionmaker
        import app.models  # noqa: F401 — регистрация моделей
        from app.schema import ensure_schema
        from app.services.reference_data import NDS_RATES, UNITS, WORK_TYPES

        engine_ref = create_engine(
            f"sqlite:///{db_path.as_posix()}",
            connect_args={"check_same_thread": False},
        )
        TestSession = sessionmaker(bind=engine_ref)

        import app.db as app_db
        from run_app import _seed_reference_data

        original_session = app_db.SessionLocal
        app_db.SessionLocal = TestSession
        try:
            Base.metadata.create_all(bind=engine_ref)
            ensure_schema(engine_ref)
            _seed_reference_data()
            _seed_reference_data()  # повторный вызов не должен дублировать

            from app.models import NdsRate, Unit, WorkType

            db = TestSession()
            try:
                self.assertEqual(len(NDS_RATES), db.query(NdsRate).count())
                self.assertEqual(len(UNITS), db.query(Unit).count())
                self.assertEqual(len(WORK_TYPES), db.query(WorkType).count())
                rates = {r.rate for r in db.query(NdsRate).all()}
                self.assertIn(0, rates)
                self.assertIn(22, rates)
            finally:
                db.close()
        finally:
            app_db.SessionLocal = original_session
            engine_ref.dispose()


if __name__ == "__main__":
    unittest.main()
