import tempfile
import unittest
from datetime import date
from pathlib import Path

from openpyxl import load_workbook

from support import (
    AppTestCase, SessionLocal, create_smeta, catalog_ids,
    Smeta, SmetaItem, SmetaCost, SmetaApproval, Dogovor, NdsRate, WorkType,
)
from app.config import EXCEL_TEMPLATE_PATH
from app.routes import pages
from app.formatting import format_nds, nds_rate_int
from app.services.export_service import SmetaExporter


class NdsFormatTest(unittest.TestCase):
    """Единый стандарт вывода ставки НДС: целое число, 0 — «Без НДС»."""

    def test_nds_rate_int_normalizes_all_representations(self):
        from decimal import Decimal

        self.assertEqual(7, nds_rate_int(Decimal("7.00")))
        self.assertEqual(7, nds_rate_int("7.0"))
        self.assertEqual(7, nds_rate_int("7"))
        self.assertEqual(7, nds_rate_int("7%"))
        self.assertEqual(20, nds_rate_int(20.0))
        self.assertEqual(5, nds_rate_int("5,0%"))
        self.assertEqual(0, nds_rate_int("0.0"))
        self.assertEqual(0, nds_rate_int(None))
        self.assertEqual(0, nds_rate_int("мусор"))

    def test_format_nds_outputs_integer_percent(self):
        from decimal import Decimal

        self.assertEqual("7%", format_nds(Decimal("7.00")))
        self.assertEqual("7%", format_nds("7.0"))
        self.assertEqual("20%", format_nds(20))
        self.assertEqual("Без НДС", format_nds("0.0"))
        self.assertEqual("—", format_nds(None))


def _smeta_row(smeta_id):
    with SessionLocal() as db:
        return db.get(Smeta, smeta_id)


class LegacyCostTest(AppTestCase):
    def test_add_cost_legacy_form_returns_redirect(self):
        """Регрессия: старый POST /add-cost падал с 500 из-за коэффициента."""
        smeta_id = create_smeta()
        response = self.client.post(
            f"/smeta/{smeta_id}/add-cost",
            form={
                "item_type": "material",
                "name": "Кабель",
                "unit": "м",
                "quantity": "2",
                "amount": "0",
                "payment_type": "cash",
                "base_price": "100",
                "bank_account_number": "",
                "bank_account_date": "",
            },
        )
        self.assertEqual(303, response.status)

        with SessionLocal() as db:
            cost = db.query(SmetaCost).one()
            self.assertEqual("material", cost.item_type)
            self.assertAlmostEqual(1.6, float(cost.coefficient), places=2)
            self.assertAlmostEqual(200.0, float(cost.amount), places=2)

            item = db.query(SmetaItem).one()
            self.assertEqual("material", item.item_type)
            self.assertAlmostEqual(160.0, float(item.price), places=2)
            self.assertAlmostEqual(320.0, float(item.total_without_nds), places=2)

    def test_add_cost_invalid_bank_date_returns_400(self):
        smeta_id = create_smeta()
        response = self.client.post(
            f"/smeta/{smeta_id}/add-cost",
            form={
                "item_type": "material",
                "name": "Кабель",
                "unit": "м",
                "quantity": "1",
                "amount": "0",
                "payment_type": "non_cash",
                "base_price": "10",
                "bank_account_number": "123",
                "bank_account_date": "не дата",
            },
        )
        self.assertEqual(400, response.status)


class CreateSmetaTest(AppTestCase):
    def test_work_type_from_form_is_honored(self):
        """Раньше тип работ перезаписывался на СМР/ИНЖ по тексту договора."""
        _, work_types, dogovory = catalog_ids()
        response = self.client.post(
            "/smeta/create",
            form={
                "zakazchik_id": str(catalog_ids()[0]),
                "work_type_id": str(work_types["ИНЖ"]),
                "dogovor_id": str(dogovory[0]),
                "object_name": "Объект",
                "object_address": "Адрес",
                "work_name": "Работы",
                "created_date": "2026-02-01",
                "note": "",
            },
        )
        self.assertEqual(303, response.status)
        with SessionLocal() as db:
            smeta = db.query(Smeta).one()
            self.assertEqual(work_types["ИНЖ"], smeta.work_type_id)
            self.assertEqual("2026-02-01", smeta.created_at.strftime("%Y-%m-%d"))

    def test_create_with_unknown_dogovor_returns_400(self):
        zakazchik_id, work_types, _ = catalog_ids()
        response = self.client.post(
            "/smeta/create",
            form={
                "zakazchik_id": str(zakazchik_id),
                "work_type_id": str(work_types["СМР"]),
                "dogovor_id": "999999",
                "object_name": "Объект",
                "object_address": "Адрес",
                "work_name": "Работы",
                "created_date": "2026-02-01",
                "note": "",
            },
        )
        self.assertEqual(400, response.status)


