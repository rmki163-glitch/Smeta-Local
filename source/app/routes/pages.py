"""
Маршруты для отображения HTML-страниц на базе Jinja2.
ПОЛНАЯ СТАБИЛИЗИРОВАННАЯ ВЕРСИЯ БЕЗ СИНТАКСИЧЕСКИХ ОШИБОК И ДУБЛЕЙ.
"""

import os
import time
from datetime import date
from pathlib import Path
from typing import List
from urllib.parse import quote

from fastapi import APIRouter, Request, Form, Query, Depends, Body, File, UploadFile
from fastapi.responses import RedirectResponse, FileResponse, JSONResponse
from sqlalchemy.orm import Session, joinedload
from sqlalchemy import case, cast, Float, func

from app.config import templates
from app.db import get_db
from app.models import (
    Zakazchik, Dogovor, Tarif, Smeta, SmetaItem, SmetaCost, SmetaApproval, WorkType, Unit, NdsRate,
)
from app.services import tarif_service, smeta_service, export_service, smeta_approval_service
from app.services import catalog_group_service
from app.services.tarif_import import parse_tarif_file, import_tarif_records, create_dogovory_from_import
from app.services.smeta_cost_service import (
    get_costs_by_smeta, update_cost, calculate_profitability, add_cost, delete_cost, patch_cost,
    calculate_contractor_payout, get_contractor_margin, DEFAULT_CONTRACTOR_RATE,
)
from app.services import settings_service
from app.services.backup_service import manager as backup_manager
from app.services.runtime_settings import manager as runtime_manager

router = APIRouter()

# Кэш поиска по тарифу (AJAX): {cache_key: (timestamp, items)}
_tarif_search_cache: dict = {}
_TARIF_CACHE_TTL = 300  # секунд

# ---------- Аналитика ----------

ANALYTICS_STATUS_LABELS = {
    "draft": "Черновик",
    "on_approval": "На согласовании",
    "approved": "Согласована",
    "paid": "Оплачена",
    "archived": "Архив",
}

ANALYTICS_GROUPS = {
    "smeta": "По сметам",
    "zakazchik": "По заказчикам",
    "dogovor": "По договорам",
    "work_type": "По типам работ",
    "month": "По месяцам",
    "status": "По статусам",
}


def _optional_float(value, label: str, errors: list) -> float | None:
    """Безопасно читает число из query-параметра (пустая строка -> None)."""
    text = str(value).strip() if value is not None else ""
    if not text:
        return None
    try:
        return float(text.replace(",", "."))
    except (TypeError, ValueError):
        errors.append(label)
        return None


def _owns_item(item: SmetaItem | None, smeta_id: int) -> bool:
    return item is not None and item.smeta_id == smeta_id


def _owns_cost(cost: SmetaCost | None, smeta_id: int) -> bool:
    return cost is not None and cost.smeta_id == smeta_id


@router.get("/")
async def index(request: Request, db: Session = Depends(get_db)):
    stats = {
        "zakazchiki_count": db.query(Zakazchik).count(),
        "dogovory_count": db.query(Dogovor).count(),
        "tarif_count": db.query(Tarif).count(),
        "smeta_count": db.query(Smeta).count(),
    }
    return templates.TemplateResponse(request, "index.html", {"stats": stats})


@router.get("/zakazchiki")
async def zakazchiki_page(request: Request, db: Session = Depends(get_db)):
    items = db.query(Zakazchik).all()
    return templates.TemplateResponse(request, "zakazchiki.html", {"items": items})


@router.get("/zakazchiki/create")
async def zakazchik_create_form(request: Request, db: Session = Depends(get_db)):
    groups = catalog_group_service.get_all_groups(db, include_inactive=False)
    return templates.TemplateResponse(
        request, "zakazchik_form.html", {"zakazchik": None, "groups": groups}
    )


def _parse_group_ids(form) -> list:
    """Собирает выбранные чекбоксы групп из формы."""
    return [v for v in form.getlist("catalog_group_ids")]


@router.post("/zakazchiki/create")
async def zakazchik_create_submit(
    request: Request,
    code: str = Form(...),
    name: str = Form(...),
    address: str = Form(""),
    store_code: str = Form(""),
    db: Session = Depends(get_db),
):
    existing = db.query(Zakazchik).filter(Zakazchik.code == code.strip()).first()
    if existing:
        return templates.TemplateResponse(
            request, "zakazchik_form.html",
            {"zakazchik": None, "error": f"Заказчик с кодом '{code}' уже существует!"},
            status_code=400,
        )
    new_zakazchik = Zakazchik(
        code=code.strip(),
        name=name.strip(),
        address=address.strip(),
        store_code=store_code.strip() or None,
    )
    db.add(new_zakazchik)
    db.commit()
    db.refresh(new_zakazchik)
    form = await request.form()
    group_ids = [v for v in form.getlist("catalog_group_ids")]
    if group_ids:
        catalog_group_service.set_zakazchik_groups(db, new_zakazchik, group_ids)
    return RedirectResponse(url="/zakazchiki", status_code=303)


@router.get("/zakazchiki/{zakazchik_id}/edit")
async def zakazchik_edit_form(request: Request, zakazchik_id: int, db: Session = Depends(get_db)):
    zakazchik = db.get(Zakazchik, zakazchik_id)
    if not zakazchik:
        return templates.TemplateResponse(
            request, "error.html", {"message": "Заказчик не найден"}, status_code=404
        )
    groups = catalog_group_service.get_all_groups(db, include_inactive=False)
    selected_ids = {g.id for g in zakazchik.catalog_groups}
    return templates.TemplateResponse(
        request, "zakazchik_form.html",
        {"zakazchik": zakazchik, "groups": groups, "selected_group_ids": selected_ids},
    )


@router.post("/zakazchiki/{zakazchik_id}/edit")
async def zakazchik_edit_submit(
    request: Request,
    zakazchik_id: int,
    code: str = Form(...),
    name: str = Form(...),
    address: str = Form(""),
    store_code: str = Form(""),
    db: Session = Depends(get_db),
):
    zakazchik = db.get(Zakazchik, zakazchik_id)
    if zakazchik:
        existing = (
            db.query(Zakazchik)
            .filter(Zakazchik.code == code.strip(), Zakazchik.id != zakazchik_id)
            .first()
        )
        if existing:
            groups = catalog_group_service.get_all_groups(db, include_inactive=False)
            return templates.TemplateResponse(
                request, "zakazchik_form.html",
                {
                    "zakazchik": zakazchik,
                    "groups": groups,
                    "selected_group_ids": {g.id for g in zakazchik.catalog_groups},
                    "error": f"Заказчик с кодом '{code}' уже существует!",
                },
                status_code=400,
            )
        zakazchik.code = code.strip()
        zakazchik.name = name.strip()
        zakazchik.address = address.strip()
        zakazchik.store_code = store_code.strip() or None
        db.commit()
        form = await request.form()
        catalog_group_service.set_zakazchik_groups(
            db, zakazchik, _parse_group_ids(form)
        )
    return RedirectResponse(url="/zakazchiki", status_code=303)


@router.post("/zakazchiki/{zakazchik_id}/delete")
async def zakazchik_delete(request: Request, zakazchik_id: int, db: Session = Depends(get_db)):
    zakazchik = db.get(Zakazchik, zakazchik_id)
    if zakazchik:
        smetas_count = db.query(Smeta).filter(Smeta.zakazchik_id == zakazchik_id).count()
        if smetas_count > 0:
            return templates.TemplateResponse(
                request, "error.html",
                {"message": f"Невозможно удалить заказчика '{zakazchik.name}': у него есть {smetas_count} смет(ы)."},
                status_code=400,
            )
        db.delete(zakazchik)
        db.commit()
    return RedirectResponse(url="/zakazchiki", status_code=303)


# ---------- Группы доступа каталога ----------

@router.get("/groups")
async def groups_page(request: Request, db: Session = Depends(get_db)):
    items = catalog_group_service.groups_with_tarif_counts(db)
    return templates.TemplateResponse(request, "groups.html", {"items": items})


@router.post("/groups/create")
async def group_create_submit(
    code: str = Form(...),
    name: str = Form(""),
    db: Session = Depends(get_db),
):
    try:
        catalog_group_service.create_group(db, code, name)
    except ValueError as exc:
        return RedirectResponse(
            url=f"/groups?msg={quote(str(exc))}&msg_type=danger", status_code=303
        )
    return RedirectResponse(url="/groups", status_code=303)


@router.post("/groups/{group_id}/rename")
async def group_rename_submit(
    group_id: int,
    name: str = Form(...),
    db: Session = Depends(get_db),
):
    catalog_group_service.rename_group(db, group_id, name)
    return RedirectResponse(url="/groups", status_code=303)


@router.post("/groups/{group_id}/toggle")
async def group_toggle_submit(group_id: int, db: Session = Depends(get_db)):
    group = catalog_group_service.get_group(db, group_id)
    if group:
        catalog_group_service.set_active(db, group_id, not group.is_active)
    return RedirectResponse(url="/groups", status_code=303)


@router.post("/groups/{group_id}/delete")
async def group_delete_submit(group_id: int, db: Session = Depends(get_db)):
    try:
        catalog_group_service.delete_group(db, group_id)
    except ValueError as exc:
        return RedirectResponse(
            url=f"/groups?msg={quote(str(exc))}&msg_type=danger", status_code=303
        )
    return RedirectResponse(url="/groups", status_code=303)


@router.get("/groups/api/list")
async def groups_api_list(db: Session = Depends(get_db)):
    groups = catalog_group_service.get_all_groups(db, include_inactive=False)
    return JSONResponse({
        "ok": True,
        "groups": [
            {"id": g.id, "code": g.code, "name": g.name or ""} for g in groups
        ],
    })


