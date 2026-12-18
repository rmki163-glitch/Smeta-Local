# -*- coding: utf-8 -*-
"""
Миграция данных после исправления расчёта материалов:
сумма расхода (smeta_costs.amount) для материалов должна быть БЕЗ коэффициента
(= кол-во × базовая цена). Итоги позиций сметы (smeta_items) остаются
с коэффициентом (кол-во × база × коэф) — их не трогаем.

Запуск: python migrate_amounts.py [путь к smeta.db]
"""
import sys, io, sqlite3

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8', errors='replace')
db_path = sys.argv[1] if len(sys.argv) > 1 else r'D:\Work\СистемаУчётаСмет\smeta.db'

con = sqlite3.connect(db_path)
con.row_factory = sqlite3.Row

rows = con.execute(
    "SELECT id, name, quantity, base_price, coefficient, amount, smeta_item_id "
    "FROM smeta_costs WHERE item_type='material'"
).fetchall()

print('Материальные расходы до миграции:')
changed = 0
for r in rows:
    qty = float(r['quantity'] or 0)
    base = float(r['base_price'] or 0)
    old_amount = float(r['amount'] or 0)
    new_amount = round(qty * base, 2) if (r['smeta_item_id'] and base > 0) else old_amount
    mark = ''
    if abs(new_amount - old_amount) > 0.005:
        mark = f'  -> будет {new_amount}'
        changed += 1
        con.execute('UPDATE smeta_costs SET amount=? WHERE id=?', (new_amount, r['id']))
    print(f"  id={r['id']} {r['name']!r}: qty={qty} base={base} amount={old_amount}{mark}")

con.commit()
print(f'\nОбновлено записей: {changed}')

# Контроль: итоги позиций сметы должны остаться с коэффициентом
print('\nКонтроль связанных позиций сметы:')
for r in con.execute(
    "SELECT c.id AS cost_id, c.name, c.quantity, c.base_price, c.coefficient, "
    "       i.price AS item_price, i.total_without_nds AS item_total "
    "FROM smeta_costs c JOIN smeta_items i ON i.id = c.smeta_item_id "
    "WHERE c.item_type='material'"
):
    qty = float(r['quantity'] or 0)
    base = float(r['base_price'] or 0)
    coef = float(r['coefficient'] or 1.6)
    expected_price = round(base * coef, 2)
    expected_total = round(qty * base * coef, 2)
    ok_p = abs(float(r['item_price'] or 0) - expected_price) < 0.01
    ok_t = abs(float(r['item_total'] or 0) - expected_total) < 0.01
    print(f"  cost={r['cost_id']} {r['name']!r}: item_price={r['item_price']} (ожид. {expected_price}, {'OK' if ok_p else 'РАСХОЖДЕНИЕ'}), "
          f"item_total={r['item_total']} (ожид. {expected_total}, {'OK' if ok_t else 'РАСХОЖДЕНИЕ'})")

con.close()
print('\nМиграция завершена.')
