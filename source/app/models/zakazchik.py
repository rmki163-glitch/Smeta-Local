"""
Модель Заказчика
"""

from sqlalchemy import Column, Integer, String, DateTime
from sqlalchemy.orm import relationship

from datetime import datetime

from app.db import Base
from app.models.catalog_group import zakazchik_catalog_groups


class Zakazchik(Base):
    __tablename__ = "zakazchiki"

    id = Column(Integer, primary_key=True, index=True)
    code = Column(String(10), unique=True, nullable=False, comment="Код заказчика, например '013'")
    store_code = Column(String(10), nullable=True, comment="Код магазина (префикс сметы)")
    name = Column(String(255), nullable=False, comment="Наименование организации")
    address = Column(String(500), comment="Адрес")
    created_at = Column(DateTime, default=datetime.utcnow)

    responsible_persons = relationship("ResponsiblePerson", back_populates="zakazchik",
                                       cascade="all, delete-orphan")
    smetas = relationship("Smeta", back_populates="zakazchik")
    catalog_groups = relationship(
        "CatalogGroup", secondary=zakazchik_catalog_groups, back_populates="zakazchiks",
    )

    @property
    def full_code(self) -> str:
        """Полный код заказчика: code + store_code, например «013СМ»."""
        return f"{self.code or ''}{self.store_code or ''}"

    @property
    def group_codes(self) -> list:
        """Коды групп доступа заказчика."""
        return [g.code for g in self.catalog_groups if g.is_active]

    def __repr__(self):
        return f"<Zakazchik(code='{self.code}', name='{self.name}')>"