@router.post("/groups/create-ajax")
async def group_create_ajax(payload: dict = Body(default={}), db: Session = Depends(get_db)):
    code = str(payload.get("code", "")).strip()
    name = str(payload.get("name", "")).strip()
    if not code:
        return JSONResponse({"ok": False, "error": "Введите код группы"}, status_code=400)
    try:
        group = catalog_group_service.create_group(db, code, name)
    except ValueError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
    return JSONResponse({"ok": True, "id": group.id, "code": group.code, "name": group.name or ""})


@router.get("/analytics")
async def analytics_page(
    request: Request,
    date_from: str = Query(""),
    date_to: str = Query(""),
    zakazchik: str = Query(""),
    dogovor: str = Query(""),
    work_type: str = Query(""),
    status: str = Query(""),
    archive: str = Query("active"),
    group_by: str = Query("smeta"),
    db: Session = Depends(get_db),
):
    """Аналитика по сметам без НДС: фильтры, свод, разрезы.

    Черновики (draft) в общий расчёт не входят — только этапы после
    согласования (фильтр по статусу «Черновик» показывает их отдельно).
    """
    from app.services.smeta_cost_service import CASH_RETENTION_RATE

    period_error = ""
    start = end = None
    if date_from:
        try:
            start = date.fromisoformat(date_from)
        except ValueError:
            period_error = "Некорректная дата начала — фильтр не применён."
    if date_to:
        try:
            end = date.fromisoformat(date_to)
        except ValueError:
            period_error = "Некорректная дата окончания — фильтр не применён."
    if start and end and start > end:
        start, end = end, start
        period_error = "Даты начала и окончания поменяны местами."

    if status not in ANALYTICS_STATUS_LABELS:
        status = ""
    if group_by not in ANALYTICS_GROUPS:
        group_by = "smeta"
    zakazchik_id = int(zakazchik) if zakazchik.isdigit() else None
    dogovor_id = int(dogovor) if dogovor.isdigit() else None
    work_type_id = int(work_type) if work_type.isdigit() else None

    query = db.query(Smeta).options(
        joinedload(Smeta.zakazchik), joinedload(Smeta.work_type),
        joinedload(Smeta.dogovor),
    )
    if start:
        query = query.filter(func.date(Smeta.created_at) >= start.isoformat())
    if end:
        query = query.filter(func.date(Smeta.created_at) <= end.isoformat())
    if zakazchik_id:
        query = query.filter(Smeta.zakazchik_id == zakazchik_id)
    if dogovor_id:
        query = query.filter(Smeta.dogovor_id == dogovor_id)
    if work_type_id:
        query = query.filter(Smeta.work_type_id == work_type_id)
    if status:
        # Явный выбор статуса (в т.ч. «Черновик» для отдельного просмотра)
        query = query.filter(Smeta.status == status)
    elif archive == "active":
        # По умолчанию черновики не участвуют в расчёте
        query = query.filter(Smeta.status != "draft")
    elif archive == "draft":
        query = query.filter(Smeta.status == "draft")
    smetas = query.order_by(Smeta.created_at.desc(), Smeta.id.desc()).all()

    zakazchiki = db.query(Zakazchik).order_by(Zakazchik.name).all()
    dogovory = db.query(Dogovor).order_by(Dogovor.number).all()
    work_types = db.query(WorkType).order_by(WorkType.name).all()

    smeta_ids = [s.id for s in smetas]

    approval_map: dict = {}
    if smeta_ids:
        approvals_q = (
            db.query(SmetaApproval)
            .filter(SmetaApproval.smeta_id.in_(smeta_ids))
            .order_by(SmetaApproval.sent_date, SmetaApproval.id)
            .all()
        )
        for ap in approvals_q:
            approval_map.setdefault(ap.smeta_id, []).append(ap)

    cost_sums: dict = {}
    if smeta_ids:
        cost_rows = (
            db.query(SmetaCost.smeta_id, SmetaCost.payment_type, func.sum(SmetaCost.amount))
            .filter(SmetaCost.smeta_id.in_(smeta_ids), SmetaCost.amount > 0)
            .group_by(SmetaCost.smeta_id, SmetaCost.payment_type)
            .all()
        )
        for sid, payment_type, total in cost_rows:
            bucket = cost_sums.setdefault(sid, [0.0, 0.0])
            if payment_type == "cash":
                bucket[0] += float(total or 0)
            elif payment_type == "non_cash":
                bucket[1] += float(total or 0)

    rows = []
    for smeta in smetas:
        cash, non_cash = cost_sums.get(smeta.id, (0.0, 0.0))
        revenue = float(smeta.total_without_nds or 0)
        if revenue > 0:
            # Формула рентабельности проекта: ((Доход - Безнал) * 0.83 - Нал)
            profit = (revenue - non_cash) * CASH_RETENTION_RATE - cash
            profitability = profit / revenue * 100
        else:
            profit = 0.0
            profitability = 0.0
        zak = smeta.zakazchik
        smeta_approvals = approval_map.get(smeta.id, [])
        approvals_label = "—"
        approvals_dates = ""
        if smeta_approvals:
            numbers = ", ".join(
                (ap.approval_number or "б/н") for ap in smeta_approvals
            )
            approvals_label = numbers
            sent = [ap.sent_date for ap in smeta_approvals if ap.sent_date]
            received = [ap.received_date for ap in smeta_approvals if ap.received_date]
            parts = []
            if sent:
                parts.append(f"отправлено {min(sent).strftime('%d.%m.%Y')}")
            if received:
                parts.append(f"согласовано {max(received).strftime('%d.%m.%Y')}")
            approvals_dates = ", ".join(parts)
        rows.append({
            "smeta": smeta,
            "zakazchik_label": (
                f"{zak.full_code} — {zak.name}" if zak else "—"
            ),
            "dogovor_label": smeta.dogovor.number if smeta.dogovor else "—",
            "work_type_label": smeta.work_type.name if smeta.work_type else "—",
            "status_label": ANALYTICS_STATUS_LABELS.get(smeta.status, smeta.status),
            "approvals_label": approvals_label,
            "approvals_dates": approvals_dates,
            "revenue": round(revenue, 2),
            "materials": round(float(smeta.total_material or 0), 2),
            "works": round(float(smeta.total_work or 0), 2),
            "expenses": round(cash + non_cash, 2),
            "cash": round(cash, 2),
            "non_cash": round(non_cash, 2),
            "profit": round(profit, 2),
            "profitability": round(profitability, 2),
        })

    table_rows = rows
    if group_by != "smeta":
        buckets: dict = {}
        for row in rows:
            smeta = row["smeta"]
            if group_by == "zakazchik":
                key = smeta.zakazchik_id or 0
                label = row["zakazchik_label"]
            elif group_by == "dogovor":
                key = smeta.dogovor_id or 0
                label = row["dogovor_label"]
            elif group_by == "work_type":
                key = smeta.work_type_id or 0
                label = row["work_type_label"]
            elif group_by == "month":
                created = smeta.created_at
                key = created.strftime("%Y-%m") if hasattr(created, "strftime") else "—"
                label = key
            else:
                key = smeta.status or ""
                label = row["status_label"]
            bucket = buckets.setdefault(key, {
                "label": label, "count": 0, "revenue": 0.0, "materials": 0.0,
                "works": 0.0, "expenses": 0.0, "profit": 0.0, "profitability": 0.0,
            })
            bucket["count"] += 1
            for field in ("revenue", "materials", "works", "expenses", "profit"):
                bucket[field] = round(bucket[field] + row[field], 2)
            bucket["profitability"] = (
                round(bucket["profit"] / bucket["revenue"] * 100, 2)
                if bucket["revenue"] > 0 else 0.0
            )
        table_rows = sorted(
            buckets.values(), key=lambda bucket: bucket["revenue"], reverse=True
        )

    count = len(rows)
    total_revenue = round(sum(row["revenue"] for row in rows), 2)
    total_materials = round(sum(row["materials"] for row in rows), 2)
    total_works = round(sum(row["works"] for row in rows), 2)
    total_cash = round(sum(row["cash"] for row in rows), 2)
    total_non_cash = round(sum(row["non_cash"] for row in rows), 2)
    total_expenses = round(total_cash + total_non_cash, 2)
    total_profit = round(sum(row["profit"] for row in rows), 2)
    total_profitability = (
        round(total_profit / total_revenue * 100, 2) if total_revenue > 0 else 0.0
    )
    draft_count = db.query(Smeta).filter(Smeta.status == "draft").count()

    return templates.TemplateResponse(
        request, "analytics.html",
        {
            "rows": table_rows,
            "detail": group_by == "smeta",
            "group_by": group_by,
            "group_labels": ANALYTICS_GROUPS,
            "status_labels": ANALYTICS_STATUS_LABELS,
            "zakazchiki": zakazchiki,
            "dogovory": dogovory,
            "work_types": work_types,
            "selected_zakazchik": zakazchik_id,
            "selected_dogovor": dogovor_id,
            "selected_work_type": work_type_id,
            "selected_status": status,
            "selected_archive": archive,
            "date_from": start.isoformat() if start else "",
            "date_to": end.isoformat() if end else "",
            "period_error": period_error,
            "count": count,
            "total_revenue": total_revenue,
            "total_materials": total_materials,
            "total_works": total_works,
            "total_expenses": total_expenses,
            "total_cash": total_cash,
            "total_non_cash": total_non_cash,
            "total_profit": total_profit,
            "total_profitability": total_profitability,
            "draft_count": draft_count,
        },
    )


@router.get("/dogovory")
async def dogovory_page(request: Request, db: Session = Depends(get_db)):
    items = db.query(Dogovor).all()
    return templates.TemplateResponse(request, "dogovory.html", {"items": items})


@router.get("/dogovory/create")
async def dogovor_create_form(request: Request, db: Session = Depends(get_db)):
    nds_rates = db.query(NdsRate).all()
    return templates.TemplateResponse(
        request,
        "dogovor_form.html",
        {
            "nds_rates": nds_rates,
            "dogovor": None,
            "company_name": settings_service.get_setting(db, "company_name"),
            "company_branch": settings_service.get_setting(db, "company_branch"),
            "company_email": settings_service.get_setting(db, "company_email"),
        },
    )


