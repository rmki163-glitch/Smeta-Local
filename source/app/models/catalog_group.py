"""
Модель Группы доступа каталога (код города/объекта из тарифа)
и таблица связи с заказчиками (многие-ко-многим).
"""

from sqlalchemy import Column, Integer, String, Boolean, Table, ForeignKey
from sqlalchemy.orm import relationship

from app.db import Base


zakazchik_catalog_groups = Table(
    "zakazchik_catalog_groups",
    Base.metadata,
    Column("zakazchik_id", Integer, ForeignKey("zakazchiki.id", ondelete="CASCADE"),
           primary_key=True),
    Column("catalog_group_id", Integer, ForeignKey("catalog_groups.id", ondelete="CASCADE"),
           primary_key=True),
)


class CatalogGroup(Base):
    __tablename__ = "catalog_groups"

    id = Column(Integer, primary_key=True, index=True)
    code = Column(String(100), unique=True, nullable=False,
                  comment="Код группы как в тарифе (catalog_group), напр. 8.ПФО")
    name = Column(String(255), comment="Человекочитаемое имя (город/объект)")
    is_active = Column(Boolean, default=True, server_default="1", comment="Активна")

    zakazchiks = relationship(
        "Zakazchik", secondary=zakazchik_catalog_groups, back_populates="catalog_groups",
    )

    def __repr__(self):
        return f"<CatalogGroup(code='{self.code}', name='{self.name}')>"
