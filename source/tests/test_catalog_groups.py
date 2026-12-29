"""Тесты групп доступа каталога и фильтрации тарифа по заказчику."""

import unittest

import support  # noqa: F401 — задаёт DATABASE_URL до импорта приложения

from support import AppTestCase, SessionLocal, create_smeta
from app.models import CatalogGroup, Tarif, Zakazchik
from app.routes import pages as pages_routes


class GroupMigrationTest(unittest.TestCase):
    def test_migrate_v4_fills_groups_from_tarif(self):
        import sqlite3
        import tempfile
        from pathlib import Path

        from sqlalchemy import create_engine, text

        from app.schema import ensure_schema, SCHEMA_VERSION

        tmp = Path(tempfile.mkdtemp(prefix="smeta-grp-"))
        db_path = tmp / "g.db"
        con = sqlite3.connect(str(db_path))
        con.executescript(
            """
            CREATE TABLE smeta (id INTEGER PRIMARY KEY, dogovor_id INTEGER, internal_note TEXT);
            CREATE TABLE smeta_items (id INTEGER PRIMARY KEY, smeta_id INTEGER, sort_order INTEGER);
            CREATE TABLE smeta_costs (id INTEGER PRIMARY KEY, smeta_id INTEGER);
            CREATE TABLE smeta_approvals (id INTEGER PRIMARY KEY, smeta_id INTEGER);
            CREATE TABLE tarif (id INTEGER PRIMARY KEY, contract_number TEXT,
                                catalog_line TEXT, catalog_group TEXT);
            INSERT INTO tarif (contract_number, catalog_line, catalog_group)
                VALUES ('№1', 'T-1', '8.ПФО'), ('№1', 'T-2', '8.ПФО'), ('№2', 'T-3', '348.00048');
            INSERT INTO tarif (contract_number, catalog_line) VALUES ('№1', 'T-4');
            """
        )
        con.commit()
        con.close()

        engine = create_engine(f"sqlite:///{db_path.as_posix()}")
        self.assertEqual(SCHEMA_VERSION, ensure_schema(engine))
        # Повторный запуск не дублирует
        self.assertEqual(SCHEMA_VERSION, ensure_schema(engine))

        with engine.connect() as conn:
            codes = [
                row[0] for row in conn.execute(
                    text("SELECT code FROM catalog_groups ORDER BY code")
                ).fetchall()
            ]
        engine.dispose()
        self.assertEqual(["348.00048", "8.ПФО"], codes)