@router.post("/dogovory/create")
async def dogovor_create_submit(
    number: str = Form(...),
    contractor_name: str = Form(...),
    contractor_branch: str = Form(...),
    contractor_email: str = Form(...),
    nds_rate_id: int = Form(...),
    db: Session = Depends(get_db),
):
    new_dogovor = Dogovor(
        number=number.strip(),
        contractor_name=contractor_name.strip(),
        contractor_branch=contractor_branch.strip(),
        contractor_email=contractor_email.strip(),
        nds_rate_id=nds_rate_id,
    )
    db.add(new_dogovor)
    db.commit()
    return RedirectResponse(url="/dogovory", status_code=303)


@router.get("/dogovory/{dogovor_id}/edit")
async def dogovor_edit_form(request: Request, dogovor_id: int, db: Session = Depends(get_db)):
    dogovor = db.get(Dogovor, dogovor_id)
    if not dogovor:
        return templates.TemplateResponse(
            request, "error.html", {"message": "Договор не найден"}, status_code=404
        )
    nds_rates = db.query(NdsRate).all()
    return templates.TemplateResponse(
        request,
        "dogovor_form.html",
        {
            "nds_rates": nds_rates,
            "dogovor": dogovor,
            "company_name": settings_service.get_setting(db, "company_name"),
            "company_branch": settings_service.get_setting(db, "company_branch"),
            "company_email": settings_service.get_setting(db, "company_email"),
        },
    )


@router.post("/dogovory/{dogovor_id}/edit")
async def dogovor_edit_submit(
    dogovor_id: int,
    number: str = Form(...),
    contractor_name: str = Form(...),
    contractor_branch: str = Form(...),
    contractor_email: str = Form(...),
    nds_rate_id: int = Form(...),
    db: Session = Depends(get_db),
):
    dogovor = db.get(Dogovor, dogovor_id)
    if dogovor:
        dogovor.number = number.strip()
        dogovor.contractor_name = contractor_name.strip()
        dogovor.contractor_branch = contractor_branch.strip()
        dogovor.contractor_email = contractor_email.strip()
        dogovor.nds_rate_id = nds_rate_id
        db.commit()
        # Ставка НДС договора влияет на итоги всех его смет
        smeta_service.recalculate_dogovor_smetas(db, dogovor_id)
    return RedirectResponse(url="/dogovory", status_code=303)


@router.post("/dogovory/{dogovor_id}/delete")
async def dogovor_delete(request: Request, dogovor_id: int, db: Session = Depends(get_db)):
    dogovor = db.get(Dogovor, dogovor_id)
    if dogovor:
        smetas_count = db.query(Smeta).filter(Smeta.dogovor_id == dogovor_id).count()
        if smetas_count > 0:
            return templates.TemplateResponse(
                request, "error.html",
                {"message": f"Невозможно удалить договор '{dogovor.number}': к нему привязано {smetas_count} смет(ы)."},
                status_code=400,
            )
        db.delete(dogovor)
        db.commit()
    return RedirectResponse(url="/dogovory", status_code=303)


@router.get("/work-types")
async def work_types_page(request: Request, db: Session = Depends(get_db)):
    items = db.query(WorkType).all()
    return templates.TemplateResponse(request, "work_types.html", {"items": items})


@router.get("/work-types/create")
async def work_type_create_form(request: Request):
    return templates.TemplateResponse(request, "work_type_form.html", {"work_type": None})


@router.post("/work-types/create")
async def work_type_create_submit(
    request: Request,
    code: str = Form(...),
    name: str = Form(...),
    description: str = Form(""),
    db: Session = Depends(get_db),
):
    existing = db.query(WorkType).filter(WorkType.code == code.strip().upper()).first()
    if existing:
        return templates.TemplateResponse(
            request, "work_type_form.html",
            {"work_type": None, "error": f"Тип работ с кодом '{code}' уже существует!"},
            status_code=400,
        )
    new_work_type = WorkType(
        code=code.strip().upper(),
        name=name.strip(),
        description=description.strip(),
    )
    db.add(new_work_type)
    db.commit()
    return RedirectResponse(url="/work-types", status_code=303)


@router.get("/work-types/{work_type_id}/edit")
async def work_type_edit_form(request: Request, work_type_id: int, db: Session = Depends(get_db)):
    work_type = db.get(WorkType, work_type_id)
    if not work_type:
        return templates.TemplateResponse(
            request, "error.html", {"message": "Тип работ не найден"}, status_code=404
        )
    return templates.TemplateResponse(request, "work_type_form.html", {"work_type": work_type})


@router.post("/work-types/{work_type_id}/edit")
async def work_type_edit_submit(
    request: Request,
    work_type_id: int,
    code: str = Form(...),
    name: str = Form(...),
    description: str = Form(""),
    db: Session = Depends(get_db),
):
    work_type = db.get(WorkType, work_type_id)
    if work_type:
        existing = (
            db.query(WorkType)
            .filter(WorkType.code == code.strip().upper(), WorkType.id != work_type_id)
            .first()
        )
        if existing:
            return templates.TemplateResponse(
                request, "work_type_form.html",
                {"work_type": work_type, "error": f"Тип работ с кодом '{code}' уже существует!"},
                status_code=400,
            )
        work_type.code = code.strip().upper()
        work_type.name = name.strip()
        work_type.description = description.strip()
        db.commit()
    return RedirectResponse(url="/work-types", status_code=303)


@router.post("/work-types/{work_type_id}/delete")
async def work_type_delete(request: Request, work_type_id: int, db: Session = Depends(get_db)):
    work_type = db.get(WorkType, work_type_id)
    if work_type:
        smetas_count = db.query(Smeta).filter(Smeta.work_type_id == work_type_id).count()
        if smetas_count > 0:
            return templates.TemplateResponse(
                request, "error.html",
                {"message": f"Невозможно удалить тип работ '{work_type.name}': используется в {smetas_count} смет(ах)."},
                status_code=400,
            )
        db.delete(work_type)
        db.commit()
    return RedirectResponse(url="/work-types", status_code=303)


