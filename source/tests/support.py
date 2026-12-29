"""
Инфраструктура тестов: временная БД, ASGI-клиент без httpx, общие сиды.

Запуск: py -3 -m unittest discover -s tests -v
"""

import asyncio
import json
import os
import tempfile
import unittest
from datetime import date
from pathlib import Path
from urllib.parse import urlencode

TMP_DIR = Path(tempfile.mkdtemp(prefix="smeta-tests-"))
os.environ["DATABASE_URL"] = f"sqlite:///{(TMP_DIR / 'test.db').as_posix()}"

from app.db import Base, SessionLocal, engine  # noqa: E402
import app.models  # noqa: E402,F401 — регистрация моделей
from app.main import app  # noqa: E402
from app.schema import ensure_schema  # noqa: E402
from app.models import (  # noqa: E402
    Zakazchik, WorkType, Dogovor, NdsRate, Tarif, Unit,
    Smeta, SmetaItem, SmetaCost, SmetaApproval,
)
from app.services import smeta_service  # noqa: E402

Base.metadata.create_all(bind=engine)
ensure_schema(engine)


class Response:
    def __init__(self, status, headers, body):
        self.status = status
        self.headers = headers
        self.body = body

    @property
    def text(self):
        return self.body.decode("utf-8")

    def json(self):
        return json.loads(self.body)


class ASGIClient:
    """Минимальный HTTP-клиент поверх ASGI-приложения (без httpx/сокетов)."""

    def __init__(self, asgi_app):
        self._app = asgi_app

    def request(self, method, path, form=None, json_data=None, query=None):
        body = b""
        headers = []
        if form is not None:
            # Поддержка многократных значений (списки) — чекбоксы и т.п.
            pairs = []
            for key, value in form.items():
                if isinstance(value, (list, tuple, set)):
                    for item in value:
                        pairs.append((key, str(item)))
                else:
                    pairs.append((key, str(value)))
            body = urlencode(pairs).encode()
            headers.append((b"content-type", b"application/x-www-form-urlencoded"))
        elif json_data is not None:
            body = json.dumps(json_data).encode()
            headers.append((b"content-type", b"application/json"))
        headers.append((b"content-length", str(len(body)).encode()))

        scope = {
            "type": "http",
            "asgi": {"version": "3.0", "spec_version": "2.3"},
            "http_version": "1.1",
            "method": method.upper(),
            "scheme": "http",
            "path": path,
            "raw_path": path.encode(),
            "query_string": urlencode(query or {}).encode(),
            "root_path": "",
            "headers": headers,
            "client": ("127.0.0.1", 50000),
            "server": ("127.0.0.1", 8000),
        }

        started = {}
        chunks = []

        async def receive():
            return {"type": "http.request", "body": body, "more_body": False}

        async def send(message):
            if message["type"] == "http.response.start":
                started["status"] = message["status"]
                started["headers"] = message.get("headers", [])
            elif message["type"] == "http.response.body":
                chunks.append(message.get("body", b""))

        asyncio.run(self._app(scope, receive, send))
        out_headers = {
            key.decode("latin-1").lower(): value.decode("latin-1")
            for key, value in started.get("headers", [])
        }
        return Response(started.get("status", 500), out_headers, b"".join(chunks))

    def get(self, path, query=None):
        return self.request("GET", path, query=query)

    def post(self, path, form=None, json_data=None):
        return self.request("POST", path, form=form, json_data=json_data)

    def patch(self, path, json_data=None):
        return self.request("PATCH", path, json_data=json_data)


def seed_base():
    with SessionLocal() as db:
        if db.query(Zakazchik).count():
            return
        nds7 = NdsRate(rate=7, description="7%")
        nds0 = NdsRate(rate=0, description="0%")
        db.add_all([nds7, nds0])
        db.flush()

        db.add_all([
            Zakazchik(code="013", store_code="СМ", name="ООО Заказчик", address="ул. Тестовая, 1"),
            WorkType(code="СМР", name="Строительно-монтажные работы"),
            WorkType(code="ИНЖ", name="Инженерные работы"),
            Dogovor(number="№ТОИР-1 от 01.01.2026", contractor_name="ООО Подрядчик", nds_rate_id=nds7.id),
            Dogovor(number="№2", contractor_name="ООО Второй", nds_rate_id=nds0.id),
            Unit(name="шт"),
            Tarif(catalog_line="T-0001", contract_number="№ТОИР-1 от 01.01.2026",
                  contractor_name="ООО Тариф", description="Позиция НДС 7", category="Кат",
                  price=100, unit="шт", nds_rate="7", currency="RUR"),
            Tarif(catalog_line="T-0002", contract_number="№2",
                  contractor_name="ООО Тариф", description="Позиция НДС 0", category="Кат",
                  price=50, unit="шт", nds_rate="0", currency="RUR"),
        ])
        db.commit()


def clear_smetas():
    with SessionLocal() as db:
        db.query(SmetaCost).delete()
        db.query(SmetaApproval).delete()
        db.query(SmetaItem).delete()
        db.query(Smeta).delete()
        db.commit()


def catalog_ids():
    with SessionLocal() as db:
        zakazchik = db.query(Zakazchik).first()
        work_types = {wt.code: wt.id for wt in db.query(WorkType).all()}
        dogovory = [d.id for d in db.query(Dogovor).order_by(Dogovor.id).all()]
        return zakazchik.id, work_types, dogovory


def create_smeta(dogovor_id=None, work_type_code="СМР", object_name="Объект"):
    zakazchik_id, work_types, dogovory = catalog_ids()
    with SessionLocal() as db:
        smeta = smeta_service.create_smeta(
            db=db,
            zakazchik_id=zakazchik_id,
            work_type_id=work_types[work_type_code],
            dogovor_id=dogovor_id or dogovory[0],
            object_name=object_name,
            object_address="Адрес объекта",
            work_name="Тестовые работы",
            created_date=date(2026, 1, 10),
            note="Примечание",
        )
        return smeta.id


class AppTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        seed_base()

    def setUp(self):
        self.client = ASGIClient(app)
        clear_smetas()

    def tearDown(self):
        clear_smetas()
