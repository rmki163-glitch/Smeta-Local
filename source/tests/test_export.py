import tempfile
import unittest
from pathlib import Path

import support

from openpyxl import load_workbook

from app.config import EXCEL_TEMPLATE_PATH
from app.db import SessionLocal
from app.models import Dogovor, Tarif
from app.services import smeta_service
from app.services.export_service import SmetaExporter


class ExportContractNumberTest(unittest.TestCase):
    """№ договора в табличной части должен совпадать с номером из S1."""

    @classmethod
    def setUpClass(cls):
        support.seed_base()

    def setUp(self):
        support.clear_smetas()
        self.out = Path(tempfile.mkdtemp(prefix="smeta-export-"))

    def tearDown(self):
        support.clear_smetas()

    def test_contract_number_filled_for_tarif_and_manual_rows(self):
        smeta_id = support.create_smeta()
        with SessionLocal() as db:
            tarif = (
                db.query(Tarif)
                .filter(Tarif.contract_number == "№ТОИР-1 от 01.01.2026")
                .first()
            )
            smeta_service.add_item_from_tarif(db, smeta_id, tarif.id, 2)
            smeta_service.add_manual_item(db, smeta_id, "Ручная позиция", 100, "шт", 1)
            path = SmetaExporter(EXCEL_TEMPLATE_PATH, self.out).export(db, smeta_id)

        ws = load_workbook(path).active
        self.assertEqual("Договор подряда №ТОИР-1 от 01.01.2026", ws["S1"].value)
        self.assertEqual("№ТОИР-1 от 01.01.2026", ws.cell(row=14, column=6).value)
        self.assertEqual("№ТОИР-1 от 01.01.2026", ws.cell(row=15, column=6).value)

    def test_contract_number_without_date_matches_s1(self):
        _, _, dogovory = support.catalog_ids()
        smeta_id = support.create_smeta(dogovor_id=dogovory[1])
        with SessionLocal() as db:
            smeta_service.add_manual_item(db, smeta_id, "Ручная позиция", 10, "шт", 1)
            dogovor = db.query(Dogovor).filter(Dogovor.id == dogovory[1]).first()
            expected_s1 = f"Договор подряда №2 от {dogovor.created_at:%d.%m.%Y}г."
            number = expected_s1.removeprefix("Договор подряда ")
            path = SmetaExporter(EXCEL_TEMPLATE_PATH, self.out).export(db, smeta_id)

        ws = load_workbook(path).active
        self.assertEqual(expected_s1, ws["S1"].value)
        self.assertEqual(number, ws.cell(row=14, column=6).value)


class ExportOrderAndMergeTest(unittest.TestCase):
    """Порядок печати: работы первыми, материалы последними; дубликаты склеиваются."""

    @classmethod
    def setUpClass(cls):
        support.seed_base()

    def setUp(self):
        support.clear_smetas()
        self.out = Path(tempfile.mkdtemp(prefix="smeta-export-"))

    def tearDown(self):
        support.clear_smetas()

    def _add_material(self, db, smeta_id, name, qty, base_price=10.0):
        """Материал заводится через «Расходы», в смету попадает с коэффициентом."""
        from app.services.smeta_cost_service import add_cost

        add_cost(
            db=db, smeta_id=smeta_id, item_type="material", name=name,
            unit="шт", quantity=qty, amount=0, payment_type="cash",
            bank_account_number="", bank_account_date=None,
            base_price=base_price, coefficient=1.0,
        )

    def test_works_first_materials_last_and_duplicates_merged(self):
        smeta_id = support.create_smeta()
        with SessionLocal() as db:
            smeta_service.add_manual_item(db, smeta_id, "Работа A", 100, "шт", 1)
            self._add_material(db, smeta_id, "Кабель", 2, base_price=10.0)
            smeta_service.add_manual_item(db, smeta_id, "Работа B", 200, "шт", 3)
            self._add_material(db, smeta_id, "Кабель", 5, base_price=10.0)

            path = SmetaExporter(EXCEL_TEMPLATE_PATH, self.out).export(db, smeta_id)

        ws = load_workbook(path).active
        descriptions = [
            ws.cell(row=r, column=9).value
            for r in range(14, 14 + 3)
        ]
        self.assertEqual(
            ["Работа A", "Работа B", "Кабель"],
            descriptions,
            "работы должны идти первыми, материалы последними",
        )

        # Дубликат «Кабель» склеен: кол-во 2+5=7, цена 10 (база × коэф 1.0)
        qty = float(ws.cell(row=16, column=18).value)
        price = float(ws.cell(row=16, column=13).value)
        self.assertAlmostEqual(7.0, qty, places=3)
        self.assertAlmostEqual(10.0, price, places=2)

        merged_total = float(ws.cell(row=16, column=19).value)
        self.assertAlmostEqual(70.0, merged_total, places=2)

    def test_same_description_different_price_not_merged(self):
        smeta_id = support.create_smeta()
        with SessionLocal() as db:
            smeta_service.add_manual_item(db, smeta_id, "Работа X", 100, "шт", 1)
            smeta_service.add_manual_item(db, smeta_id, "Работа X", 200, "шт", 1)
            path = SmetaExporter(EXCEL_TEMPLATE_PATH, self.out).export(db, smeta_id)

        ws = load_workbook(path).active
        descriptions = [
            ws.cell(row=r, column=9).value
            for r in range(14, 14 + 2)
        ]
        self.assertEqual(["Работа X", "Работа X"], descriptions)
        totals = [float(ws.cell(row=r, column=19).value) for r in range(14, 14 + 2)]
        self.assertAlmostEqual(100.0, totals[0], places=2)
        self.assertAlmostEqual(200.0, totals[1], places=2)


if __name__ == "__main__":
    unittest.main()
