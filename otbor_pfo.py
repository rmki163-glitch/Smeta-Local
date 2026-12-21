# -*- coding: utf-8 -*-
"""
Отбор каталога ВЭК СЕРВИС для Самары (ПФО).
Условия: "Группа доступа каталога" = 8.ПФО
         И "№ договора" = №01/2546 от 01.12.2026 или №01/846 от 21.09.2021
Запуск:
    python otbor_pfo.py                       # файл по умолчанию рядом со скриптом
    python otbor_pfo.py "путь\к файлу.xlsx"   # или явный путь
Требуется: openpyxl  (python -m pip install openpyxl)
"""
import sys
from pathlib import Path

import openpyxl
from openpyxl.cell import WriteOnlyCell
from openpyxl.utils import get_column_letter

DEFAULT_SRC = "Каталог ВЭК сервис 2026-12-01.xlsx"
GROUP = "8.ПФО"
CONTRACTS = {"№01/2546 от 01.12.2026", "№01/846 от 21.09.2021"}

# ширины колонок для удобства чтения (раскладка исходного каталога, 25 колонок)
WIDTHS = {1: 18, 3: 14, 4: 13, 5: 28, 6: 38, 7: 42, 8: 70, 9: 16, 11: 12,
          12: 14, 13: 8, 14: 14, 15: 10, 16: 12, 17: 12, 18: 42, 19: 13,
          20: 10, 21: 60}


def norm(v):
    """Нормализация для сравнения: неразрывные пробелы -> обычные, схлопнуть пробелы."""
    return "" if v is None else " ".join(str(v).replace("\xa0", " ").split())


def main():
    src = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).parent / DEFAULT_SRC
    if not src.exists():
        sys.exit(f"Файл не найден: {src}\nУкажите путь: python otbor_pfo.py \"путь.xlsx\"")
    dst = src.with_name(src.stem + " (8.ПФО, отбор).xlsx")

    print(f"Читаю: {src}")
    wb_in = openpyxl.load_workbook(src, read_only=True, data_only=True)
    ws_in = wb_in["FS302"] if "FS302" in wb_in.sheetnames else wb_in[wb_in.sheetnames[0]]

    # 1) ищем строку заголовков и нужные колонки (в текущем файле это строка 9)
    header_row = col_contract = col_group = col_price = None
    n_cols = 0
    preamble = []
    rows = ws_in.iter_rows(values_only=True)
    for i, row in enumerate(rows, start=1):
        preamble.append(list(row))
        vals = [norm(v) for v in row]
        if "Группа доступа каталога" in vals and "№ договора" in vals:
            header_row = i
            col_group = vals.index("Группа доступа каталога")
            col_contract = vals.index("№ договора")
            col_price = vals.index("Цена (без НДС)") if "Цена (без НДС)" in vals else None
            n_cols = len(row)
            break
        if i >= 30:
            break
    if header_row is None:
        sys.exit("Не нашёл строку заголовков с колонками '№ договора' и 'Группа доступа каталога'.")
    print(f"Заголовки в строке {header_row}: договор - кол.{col_contract + 1}, группа - кол.{col_group + 1}")

    # 2) пишем новый файл: шапка как в оригинале + только подходящие строки
    wb_out = openpyxl.Workbook(write_only=True)
    ws_out = wb_out.create_sheet(ws_in.title)
    for idx, w in WIDTHS.items():
        if idx <= n_cols:
            ws_out.column_dimensions[get_column_letter(idx)].width = w
    ws_out.freeze_panes = f"A{header_row + 1}"

    for row in preamble:
        ws_out.append(row)

    total = kept = 0
    by_contract = {}
    for row in rows:  # продолжаем чтение с того места, где остановились
        if row[0] is None or norm(row[0]) == "":
            continue
        total += 1
        if norm(row[col_group]) == GROUP and norm(row[col_contract]) in CONTRACTS:
            cells = list(row)
            if col_price is not None and isinstance(cells[col_price], (int, float)):
                c = WriteOnlyCell(ws_out, value=cells[col_price])
                c.number_format = "#,##0.00"
                cells[col_price] = c
            ws_out.append(cells)
            kept += 1
            key = norm(row[col_contract])
            by_contract[key] = by_contract.get(key, 0) + 1
    wb_in.close()

    ws_out.auto_filter.ref = f"A{header_row}:{get_column_letter(n_cols)}{header_row + kept}"
    try:
        wb_out.save(dst)
    except PermissionError:
        sys.exit(f"Не могу записать {dst} - закройте файл в Excel и запустите снова.")

    print(f"Всего строк в исходнике: {total}")
    print(f"Отобрано: {kept}")
    for k in sorted(by_contract):
        print(f"   {k}: {by_contract[k]}")
    print(f"Готово. Файл: {dst}")


if __name__ == "__main__":
    main()