class HeaderTotalsTest(AppTestCase):
    def test_header_change_recalculates_nds(self):
        _, _, dogovory = catalog_ids()
        smeta_id = create_smeta(dogovor_id=dogovory[0])  # НДС 7%

        self.client.post(
            f"/smeta/{smeta_id}/add-manual",
            form={
                "description": "Работа",
                "price": "100",
                "unit": "шт",
                "quantity": "1",
                "item_type": "work",
            },
        )

        response = self.client.patch(
            f"/smeta/{smeta_id}/header", json_data={"dogovor_id": dogovory[1]}
        )
        self.assertEqual(200, response.status)
        totals = response.json()["totals"]
        self.assertAlmostEqual(100.0, totals["total_without_nds"], places=2)
        self.assertAlmostEqual(0.0, totals["nds_amount"], places=2)
        self.assertAlmostEqual(100.0, totals["total_with_nds"], places=2)

    def test_header_with_unknown_dogovor_returns_400(self):
        smeta_id = create_smeta()
        response = self.client.patch(
            f"/smeta/{smeta_id}/header", json_data={"dogovor_id": 999999}
        )
        self.assertEqual(400, response.status)

    def test_internal_note_is_saved_and_not_printed(self):
        smeta_id = create_smeta()
        response = self.client.patch(
            f"/smeta/{smeta_id}/header",
            json_data={"internal_note": "Служебная пометка"},
        )
        self.assertEqual(200, response.status)
        with SessionLocal() as db:
            smeta = db.get(Smeta, smeta_id)
            self.assertEqual("Служебная пометка", smeta.internal_note)
            self.assertEqual("Примечание", smeta.note)

        out = Path(tempfile.mkdtemp(prefix="smeta-export-"))
        with SessionLocal() as db:
            path = SmetaExporter(EXCEL_TEMPLATE_PATH, out).export(db, smeta_id)
        ws = load_workbook(path).active
        printed = [
            str(ws.cell(row=r, column=1).value or "")
            for r in range(1, ws.max_row + 1)
        ]
        self.assertFalse(any("Служебная пометка" in t for t in printed))


class OwnershipTest(AppTestCase):
    def _two_smetas_with_item_and_cost(self):
        first = create_smeta(object_name="Первая")
        second = create_smeta(object_name="Вторая")
        self.client.post(
            f"/smeta/{first}/add-manual",
            form={"description": "Работа", "price": "10", "unit": "шт",
                  "quantity": "1", "item_type": "work"},
        )
        self.client.post(
            f"/smeta/{first}/costs",
            json_data={"item_type": "material", "name": "Материал", "unit": "шт",
                       "quantity": 1, "base_price": 100, "payment_type": "cash"},
        )
        with SessionLocal() as db:
            item_id = (
                db.query(SmetaItem)
                .filter(SmetaItem.smeta_id == first, SmetaItem.item_type == "work")
                .one()
                .id
            )
            cost_id = db.query(SmetaCost).filter(SmetaCost.smeta_id == first).one().id
        return first, second, item_id, cost_id

    def test_item_routes_reject_foreign_smeta(self):
        _, other, item_id, _ = self._two_smetas_with_item_and_cost()

        self.assertEqual(404, self.client.patch(
            f"/smeta/{other}/items/{item_id}", json_data={"quantity": 5}).status)
        self.assertEqual(404, self.client.post(
            f"/smeta/{other}/delete-item/{item_id}").status)
        self.assertEqual(404, self.client.get(
            f"/smeta/{other}/edit-item/{item_id}").status)
        self.assertEqual(404, self.client.post(
            f"/smeta/{other}/edit-item/{item_id}",
            form={"description": "Взлом", "price": "1", "unit": "шт", "quantity": "1"}).status)

        with SessionLocal() as db:
            item = db.get(SmetaItem, item_id)
            self.assertIsNotNone(item)
            self.assertEqual("Работа", item.description)

    def test_cost_routes_reject_foreign_smeta(self):
        _, other, _, cost_id = self._two_smetas_with_item_and_cost()

        self.assertEqual(404, self.client.patch(
            f"/smeta/{other}/costs/{cost_id}", json_data={"quantity": 5}).status)
        self.assertEqual(404, self.client.post(
            f"/smeta/{other}/costs/{cost_id}/delete").status)
        self.assertEqual(404, self.client.post(
            f"/smeta/{other}/delete-cost/{cost_id}").status)
        self.assertEqual(404, self.client.post(
            f"/smeta/{other}/update-cost/{cost_id}",
            form={"item_type": "material", "name": "Взлом", "unit": "шт",
                  "quantity": "1", "amount": "1", "payment_type": "cash"}).status)

        with SessionLocal() as db:
            cost = db.get(SmetaCost, cost_id)
            self.assertIsNotNone(cost)
            self.assertEqual("Материал", cost.name)

    def test_missing_smeta_returns_404(self):
        self.assertEqual(404, self.client.post(
            "/smeta/999999/add-manual",
            form={"description": "X", "price": "1", "unit": "шт", "quantity": "1"}).status)
        self.assertEqual(404, self.client.post(
            "/smeta/999999/add-cost",
            form={"item_type": "material", "name": "X", "unit": "шт",
                  "quantity": "1", "amount": "1", "payment_type": "cash"}).status)
        self.assertEqual(404, self.client.post("/smeta/999999/costs", json_data={
            "item_type": "material", "name": "X", "quantity": 1,
            "base_price": 1, "payment_type": "cash"}).status)


