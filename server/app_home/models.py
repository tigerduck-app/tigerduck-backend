"""What the apps' Home tab reads (docs/portal/MOCK-SPEC.md 2.12, section 4
item 8): the greeting rules and the default icon order, which the portal
writes, and the icons each app version ships, which register reports. Keep
in step with `e4b8c1d6a9f2_app_home.py`."""

from __future__ import annotations

from datetime import date, datetime, time

from sqlalchemy import (
    ARRAY,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Integer,
    SmallInteger,
    String,
    Text,
    Time,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from server.db import Base, among

FAMILIES = ("apple", "android")
TEXT_ZH_MAX = 24
TEXT_EN_MAX = 48
MAX_ICONS = 10


class HomeGreeting(Base):
    __tablename__ = "home_greetings"
    __table_args__ = (
        CheckConstraint(
            "weekdays <@ ARRAY[1, 2, 3, 4, 5, 6, 7]::smallint[]", name="chk_home_greetings_weekdays"
        ),
        CheckConstraint(
            "date_from IS NULL OR date_to IS NULL OR date_from <= date_to",
            name="chk_home_greetings_dates",
        ),
        CheckConstraint(among("family", FAMILIES), name="chk_home_greetings_family"),
        CheckConstraint(
            "min_version IS NULL OR family IS NOT NULL", name="chk_home_greetings_min_version"
        ),
        CheckConstraint("weight BETWEEN 1 AND 100", name="chk_home_greetings_weight"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    enabled: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))
    # Taipei times; an end before the start runs past midnight, equal is all day.
    start_time: Mapped[time] = mapped_column(Time)
    end_time: Mapped[time] = mapped_column(Time)
    # ISO weekdays, empty for every day.
    weekdays: Mapped[list[int]] = mapped_column(ARRAY(SmallInteger), server_default="{}")
    date_from: Mapped[date | None] = mapped_column(Date, nullable=True)
    date_to: Mapped[date | None] = mapped_column(Date, nullable=True)
    # Null for every app, Windows and Linux too.
    family: Mapped[str | None] = mapped_column(String(8), nullable=True)
    min_version: Mapped[str | None] = mapped_column(String(32), nullable=True)
    weight: Mapped[int] = mapped_column(SmallInteger)
    text_zh: Mapped[str] = mapped_column(String(TEXT_ZH_MAX))
    text_en: Mapped[str] = mapped_column(String(TEXT_EN_MAX))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_by: Mapped[str] = mapped_column(Text)


class HomeSettings(Base):
    """One row: the default icon order and the last write to any Home setting."""

    __tablename__ = "home_settings"
    __table_args__ = (
        CheckConstraint("id = 1", name="chk_home_settings_one_row"),
        CheckConstraint(
            f"cardinality(icon_order) <= {MAX_ICONS}", name="chk_home_settings_icon_order"
        ),
    )

    id: Mapped[int] = mapped_column(SmallInteger, primary_key=True, server_default="1")
    # Asset names, first choice first.
    icon_order: Mapped[list[str]] = mapped_column(ARRAY(Text), server_default="{}")
    snow: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    updated_by: Mapped[str | None] = mapped_column(Text, nullable=True)


class AppVersionIcons(Base):
    """The icons one app version reports it ships, from register."""

    __tablename__ = "app_version_icons"
    __table_args__ = (CheckConstraint(among("family", FAMILIES), name="chk_app_version_icons_family"),)

    family: Mapped[str] = mapped_column(String(8), primary_key=True)
    app_version: Mapped[str] = mapped_column(String(32), primary_key=True)
    icons: Mapped[list[str]] = mapped_column(ARRAY(Text))
    first_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
