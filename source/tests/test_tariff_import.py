import unittest

from support import SessionLocal, Tarif
from app.services.tarif_import import import_tarif_records


def _record(line, description, price=10.0):
    return {
        "catalog_line": line,
        "contract_number": "№ИМП-1",
        "contractor_name": "ООО Тариф",
        "description": description,
        "price": price,
        "nds_rate": 7.0,
        "unit": "шт",
        "currency": "RUR",
        "delivery_days": 0,
        "item_type": "material",
        "sort_order": 1,
    }


class TarifImportDedupTest(unittest.TestCase):
    def test_duplicates_are_skipped_and_empty_lines_kept(self):
        with SessionLocal() as db:
            db.query(Tarif).filter(Tarif.contract_number == "№ИМП-1").delete()
            db.commit()

        records = [
            _record("IMP-1", "Позиция 1"),
            _record("IMP-1", "Позиция 1 (дубль)"),
            _record("IMP-2", "Позиция 2"),
            _record("", "Позиция без номера строки"),
        ]
        with SessionLocal() as db:
            imported = import_tarif_records(db, records)
            rows = db.query(Tarif).filter(Tarif.contract_number == "№ИМП-1").all()
            lines = sorted(str(row.catalog_line) for row in rows)
            empty_rows = [row for row in rows if row.catalog_line is None]

            # Повторный импорт тех же строк ничего не добавляет
            again = import_tarif_records(db, records)

        self.assertEqual(3, imported)
        self.assertEqual(0, again)
        self.assertEqual(["IMP-1", "IMP-2", "None"], lines)
        self.assertEqual(1, len(empty_rows))
        self.assertEqual("Позиция без номера строки", empty_rows[0].description)


if __name__ == "__main__":
    unittest.main()