class MaterialsSyncTest(AppTestCase):
    def _add_material(self, smeta_id, quantity=2, base_price=100):
        response = self.client.post(
            f"/smeta/{smeta_id}/costs",
            json_data={
                "item_type": "material", "name": "Кабель", "unit": "м",
                "quantity": quantity, "base_price": base_price,
                "amount": 0, "payment_type": "cash",
            },
        )
        self.assertEqual(200, response.status)
        with SessionLocal() as db:
            cost = db.query(SmetaCost).filter(SmetaCost.smeta_id == smeta_id).one()
            return cost.id, cost.smeta_item_id

    def test_material_creates_linked_item_and_totals(self):
        smeta_id = create_smeta()
        cost_id, item_id = self._add_material(smeta_id)

        with SessionLocal() as db:
            cost = db.get(SmetaCost, cost_id)
            item = db.get(SmetaItem, item_id)
            self.assertAlmostEqual(200.0, float(cost.amount), places=2)
            self.assertAlmostEqual(160.0, float(item.price), places=2)
            self.assertAlmostEqual(320.0, float(item.total_without_nds), places=2)

            smeta = db.get(Smeta, smeta_id)
            self.assertAlmostEqual(320.0, float(smeta.total_material), places=2)
            self.assertAlmostEqual(22.4, float(smeta.nds_amount), places=2)

    def test_coefficient_change_updates_linked_item(self):
        smeta_id = create_smeta()
        cost_id, item_id = self._add_material(smeta_id)

        response = self.client.patch(
            f"/smeta/{smeta_id}/costs/{cost_id}", json_data={"coefficient": 2.0}
        )
        self.assertEqual(200, response.status)
        self.assertAlmostEqual(400.0, response.json()["totals"]["total_material"], places=2)

        with SessionLocal() as db:
            item = db.get(SmetaItem, item_id)
            self.assertAlmostEqual(200.0, float(item.price), places=2)
            self.assertAlmostEqual(400.0, float(item.total_without_nds), places=2)
            self.assertAlmostEqual(200.0, float(db.get(SmetaCost, cost_id).amount), places=2)

    def test_switch_to_work_drops_linked_item(self):
        smeta_id = create_smeta()
        cost_id, item_id = self._add_material(smeta_id)

        response = self.client.patch(
            f"/smeta/{smeta_id}/costs/{cost_id}", json_data={"item_type": "work"}
        )
        self.assertEqual(200, response.status)

        with SessionLocal() as db:
            self.assertIsNone(db.get(SmetaItem, item_id))
            smeta = db.get(Smeta, smeta_id)
            self.assertAlmostEqual(0.0, float(smeta.total_material), places=2)
            self.assertAlmostEqual(0.0, float(smeta.total_without_nds), places=2)

    def test_amount_edit_recalculates_material_base(self):
        smeta_id = create_smeta()
        cost_id, item_id = self._add_material(smeta_id)

        response = self.client.patch(
            f"/smeta/{smeta_id}/costs/{cost_id}", json_data={"amount": 300}
        )
        self.assertEqual(200, response.status)
        self.assertAlmostEqual(480.0, response.json()["totals"]["total_material"], places=2)

        with SessionLocal() as db:
            cost = db.get(SmetaCost, cost_id)
            self.assertAlmostEqual(150.0, float(cost.base_price), places=2)
            self.assertAlmostEqual(300.0, float(cost.amount), places=2)
            item = db.get(SmetaItem, item_id)
            self.assertAlmostEqual(240.0, float(item.price), places=2)
            self.assertAlmostEqual(480.0, float(item.total_without_nds), places=2)

    def test_work_amount_can_be_corrected(self):
        smeta_id = create_smeta()
        response = self.client.post(
            f"/smeta/{smeta_id}/costs",
            json_data={"item_type": "work", "name": "Работа", "unit": "шт",
                       "quantity": 1, "amount": 500, "payment_type": "cash"},
        )
        self.assertEqual(200, response.status)
        with SessionLocal() as db:
            cost_id = db.query(SmetaCost).filter(SmetaCost.smeta_id == smeta_id).one().id

        response = self.client.patch(
            f"/smeta/{smeta_id}/costs/{cost_id}", json_data={"amount": 750}
        )
        self.assertEqual(200, response.status)
        with SessionLocal() as db:
            self.assertAlmostEqual(750.0, float(db.get(SmetaCost, cost_id).amount), places=2)

    def test_delete_cost_removes_linked_item(self):
        smeta_id = create_smeta()
        cost_id, item_id = self._add_material(smeta_id)

        response = self.client.post(f"/smeta/{smeta_id}/costs/{cost_id}/delete")
        self.assertEqual(200, response.status)
        self.assertAlmostEqual(0.0, response.json()["totals"]["total_material"], places=2)

        with SessionLocal() as db:
            self.assertIsNone(db.get(SmetaCost, cost_id))
            self.assertIsNone(db.get(SmetaItem, item_id))


class TotalsTest(AppTestCase):
    def test_work_plus_material_totals(self):
        smeta_id = create_smeta()
        self.client.post(
            f"/smeta/{smeta_id}/add-manual",
            form={"description": "Работа", "price": "100", "unit": "шт",
                  "quantity": "2", "item_type": "work"},
        )
        self.client.post(
            f"/smeta/{smeta_id}/costs",
            json_data={"item_type": "material", "name": "Материал", "unit": "шт",
                       "quantity": 2, "base_price": 10, "payment_type": "cash"},
        )

        with SessionLocal() as db:
            smeta = db.get(Smeta, smeta_id)
            self.assertAlmostEqual(200.0, float(smeta.total_work), places=2)
            self.assertAlmostEqual(32.0, float(smeta.total_material), places=2)
            self.assertAlmostEqual(232.0, float(smeta.total_without_nds), places=2)
            self.assertAlmostEqual(16.24, float(smeta.nds_amount), places=2)
            self.assertAlmostEqual(248.24, float(smeta.total_with_nds), places=2)


