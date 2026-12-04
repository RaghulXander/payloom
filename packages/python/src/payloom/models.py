"""Optional SQLAlchemy 2.0 model factory for Payloom host applications."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from sqlalchemy import DateTime, ForeignKey, Index, Integer, String, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.types import JSON

from payloom.contracts import PaymentModels


def create_payloom_models(
    base_cls: Any,
    *,
    user_model: Any,
    user_id_column: str = "users.id",
    id_type: Any = String(64),
) -> PaymentModels:
    """Create the four Payloom ledger tables bound to the host SQLAlchemy Base."""

    json_type = JSON().with_variant(JSONB(), "postgresql")

    class PayloomOrder(base_cls):
        __tablename__ = "payment_orders"
        __table_args__ = (Index("idx_payloom_orders_user_status", "user_id", "status"),)

        id: Mapped[str] = mapped_column(id_type, primary_key=True, default=lambda: str(uuid.uuid4()))
        user_id: Mapped[str] = mapped_column(
            id_type, ForeignKey(user_id_column, ondelete="CASCADE"), nullable=False, index=True
        )
        provider: Mapped[str] = mapped_column(String(32), nullable=False)
        environment: Mapped[str] = mapped_column(String(16), nullable=False)
        plan: Mapped[str] = mapped_column(String(64), nullable=False)
        term_months: Mapped[int] = mapped_column(Integer, nullable=False)
        amount_paise: Mapped[int] = mapped_column(Integer, nullable=False)
        refunded_paise: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
        currency: Mapped[str] = mapped_column(String(8), nullable=False)
        receipt: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
        provider_order_id: Mapped[Optional[str]] = mapped_column(String(128), nullable=True, unique=True)
        status: Mapped[str] = mapped_column(String(32), nullable=False, default="CREATED")
        invoice_number: Mapped[Optional[str]] = mapped_column(String(64), nullable=True, unique=True)
        invoice_sent_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
        failure_reason: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
        paid_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
        created_at: Mapped[datetime] = mapped_column(
            DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), nullable=False
        )
        updated_at: Mapped[datetime] = mapped_column(
            DateTime(timezone=True),
            default=lambda: datetime.now(timezone.utc),
            onupdate=lambda: datetime.now(timezone.utc),
            nullable=False,
        )

    class PayloomTransaction(base_cls):
        __tablename__ = "payment_transactions"
        __table_args__ = (
            UniqueConstraint("provider", "provider_payment_id", name="uq_payloom_tx_provider_payment"),
        )

        id: Mapped[str] = mapped_column(id_type, primary_key=True, default=lambda: str(uuid.uuid4()))
        order_id: Mapped[str] = mapped_column(
            id_type, ForeignKey("payment_orders.id", ondelete="CASCADE"), nullable=False, index=True
        )
        user_id: Mapped[str] = mapped_column(
            id_type, ForeignKey(user_id_column, ondelete="CASCADE"), nullable=False, index=True
        )
        provider: Mapped[str] = mapped_column(String(32), nullable=False)
        environment: Mapped[str] = mapped_column(String(16), nullable=False)
        provider_payment_id: Mapped[str] = mapped_column(String(128), nullable=False)
        provider_order_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
        amount_paise: Mapped[int] = mapped_column(Integer, nullable=False)
        currency: Mapped[str] = mapped_column(String(8), nullable=False)
        status: Mapped[str] = mapped_column(String(32), nullable=False)
        method: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
        verified_via: Mapped[str] = mapped_column(String(32), nullable=False)
        raw_payload: Mapped[Optional[Dict[str, Any]]] = mapped_column(json_type, nullable=True)
        created_at: Mapped[datetime] = mapped_column(
            DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), nullable=False
        )
        updated_at: Mapped[datetime] = mapped_column(
            DateTime(timezone=True),
            default=lambda: datetime.now(timezone.utc),
            onupdate=lambda: datetime.now(timezone.utc),
            nullable=False,
        )

    class PayloomRefund(base_cls):
        __tablename__ = "payment_refunds"
        __table_args__ = (
            UniqueConstraint("provider", "provider_refund_id", name="uq_payloom_refunds_provider_refund"),
        )

        id: Mapped[str] = mapped_column(id_type, primary_key=True, default=lambda: str(uuid.uuid4()))
        order_id: Mapped[str] = mapped_column(
            id_type, ForeignKey("payment_orders.id", ondelete="CASCADE"), nullable=False, index=True
        )
        transaction_id: Mapped[str] = mapped_column(
            id_type, ForeignKey("payment_transactions.id", ondelete="CASCADE"), nullable=False, index=True
        )
        user_id: Mapped[str] = mapped_column(
            id_type, ForeignKey(user_id_column, ondelete="CASCADE"), nullable=False, index=True
        )
        provider: Mapped[str] = mapped_column(String(32), nullable=False)
        environment: Mapped[str] = mapped_column(String(16), nullable=False)
        provider_refund_id: Mapped[str] = mapped_column(String(128), nullable=False)
        provider_payment_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
        amount_paise: Mapped[int] = mapped_column(Integer, nullable=False)
        currency: Mapped[str] = mapped_column(String(8), nullable=False)
        status: Mapped[str] = mapped_column(String(32), nullable=False)
        reason: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
        initiated_by: Mapped[Optional[str]] = mapped_column(
            id_type, ForeignKey(user_id_column, ondelete="SET NULL"), nullable=True
        )
        raw_payload: Mapped[Optional[Dict[str, Any]]] = mapped_column(json_type, nullable=True)
        processed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
        created_at: Mapped[datetime] = mapped_column(
            DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), nullable=False
        )
        updated_at: Mapped[datetime] = mapped_column(
            DateTime(timezone=True),
            default=lambda: datetime.now(timezone.utc),
            onupdate=lambda: datetime.now(timezone.utc),
            nullable=False,
        )

    class PayloomWebhookEvent(base_cls):
        __tablename__ = "payment_webhook_events"
        __table_args__ = (
            UniqueConstraint("provider", "event_id", name="uq_payloom_webhooks_provider_event"),
        )

        id: Mapped[str] = mapped_column(id_type, primary_key=True, default=lambda: str(uuid.uuid4()))
        provider: Mapped[str] = mapped_column(String(32), nullable=False)
        environment: Mapped[str] = mapped_column(String(16), nullable=False)
        event_id: Mapped[str] = mapped_column(String(128), nullable=False)
        event_type: Mapped[str] = mapped_column(String(64), nullable=False)
        provider_order_id: Mapped[Optional[str]] = mapped_column(String(128), nullable=True, index=True)
        provider_payment_id: Mapped[Optional[str]] = mapped_column(String(128), nullable=True, index=True)
        outcome: Mapped[str] = mapped_column(String(32), nullable=False)
        detail: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
        received_at: Mapped[datetime] = mapped_column(
            DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), nullable=False
        )

    return PaymentModels(
        order_model=PayloomOrder,
        transaction_model=PayloomTransaction,
        refund_model=PayloomRefund,
        webhook_event_model=PayloomWebhookEvent,
        user_model=user_model,
    )