@router.get("/tarif")
async def tarif_page(
    request: Request,
    zakazchik_id: str = Query(None),
    category: str = Query(None),
    catalog_description: str = Query(None),
    description: str = Query(None),
    price_from: str = Query(None),
    price_to: str = Query(None),
    unit: str = Query(None),
    nds_rate: str = Query(None),
    contract_number: str = Query(None),
    lm_code: str = Query(None),
    catalog_line: str = Query(None),
    msg: str = Query(None),
    msg_type: str = Query(None),
    db: Session = Depends(get_db),
):
    NO_CONTRACT = "__none__"
    NO_GROUP = "__nogroup__"

    stats = {"tarif_count": db.query(Tarif).count()}
    categories = tarif_service.get_unique_categories(db)
    # Категории подстраиваются под выбранный договор (или полный список)
    if (contract_number or "").strip() and (contract_number or "").strip() != NO_CONTRACT:
        categories = tarif_service.get_unique_categories_by_contract(db, contract_number.strip())
    contracts = [
        row[0]
        for row in db.query(Tarif.contract_number).distinct().order_by(Tarif.contract_number)
        if row[0] and row[0].strip()
    ]
    # Заказчики для фильтра «Заказчик» (только с активными группами)
    zakazchik_options = catalog_group_service.zakazchiks_with_groups(db)
    all_groups = catalog_group_service.get_all_groups(db, include_inactive=False)
    group_names = {g.code: (g.name or "") for g in all_groups}

    errors: list = []
    pf = _optional_float(price_from, "цена «от»", errors)
    pt = _optional_float(price_to, "цена «до»", errors)
    nds_val = _optional_float(nds_rate, "ставка НДС", errors)
    if errors:
        msg = "Некорректное значение: " + ", ".join(errors)
        msg_type = "danger"

    contract_query = (contract_number or "").strip()
    zakazchik_query = (zakazchik_id or "").strip()
    zakazchik_val = None
    try:
        if zakazchik_query and zakazchik_query != NO_GROUP:
            zakazchik_val = int(zakazchik_query)
    except ValueError:
        zakazchik_val = None

    has_filters = bool(
        zakazchik_query
        or (category and category.strip())
        or (catalog_description and catalog_description.strip())
        or (description and description.strip())
        or (lm_code and lm_code.strip())
        or (catalog_line and catalog_line.strip())
        or (unit and unit.strip())
        or contract_query
        or pf is not None
        or pt is not None
        or nds_val is not None
    )

    selected_zakazchik = db.get(Zakazchik, zakazchik_val) if zakazchik_val else None

    if zakazchik_query == NO_GROUP:
        # Пункт «без группы»: позиции, код группы которых не привязан
        # ни к одному активному заказчику
        linked_codes = set()
        for z in zakazchik_options:
            linked_codes.update(catalog_group_service.zakazchik_group_codes(db, z.id))
        query = db.query(Tarif).filter(
            (Tarif.catalog_group.is_(None))
            | (Tarif.catalog_group == "")
            | (~Tarif.catalog_group.in_(linked_codes)) if linked_codes else True
        )
        # упрощение для пустого набора: показываем позиции без кода
        if linked_codes:
            query = db.query(Tarif).filter(
                (Tarif.catalog_group.is_(None))
                | (Tarif.catalog_group == "")
                | (Tarif.catalog_group.notin_(linked_codes))
            )
        else:
            query = db.query(Tarif)
        items = (
            query.order_by(
                Tarif.catalog_group,
                Tarif.contract_number,
                Tarif.category,
                Tarif.description,
                Tarif.catalog_line,
            )
            .limit(500)
            .all()
        )
    elif selected_zakazchik:
        # Расценки заказчика: по ВСЕМ его группам + остальные фильтры
        codes = catalog_group_service.zakazchik_group_codes(db, selected_zakazchik.id)
        query = db.query(Tarif).filter(Tarif.catalog_group.in_(codes))
        if category and category.strip():
            query = query.filter(Tarif.category == category.strip())
        if catalog_description and catalog_description.strip():
            pattern = f"%{catalog_description.strip()}%"
            query = query.filter(
                func.smeta_lower(Tarif.catalog_description).like(func.smeta_lower(pattern))
            )
        if description and description.strip():
            pattern = f"%{description.strip()}%"
            query = query.filter(
                func.smeta_lower(Tarif.description).like(func.smeta_lower(pattern))
            )
        if lm_code and lm_code.strip():
            pattern = f"%{lm_code.strip()}%"
            query = query.filter(
                func.smeta_lower(Tarif.lm_code).like(func.smeta_lower(pattern))
            )
        if catalog_line and catalog_line.strip():
            query = query.filter(Tarif.catalog_line.like(f"%{catalog_line.strip()}%"))
        if pf is not None:
            query = query.filter(Tarif.price >= pf)
        if pt is not None:
            query = query.filter(Tarif.price <= pt)
        if unit and unit.strip():
            query = query.filter(Tarif.unit == unit.strip())
        if nds_val is not None:
            query = query.filter(cast(Tarif.nds_rate, Float) == nds_val)
        if contract_query == NO_CONTRACT:
            query = query.filter(
                (Tarif.contract_number.is_(None)) | (Tarif.contract_number == "")
            )
        elif contract_query:
            query = query.filter(Tarif.contract_number == contract_query)
        items = (
            query.order_by(
                Tarif.catalog_group,
                Tarif.contract_number,
                Tarif.category,
                Tarif.description,
                Tarif.catalog_line,
            )
            .limit(500)
            .all()
        )
    elif has_filters:
        query = db.query(Tarif)
        if category and category.strip():
            query = query.filter(Tarif.category == category.strip())
        if catalog_description and catalog_description.strip():
            pattern = f"%{catalog_description.strip()}%"
            query = query.filter(
                func.smeta_lower(Tarif.catalog_description).like(func.smeta_lower(pattern))
            )
        if description and description.strip():
            pattern = f"%{description.strip()}%"
            query = query.filter(
                func.smeta_lower(Tarif.description).like(func.smeta_lower(pattern))
            )
        if lm_code and lm_code.strip():
            # Код позиции LM: регистронезависимый поиск по подстроке
            pattern = f"%{lm_code.strip()}%"
            query = query.filter(
                func.smeta_lower(Tarif.lm_code).like(func.smeta_lower(pattern))
            )
        if catalog_line and catalog_line.strip():
            # № каталога и строки: поиск по подстроке (обычно цифры)
            query = query.filter(Tarif.catalog_line.like(f"%{catalog_line.strip()}%"))
        if pf is not None:
            query = query.filter(Tarif.price >= pf)
        if pt is not None:
            query = query.filter(Tarif.price <= pt)
        if unit and unit.strip():
            query = query.filter(Tarif.unit == unit.strip())
        if nds_val is not None:
            # В каталоге ставка хранится как текст («7», «7.0»), сравниваем численно
            query = query.filter(cast(Tarif.nds_rate, Float) == nds_val)
        if contract_query == NO_CONTRACT:
            # Пункт «без договора»: позиции с пустым номером
            query = query.filter(
                (Tarif.contract_number.is_(None)) | (Tarif.contract_number == "")
            )
        elif contract_query:
            # Конкретный номер из выпадающего списка — точное совпадение
            query = query.filter(Tarif.contract_number == contract_query)
        items = (
            query.order_by(
                Tarif.contract_number,
                Tarif.category,
                Tarif.description,
                Tarif.catalog_line,
            )
            .limit(500)
            .all()
        )
    else:
        items = (
            db.query(Tarif)
            .order_by(
                Tarif.contract_number,
                Tarif.category,
                Tarif.description,
                Tarif.catalog_line,
            )
            .limit(50)
            .all()
        )

    return templates.TemplateResponse(
        request, "tarif.html",
        {
            "items": items,
            "categories": categories,
            "contracts": contracts,
            "no_contract_value": NO_CONTRACT,
            "no_group_value": NO_GROUP,
            "zakazchik_options": zakazchik_options,
            "group_names": group_names,
            "selected_zakazchik": selected_zakazchik,
            "stats": stats,
            "nds_rates": db.query(NdsRate).all(),
            "filters": {
                "category": category or "",
                "catalog_description": catalog_description or "",
                "description": description or "",
                "price_from": price_from or "",
                "price_to": price_to or "",
                "unit": unit or "",
                "nds_rate": nds_rate or "",
                "contract_number": contract_query,
                "lm_code": lm_code or "",
                "catalog_line": catalog_line or "",
                "zakazchik_id": zakazchik_query,
            },
            "has_filters": has_filters,
            "msg": msg,
            "msg_type": msg_type,
        },
    )


@router.get("/tarif/categories")
async def tarif_categories_api(
    contract_number: str = Query(""),
    db: Session = Depends(get_db),
):
    """AJAX: категории каталога под выбранный договор (для фильтра Тарифа)."""
    NO_CONTRACT = "__none__"
    contract_query = (contract_number or "").strip()
    if not contract_query or contract_query == NO_CONTRACT:
        cats = tarif_service.get_unique_categories(db)
    else:
        cats = tarif_service.get_unique_categories_by_contract(db, contract_query)
    return JSONResponse({"ok": True, "categories": cats})


@router.get("/tarif/customer-info")
async def tarif_customer_info_api(
    zakazchik_id: int = Query(...),
    db: Session = Depends(get_db),
):
    """AJAX: группы выбранного заказчика (для фильтра Тарифа)."""
    zakazchik = db.get(Zakazchik, zakazchik_id)
    if not zakazchik:
        return JSONResponse({"ok": False, "error": "Заказчик не найден"}, status_code=404)
    groups = catalog_group_service.get_all_groups(db, include_inactive=False)
    group_names = {g.code: (g.name or "") for g in groups}
    codes = catalog_group_service.zakazchik_group_codes(db, zakazchik_id)
    return JSONResponse({
        "ok": True,
        "zakazchik_id": zakazchik_id,
        "name": zakazchik.name,
        "full_code": zakazchik.full_code,
        "groups": [
            {"code": c, "name": group_names.get(c, "")} for c in codes
        ],
    })


def _clear_tarif_catalog(db: Session) -> int:
    """Очищает каталог тарифа, отвязывая позиции смет от удаляемых записей."""
    deleted = db.query(Tarif).count()
    db.query(SmetaItem).filter(SmetaItem.tarif_item_id.isnot(None)).update(
        {"tarif_item_id": None}, synchronize_session=False
    )
    db.query(Tarif).delete()
    db.commit()
    return deleted


def _tarif_flash_redirect(msg: str, msg_type: str = "success") -> RedirectResponse:
    return RedirectResponse(url=f"/tarif?msg={quote(msg)}&msg_type={msg_type}", status_code=303)


@router.post("/tarif/import")
async def tarif_import_submit(
    file: UploadFile = File(...),
    nds_rate_id: int = Form(None),
    create_dogovor: bool = Form(False),
    replace_tarif: bool = Form(False),
    db: Session = Depends(get_db),
):
    if not file.filename or not file.filename.lower().endswith(".xlsx"):
        return _tarif_flash_redirect("Ошибка: файл должен быть в формате .xlsx", "danger")
    try:
        records, dogovor_info = parse_tarif_file(file.file)
    except Exception as exc:
        return _tarif_flash_redirect(f"Ошибка чтения файла: {exc}", "danger")
    if not records:
        return _tarif_flash_redirect(
            "В файле не найдено ни одной позиции (проверьте заголовки таблицы)", "danger"
        )

    if replace_tarif:
        _clear_tarif_catalog(db)

    imported = import_tarif_records(db, records)
    _tarif_search_cache.clear()
    message = "Каталог заменён. " if replace_tarif else ""
    message += f"Импортировано позиций: {imported}"

    if create_dogovor:
        if not nds_rate_id:
            message += ". Договоры не созданы: не выбрана ставка НДС"
        elif not dogovor_info:
            message += ". Договоры не созданы: в файле нет № договора"
        else:
            created, existed = create_dogovory_from_import(db, dogovor_info, nds_rate_id)
            if created:
                shown = ", ".join(created[:5])
                if len(created) > 5:
                    shown += "..."
                message += f". Создано договоров: {len(created)} ({shown})"
            if existed:
                message += f". Пропущено существующих: {existed}"

    return _tarif_flash_redirect(message)


@router.post("/tarif/clear")
async def tarif_clear_submit(
    delete_dogovory: bool = Form(False),
    db: Session = Depends(get_db),
):
    deleted = _clear_tarif_catalog(db)
    _tarif_search_cache.clear()
    message = f"База расценок очищена: удалено позиций {deleted}"
    if delete_dogovory:
        removed, kept = 0, 0
        for dogovor in db.query(Dogovor).all():
            if db.query(Smeta).filter(Smeta.dogovor_id == dogovor.id).count() > 0:
                kept += 1
            else:
                db.delete(dogovor)
                removed += 1
        db.commit()
        message += f". Удалено договоров: {removed}"
        if kept:
            message += f", оставлено (есть сметы): {kept}"
    return _tarif_flash_redirect(message, "warning")


@router.get("/tarif/{tarif_id}")
async def tarif_detail_page(request: Request, tarif_id: int, db: Session = Depends(get_db)):
    tarif_item = db.query(Tarif).filter(Tarif.id == tarif_id).first()
    if not tarif_item:
        return templates.TemplateResponse(
            request, "error.html", {"message": "Позиция тарифа не найдена"}, status_code=404
        )
    return templates.TemplateResponse(request, "tarif_detail.html", {"item": tarif_item})