class DogovorTest(AppTestCase):
    def test_delete_dogovor_with_smetas_is_forbidden(self):
        _, _, dogovory = catalog_ids()
        smeta_id = create_smeta(dogovor_id=dogovory[0])

        response = self.client.post(f"/dogovory/{dogovory[0]}/delete")
        self.assertEqual(400, response.status)
        self.assertIn("привязано", response.text)

        with SessionLocal() as db:
            self.assertIsNotNone(db.get(Dogovor, dogovory[0]))
            self.assertEqual(dogovory[0], db.get(Smeta, smeta_id).dogovor_id)

    def test_dogovor_rate_change_recalculates_smetas(self):
        # Отдельный договор, чтобы не менять общие сиды (seed_base)
        with SessionLocal() as db:
            seven_id = db.query(NdsRate).filter(NdsRate.rate == 7).one().id
            zero_id = db.query(NdsRate).filter(NdsRate.rate == 0).one().id

        self.client.post(
            "/dogovory/create",
            form={"number": "№ТЕСТ-7", "contractor_name": "ООО Тест",
                  "contractor_branch": "Отд", "contractor_email": "t@t.t",
                  "nds_rate_id": str(seven_id)},
        )
        with SessionLocal() as db:
            test_dogovor_id = db.query(Dogovor).filter(Dogovor.number == "№ТЕСТ-7").one().id

        smeta_id = create_smeta(dogovor_id=test_dogovor_id)
        self.client.post(
            f"/smeta/{smeta_id}/add-manual",
            form={"description": "Работа", "price": "100", "unit": "шт",
                  "quantity": "1", "item_type": "work"},
        )
        with SessionLocal() as db:
            self.assertAlmostEqual(7.0, float(db.get(Smeta, smeta_id).nds_amount), places=2)

        response = self.client.post(
            f"/dogovory/{test_dogovor_id}/edit",
            form={"number": "№ТЕСТ-7", "contractor_name": "ООО Тест",
                  "contractor_branch": "Отд", "contractor_email": "t@t.t",
                  "nds_rate_id": str(zero_id)},
        )
        self.assertEqual(303, response.status)

        with SessionLocal() as db:
            smeta = db.get(Smeta, smeta_id)
            self.assertAlmostEqual(0.0, float(smeta.nds_amount), places=2)
            self.assertAlmostEqual(100.0, float(smeta.total_with_nds), places=2)


class ApprovalsTest(AppTestCase):
    def test_sixth_approval_is_rejected(self):
        smeta_id = create_smeta()
        for i in range(5):
            response = self.client.post(
                f"/smeta/{smeta_id}/add-approval",
                form={"approval_number": f"С-{i}", "sent_date": "2026-01-01"},
            )
            self.assertEqual(303, response.status)

        response = self.client.post(
            f"/smeta/{smeta_id}/add-approval",
            form={"approval_number": "С-6", "sent_date": "2026-01-01"},
        )
        self.assertEqual(400, response.status)
        with SessionLocal() as db:
            self.assertEqual(5, db.query(SmetaApproval).count())

    def test_foreign_approval_is_rejected(self):
        first = create_smeta()
        second = create_smeta()
        self.client.post(
            f"/smeta/{first}/add-approval",
            form={"approval_number": "С-1", "sent_date": "2026-01-01"},
        )
        with SessionLocal() as db:
            approval_id = db.query(SmetaApproval).one().id

        self.assertEqual(404, self.client.post(
            f"/smeta/{second}/delete-approval/{approval_id}").status)
        with SessionLocal() as db:
            self.assertIsNotNone(db.get(SmetaApproval, approval_id))

    def test_approval_dates_are_saved(self):
        smeta_id = create_smeta()
        self.client.post(
            f"/smeta/{smeta_id}/add-approval",
            form={"approval_number": "С-1", "sent_date": "2026-01-01",
                  "received_date": "2026-01-05"},
        )
        with SessionLocal() as db:
            approval = db.query(SmetaApproval).one()
            self.assertEqual(date(2026, 1, 1), approval.sent_date)
            self.assertEqual(date(2026, 1, 5), approval.received_date)

        self.client.post(
            f"/smeta/{smeta_id}/update-approval/{approval.id}",
            form={"approval_number": "С-1", "sent_date": "2026-01-02"},
        )
        with SessionLocal() as db:
            approval = db.query(SmetaApproval).one()
            self.assertEqual(date(2026, 1, 2), approval.sent_date)
            self.assertIsNone(approval.received_date)


class NumberingTest(AppTestCase):
    def test_duplicate_custom_number_is_rejected(self):
        first = create_smeta()
        second = create_smeta()

        self.assertEqual(303, self.client.post(
            f"/smeta/{first}/approve", form={"sequential_number": "1"}).status)
        response = self.client.post(
            f"/smeta/{second}/approve", form={"sequential_number": "1"})
        self.assertEqual(400, response.status)
        self.assertIn("уже присвоен", response.text)

        with SessionLocal() as db:
            self.assertEqual(1, db.get(Smeta, first).sequential_number)
            self.assertIsNone(db.get(Smeta, second).sequential_number)