class CatalogGroupTest(AppTestCase):
    def _make_group(self, code, name=""):
        from app.services import catalog_group_service

        with SessionLocal() as db:
            return catalog_group_service.create_group(db, code, name)

    def test_create_rename_toggle_delete(self):
        from app.services import catalog_group_service

        group = self._make_group("100.ТЕСТ", "Город Тест")
        self.assertEqual("100.ТЕСТ", group.code)

        with SessionLocal() as db:
            renamed = catalog_group_service.rename_group(db, group.id, "Тольятти")
            self.assertEqual("Тольятти", renamed.name)

        # Дубликат кода запрещён
        with self.assertRaises(ValueError):
            self._make_group("100.ТЕСТ")

        # Удаление неиспользуемой группы разрешено
        with SessionLocal() as db:
            self.assertTrue(catalog_group_service.delete_group(db, group.id))

    def test_delete_group_with_tarif_is_rejected(self):
        from app.services import catalog_group_service

        group = self._make_group("200.ТЕСТ")
        with SessionLocal() as db:
            db.add(Tarif(catalog_line="TG-1", contract_number="№Т",
                         catalog_group="200.ТЕСТ", description="Позиция",
                         price=1, unit="шт", nds_rate="7"))
            db.commit()
            with self.assertRaises(ValueError):
                catalog_group_service.delete_group(db, group.id)

    def test_zakazchik_multiple_groups(self):
        from app.services import catalog_group_service

        g1 = self._make_group("300.А", "Город А")
        g2 = self._make_group("300.Б", "Город Б")
        g3 = self._make_group("300.В")

        smeta_id = create_smeta()
        with SessionLocal() as db:
            z = db.query(Zakazchik).first()
            catalog_group_service.set_zakazchik_groups(db, z, [g1.id, g2.id])
            codes = catalog_group_service.zakazchik_group_codes(db, z.id)
            self.assertEqual(sorted(["300.А", "300.Б"]), sorted(codes))

            # Повторная установка — замена набора, без дублей
            catalog_group_service.set_zakazchik_groups(db, z, [g2.id, g3.id])
            db.refresh(z)
            self.assertEqual(2, len(z.catalog_groups))

            # Полная очистка
            catalog_group_service.set_zakazchik_groups(db, z, [])
            db.refresh(z)
            self.assertEqual([], z.catalog_groups)

    def test_create_ajax_route(self):
        response = self.client.post(
            "/groups/create-ajax",
            json_data={"code": "400.АЯКС", "name": "Аякс"},
        )
        self.assertEqual(200, response.status)
        data = response.json()
        self.assertTrue(data["ok"])
        self.assertEqual("400.АЯКС", data["code"])

        # Дубликат — 400 с ошибкой
        response = self.client.post(
            "/groups/create-ajax",
            json_data={"code": "400.АЯКС"},
        )
        self.assertEqual(400, response.status)

    def test_groups_page_renders(self):
        self._make_group("500.СТР", "Страница")
        response = self.client.get("/groups")
        self.assertEqual(200, response.status)
        self.assertIn("500.СТР", response.text)
        self.assertIn("Страница", response.text)

    def test_zakazchik_form_shows_group_checkboxes(self):
        g1 = self._make_group("600.Ф1", "Форма 1")
        g2 = self._make_group("600.Ф2")
        response = self.client.get("/zakazchiki/create")
        self.assertEqual(200, response.status)
        self.assertIn("catalog_group_ids", response.text)
        self.assertIn("600.Ф1", response.text)
        self.assertIn("600.Ф2", response.text)

        # Создание заказчика с двумя группами через форму
        response = self.client.post(
            "/zakazchiki/create",
            form={
                "code": "777",
                "name": "Мульти Заказчик",
                "address": "",
                "store_code": "МТ",
                "catalog_group_ids": [str(g1.id), str(g2.id)],
            },
        )
        self.assertEqual(303, response.status)
        with SessionLocal() as db:
            z = db.query(Zakazchik).filter(Zakazchik.code == "777").one()
            self.assertEqual({g1.id, g2.id}, {g.id for g in z.catalog_groups})

    def test_tarif_filter_by_zakazchik_shows_all_group_items(self):
        from app.services import catalog_group_service

        g1 = self._make_group("700.А", "Город А")
        g2 = self._make_group("700.Б", "Город Б")
        with SessionLocal() as db:
            for line, code in (("TZ-1", "700.А"), ("TZ-2", "700.Б"), ("TZ-3", "700.ЧУЖАЯ")):
                db.add(Tarif(catalog_line=line, contract_number="№Т",
                             catalog_group=code, description=f"Позиция {line}",
                             price=1, unit="шт", nds_rate="7"))
            db.commit()

        response = self.client.get("/zakazchiki/create")
        self.assertEqual(200, response.status)
        # Создаём заказчика с двумя группами и ищем его расценки
        response = self.client.post(
            "/zakazchiki/create",
            form={
                "code": "888",
                "name": "Фильтр Заказчик",
                "address": "",
                "store_code": "ФЛ",
                "catalog_group_ids": [str(g1.id), str(g2.id)],
            },
        )
        self.assertEqual(303, response.status)
        with SessionLocal() as db:
            z = db.query(Zakazchik).filter(Zakazchik.code == "888").one()
            zakazchik_id = z.id

        response = self.client.get("/tarif", query={"zakazchik_id": str(zakazchik_id)})
        self.assertEqual(200, response.status)
        self.assertIn("Позиция TZ-1", response.text)
        self.assertIn("Позиция TZ-2", response.text)
        self.assertNotIn("Позиция TZ-3", response.text)

    def test_smeta_tarif_search_filters_by_zakazchik_groups(self):
        from app.services import catalog_group_service

        g1 = self._make_group("800.СМ", "Самара")
        g_other = self._make_group("800.ДР", "Другой")
        smeta_id = create_smeta()
        with SessionLocal() as db:
            z = db.query(Zakazchik).first()
            catalog_group_service.set_zakazchik_groups(db, z, [g1.id])
            smeta = db.get(__import__("app.models", fromlist=["Smeta"]).Smeta, smeta_id)
            self.assertIsNotNone(smeta.zakazchik)
            # Позиции: одна в группе заказчика, другая в чужой группе,
            # обе по договору сметы
            contract = smeta.dogovor.number
            for line, code in (("SS-1", "800.СМ"), ("SS-2", "800.ДР")):
                db.add(Tarif(catalog_line=line, contract_number=contract,
                             catalog_group=code, description=f"Смета позиция {line}",
                             price=1, unit="шт", nds_rate="7"))
            db.commit()

        response = self.client.get(
            f"/smeta/{smeta_id}/search-tarif", query={"description": "Смета позиция"}
        )
        self.assertEqual(200, response.status)
        self.assertIn("Смета позиция SS-1", response.text)
        self.assertNotIn("Смета позиция SS-2", response.text)
        self.assertNotIn("не назначены группы", response.text)

    def test_smeta_tarif_search_hint_when_no_groups(self):
        from app.services import catalog_group_service

        smeta_id = create_smeta()
        # Убираем группы заказчика (могли остаться от предыдущего теста)
        with SessionLocal() as db:
            z = db.query(Zakazchik).first()
            catalog_group_service.set_zakazchik_groups(db, z, [])
        response = self.client.get(
            f"/smeta/{smeta_id}/search-tarif", query={"description": "что-то"}
        )
        self.assertEqual(200, response.status)
        self.assertIn("не назначены группы", response.text)


if __name__ == "__main__":
    unittest.main()