@router.get("/smeta")
async def smeta_list_page(
    request: Request,
    status: str = Query(None),
    show_archived: bool = Query(False),
    db: Session = Depends(get_db),
):
    """Список смет с фильтрацией по статусу и умной сортировкой"""
    query = db.query(Smeta).options(joinedload(Smeta.items))

    if not show_archived:
        query = query.filter(Smeta.status != "archived")
    if status:
        query = query.filter(Smeta.status == status)

    status_priority = case(
        (Smeta.status == "draft", 1),
        (Smeta.status == "on_approval", 2),
        (Smeta.status == "approved", 3),
        (Smeta.status == "paid", 4),
        (Smeta.status == "archived", 5),
        else_=6,
    )
    query = query.order_by(status_priority, Smeta.id.desc())
    smetas = query.all()

    return templates.TemplateResponse(
        request, "smeta_list.html",
        {
            "smetas": smetas,
            "current_status": status or "",
            "show_archived": show_archived,
            "status_counts": {
                "draft": db.query(Smeta).filter(Smeta.status == "draft").count(),
                "on_approval": db.query(Smeta).filter(Smeta.status == "on_approval").count(),
                "approved": db.query(Smeta).filter(Smeta.status == "approved").count(),
                "paid": db.query(Smeta).filter(Smeta.status == "paid").count(),
                "archived": db.query(Smeta).filter(Smeta.status == "archived").count(),
                "all": db.query(Smeta).count(),
            },
        },
    )


@router.get("/smeta/create")
async def smeta_create_form(request: Request, db: Session = Depends(get_db)):
    return templates.TemplateResponse(
        request, "smeta_create.html",
        {
            "zakazchiki": db.query(Zakazchik).all(),
            "dogovory": db.query(Dogovor).all(),
            "work_types": db.query(WorkType).all(),
            "today": date.today().isoformat(),
        },
    )


@router.post("/smeta/create")
async def smeta_create_submit(
    request: Request,
    zakazchik_id: int = Form(...),
    work_type_id: int = Form(...),
    dogovor_id: int = Form(...),
    object_name: str = Form(...),
    object_address: str = Form(""),
    work_name: str = Form(...),
    created_date: str = Form(...),
    note: str = Form("Срок поставки ХХ календарных дней.\nСмета действительна 14 календарных дней."),
    db: Session = Depends(get_db),
):
    try:
        created = date.fromisoformat(created_date)
    except ValueError:
        return templates.TemplateResponse(
            request, "error.html", {"message": "Некорректная дата составления"}, status_code=400
        )
    try:
        smeta = smeta_service.create_smeta(
            db=db,
            zakazchik_id=zakazchik_id,
            work_type_id=work_type_id,
            dogovor_id=dogovor_id,
            object_name=object_name,
            object_address=object_address,
            work_name=work_name,
            created_date=created,
            note=note,
        )
    except ValueError as e:
        return templates.TemplateResponse(request, "error.html", {"message": str(e)}, status_code=400)
    return RedirectResponse(url=f"/smeta/{smeta.id}", status_code=303)


@router.get("/smeta/{smeta_id}")
async def smeta_view_page(request: Request, smeta_id: int, db: Session = Depends(get_db)):
    smeta = db.get(Smeta, smeta_id)
    if not smeta:
        return templates.TemplateResponse(
            request, "error.html", {"message": "Смета не найдена"}, status_code=404
        )

    costs_list = get_costs_by_smeta(db, smeta_id) or []
    profitability = calculate_profitability(db, smeta_id)
    contractor_payout = calculate_contractor_payout(db, smeta_id, get_contractor_margin(db))

    contract_number = smeta.dogovor.number if smeta.dogovor else None

    return templates.TemplateResponse(
        request, "smeta_view.html",
        {
            "smeta": smeta,
            "categories": tarif_service.get_unique_categories_by_contract(db, contract_number),
            "units": db.query(Unit).order_by(Unit.name).all(),
            "approvals": smeta_approval_service.get_approvals(db, smeta_id),
            "costs": costs_list,
            "profitability": profitability,
            "contractor_payout": contractor_payout,
            "today": date.today().isoformat(),
            "tab_position": settings_service.get_setting(db, "default_tab_position", "top"),
            "profit_display_mode": settings_service.get_setting(db, "profit_display_mode", "embedded"),
            "material_coefficient": float(smeta.material_coefficient or 1.6),
            "zakazchiki": db.query(Zakazchik).order_by(Zakazchik.name).all(),
            "dogovory": db.query(Dogovor).all(),
            "work_types": db.query(WorkType).all(),
        },
    )


def _pane_context(db: Session, smeta: Smeta, pane: str) -> dict:
    """Общий контекст для рендера фрагментов слоёв."""
    ctx = {
        "smeta": smeta,
        "units": db.query(Unit).order_by(Unit.name).all(),
        "today": date.today().isoformat(),
        "tab_position": settings_service.get_setting(db, "default_tab_position", "top"),
        "profit_display_mode": settings_service.get_setting(db, "profit_display_mode", "embedded"),
        "material_coefficient": float(smeta.material_coefficient or 1.6),
    }

    if pane == "items":
        contract_number = smeta.dogovor.number if smeta.dogovor else None
        ctx["categories"] = tarif_service.get_unique_categories_by_contract(db, contract_number)
        return ctx

    if pane in ("costs", "profit"):
        ctx["costs"] = get_costs_by_smeta(db, smeta.id) or []
        ctx["profitability"] = calculate_profitability(db, smeta.id)
        ctx["contractor_payout"] = calculate_contractor_payout(db, smeta.id, get_contractor_margin(db))
        return ctx

    if pane == "approvals":
        ctx["approvals"] = smeta_approval_service.get_approvals(db, smeta.id)
        return ctx

    if pane == "header":
        ctx["zakazchiki"] = db.query(Zakazchik).order_by(Zakazchik.name).all()
        ctx["dogovory"] = db.query(Dogovor).all()
        ctx["work_types"] = db.query(WorkType).all()

    return ctx


PANE_TEMPLATES = {
    "header": "smeta_panes/header.html",
    "items": "smeta_panes/items.html",
    "costs": "smeta_panes/costs.html",
    "profit": "smeta_panes/profit.html",
    "approvals": "smeta_panes/approvals.html",
}


@router.get("/smeta/{smeta_id}/pane/{pane_name}")
async def smeta_pane_fragment(request: Request, smeta_id: int, pane_name: str, db: Session = Depends(get_db)):
    """Возвращает HTML-фрагмент одного слоя — используется JS для обновления без перезагрузки."""
    if pane_name not in PANE_TEMPLATES:
        return JSONResponse({"ok": False, "error": "Неизвестный слой"}, status_code=404)
    smeta = db.get(Smeta, smeta_id)
    if not smeta:
        return JSONResponse({"ok": False, "error": "Смета не найдена"}, status_code=404)
    return templates.TemplateResponse(
        request, PANE_TEMPLATES[pane_name], _pane_context(db, smeta, pane_name)
    )


@router.patch("/smeta/{smeta_id}/header")
async def smeta_patch_header(smeta_id: int, payload: dict = Body(default={}), db: Session = Depends(get_db)):
    """AJAX-обновление шапки сметы."""
    if not db.get(Smeta, smeta_id):
        return JSONResponse({"ok": False, "error": "Смета не найдена"}, status_code=404)
    try:
        smeta = smeta_service.update_header(db, smeta_id, payload or {})
    except ValueError as e:
        return JSONResponse({"ok": False, "error": str(e)}, status_code=400)
    return JSONResponse({
        "ok": True,
        "full_number": smeta.full_number,
        "status": smeta.status,
        "totals": smeta_service.get_smeta_totals_dict(db, smeta_id),
    })


@router.patch("/smeta/{smeta_id}/items/{item_id}")
async def smeta_patch_item(smeta_id: int, item_id: int, payload: dict = Body(default={}), db: Session = Depends(get_db)):
    """AJAX-обновление позиции сметы (описание, цена, кол-во, тип)."""
    item = db.get(SmetaItem, item_id)
    if not _owns_item(item, smeta_id):
        return JSONResponse({"ok": False, "error": "Позиция не найдена в этой смете"}, status_code=404)
    try:
        item = smeta_service.patch_item(db, item_id, payload or {})
    except ValueError as e:
        return JSONResponse({"ok": False, "error": str(e)}, status_code=400)
    return JSONResponse({
        "ok": True,
        "item": {
            "id": item.id,
            "description": item.description,
            "quantity": float(item.quantity or 0),
            "price": float(item.price or 0),
            "unit": item.unit,
            "item_type": item.item_type,
            "total_without_nds": float(item.total_without_nds or 0),
        },
        "totals": smeta_service.get_smeta_totals_dict(db, smeta_id),
    })


@router.post("/smeta/{smeta_id}/items/from-tarif")
async def smeta_add_item_ajax(smeta_id: int, payload: dict = Body(default={}), db: Session = Depends(get_db)):
    """AJAX-добавление позиции из тарифа: {tarif_item_id, quantity, item_type}."""
    if not db.get(Smeta, smeta_id):
        return JSONResponse({"ok": False, "error": "Смета не найдена"}, status_code=404)
    try:
        item = smeta_service.add_item_from_tarif(
            db=db,
            smeta_id=smeta_id,
            tarif_item_id=int(payload.get("tarif_item_id")),
            quantity=float(payload.get("quantity") or 1),
            item_type=payload.get("item_type", "work"),
        )
    except (ValueError, TypeError) as e:
        return JSONResponse({"ok": False, "error": str(e)}, status_code=400)
    return JSONResponse({
        "ok": True,
        "items_count": db.query(SmetaItem).filter(SmetaItem.smeta_id == smeta_id).count(),
        "totals": smeta_service.get_smeta_totals_dict(db, smeta_id),
    })


