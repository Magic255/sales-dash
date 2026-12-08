"""Explicit platform-owner grants, separate from company membership roles."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import DateTime, ForeignKey, String, Uuid, func
from sqlalchemy.orm import Mapped, mapped_column

from ..extensions import db


class PlatformOwner(db.Model):
    """Global app oversight grant; never implies access to tenant business records."""

    __tablename__ = "platform_owners"

    user_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    granted_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    granted_by: Mapped[str] = mapped_column(
        String(120), nullable=False, default="operator", server_default="operator"
    )