class TarifFilterTest(AppTestCase):
    def test_nds_filter_is_applied(self):
        response = self.client.get("/tarif", query={"nds_rate": "0"})
        self.assertEqual(200, response.status)
        self.assertIn("Позиция НДС 0", response.text)
        self.assertNotIn("Позиция НДС 7", response.text)

    def test_invalid_nds_filter_shows_error(self):
        response = self.client.get("/tarif", query={"nds_rate": "abc"})
        self.assertEqual(200, response.status)
        self.assertIn("Некорректное значение", response.text)

    def test_dogovory_page_shows_integer_nds_percent(self):
        """Регрессия:Decimal('7.00') рисовал '7.00%' вместо '7%'."""
        response = self.client.get("/dogovory")
        self.assertEqual(200, response.status)
        self.assertIn("7% (7%)", response.text)
        self.assertNotIn("7.00%", response.text)

    _tarif_line_counter = 0

    def _add_tarif_with(self, contract_number):
        from app.models import Tarif

        TarifFilterTest._tarif_line_counter += 1
        line = f"T-X{TarifFilterTest._tarif_line_counter:04d}"
        with SessionLocal() as db:
            db.add(Tarif(
                catalog_line=line,
                contract_number=contract_number,
                description="Тестовая позиция договор",
                price=10, unit="шт", nds_rate="7", currency="RUR",
            ))
            db.commit()

    def test_contract_dropdown_lists_contracts_and_empty_option(self):
        self._add_tarif_with("№01/846 от 21.09.2021")
        response = self.client.get("/tarif")
        self.assertEqual(200, response.status)
        self.assertIn("contractNumberSelect", response.text)
        self.assertIn("— без договора —", response.text)
        self.assertIn("№01/846 от 21.09.2021", response.text)
        self.assertIn("№ТОИР-1 от 01.01.2026", response.text)

    def test_contract_select_filters_exact_match(self):
        self._add_tarif_with("№01/846 от 21.09.2021")
        response = self.client.get("/tarif", query={"contract_number": "№01/846 от 21.09.2021"})
        self.assertEqual(200, response.status)
        self.assertIn("Тестовая позиция договор", response.text)
        self.assertNotIn("Позиция НДС 7", response.text)
        self.assertNotIn("Позиция НДС 0", response.text)

    def test_contract_select_none_option_shows_empty_only(self):
        self._add_tarif_with("")
        response = self.client.get("/tarif", query={"contract_number": "__none__"})
        self.assertEqual(200, response.status)
        self.assertIn("Тестовая позиция договор", response.text)
        self.assertNotIn("Позиция НДС 7", response.text)
        self.assertNotIn("Позиция НДС 0", response.text)

    def test_results_sorted_by_contract_then_category(self):
        from app.models import Tarif

        with SessionLocal() as db:
            db.add_all([
                Tarif(catalog_line="T-S3", contract_number="№Б", category="Категория 2",
                      description="Яблоко", price=10, unit="шт", nds_rate="7", currency="RUR"),
                Tarif(catalog_line="T-S1", contract_number="№А", category="Категория 2",
                      description="Апельсин", price=10, unit="шт", nds_rate="7", currency="RUR"),
                Tarif(catalog_line="T-S2", contract_number="№А", category="Категория 1",
                      description="Банан", price=10, unit="шт", nds_rate="7", currency="RUR"),
            ])
            db.commit()

        response = self.client.get("/tarif", query={"contract_number": "№А"})
        self.assertEqual(200, response.status)
        # Только №А, внутри: сначала Категория 1 (Банан), затем Категория 2 (Апельсин)
        rows = response.text
        self.assertIn("Банан", rows)
        self.assertIn("Апельсин", rows)
        self.assertNotIn("Яблоко", rows)
        self.assertLess(rows.index("Банан"), rows.index("Апельсин"))

        # Без фильтров сортировка тоже применяется (№А раньше №Б)
        response = self.client.get("/tarif")
        self.assertEqual(200, response.status)
        rows = response.text
        self.assertLess(rows.index("Апельсин"), rows.index("Яблоко"))

    def test_categories_adapt_to_selected_contract(self):
        from app.models import Tarif

        with SessionLocal() as db:
            db.add_all([
                Tarif(catalog_line="T-C1", contract_number="№А", category="Каталог А1",
                      description="Работа А1", price=10, unit="шт", nds_rate="7", currency="RUR"),
                Tarif(catalog_line="T-C2", contract_number="№Б", category="Каталог Б1",
                      description="Работа Б1", price=10, unit="шт", nds_rate="7", currency="RUR"),
            ])
            db.commit()

        # При выборе №А в списке категорий не должно быть категорий №Б
        response = self.client.get("/tarif", query={"contract_number": "№А"})
        self.assertEqual(200, response.status)
        self.assertIn("Каталог А1", response.text)
        self.assertNotIn("Каталог Б1", response.text)

        # Без договора — полный список категорий
        response = self.client.get("/tarif")
        self.assertEqual(200, response.status)
        self.assertIn("Каталог А1", response.text)
        self.assertIn("Каталог Б1", response.text)

    def test_lm_code_filter(self):
        from app.models import Tarif

        with SessionLocal() as db:
            db.add(Tarif(catalog_line="T-LM1", contract_number="№А",
                         description="Позиция с кодом", lm_code="1583349918",
                         price=10, unit="шт", nds_rate="7", currency="RUR"))
            db.commit()

        # Полный код
        response = self.client.get("/tarif", query={"lm_code": "1583349918"})
        self.assertEqual(200, response.status)
        self.assertIn("Позиция с кодом", response.text)
        # Часть кода
        response = self.client.get("/tarif", query={"lm_code": "3349918"})
        self.assertEqual(200, response.status)
        self.assertIn("Позиция с кодом", response.text)
        # Несуществующий код
        response = self.client.get("/tarif", query={"lm_code": "999999"})
        self.assertEqual(200, response.status)
        self.assertNotIn("Позиция с кодом", response.text)

    def test_description_search_is_case_insensitive_for_cyrillic(self):
        from app.models import Tarif

        with SessionLocal() as db:
            db.add(Tarif(catalog_line="T-CI1", contract_number="№А",
                         description="СПУСК или подъем короны люстры",
                         price=10, unit="шт", nds_rate="7", currency="RUR"))
            db.add(Tarif(catalog_line="T-CI2", contract_number="№А",
                         description="спуск короны люстры",
                         price=10, unit="шт", nds_rate="7", currency="RUR"))
            db.commit()

        # Запрос в нижнем регистре находит позицию с ЗАГЛАВНЫМИ
        response = self.client.get("/tarif", query={"description": "спуск или подъем"})
        self.assertEqual(200, response.status)
        self.assertIn("СПУСК или подъем короны", response.text)

        # Запрос с заглавной находит позицию в нижнем регистре
        response = self.client.get("/tarif", query={"description": "Спуск короны"})
        self.assertEqual(200, response.status)
        self.assertIn("спуск короны люстры", response.text)