@router.patch("/smeta/{smeta_id}/costs/{cost_id}")
async def smeta_patch_cost(smeta_id: int, cost_id: int, payload: dict = Body(default={}), db: Session = Depends(get_db)):
    """AJAX-обновление строки расхода (в т.ч. индивидуального коэффициента)."""
    from app.services.smeta_service import _recalculate_smeta_totals

    existing = db.get(SmetaCost, cost_id)
    if not _owns_cost(existing, smeta_id):
        return JSONResponse({"ok": False, "error": "Расход не найден в этой смете"}, status_code=404)

    try:
        cost = patch_cost(db, cost_id, payload or {})
    except ValueError as e:
        return JSONResponse({"ok": False, "error": str(e)}, status_code=400)

    _recalculate_smeta_totals(db, smeta_id)

    if cost is None:
        # Удаление не приходит сюда, но на всякий случай — защита
        return JSONResponse({
            "ok": True,
            "deleted": True,
            "costs_count": len(get_costs_by_smeta(db, smeta_id)),
            "totals": smeta_service.get_smeta_totals_dict(db, smeta_id),
        })

    return JSONResponse({
        "ok": True,
        "cost": {
            "id": cost.id,
            "name": cost.name,
            "quantity": float(cost.quantity or 0),
            "base_price": float(cost.base_price or 0),
            "coefficient": float(cost.coefficient or 1.6),
            "amount": float(cost.amount or 0),
            "payment_type": cost.payment_type,
        },
        "totals": smeta_service.get_smeta_totals_dict(db, smeta_id),
    })


@router.post("/smeta/{smeta_id}/costs")
async def smeta_add_cost_ajax(smeta_id: int, payload: dict = Body(default={}), db: Session = Depends(get_db)):
    """AJAX-добавление расхода: {item_type, name, unit, quantity, base_price|amount, payment_type, ...}."""
    if not db.get(Smeta, smeta_id):
        return JSONResponse({"ok": False, "error": "Смета не найдена"}, status_code=404)
    try:
        bank_date = payload.get("bank_account_date")
        add_cost(
            db=db,
            smeta_id=smeta_id,
            item_type=payload.get("item_type", "material"),
            name=str(payload.get("name", "")).strip(),
            unit=str(payload.get("unit", "")),
            quantity=float(payload.get("quantity") or 0),
            amount=float(payload.get("amount") or 0),
            payment_type=payload.get("payment_type", "cash"),
            bank_account_number=str(payload.get("bank_account_number", "")),
            bank_account_date=date.fromisoformat(str(bank_date)[:10]) if bank_date else None,
            base_price=float(payload.get("base_price") or 0),
            coefficient=payload.get("coefficient"),
        )
    except (ValueError, TypeError) as e:
        return JSONResponse({"ok": False, "error": str(e)}, status_code=400)

    from app.services.smeta_service import _recalculate_smeta_totals

    _recalculate_smeta_totals(db, smeta_id)
    return JSONResponse({
        "ok": True,
        "costs_count": len(get_costs_by_smeta(db, smeta_id)),
        "totals": smeta_service.get_smeta_totals_dict(db, smeta_id),
    })


@router.post("/smeta/{smeta_id}/costs/{cost_id}/delete")
async def smeta_delete_cost_ajax(smeta_id: int, cost_id: int, db: Session = Depends(get_db)):
    """AJAX-удаление расхода."""
    if not _owns_cost(db.get(SmetaCost, cost_id), smeta_id):
        return JSONResponse({"ok": False, "error": "Расход не найден в этой смете"}, status_code=404)
    delete_cost(db, cost_id)

    from app.services.smeta_service import _recalculate_smeta_totals

    _recalculate_smeta_totals(db, smeta_id)
    return JSONResponse({
        "ok": True,
        "costs_count": len(get_costs_by_smeta(db, smeta_id)),
        "totals": smeta_service.get_smeta_totals_dict(db, smeta_id),
    })


@router.post("/smeta/{smeta_id}/costs/recalculate")
async def smeta_recalculate_costs(smeta_id: int, payload: dict = Body(default={}), db: Session = Depends(get_db)):
    """Пересчёт всех материалов сметы с новым коэффициентом («Применить ко всем материалам»)."""
    coefficient = payload.get("coefficient")
    apply_all = bool(payload.get("apply_all", True))

    try:
        smeta = smeta_service.set_material_coefficient(
            db, smeta_id, float(coefficient) if coefficient else 1.6, apply_all=apply_all
        )
    except (ValueError, TypeError) as e:
        return JSONResponse({"ok": False, "error": str(e)}, status_code=400)

    return JSONResponse({
        "ok": True,
        "material_coefficient": float(smeta.material_coefficient or 1.6),
        "totals": smeta_service.get_smeta_totals_dict(db, smeta_id),
    })


@router.get("/smeta/{smeta_id}/profit")
async def smeta_profit_json(smeta_id: int, db: Session = Depends(get_db)):
    """AJAX-пересчёт рентабельности (кнопка «Пересчитать» и автообновление)."""
    if not db.get(Smeta, smeta_id):
        return JSONResponse({"ok": False, "error": "Смета не найдена"}, status_code=404)
    profitability = calculate_profitability(db, smeta_id)
    contractor_payout = calculate_contractor_payout(db, smeta_id, get_contractor_margin(db))
    return JSONResponse({
        "ok": True,
        "profitability": profitability,
        "contractor_payout": contractor_payout,
    })


@router.get("/smeta/{smeta_id}/contractor-payout")
async def smeta_contractor_payout_json(
    smeta_id: int,
    margin: float = Query(30.0),
    db: Session = Depends(get_db),
):
    """AJAX-расчёт перевода подрядчику при заданной целевой рентабельности."""
    if not db.get(Smeta, smeta_id):
        return JSONResponse({"ok": False, "error": "Смета не найдена"}, status_code=404)
    margin = max(0.0, min(95.0, margin))
    payout = calculate_contractor_payout(db, smeta_id, margin)
    return JSONResponse({"ok": True, "contractor_payout": payout})


@router.post("/settings/ui")
async def settings_ui_save(payload: dict = Body(default={}), db: Session = Depends(get_db)):
    """Сохранение настройки интерфейса: default_tab_position / profit_display_mode."""
    key = str(payload.get("key", ""))
    value = str(payload.get("value", ""))

    if key == "default_tab_position" and value not in settings_service.ALLOWED_TAB_POSITIONS:
        return JSONResponse({"ok": False, "error": "Недопустимая позиция вкладок"}, status_code=400)
    if key == "profit_display_mode" and value not in settings_service.ALLOWED_PROFIT_MODES:
        return JSONResponse({"ok": False, "error": "Недопустимый режим рентабельности"}, status_code=400)

    if not settings_service.set_setting(db, key, value):
        return JSONResponse({"ok": False, "error": "Неизвестная настройка"}, status_code=400)

    return JSONResponse({"ok": True, "key": key, "value": value})


def _utils_redirect(tab: str, message: str, msg_type: str = "success") -> RedirectResponse:
    return RedirectResponse(
        url=f"/utils?tab={tab}&msg={quote(message)}&msg_type={msg_type}",
        status_code=303,
    )


@router.get("/utils")
async def utils_page(
    request: Request,
    tab: str = Query("backup"),
    msg: str = Query(None),
    msg_type: str = Query(None),
    db: Session = Depends(get_db),
):
    """Утилиты: резервное копирование, реквизиты фирмы, настройка порта."""
    if tab not in ("backup", "company", "port"):
        tab = "backup"
    active_port = request.url.port or 8000
    company = {
        "name": settings_service.get_setting(db, "company_name"),
        "branch": settings_service.get_setting(db, "company_branch"),
        "email": settings_service.get_setting(db, "company_email"),
    }
    return templates.TemplateResponse(
        request,
        "utils.html",
        {
            "status": backup_manager.status(),
            "port_info": runtime_manager.info(active_port=active_port),
            "company": company,
            "tab": tab,
            "msg": msg,
            "msg_type": msg_type or "info",
        },
    )


@router.get("/backup")
async def backup_page_legacy():
    return RedirectResponse(url="/utils?tab=backup", status_code=303)


@router.post("/backup/config")
async def backup_config_submit(
    archive_dir: str = Form(""),
    auto_restore: bool = Form(False),
    auto_backup: bool = Form(False),
):
    cfg = backup_manager.save_config(
        archive_dir=archive_dir,
        auto_restore=auto_restore,
        auto_backup=auto_backup,
    )
    if cfg["archive_dir"]:
        folder = Path(cfg["archive_dir"])
        if not folder.exists():
            return _utils_redirect(
                "backup",
                "Настройки сохранены, но папка сейчас недоступна (диск не подключён?).",
                "warning",
            )
        probe = folder / f".smeta_write_test_{os.getpid()}"
        try:
            probe.write_text("ok", encoding="utf-8")
            probe.unlink()
        except OSError:
            return _utils_redirect(
                "backup",
                "Настройки сохранены, но в папку нельзя записать: "
                "диск защищён от записи или нет прав доступа.",
                "danger",
            )
    return _utils_redirect("backup", "Настройки сохранены.")


@router.post("/backup/save")
async def backup_save_submit():
    try:
        info = backup_manager.backup_now("manual")
    except (ValueError, OSError) as exc:
        return _utils_redirect("backup", f"Архив не сохранён: {exc}", "danger")
    return _utils_redirect("backup", f"База сохранена на диск: {info['archive_db']}")


@router.post("/utils/company")
async def utils_company_submit(
    company_name: str = Form(...),
    company_branch: str = Form(""),
    company_email: str = Form(""),
    db: Session = Depends(get_db),
):
    name = company_name.strip()
    if not name:
        return _utils_redirect("company", "Название фирмы не может быть пустым.", "danger")
    settings_service.set_setting(db, "company_name", name)
    settings_service.set_setting(db, "company_branch", company_branch.strip())
    settings_service.set_setting(db, "company_email", company_email.strip())
    return _utils_redirect("company", "Реквизиты фирмы сохранены.")


@router.post("/backup/restore")
async def backup_restore_submit():
    try:
        info = backup_manager.restore_now()
    except (ValueError, OSError) as exc:
        return _utils_redirect("backup", f"База не загружена: {exc}", "danger")
    _tarif_search_cache.clear()
    return _utils_redirect(
        "backup",
        "База загружена с диска. Рекомендуется перезапустить программу. "
        f"Копия прежней базы: {info['safety_copy'] or '—'}",
    )


