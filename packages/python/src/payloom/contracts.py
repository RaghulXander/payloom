"""Contracts, errors, and host-app hook protocols for the reusable payments SDK."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Dict, List, Optional, Protocol, Type

from sqlalchemy.orm import Session


class PaymentGatewayError(Exception):
    """Base error raised for provider, configuration, or validation failures."""

    def __init__(self, message: str, *, status_code: int = 502):
        super().__init__(message)
        self.status_code = status_code


class PaymentSignatureError(PaymentGatewayError):
    """Raised when a checkout or webhook signature fails verification."""

    def __init__(self, message: str = "Invalid payment signature."):
        super().__init__(message, status_code=400)


class PaymentConfigurationError(PaymentGatewayError):
    """Raised when provider credentials or configuration are missing."""

    def __init__(self, message: str):
        super().__init__(message, status_code=503)


class PaymentValidationError(PaymentGatewayError):
    """Raised when order, amount, currency, or refund checks fail."""

    def __init__(self, message: str, *, status_code: int = 400):
        super().__init__(message, status_code=status_code)


class PaymentNotFoundError(PaymentGatewayError):
    """Raised when an order is absent or outside the caller's scope."""

    def __init__(self, message: str = "Payment order not found."):
        super().__init__(message, status_code=404)


@dataclass(frozen=True)
class PayerInfo:
    user_id: str
    name: str
    email: str


@dataclass(frozen=True)
class OfferSpec:
    sku: str
    title: str
    term_months: int
    amount_paise: int
    currency: str
    environment: str
    checkout_description: str
    metadata: Dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class InvoicePayload:
    invoice_number: str
    issued_at: datetime
    order_id: str
    provider: str
    provider_order_id: Optional[str]
    provider_payment_id: Optional[str]
    customer_name: str
    customer_email: str
    item_title: str
    term_months: int
    amount_paise: int
    refunded_paise: int
    currency: str
    status: str
    environment: str
    seller_name: str
    support_email: str
    payment_method: Optional[str] = None
    notes: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "invoice_number": self.invoice_number,
            "issued_at": self.issued_at.isoformat(),
            "order_id": self.order_id,
            "provider": self.provider,
            "provider_order_id": self.provider_order_id,
            "provider_payment_id": self.provider_payment_id,
            "customer_name": self.customer_name,
            "customer_email": self.customer_email,
            "item_title": self.item_title,
            "term_months": self.term_months,
            "amount_paise": self.amount_paise,
            "refunded_paise": self.refunded_paise,
            "currency": self.currency,
            "status": self.status,
            "environment": self.environment,
            "seller_name": self.seller_name,
            "support_email": self.support_email,
            "payment_method": self.payment_method,
            "notes": self.notes,
        }


@dataclass(frozen=True)
class PaymentModels:
    """SQLAlchemy model bundle supplied by the host application."""

    order_model: Type[Any]
    transaction_model: Type[Any]
    refund_model: Type[Any]
    webhook_event_model: Type[Any]
    user_model: Type[Any]


class PaymentProviderAdapter(Protocol):
    provider_name: str

    def create_order(
        self,
        *,
        amount_paise: int,
        currency: str,
        receipt: str,
        notes: Dict[str, str],
    ) -> Dict[str, Any]: ...

    def fetch_payment(self, payment_id: str) -> Dict[str, Any]: ...

    def fetch_order_payments(self, provider_order_id: str) -> List[Dict[str, Any]]: ...

    def create_refund(
        self,
        *,
        payment_id: str,
        amount_paise: Optional[int] = None,
        notes: Optional[Dict[str, str]] = None,
        receipt: Optional[str] = None,
    ) -> Dict[str, Any]: ...

    def fetch_refund(self, refund_id: str) -> Dict[str, Any]: ...

    def verify_checkout_signature(
        self,
        *,
        provider_order_id: str,
        provider_payment_id: str,
        signature: str,
    ) -> bool: ...

    def verify_webhook_signature(
        self,
        *,
        raw_body: bytes,
        signature: str,
        webhook_secret: str,
    ) -> bool: ...


class CatalogResolver(Protocol):
    def get_public_catalog(self) -> Dict[str, Any]: ...

    def resolve_offer(
        self,
        *,
        sku: str,
        term_months: int,
        payer: PayerInfo,
    ) -> Optional[OfferSpec]: ...

    def format_sku_name(self, sku: str) -> str: ...


class FulfillmentHook(Protocol):
    def get_order_fulfillment_id(self, db: Session, *, order: Any) -> Optional[str]: ...

    def on_payment_captured(
        self,
        db: Session,
        *,
        order: Any,
        transaction: Any,
    ) -> Optional[str]: ...

    def on_payment_refunded(
        self,
        db: Session,
        *,
        order: Any,
        refund: Any,
        is_full_refund: bool,
        actor_id: Optional[str],
        reason: Optional[str],
    ) -> None: ...

    def get_post_capture_context(self, db: Session, *, user_id: str) -> Dict[str, Any]: ...


class ReceiptMailer(Protocol):
    def send_payment_receipt(self, invoice: InvoicePayload, *, html_body: str, text_body: str) -> bool: ...

    def send_refund_notice(
        self,
        invoice: InvoicePayload,
        *,
        refund_amount_paise: int,
        reason: Optional[str],
        html_body: str,
        text_body: str,
    ) -> bool: ...