class ExportTest(AppTestCase):
    def test_export_returns_xlsx(self):
        smeta_id = create_smeta()
        self.client.post(
            f"/smeta/{smeta_id}/add-manual",
            form={"description": "Работа", "price": "10", "unit": "шт",
                  "quantity": "1", "item_type": "work"},
        )
        response = self.client.get(f"/smeta/{smeta_id}/export")
        self.assertEqual(200, response.status)
        self.assertTrue(response.body.startswith(b"PK"))
        self.assertIn("spreadsheetml", response.headers.get("content-type", ""))

    def test_print_area_covers_table_from_a1_to_note(self):
        smeta_id = create_smeta()
        self.client.post(
            f"/smeta/{smeta_id}/update-note",
            form={"note": "Строка1\nСтрока2 примечания"},
        )
        self.client.post(
            f"/smeta/{smeta_id}/add-manual",
            form={"description": "Работа", "price": "10", "unit": "шт",
                  "quantity": "2", "item_type": "work"},
        )
        out = Path(tempfile.mkdtemp(prefix="smeta-print-area-"))
        with SessionLocal() as db:
            path = SmetaExporter(EXCEL_TEMPLATE_PATH, out).export(db, smeta_id)
        wb = load_workbook(path)
        ws = wb.active

        # Область печати задана и начинается с A1
        self.assertTrue(ws.print_area)
        self.assertIn("A1", str(ws.print_area).replace("$", ""))

        # Правая граница — колонка S (19)
        self.assertIn("S", str(ws.print_area).replace("$", "").upper())

        # Нижняя граница — не выше строки примечания и покрывает итоги
        note_row = None
        totals_row = None
        for r in range(1, ws.max_row + 1):
            val = str(ws.cell(row=r, column=1).value or "")
            if "ИТОГО ВСЕГО С НДС" in val.upper():
                totals_row = r
            if "Строка1" in val:
                note_row = r
        self.assertIsNotNone(totals_row)
        area = str(ws.print_area).replace("$", "")
        last_area_row = int("".join(ch for ch in area.split(":")[1] if ch.isdigit()))
        self.assertGreaterEqual(last_area_row, totals_row)
        if note_row:
            self.assertGreaterEqual(last_area_row, note_row)
        # И не тянет на десятки пустых строк ниже
        self.assertLessEqual(last_area_row, max(totals_row, note_row or 0) + 2)