@router.post("/utils/port")
async def utils_port_submit(request: Request, port: str = Form(...)):
    active_port = request.url.port or 8000
    try:
        value = runtime_manager.save_port(port, running_port=active_port)
    except ValueError as exc:
        return _utils_redirect("port", str(exc), "danger")
    return _utils_redirect(
        "port",
        f"Порт {value} сохранён. Закройте программу и запустите снова — "
        f"она откроется по адресу http://127.0.0.1:{value}",
    )


@router.post("/smeta/{smeta_id}/delete")
async def smeta_delete(smeta_id: int, db: Session = Depends(get_db)):
    """Полное удаление сметы"""
    smeta_service.delete_smeta(db, smeta_id)
    return RedirectResponse(url="/smeta", status_code=303)


@router.post("/smeta/{smeta_id}/update-note")
async def smeta_update_note(smeta_id: int, note: str = Form(...), db: Session = Depends(get_db)):
    """Изменение примечания сметы"""
    smeta_service.update_note(db, smeta_id, note)
    return RedirectResponse(url=f"/smeta/{smeta_id}", status_code=303)


@router.post("/smeta/{smeta_id}/update-status")
async def smeta_update_status(smeta_id: int, status: str = Form(...), db: Session = Depends(get_db)):
    """Изменение статуса сметы; номер обнуляется только при возврате до согласования"""
    smeta = db.query(Smeta).filter(Smeta.id == smeta_id).first()
    if smeta and status in ("draft", "on_approval", "approved", "paid", "archived"):
        smeta.status = status
        if status in ("draft", "on_approval"):
            smeta.sequential_number = None
        db.commit()
    return RedirectResponse(url=f"/smeta/{smeta_id}", status_code=303)


@router.post("/smeta/{smeta_id}/approve")
async def smeta_approve(
    request: Request,
    smeta_id: int,
    sequential_number: str = Form(""),
    db: Session = Depends(get_db),
):
    if not db.get(Smeta, smeta_id):
        return templates.TemplateResponse(
            request, "error.html", {"message": "Смета не найдена"}, status_code=404
        )
    custom_number = None
    if sequential_number and sequential_number.strip():
        try:
            custom_number = int(sequential_number.strip())
        except ValueError:
            return templates.TemplateResponse(
                request, "error.html", {"message": "Номер сметы должен быть целым числом"}, status_code=400
            )
    try:
        smeta_service.assign_smeta_number(db, smeta_id, custom_number)
    except ValueError as e:
        return templates.TemplateResponse(request, "error.html", {"message": str(e)}, status_code=400)
    return RedirectResponse(url=f"/smeta/{smeta_id}", status_code=303)


@router.post("/smeta/{smeta_id}/add-from-tarif")
async def smeta_add_from_tarif(
    request: Request,
    smeta_id: int,
    tarif_item_id: int = Form(...),
    quantity: float = Form(...),
    item_type: str = Form("work"),
    db: Session = Depends(get_db),
):
    if not db.get(Smeta, smeta_id):
        return templates.TemplateResponse(
            request, "error.html", {"message": "Смета не найдена"}, status_code=404
        )
    try:
        smeta_service.add_item_from_tarif(db=db, smeta_id=smeta_id, tarif_item_id=tarif_item_id, quantity=quantity, item_type=item_type)
    except ValueError as e:
        return templates.TemplateResponse(request, "error.html", {"message": str(e)}, status_code=400)
    return RedirectResponse(url=f"/smeta/{smeta_id}", status_code=303)


@router.post("/smeta/{smeta_id}/add-manual")
async def smeta_add_manual(
    request: Request,
    smeta_id: int,
    description: str = Form(...),
    price: float = Form(...),
    unit: str = Form(...),
    quantity: float = Form(...),
    item_type: str = Form("work"),
    db: Session = Depends(get_db),
):
    if not db.get(Smeta, smeta_id):
        return templates.TemplateResponse(
            request, "error.html", {"message": "Смета не найдена"}, status_code=404
        )
    smeta_service.add_manual_item(db=db, smeta_id=smeta_id, description=description, price=price, unit=unit, quantity=quantity, item_type=item_type)
    return RedirectResponse(url=f"/smeta/{smeta_id}", status_code=303)


@router.post("/smeta/{smeta_id}/delete-item/{item_id}")
async def smeta_delete_item(request: Request, smeta_id: int, item_id: int, db: Session = Depends(get_db)):
    if not _owns_item(db.get(SmetaItem, item_id), smeta_id):
        return templates.TemplateResponse(
            request, "error.html", {"message": "Позиция не найдена в этой смете"}, status_code=404
        )
    try:
        smeta_service.delete_item(db, item_id)
    except ValueError as e:
        return templates.TemplateResponse(request, "error.html", {"message": str(e)}, status_code=400)
    return RedirectResponse(url=f"/smeta/{smeta_id}", status_code=303)


@router.get("/smeta/{smeta_id}/edit-item/{item_id}")
async def smeta_edit_item_form(request: Request, smeta_id: int, item_id: int, db: Session = Depends(get_db)):
    smeta = db.get(Smeta, smeta_id)
    item = db.get(SmetaItem, item_id)
    if not smeta or not _owns_item(item, smeta_id):
        return templates.TemplateResponse(
            request, "error.html", {"message": "Позиция не найдена в этой смете"}, status_code=404
        )
    units = db.query(Unit).order_by(Unit.name).all()
    return templates.TemplateResponse(request, "smeta_item_edit.html", {"smeta": smeta, "item": item, "units": units})


@router.post("/smeta/{smeta_id}/edit-item/{item_id}")
async def smeta_edit_item_submit(
    request: Request,
    smeta_id: int,
    item_id: int,
    description: str = Form(...),
    price: float = Form(...),
    unit: str = Form(...),
    quantity: float = Form(...),
    item_type: str = Form("work"),
    db: Session = Depends(get_db),
):
    if not _owns_item(db.get(SmetaItem, item_id), smeta_id):
        return templates.TemplateResponse(
            request, "error.html", {"message": "Позиция не найдена в этой смете"}, status_code=404
        )
    try:
        smeta_service.update_item(db=db, item_id=item_id, description=description, price=price, unit=unit, quantity=quantity, item_type=item_type)
    except ValueError as e:
        return templates.TemplateResponse(request, "error.html", {"message": str(e)}, status_code=400)
    return RedirectResponse(url=f"/smeta/{smeta_id}", status_code=303)


@router.get("/smeta/{smeta_id}/search-tarif")
async def smeta_search_tarif(
    request: Request,
    smeta_id: int,
    category: str = Query(None),
    catalog_description: str = Query(None),
    description: str = Query(None),
    price_from: str = Query(None),
    price_to: str = Query(None),
    price_exact: str = Query(None),
    db: Session = Depends(get_db),
):
    smeta = db.get(Smeta, smeta_id)
    if not smeta:
        return templates.TemplateResponse(
            request, "error.html", {"message": "Смета не найдена"}, status_code=404
        )

    errors: list = []
    pf = _optional_float(price_from, "цена «от»", errors)
    pt = _optional_float(price_to, "цена «до»", errors)
    pe = _optional_float(price_exact, "точная цена", errors)

    contract_number = smeta.dogovor.number if smeta.dogovor else None

    # Группы доступа заказчика сметы: фильтруем расценки по ним
    group_codes = []
    group_hint = ""
    if smeta.zakazchik:
        group_codes = catalog_group_service.zakazchik_group_codes(db, smeta.zakazchik.id)
        if not group_codes:
            group_hint = (
                f"Заказчику «{smeta.zakazchik.name}» не назначены группы доступа — "
                "показаны все позиции договора. Назначьте группы в карточке заказчика, "
                "чтобы видеть только его расценки."
            )

    # Кэш поиска: {cache_key: (timestamp, items)}
    cache_key = (smeta_id, contract_number, category, catalog_description, description, pf, pt, pe, tuple(group_codes))
    now = time.monotonic()
    cached = _tarif_search_cache.get(cache_key)
    if cached and (now - cached[0]) < _TARIF_CACHE_TTL:
        items = cached[1]
    else:
        items = tarif_service.search_tarif_by_contract(
            db=db,
            contract_number=contract_number,
            category=category,
            catalog_description=catalog_description,
            description=description,
            price_from=pf,
            price_to=pt,
            price_exact=pe,
            limit=100,
            group_codes=group_codes,
        )
        _tarif_search_cache[cache_key] = (now, items)
        if len(_tarif_search_cache) > 200:
            oldest_key = min(_tarif_search_cache, key=lambda k: _tarif_search_cache[k][0])
            _tarif_search_cache.pop(oldest_key, None)

    return templates.TemplateResponse(
        request, "partials/tarif_search_results.html",
        {
            "items": items,
            "smeta_id": smeta_id,
            "contract_number": contract_number,
            "group_hint": group_hint,
            "error": ("Некорректное значение: " + ", ".join(errors)) if errors else None,
        },
    )


@router.get("/smeta/{smeta_id}/export")
async def smeta_export(smeta_id: int, db: Session = Depends(get_db)):
    filepath = export_service.export_smeta_to_excel(db, smeta_id)
    return FileResponse(
        filepath,
        filename=os.path.basename(filepath),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )


@router.post("/smeta/{smeta_id}/add-approval")
async def smeta_add_approval(
    request: Request,
    smeta_id: int,
    approval_number: str = Form(...),
    sent_date: str = Form(None),
    received_date: str = Form(None),
    db: Session = Depends(get_db),
):
    smeta = db.get(Smeta, smeta_id)
    if not smeta:
        return templates.TemplateResponse(
            request, "error.html", {"message": "Смета не найдена"}, status_code=404
        )
    if db.query(SmetaApproval).filter(SmetaApproval.smeta_id == smeta_id).count() >= 5:
        return templates.TemplateResponse(
            request, "error.html",
            {"message": "К смете можно привязать не более 5 согласований"}, status_code=400,
        )
    try:
        sent = date.fromisoformat(sent_date) if sent_date else None
        received = date.fromisoformat(received_date) if received_date else None
    except ValueError:
        return templates.TemplateResponse(
            request, "error.html", {"message": "Некорректная дата согласования"}, status_code=400
        )
    smeta_approval_service.create_approval(db=db, smeta_id=smeta_id, approval_number=approval_number, sent_date=sent, received_date=received)
    return RedirectResponse(url=f"/smeta/{smeta_id}", status_code=303)


