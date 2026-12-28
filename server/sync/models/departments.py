"""The departments a student belongs to, as the school names them."""

from __future__ import annotations
import uuid
from datetime import datetime
from sqlalchemy import CheckConstraint, DateTime, ForeignKey, String, func
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column
from server.db import Base, among
from server.sync.models.enums import DepartmentKind


class UserDepartment(Base):
    """One department of the student: the one they are in, one they double
    major in, or one they minor in. Keep in sync with
    `a6d2f8b4c1e7_user_departments.py`."""

    __tablename__ = "user_departments"

    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    kind: Mapped[str] = mapped_column(String(16), primary_key=True)
    # The Chinese name the course catalog lists the department under.
    name: Mapped[str] = mapped_column(String(64), primary_key=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    __table_args__ = (
        CheckConstraint(
            among("kind", [k.value for k in DepartmentKind]), name="chk_user_departments_kind"
        ),
    )