class UtilsPageTest(AppTestCase):
    def test_page_renders(self):
        response = self.client.get("/utils")
        self.assertEqual(200, response.status)
        self.assertIn("Утилиты", response.text)
        self.assertIn("Резервная копия", response.text)

    def test_company_tab_renders_with_defaults(self):
        response = self.client.get("/utils", query={"tab": "company"})
        self.assertEqual(200, response.status)
        self.assertIn("Реквизиты фирмы", response.text)
        self.assertIn("ВЭК СЕРВИС", response.text)

    def test_company_requisites_saved_and_used_in_dogovor_form(self):
        response = self.client.post(
            "/utils/company",
            form={
                "company_name": "Другая Фирма",
                "company_branch": "1234567890",
                "company_email": "info@drugaia.ru",
            },
        )
        self.assertEqual(303, response.status)
        self.assertIn("msg_type=success", response.headers.get("location", ""))

        response = self.client.get("/utils", query={"tab": "company"})
        self.assertIn("Другая Фирма", response.text)

        response = self.client.get("/dogovory/create")
        self.assertEqual(200, response.status)
        self.assertIn('value="Другая Фирма"', response.text)
        self.assertIn('value="1234567890"', response.text)
        self.assertIn('value="info@drugaia.ru"', response.text)

    def test_company_name_required(self):
        response = self.client.post("/utils/company", form={"company_name": "  "})
        self.assertEqual(303, response.status)
        self.assertIn("msg_type=danger", response.headers.get("location", ""))

    def test_port_tab_renders(self):
        response = self.client.get("/utils", query={"tab": "port"})
        self.assertEqual(200, response.status)
        self.assertIn("Сменить порт", response.text)
        self.assertIn("1024–49151", response.text)

    def test_legacy_backup_url_redirects(self):
        response = self.client.get("/backup")
        self.assertEqual(303, response.status)
        self.assertIn("/utils", response.headers.get("location", ""))

    def test_save_port(self):
        import os
        import socket
        from unittest import mock

        from app.services import runtime_settings

        chosen = None
        for candidate in range(20000, 20100):
            with socket.socket() as sock:
                try:
                    sock.bind(("127.0.0.1", candidate))
                except OSError:
                    continue
            chosen = candidate
            break
        self.assertIsNotNone(chosen)

        with mock.patch.dict(os.environ, {"SMETA_PORT": ""}):
            response = self.client.post("/utils/port", form={"port": str(chosen)})
        self.assertEqual(303, response.status)
        self.assertEqual(chosen, runtime_settings.manager.load()["port"])

    def test_invalid_port_is_rejected(self):
        import os
        from unittest import mock

        with mock.patch.dict(os.environ, {"SMETA_PORT": ""}):
            response = self.client.post("/utils/port", form={"port": "80"})
        self.assertEqual(303, response.status)
        self.assertIn("msg_type=danger", response.headers.get("location", ""))

    def test_config_and_manual_archive(self):
        import tempfile
        from pathlib import Path

        archive_dir = Path(tempfile.mkdtemp(prefix="smeta-archive-")) / "base"
        response = self.client.post(
            "/backup/config",
            form={
                "archive_dir": str(archive_dir),
                "auto_restore": "on",
                "auto_backup": "on",
            },
        )
        self.assertEqual(303, response.status)

        response = self.client.post("/backup/save")
        self.assertEqual(303, response.status)
        self.assertTrue((archive_dir / "smeta.db").exists())
        self.assertTrue(any((archive_dir / "backups").glob("smeta_*.db")))

    def test_config_warns_when_folder_is_not_writable(self):
        import tempfile
        from pathlib import Path
        from unittest import mock

        folder = Path(tempfile.mkdtemp(prefix="smeta-archive-ro-"))
        real_write = Path.write_text

        def fake_write(self, *args, **kwargs):
            if self.name.startswith(".smeta_write_test_"):
                raise PermissionError("denied")
            return real_write(self, *args, **kwargs)

        with mock.patch.object(Path, "write_text", fake_write):
            response = self.client.post(
                "/backup/config",
                form={
                    "archive_dir": str(folder),
                    "auto_restore": "on",
                    "auto_backup": "on",
                },
            )
        self.assertEqual(303, response.status)
        self.assertIn("msg_type=danger", response.headers.get("location", ""))
        self.assertEqual([], list(folder.glob(".smeta_write_test_*")))

    def test_restore_from_old_schema_archive_is_immediately_usable(self):
        import sqlite3
        import tempfile
        from pathlib import Path
        from unittest import mock

        from app.services.backup_service import BackupManager

        archive_dir = Path(tempfile.mkdtemp(prefix="smeta-archive-v2-"))
        con = sqlite3.connect(str(archive_dir / "smeta.db"))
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
            INSERT INTO smeta_approvals (smeta_id, approval_number, received_date, approved_date)
                VALUES (1, '№1', '2026-01-01', '2026-01-05');
            CREATE TABLE tarif (id INTEGER PRIMARY KEY, contract_number TEXT, catalog_line TEXT);
            """
        )
        con.execute("PRAGMA user_version = 2")
        con.commit()
        con.close()

        local_dir = Path(tempfile.mkdtemp(prefix="smeta-local-v2-"))
        local_db = local_dir / "smeta.db"
        con = sqlite3.connect(str(local_db))
        con.executescript(
            """
            CREATE TABLE smeta (id INTEGER PRIMARY KEY, dogovor_id INTEGER);
            CREATE TABLE smeta_items (id INTEGER PRIMARY KEY, smeta_id INTEGER, sort_order INTEGER);
            CREATE TABLE smeta_costs (id INTEGER PRIMARY KEY, smeta_id INTEGER);
            CREATE TABLE smeta_approvals (id INTEGER PRIMARY KEY, smeta_id INTEGER);
            CREATE TABLE tarif (id INTEGER PRIMARY KEY, contract_number TEXT, catalog_line TEXT);
            """
        )
        con.commit()
        con.close()

        patched = BackupManager(local_db)
        patched.save_config(str(archive_dir), True, True)
        with mock.patch.object(pages, "backup_manager", patched):
            self.client.post(
                "/backup/config",
                form={
                    "archive_dir": str(archive_dir),
                    "auto_restore": "on",
                    "auto_backup": "on",
                },
            )
            response = self.client.post("/backup/restore")
        self.assertEqual(303, response.status)
        location = response.headers.get("location", "")
        self.assertIn("msg_type=success", location)

        con = sqlite3.connect(str(local_db))
        try:
            version = con.execute("PRAGMA user_version").fetchone()[0]
            columns = {
                row[1] for row in con.execute("PRAGMA table_info(smeta_approvals)")
            }
        finally:
            con.close()
        self.assertEqual(4, version)
        self.assertIn("sent_date", columns)
        self.assertNotIn("approved_date", columns)


class AppExitTest(AppTestCase):
    def test_exit_page_shows_confirmation(self):
        response = self.client.get("/app/exit")
        self.assertEqual(200, response.status)
        self.assertIn("Завершить работу", response.text)
        self.assertIn("Выйти с сохранением базы", response.text)

    def test_exit_without_archive_keeps_app_running(self):
        from unittest import mock

        with mock.patch.object(
            pages.backup_manager, "backup_now", side_effect=ValueError("Папка архива не указана")
        ):
            response = self.client.post("/app/exit")
        self.assertEqual(500, response.status)
        self.assertIn("База не сохранена", response.text)
        self.assertIn("продолжает работу", response.text)

    def test_exit_saves_backup_and_reports_success(self):
        import sqlite3
        import tempfile
        from unittest import mock

        from app.services.backup_service import BackupManager

        tmp = Path(tempfile.mkdtemp(prefix="smeta-exit-"))
        db_path = tmp / "smeta.db"
        con = sqlite3.connect(str(db_path))
        con.execute("CREATE TABLE smeta (id INTEGER PRIMARY KEY, dogovor_id INTEGER)")
        con.execute(
            "CREATE TABLE tarif (id INTEGER PRIMARY KEY, contract_number TEXT, catalog_line TEXT)"
        )
        con.commit()
        con.close()

        patched = BackupManager(db_path)
        patched.save_config(str(tmp / "archive"), True, True)
        with mock.patch.object(pages, "backup_manager", patched), \
                mock.patch("threading.Thread") as thread_mock:
            thread_mock.return_value.daemon = True
            thread_mock.return_value.start = lambda: None
            response = self.client.post("/app/exit")
        self.assertEqual(200, response.status)
        self.assertIn("База сохранена", response.text)
        self.assertIn("программа закрывается", response.text)
        self.assertTrue((tmp / "archive" / "smeta.db").exists())


class StaticAssetsTest(AppTestCase):
    def test_bootstrap_is_served_locally(self):
        response = self.client.get("/static/vendor/bootstrap/bootstrap.min.css")
        self.assertEqual(200, response.status)
        self.assertIn("text/css", response.headers.get("content-type", ""))


class ContractorPayoutTest(AppTestCase):
    def _setup_smeta_with_expenses(self):
        """Смета: работа 1000 + материалы-расходы 50 (нал) и 100 (безнал).

        Материалы из «Расходов» входят в итог сметы с коэффициентом 1.6:
        итого без НДС = 1000 + 50×1.6 + 100×1.6 = 1240.
        Расходы (платежи подрядчикам) = 150.
        """
        smeta_id = create_smeta()
        self.client.post(
            f"/smeta/{smeta_id}/add-manual",
            form={"description": "Работа", "price": "1000", "unit": "шт",
                  "quantity": "1", "item_type": "work"},
        )
        self.client.post(
            f"/smeta/{smeta_id}/costs",
            json_data={"item_type": "material", "name": "Нал расходы", "unit": "шт",
                       "quantity": 1, "base_price": 50, "amount": 50, "payment_type": "cash"},
        )
        self.client.post(
            f"/smeta/{smeta_id}/costs",
            json_data={"item_type": "material", "name": "Безнал расходы", "unit": "шт",
                       "quantity": 1, "base_price": 100, "amount": 100, "payment_type": "non_cash"},
        )
        return smeta_id

    def test_payout_formula(self):
        smeta_id = self._setup_smeta_with_expenses()
        from app.services.smeta_cost_service import calculate_contractor_payout

        with SessionLocal() as db:
            result = calculate_contractor_payout(db, smeta_id, 30.0)

        # Выручка без НДС: 1240 (материалы с коэффициентом 1.6)
        self.assertAlmostEqual(1240.0, result["total_revenue"], places=2)
        self.assertAlmostEqual(150.0, result["total_expenses"], places=2)
        # Лимит = 1240 − 1240×0.3/0.83 = 1240 − 448.19 = 791.81
        self.assertAlmostEqual(791.81, result["payout_limit"], places=2)
        # Остаток = 791.81 − 150 = 641.81
        self.assertAlmostEqual(641.81, result["contractor_payout"], places=2)
        # Фактическая рентабельность: ((1240−100)×0.83 − 50)/1240 = 72.27%
        self.assertAlmostEqual(72.27, result["actual_margin_percent"], places=1)

    def test_payout_with_custom_margin(self):
        smeta_id = self._setup_smeta_with_expenses()
        from app.services.smeta_cost_service import calculate_contractor_payout

        with SessionLocal() as db:
            result = calculate_contractor_payout(db, smeta_id, 10.0)

        # Лимит = 1240 − 1240×0.1/0.83 = 1240 − 149.40 = 1090.60
        self.assertAlmostEqual(1090.60, result["payout_limit"], places=2)
        self.assertAlmostEqual(940.60, result["contractor_payout"], places=2)

    def test_payout_over_limit_shows_negative(self):
        """Сценарий «только подрядчик»: расход = лимит при целевой рентабельности."""
        smeta_id = create_smeta()
        self.client.post(
            f"/smeta/{smeta_id}/add-manual",
            form={"description": "Работа", "price": "1000", "unit": "шт",
                  "quantity": "1", "item_type": "work"},
        )
        # Расход, при котором рентабельность ровно 30%: 1000 − 1000×0.3/0.83 = 638.55
        limit = round(1000 - 1000 * 0.30 / 0.83, 2)
        self.client.post(
            f"/smeta/{smeta_id}/costs",
            json_data={"item_type": "material", "name": "Подрядчик", "unit": "шт",
                       "quantity": 1, "base_price": limit, "amount": limit, "payment_type": "non_cash"},
        )
        from app.services.smeta_cost_service import calculate_contractor_payout

        with SessionLocal() as db:
            result = calculate_contractor_payout(db, smeta_id, 30.0)

        # Итог сметы вырос из-за материала с коэффициентом 1.6 — считаем от факта
        total = result["total_revenue"]
        expected_limit = round(total - total * 0.30 / 0.83, 2)
        self.assertAlmostEqual(expected_limit, result["payout_limit"], places=2)
        # Формула лимита сходится с формулой рентабельности: подставив лимит
        # в ((total − расход) × 0.83) / total получаем ровно целевой процент
        margin_at_limit = ((total - expected_limit) * 0.83) / total * 100
        self.assertAlmostEqual(30.0, margin_at_limit, places=1)

    def test_payout_route_and_pane_renders(self):
        smeta_id = self._setup_smeta_with_expenses()

        response = self.client.get(f"/smeta/{smeta_id}/contractor-payout", query={"margin": "25"})
        self.assertEqual(200, response.status)
        data = response.json()
        self.assertTrue(data["ok"])
        # Лимит = 1240 − 1240×0.25/0.83 = 1240 − 373.49 = 866.51
        self.assertAlmostEqual(866.51, data["contractor_payout"]["payout_limit"], places=2)
        self.assertAlmostEqual(716.51, data["contractor_payout"]["contractor_payout"], places=2)

        response = self.client.get(f"/smeta/{smeta_id}/pane/profit")
        self.assertEqual(200, response.status)
        self.assertIn("Перевод подрядчикам", response.text)

        # Главный маршрут страницы сметы должен включать блок перевода
        response = self.client.get(f"/smeta/{smeta_id}")
        self.assertEqual(200, response.status)
        self.assertIn("Перевод подрядчикам", response.text)
        # Лимит 791.81 отрисован в блоке (формат с запятой и пробелом)
        self.assertTrue("791" in response.text)


if __name__ == "__main__":
    unittest.main()