@router.post("/smeta/{smeta_id}/update-approval/{approval_id}")
async def smeta_update_approval(
    request: Request,
    smeta_id: int,
    approval_id: int,
    approval_number: str = Form(...),
    sent_date: str = Form(None),
    received_date: str = Form(None),
    db: Session = Depends(get_db),
):
    approval = db.get(SmetaApproval, approval_id)
    if approval is None or approval.smeta_id != smeta_id:
        return templates.TemplateResponse(
            request, "error.html", {"message": "Согласование не найдено в этой смете"}, status_code=404
        )
    try:
        sent = date.fromisoformat(sent_date) if sent_date else None
        received = date.fromisoformat(received_date) if received_date else None
    except ValueError:
        return templates.TemplateResponse(
            request, "error.html", {"message": "Некорректная дата согласования"}, status_code=400
        )
    smeta_approval_service.update_approval(db=db, approval_id=approval_id, approval_number=approval_number, sent_date=sent, received_date=received)
    return RedirectResponse(url=f"/smeta/{smeta_id}", status_code=303)


@router.post("/smeta/{smeta_id}/delete-approval/{approval_id}")
async def smeta_delete_approval(request: Request, smeta_id: int, approval_id: int, db: Session = Depends(get_db)):
    approval = db.get(SmetaApproval, approval_id)
    if approval is None or approval.smeta_id != smeta_id:
        return templates.TemplateResponse(
            request, "error.html", {"message": "Согласование не найдено в этой смете"}, status_code=404
        )
    smeta_approval_service.delete_approval(db, approval_id)
    return RedirectResponse(url=f"/smeta/{smeta_id}", status_code=303)


@router.post("/smeta/{smeta_id}/add-cost")
async def smeta_add_cost(
    request: Request,
    smeta_id: int,
    item_type: str = Form(...),
    name: str = Form(...),
    unit: str = Form(...),
    quantity: float = Form(0),
    amount: float = Form(0),
    payment_type: str = Form(...),
    base_price: float = Form(0),
    bank_account_number: str = Form(""),
    bank_account_date: str = Form(""),
    db: Session = Depends(get_db),
):
    if not db.get(Smeta, smeta_id):
        return templates.TemplateResponse(
            request, "error.html", {"message": "Смета не найдена"}, status_code=404
        )
    try:
        ba_date = date.fromisoformat(bank_account_date) if bank_account_date else None
    except ValueError:
        return templates.TemplateResponse(
            request, "error.html", {"message": "Некорректная дата платёжного поручения"}, status_code=400
        )
    add_cost(
        db=db, smeta_id=smeta_id, item_type=item_type, name=name, unit=unit,
        quantity=quantity, amount=amount, payment_type=payment_type,
        bank_account_number=bank_account_number, bank_account_date=ba_date,
        base_price=base_price,
        coefficient=None,  # берётся коэффициент материалов сметы
    )

    from app.services.smeta_service import _recalculate_smeta_totals

    _recalculate_smeta_totals(db, smeta_id)
    return RedirectResponse(url=f"/smeta/{smeta_id}", status_code=303)


@router.post("/smeta/{smeta_id}/update-cost/{cost_id}")
async def smeta_update_cost(
    request: Request,
    smeta_id: int,
    cost_id: int,
    item_type: str = Form(...),
    name: str = Form(...),
    unit: str = Form(...),
    quantity: float = Form(0),
    amount: float = Form(0),
    payment_type: str = Form(...),
    bank_account_number: str = Form(""),
    bank_account_date: str = Form(""),
    db: Session = Depends(get_db),
):
    if not _owns_cost(db.get(SmetaCost, cost_id), smeta_id):
        return templates.TemplateResponse(
            request, "error.html", {"message": "Расход не найден в этой смете"}, status_code=404
        )
    try:
        ba_date = date.fromisoformat(bank_account_date) if bank_account_date else None
    except ValueError:
        return templates.TemplateResponse(
            request, "error.html", {"message": "Некорректная дата платёжного поручения"}, status_code=400
        )
    update_cost(
        db=db, cost_id=cost_id, item_type=item_type, name=name, unit=unit,
        quantity=quantity, amount=amount, payment_type=payment_type,
        bank_account_number=bank_account_number, bank_account_date=ba_date,
    )

    from app.services.smeta_service import _recalculate_smeta_totals

    _recalculate_smeta_totals(db, smeta_id)
    return RedirectResponse(url=f"/smeta/{smeta_id}", status_code=303)


@router.post("/smeta/{smeta_id}/delete-cost/{cost_id}")
async def smeta_delete_cost(request: Request, smeta_id: int, cost_id: int, db: Session = Depends(get_db)):
    if not _owns_cost(db.get(SmetaCost, cost_id), smeta_id):
        return templates.TemplateResponse(
            request, "error.html", {"message": "Расход не найден в этой смете"}, status_code=404
        )
    delete_cost(db, cost_id)
    return RedirectResponse(url=f"/smeta/{smeta_id}", status_code=303)


@router.post("/smeta/{smeta_id}/update-costs-bulk")
async def smeta_update_costs_bulk(
    request: Request,
    smeta_id: int,
    cost_ids: List[str] = Form([]),
    delete_ids: List[str] = Form([]),
    db: Session = Depends(get_db),
):
    for del_id in delete_ids:
        try:
            del_cost_id = int(del_id)
        except (TypeError, ValueError):
            continue
        if _owns_cost(db.get(SmetaCost, del_cost_id), smeta_id):
            delete_cost(db, del_cost_id)

    form_data = await request.form()

    for cid_str in cost_ids:
        if cid_str in delete_ids:
            continue
        try:
            cid = int(cid_str)
        except (TypeError, ValueError):
            continue
        if not _owns_cost(db.get(SmetaCost, cid), smeta_id):
            continue

        quantity_raw = form_data.get(f"quantity_{cid}", "0")
        amount_raw = form_data.get(f"amount_{cid}", "0")
        bank_date_str = form_data.get(f"bank_account_date_{cid}", "")

        try:
            quantity_val = float(quantity_raw.replace(",", ".")) if quantity_raw else 0.0
            amount_val = float(amount_raw.replace(",", ".")) if amount_raw else 0.0
            bank_date_val = date.fromisoformat(bank_date_str) if bank_date_str else None
        except ValueError:
            continue

        update_cost(
            db=db,
            cost_id=cid,
            item_type=form_data.get(f"item_type_{cid}", "material"),
            name=form_data.get(f"name_{cid}", ""),
            unit=form_data.get(f"unit_{cid}", ""),
            quantity=quantity_val,
            amount=amount_val,
            payment_type=form_data.get(f"payment_type_{cid}", "cash"),
            bank_account_number=form_data.get(f"bank_account_number_{cid}", ""),
            bank_account_date=bank_date_val,
        )

    return RedirectResponse(url=f"/smeta/{smeta_id}", status_code=303)


@router.get("/app/exit")
async def app_exit_page(request: Request):
    """Страница подтверждения выхода."""
    from fastapi.responses import HTMLResponse

    content = (
        '<div class="card">'
        '<div class="card-body">'
        "<h4 class=\"card-title\">Завершить работу программы?</h4>"
        "<p class=\"text-muted\">Перед выходом база будет сохранена в папку архива"
        " (как при закрытии программы).</p>"
        '<form method="post" action="/app/exit">'
        '<button type="submit" class="btn btn-danger">Выйти с сохранением базы</button>'
        '<a href="/" class="btn btn-secondary ms-2">Отмена</a>'
        "</form>"
        "</div>"
        "</div>"
    )
    return HTMLResponse(_EXIT_PAGE_HTML.replace("{CONTENT}", content))


_EXIT_PAGE_HTML = """<!DOCTYPE html>
<html lang="ru">
<head>
    <meta charset="UTF-8">
    <title>Выход</title>
    <link href="/static/vendor/bootstrap/bootstrap.min.css" rel="stylesheet">
</head>
<body class="bg-light">
<div class="container py-5" style="max-width: 560px;">
    {CONTENT}
</div>
</body>
</html>"""


@router.post("/app/exit")
async def app_exit_submit():
    """Сохраняет базу в архив на диске и завершает программу.

    Backup выполняется синхронно до ответа, чтобы пользователь увидел
    результат сохранения. Остановка сервера — в фоне: после того как
    ответ уйдёт. os._exit пропускает atexit-обработчики (повторный
    backup уже не нужен — его сделал сам маршрут).
    """
    import threading
    import time

    import os

    from fastapi.responses import HTMLResponse

    backup_error = ""
    try:
        info = backup_manager.backup_now("exit")
    except (ValueError, OSError) as exc:
        backup_error = str(exc)
        info = None

    def shutdown():
        time.sleep(1.5)
        os._exit(0)

    threading.Thread(target=shutdown, daemon=True).start()

    if backup_error:
        content = (
            '<div class="alert alert-danger">'
            "<h4>База не сохранена</h4>"
            f"<p>{backup_error}</p>"
            "<p>Программа продолжает работу — закройте это окно и устраните причину"
            " (например, подключите диск).</p>"
            "</div>"
        )
        return HTMLResponse(_EXIT_PAGE_HTML.replace("{CONTENT}", content), status_code=500)

    content = (
        '<div class="alert alert-success">'
        "<h4>База сохранена, программа закрывается</h4>"
        f"<p>Архив: <code>{info['archive_db']}</code></p>"
        "<p>Окно программы закроется через несколько секунд. "
        "Можно закрыть его и вручную.</p>"
        "</div>"
    )
    return HTMLResponse(_EXIT_PAGE_HTML.replace("{CONTENT}", content))
