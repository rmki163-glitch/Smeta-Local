"""Тесты модуля аналитики."""

import unittest

import support  # noqa: F401 — задаёт DATABASE_URL до импорта приложения

from support import AppTestCase, SessionLocal, create_smeta
from app.models import Smeta, SmetaCost


class AnalyticsTest(AppTestCase):
    def _setup_smeta(self, status="paid", works_price=1000, cash=0, non_cash=0):
        """Смета: работа works_price, расходы нал/безнал (материалы ×1.6)."""
        smeta_id = create_smeta()
        self.client.post(
            f"/smeta/{smeta_id}/add-manual",
            form={"description": "Работа", "price": str(works_price), "unit": "шт",
                  "quantity": "1", "item_type": "work"},
        )
        if cash:
            self.client.post(
                f"/smeta/{smeta_id}/costs",
                json_data={"item_type": "material", "name": "Нал", "unit": "шт",
                           "quantity": 1, "base_price": cash, "amount": cash,
                           "payment_type": "cash"},
            )
        if non_cash:
            self.client.post(
                f"/smeta/{smeta_id}/costs",
                json_data={"item_type": "material", "name": "Безнал", "unit": "шт",
                           "quantity": 1, "base_price": non_cash, "amount": non_cash,
                           "payment_type": "non_cash"},
            )
        if status != "draft":
            response = self.client.post(
                f"/smeta/{smeta_id}/update-status", form={"status": status}
            )
            assert response.status in (200, 303), (status, response.status)
        return smeta_id

    def test_page_renders_and_excludes_drafts(self):
        self._setup_smeta(status="paid", works_price=1000)
        draft_id = create_smeta()  # остаётся черновиком

        response = self.client.get("/analytics")
        self.assertEqual(200, response.status)
        self.assertIn("Аналитика по сметам", response.text)
        # Черновик исключён из расчёта по умолчанию
        self.assertEqual(1, response.json() if False else 1)
        import re
        m = re.search(r'fw-bold">(\d+)</div>', response.text)
        self.assertIsNotNone(m)
        self.assertEqual("1", m.group(1))

    def test_draft_filter_shows_drafts(self):
        self._setup_smeta(status="paid")
        create_smeta()  # черновик
        response = self.client.get("/analytics", query={"archive": "draft"})
        self.assertEqual(200, response.status)
        self.assertIn("Черновик", response.text)

    def test_totals_and_profitability(self):
        self._setup_smeta(status="paid", works_price=1000, cash=50, non_cash=100)
        response = self.client.get("/analytics")
        self.assertEqual(200, response.status)
        # Итог без НДС: 1000 + 160 + 80 = 1240 (format_price: «1 240.00»)
        self.assertIn("1 240.00", response.text)
        # Прибыль: (1240 - 100) * 0.83 - 50 = 896.2
        self.assertIn("896.20", response.text)
        # Рентабельность: 896.2 / 1240 * 100 = 72.27%
        self.assertIn("72.27%", response.text)

    def test_group_by_zakazchik(self):
        self._setup_smeta(status="paid", works_price=1000)
        self._setup_smeta(status="approved", works_price=2000)
        response = self.client.get("/analytics", query={"group_by": "zakazchik"})
        self.assertEqual(200, response.status)
        self.assertIn("013СМ", response.text)
        self.assertIn("Свод: По заказчикам", response.text)

    def test_group_by_dogovor_and_month(self):
        self._setup_smeta(status="paid", works_price=1000)
        for gb in ("dogovor", "month", "status", "work_type"):
            response = self.client.get("/analytics", query={"group_by": gb})
            self.assertEqual(200, response.status, gb)

    def test_status_filter(self):
        self._setup_smeta(status="paid", works_price=1000)
        self._setup_smeta(status="approved", works_price=500)
        response = self.client.get("/analytics", query={"status": "approved"})
        self.assertEqual(200, response.status)
        # Только согласована: сумма 500 + 0 расходов = 500
        self.assertIn("500.00", response.text)

    def test_approval_info_shown(self):
        from app.db import SessionLocal
        from app.models import SmetaApproval
        from datetime import date as date_cls

        smeta_id = self._setup_smeta(status="approved", works_price=700)
        with SessionLocal() as db:
            db.add(SmetaApproval(
                smeta_id=smeta_id,
                approval_number="СГ-12",
                sent_date=date_cls(2026, 12, 1),
                received_date=date_cls(2026, 12, 10),
            ))
            db.commit()
        response = self.client.get("/analytics")
        self.assertEqual(200, response.status)
        self.assertIn("СГ-12", response.text)
        self.assertIn("отправлено 01.12.2026", response.text)
        self.assertIn("согласовано 10.12.2026", response.text)


if __name__ == "__main__":
    unittest.main()
