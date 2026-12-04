"""Reusable payment orchestration service (orders, verification, invoices, refunds, webhooks)."""

from __future__ import annotations

import hashlib
import json
import uuid
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple

from sqlalchemy import func, or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from payloom.contracts import (
    CatalogResolver,
    FulfillmentHook,
    InvoicePayload,
    PayerInfo,
    PaymentConfigurationError,
    PaymentGatewayError,
    PaymentModels,
    PaymentNotFoundError,
    PaymentProviderAdapter,
    PaymentSignatureError,
    PaymentValidationError,
    ReceiptMailer,
)
from payloom.invoice import (
    NoopReceiptMailer,
    generate_invoice_number,
    render_invoice_html,
    render_invoice_text,
    render_refund_notice,
)
from payloom.razorpay import RazorpayAdapter

PROVIDER_RAZORPAY = "razorpay"

ORDER_CREATED = "CREATED"
ORDER_PENDING = "PENDING"
ORDER_CAPTURED = "CAPTURED"
ORDER_FAILED = "FAILED"
ORDER_PARTIALLY_REFUNDED = "PARTIALLY_REFUNDED"
ORDER_REFUNDED = "REFUNDED"

REFUNDABLE_STATUSES = {ORDER_CAPTURED, ORDER_PARTIALLY_REFUNDED}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _aware(dt: Optional[datetime]) -> Optional[datetime]:
    if dt is not None and dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


def _sanitize_snapshot(payload: Dict[str, Any]) -> Dict[str, Any]:
    allowed = (
        "id",
        "entity",
        "order_id",
        "payment_id",
        "amount",
        "currency",
        "status",
        "method",
        "captured",
        "error_code",
        "error_description",
        "created_at",
    )
    return {key: payload[key] for key in allowed if key in payload}


def _matches_order(order: Any, payment: Dict[str, Any]) -> Optional[str]:
    if str(payment.get("order_id") or "") != str(order.provider_order_id or ""):
        return "Payment order does not match this purchase."
    try:
        paid_amount = int(payment.get("amount"))
    except (TypeError, ValueError):
        return "Payment amount is missing or invalid."
    if paid_amount != order.amount_paise:
        return "Payment amount does not match the order total."
    if str(payment.get("currency") or "").upper() != order.currency.upper():
        return "Payment currency does not match the order currency."
    return None


class PaymentCoreService:
    """Framework-agnostic payment, invoice, and refund engine."""

    def __init__(
        self,
        *,
        models: PaymentModels,
        catalog: CatalogResolver,
        fulfillment: FulfillmentHook,
        adapter_factory: Callable[[], PaymentProviderAdapter],
        environment_getter: Callable[[], str],
        key_id_getter: Callable[[], str],
        webhook_secret_getter: Callable[[], str],
        checkout_configured_getter: Callable[[], bool],
        mailer: Optional[ReceiptMailer] = None,
        seller_name: str = "Payloom",
        support_email: str = "billing@example.com",
    ) -> None:
        self.models = models
        self.catalog = catalog
        self.fulfillment = fulfillment
        self.adapter_factory = adapter_factory
        self.environment_getter = environment_getter
        self.key_id_getter = key_id_getter
        self.webhook_secret_getter = webhook_secret_getter
        self.checkout_configured_getter = checkout_configured_getter
        self.mailer: ReceiptMailer = mailer or NoopReceiptMailer()
        self.seller_name = seller_name
        self.support_email = support_email

    def _adapter(self) -> PaymentProviderAdapter:
        if not self.checkout_configured_getter():
            raise PaymentConfigurationError("Razorpay checkout is not configured on this server.")
        return self.adapter_factory()

    def get_catalog(self) -> Dict[str, Any]:
        return self.catalog.get_public_catalog()

    def serialize_refund(self, refund: Any) -> Dict[str, Any]:
        return {
            "id": refund.id,
            "order_id": refund.order_id,
            "provider_refund_id": refund.provider_refund_id,
            "provider_payment_id": refund.provider_payment_id,
            "amount_paise": refund.amount_paise,
            "currency": refund.currency,
            "status": refund.status,
            "reason": refund.reason,
            "processed_at": refund.processed_at.isoformat() if refund.processed_at else None,
            "created_at": refund.created_at.isoformat() if refund.created_at else None,
        }

    def serialize_order(
        self,
        db: Session,
        order: Any,
        *,
        fulfillment_id: Optional[str] = None,
        include_customer: bool = False,
        include_refunds: bool = False,
    ) -> Dict[str, Any]:
        OrderModel = self.models.order_model
        RefundModel = self.models.refund_model
        UserModel = self.models.user_model
        _ = OrderModel
        resolved_fulfillment_id = (
            fulfillment_id
            if fulfillment_id is not None
            else self.fulfillment.get_order_fulfillment_id(db, order=order)
        )
        data: Dict[str, Any] = {
            "id": order.id,
            "provider": order.provider,
            "environment": order.environment,
            "plan": order.plan,
            "plan_name": self.catalog.format_sku_name(order.plan),
            "term_months": order.term_months,
            "amount_paise": order.amount_paise,
            "refunded_paise": int(getattr(order, "refunded_paise", 0) or 0),
            "currency": order.currency,
            "receipt": order.receipt,
            "provider_order_id": order.provider_order_id,
            "status": order.status,
            "invoice_number": order.invoice_number,
            "invoice_sent_at": order.invoice_sent_at.isoformat() if order.invoice_sent_at else None,
            "failure_reason": order.failure_reason,
            "paid_at": order.paid_at.isoformat() if order.paid_at else None,
            "created_at": order.created_at.isoformat() if order.created_at else None,
            "entitlement_id": resolved_fulfillment_id,
        }
        if include_customer:
            user = db.get(UserModel, order.user_id)
            data["customer"] = (
                {"id": user.id, "name": user.name or "", "email": user.email or ""}
                if user is not None
                else None
            )
        if include_refunds:
            refunds = (
                db.query(RefundModel)
                .filter(RefundModel.order_id == order.id)
                .order_by(RefundModel.created_at.desc())
                .all()
            )
            data["refunds"] = [self.serialize_refund(r) for r in refunds]
        return data

    def list_orders(self, db: Session, *, user_id: str, limit: int = 20) -> List[Dict[str, Any]]:
        OrderModel = self.models.order_model
        orders = (
            db.query(OrderModel)
            .filter(OrderModel.user_id == user_id)
            .order_by(OrderModel.created_at.desc())
            .limit(max(1, min(limit, 50)))
            .all()
        )
        return [self.serialize_order(db, order, include_refunds=True) for order in orders]

    def admin_list_orders(
        self,
        db: Session,
        *,
        status: Optional[str] = None,
        environment: Optional[str] = None,
        search: Optional[str] = None,
        page: int = 1,
        limit: int = 25,
    ) -> Dict[str, Any]:
        OrderModel = self.models.order_model
        UserModel = self.models.user_model
        query = db.query(OrderModel)
        if status and status.upper() != "ALL":
            query = query.filter(OrderModel.status == status.strip().upper())
        if environment and environment.lower() in ("test", "live"):
            query = query.filter(OrderModel.environment == environment.strip().lower())
        if search and search.strip():
            term = f"%{search.strip().lower()}%"
            matching_users = db.query(UserModel.id).filter(
                or_(
                    func.lower(UserModel.email).like(term),
                    func.lower(UserModel.name).like(term),
                )
            )
            query = query.filter(
                or_(
                    func.lower(OrderModel.id).like(term),
                    func.lower(func.coalesce(OrderModel.provider_order_id, "")).like(term),
                    func.lower(func.coalesce(OrderModel.invoice_number, "")).like(term),
                    func.lower(OrderModel.receipt).like(term),
                    OrderModel.user_id.in_(matching_users),
                )
            )

        total = query.count()
        capped_limit = max(1, min(limit, 100))
        safe_page = max(1, page)
        orders = (
            query.order_by(OrderModel.created_at.desc())
            .offset((safe_page - 1) * capped_limit)
            .limit(capped_limit)
            .all()
        )
        return {
            "orders": [
                self.serialize_order(db, order, include_customer=True, include_refunds=True)
                for order in orders
            ],
            "total": total,
            "page": safe_page,
            "limit": capped_limit,
        }

    def create_order(
        self,
        db: Session,
        *,
        payer: PayerInfo,
        sku: str,
        term_months: int,
    ) -> Dict[str, Any]:
        adapter = self._adapter()
        offer = self.catalog.resolve_offer(sku=sku, term_months=term_months, payer=payer)
        if offer is None:
            raise PaymentValidationError(
                "This plan and duration is not currently open for online checkout.",
                status_code=422,
            )

        OrderModel = self.models.order_model
        order = OrderModel(
            id=str(uuid.uuid4()),
            user_id=payer.user_id,
            provider=PROVIDER_RAZORPAY,
            environment=offer.environment,
            plan=offer.sku,
            term_months=offer.term_months,
            amount_paise=offer.amount_paise,
            currency=offer.currency,
            receipt=f"elp_{uuid.uuid4().hex[:20]}",
            status=ORDER_CREATED,
        )
        db.add(order)
        db.flush()

        try:
            remote = adapter.create_order(
                amount_paise=offer.amount_paise,
                currency=offer.currency,
                receipt=order.receipt,
                notes={
                    "local_order_id": order.id,
                    "user_id": payer.user_id,
                    "plan": offer.sku,
                    "term_months": str(offer.term_months),
                    "environment": offer.environment,
                },
            )
            remote_id = str(remote.get("id") or "").strip()
            remote_amount = int(remote.get("amount", -1))
            remote_currency = str(remote.get("currency") or "").upper()
            if not remote_id or remote_amount != offer.amount_paise or remote_currency != offer.currency:
                raise PaymentGatewayError(
                    "Razorpay returned an order that did not match the requested plan.",
                    status_code=502,
                )
        except Exception as exc:
            order.status = ORDER_FAILED
            order.failure_reason = str(exc)[:500]
            db.commit()
            if isinstance(exc, PaymentGatewayError):
                raise
            raise PaymentGatewayError("Could not start Razorpay checkout.", status_code=502) from exc

        order.provider_order_id = remote_id
        order.status = ORDER_PENDING
        db.commit()
        db.refresh(order)

        return {
            "order": self.serialize_order(db, order),
            "checkout": {
                "key_id": self.key_id_getter(),
                "provider_order_id": order.provider_order_id,
                "amount_paise": order.amount_paise,
                "currency": order.currency,
                "name": self.seller_name,
                "description": offer.checkout_description,
                "prefill": {
                    "name": payer.name,
                    "email": payer.email,
                },
            },
        }

    def dismiss_order(self, db: Session, *, user_id: str, local_order_id: str) -> Dict[str, Any]:
        OrderModel = self.models.order_model
        order = db.query(OrderModel).filter_by(id=local_order_id, user_id=user_id).first()
        if not order:
            raise PaymentNotFoundError()
        if order.status == ORDER_CREATED:
            order.status = ORDER_PENDING
            db.commit()
            db.refresh(order)
        fulfillment_id = self.fulfillment.get_order_fulfillment_id(db, order=order)
        return {
            "order": self.serialize_order(db, order, fulfillment_id=fulfillment_id),
            "entitlement_granted": fulfillment_id is not None,
        }

    def verify_checkout(
        self,
        db: Session,
        *,
        user_id: str,
        local_order_id: str,
        razorpay_order_id: str,
        razorpay_payment_id: str,
        razorpay_signature: str,
    ) -> Dict[str, Any]:
        adapter = self._adapter()
        active_env = self.environment_getter()
        OrderModel = self.models.order_model

        order = (
            db.query(OrderModel)
            .filter_by(id=local_order_id, user_id=user_id)
            .with_for_update()
            .first()
        )
        if not order:
            raise PaymentNotFoundError()
        if active_env and order.environment != active_env:
            raise PaymentValidationError("Payment order environment does not match server configuration.")
        if not order.provider_order_id or order.provider_order_id != razorpay_order_id.strip():
            raise PaymentValidationError("Razorpay order ID does not match this purchase.")

        if not adapter.verify_checkout_signature(
            provider_order_id=razorpay_order_id.strip(),
            provider_payment_id=razorpay_payment_id.strip(),
            signature=razorpay_signature,
        ):
            raise PaymentSignatureError("Payment signature verification failed.")

        payment = adapter.fetch_payment(razorpay_payment_id.strip())
        mismatch = _matches_order(order, payment)
        if mismatch:
            raise PaymentValidationError(mismatch)

        payment_status = str(payment.get("status") or "").lower()
        if payment_status == "captured":
            order, fulfillment_id, created = self._fulfill_captured_payment(
                db,
                order=order,
                payment=payment,
                verified_via="checkout_callback",
            )
            self._maybe_send_receipt_email(db, order=order)
            return {
                "order": self.serialize_order(db, order, fulfillment_id=fulfillment_id),
                "entitlement_granted": True,
                "entitlement_created": created,
                "access": self.fulfillment.get_post_capture_context(db, user_id=user_id).get("access"),
            }

        if payment_status == "failed":
            order = self._record_failed_payment(
                db,
                order=order,
                payment=payment,
                verified_via="checkout_callback",
            )
            raise PaymentValidationError(
                order.failure_reason or "Payment failed. No charge was captured.",
                status_code=402,
            )

        if order.status == ORDER_CREATED:
            order.status = ORDER_PENDING
            db.commit()
            db.refresh(order)
        return {
            "order": self.serialize_order(db, order),
            "entitlement_granted": False,
            "entitlement_created": False,
            "access": self.fulfillment.get_post_capture_context(db, user_id=user_id).get("access"),
        }

    def reconcile_order(
        self,
        db: Session,
        *,
        user_id: str,
        is_staff: bool,
        local_order_id: str,
    ) -> Dict[str, Any]:
        OrderModel = self.models.order_model
        query = db.query(OrderModel).filter(OrderModel.id == local_order_id)
        if not is_staff:
            query = query.filter(OrderModel.user_id == user_id)
        order = query.with_for_update().first()
        if not order:
            raise PaymentNotFoundError()

        existing_fid = self.fulfillment.get_order_fulfillment_id(db, order=order)
        if order.status in REFUNDABLE_STATUSES and existing_fid is not None:
            return {
                "order": self.serialize_order(db, order, fulfillment_id=existing_fid),
                "entitlement_granted": True,
                "entitlement_created": False,
                "access": self.fulfillment.get_post_capture_context(db, user_id=order.user_id).get("access"),
            }

        if not order.provider_order_id:
            return {
                "order": self.serialize_order(db, order),
                "entitlement_granted": False,
                "entitlement_created": False,
                "access": self.fulfillment.get_post_capture_context(db, user_id=order.user_id).get("access"),
            }

        adapter = self._adapter()
        active_env = self.environment_getter()
        if active_env and order.environment != active_env:
            raise PaymentValidationError("Payment order environment does not match server configuration.")

        payments = adapter.fetch_order_payments(order.provider_order_id)
        captured = next(
            (
                item
                for item in payments
                if str(item.get("status") or "").lower() == "captured"
                and _matches_order(order, item) is None
            ),
            None,
        )
        if captured is not None:
            order, fulfillment_id, created = self._fulfill_captured_payment(
                db,
                order=order,
                payment=captured,
                verified_via="reconcile",
            )
            self._maybe_send_receipt_email(db, order=order)
            return {
                "order": self.serialize_order(db, order, fulfillment_id=fulfillment_id),
                "entitlement_granted": True,
                "entitlement_created": created,
                "access": self.fulfillment.get_post_capture_context(db, user_id=order.user_id).get("access"),
            }

        failed = next(
            (
                item
                for item in payments
                if str(item.get("status") or "").lower() == "failed"
                and _matches_order(order, item) is None
            ),
            None,
        )
        if failed is not None and order.status not in REFUNDABLE_STATUSES and order.status != ORDER_REFUNDED:
            order = self._record_failed_payment(
                db,
                order=order,
                payment=failed,
                verified_via="reconcile",
            )

        return {
            "order": self.serialize_order(db, order),
            "entitlement_granted": False,
            "entitlement_created": False,
            "access": self.fulfillment.get_post_capture_context(db, user_id=order.user_id).get("access"),
        }

    def get_invoice(
        self,
        db: Session,
        *,
        user_id: str,
        is_staff: bool,
        local_order_id: str,
    ) -> Dict[str, Any]:
        OrderModel = self.models.order_model
        query = db.query(OrderModel).filter(OrderModel.id == local_order_id)
        if not is_staff:
            query = query.filter(OrderModel.user_id == user_id)
        order = query.first()
        if not order:
            raise PaymentNotFoundError()
        if order.status not in (ORDER_CAPTURED, ORDER_PARTIALLY_REFUNDED, ORDER_REFUNDED):
            raise PaymentValidationError("An invoice is issued only after payment capture.")
        if not order.invoice_number:
            order.invoice_number = generate_invoice_number(order.id, order.environment, _aware(order.paid_at))
            db.commit()
            db.refresh(order)
        invoice = self._build_invoice(db, order=order)
        return {
            "invoice": invoice.to_dict(),
            "html": render_invoice_html(invoice),
            "text": render_invoice_text(invoice),
        }

    def resend_invoice(self, db: Session, *, local_order_id: str) -> Dict[str, Any]:
        OrderModel = self.models.order_model
        order = db.query(OrderModel).filter_by(id=local_order_id).first()
        if not order:
            raise PaymentNotFoundError()
        if order.status not in (ORDER_CAPTURED, ORDER_PARTIALLY_REFUNDED, ORDER_REFUNDED):
            raise PaymentValidationError("Invoices can only be sent for captured orders.")
        sent = self._maybe_send_receipt_email(db, order=order, force=True)
        return {
            "order": self.serialize_order(db, order, include_customer=True, include_refunds=True),
            "sent": sent,
        }

    def initiate_refund(
        self,
        db: Session,
        *,
        local_order_id: str,
        actor_id: str,
        amount_paise: Optional[int] = None,
        reason: Optional[str] = None,
    ) -> Dict[str, Any]:
        adapter = self._adapter()
        active_env = self.environment_getter()
        OrderModel = self.models.order_model
        TxModel = self.models.transaction_model
        RefundModel = self.models.refund_model

        order = db.query(OrderModel).filter_by(id=local_order_id).with_for_update().first()
        if not order:
            raise PaymentNotFoundError()
        if active_env and order.environment != active_env:
            raise PaymentValidationError("Order environment does not match server Razorpay credentials.")
        if order.status not in REFUNDABLE_STATUSES:
            raise PaymentValidationError(f"Order in status {order.status} cannot be refunded.")

        remaining = order.amount_paise - int(order.refunded_paise or 0)
        if remaining <= 0:
            raise PaymentValidationError("Order has already been fully refunded.")

        refund_amount = remaining if amount_paise is None else int(amount_paise)
        if refund_amount <= 0 or refund_amount > remaining:
            raise PaymentValidationError(f"Refund amount must be between 1 and {remaining} paise.")

        tx = (
            db.query(TxModel)
            .filter_by(order_id=order.id, status="CAPTURED")
            .order_by(TxModel.created_at.desc())
            .first()
        )
        if not tx:
            raise PaymentValidationError("No captured payment transaction found for this order.")

        clean_reason = (reason or "").strip()[:500] or None
        notes = {"local_order_id": order.id, "actor_id": actor_id}
        if clean_reason:
            notes["reason"] = clean_reason[:200]

        remote = adapter.create_refund(
            payment_id=tx.provider_payment_id,
            amount_paise=refund_amount,
            notes=notes,
            receipt=f"ref_{order.id.replace('-', '')[:20]}",
        )
        provider_refund_id = str(remote.get("id") or "").strip()
        if not provider_refund_id:
            raise PaymentGatewayError("Razorpay did not return a refund ID.", status_code=502)

        remote_status = str(remote.get("status") or "processed").upper()
        if remote_status not in ("PENDING", "PROCESSED", "FAILED"):
            remote_status = "PENDING"
        now = _now()
        refund = RefundModel(
            order_id=order.id,
            transaction_id=tx.id,
            user_id=order.user_id,
            provider=PROVIDER_RAZORPAY,
            environment=order.environment,
            provider_refund_id=provider_refund_id,
            provider_payment_id=tx.provider_payment_id,
            amount_paise=int(remote.get("amount") or refund_amount),
            currency=str(remote.get("currency") or order.currency).upper(),
            status=remote_status,
            reason=clean_reason,
            initiated_by=actor_id,
            raw_payload=_sanitize_snapshot(remote),
            processed_at=now if remote_status == "PROCESSED" else None,
        )
        db.add(refund)
        db.flush()

        if remote_status != "FAILED":
            self._apply_refund_accounting(
                db,
                order=order,
                refund=refund,
                actor_id=actor_id,
                reason=clean_reason,
            )
        db.commit()
        db.refresh(order)
        db.refresh(refund)

        if remote_status != "FAILED":
            self._send_refund_notice(db, order=order, refund_amount_paise=refund.amount_paise, reason=clean_reason)

        return {
            "order": self.serialize_order(db, order, include_customer=True, include_refunds=True),
            "refund": self.serialize_refund(refund),
        }

    def handle_webhook(
        self,
        db: Session,
        *,
        raw_body: bytes,
        signature: str,
        event_id_header: Optional[str] = None,
    ) -> Dict[str, Any]:
        webhook_secret = self.webhook_secret_getter()
        if not webhook_secret:
            raise PaymentConfigurationError("Razorpay webhook secret is not configured.")

        if not RazorpayAdapter.verify_webhook_signature(
            raw_body=raw_body,
            signature=signature,
            webhook_secret=webhook_secret,
        ):
            raise PaymentSignatureError("Invalid Razorpay webhook signature.")

        try:
            payload = json.loads(raw_body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise PaymentValidationError("Malformed webhook JSON payload.") from exc
        if not isinstance(payload, dict):
            raise PaymentValidationError("Webhook payload must be a JSON object.")

        event_type = str(payload.get("event") or "").strip()
        if not event_type:
            raise PaymentValidationError("Webhook payload is missing the event name.")

        event_id = (event_id_header or "").strip() or f"sha256:{hashlib.sha256(raw_body).hexdigest()}"
        active_env = self.environment_getter()
        webhook_env = active_env or "unknown"

        EventModel = self.models.webhook_event_model
        existing_event = (
            db.query(EventModel)
            .filter_by(provider=PROVIDER_RAZORPAY, event_id=event_id)
            .first()
        )
        if existing_event is not None:
            return {
                "status": "duplicate",
                "event_id": event_id,
                "event_type": event_type,
                "entitlement_granted": False,
            }

        if event_type in ("refund.processed", "refund.failed", "refund.created"):
            return self._handle_refund_webhook(
                db,
                payload=payload,
                event_id=event_id,
                event_type=event_type,
                active_env=active_env,
                webhook_env=webhook_env,
            )

        payment_entity = (
            payload.get("payload", {}).get("payment", {}).get("entity")
            if isinstance(payload.get("payload"), dict)
            else None
        )
        if not isinstance(payment_entity, dict):
            payment_entity = {}
        provider_order_id = str(payment_entity.get("order_id") or "").strip() or None
        provider_payment_id = str(payment_entity.get("id") or "").strip() or None

        if event_type not in ("payment.captured", "payment.failed"):
            return self._record_webhook_outcome(
                db,
                environment=webhook_env,
                event_id=event_id,
                event_type=event_type,
                provider_order_id=provider_order_id,
                provider_payment_id=provider_payment_id,
                outcome="IGNORED",
                detail="Unhandled Razorpay event type.",
            )

        if not provider_order_id or not provider_payment_id:
            self._record_webhook_outcome(
                db,
                environment=webhook_env,
                event_id=event_id,
                event_type=event_type,
                provider_order_id=provider_order_id,
                provider_payment_id=provider_payment_id,
                outcome="REJECTED",
                detail="Webhook payment entity is missing order_id or id.",
            )
            raise PaymentValidationError("Webhook payment entity is missing order_id or payment id.")

        OrderModel = self.models.order_model
        order = (
            db.query(OrderModel)
            .filter(OrderModel.provider_order_id == provider_order_id)
            .with_for_update()
            .first()
        )
        if order is None:
            self._record_webhook_outcome(
                db,
                environment=webhook_env,
                event_id=event_id,
                event_type=event_type,
                provider_order_id=provider_order_id,
                provider_payment_id=provider_payment_id,
                outcome="REJECTED",
                detail="Order was not found.",
            )
            raise PaymentValidationError("Order not found for webhook payment.")

        if active_env and order.environment != active_env:
            self._record_webhook_outcome(
                db,
                environment=webhook_env,
                event_id=event_id,
                event_type=event_type,
                provider_order_id=provider_order_id,
                provider_payment_id=provider_payment_id,
                outcome="REJECTED",
                detail="Order environment mismatch.",
            )
            raise PaymentValidationError("Order environment does not match webhook configuration.")

        mismatch = _matches_order(order, payment_entity)
        if mismatch:
            self._record_webhook_outcome(
                db,
                environment=order.environment,
                event_id=event_id,
                event_type=event_type,
                provider_order_id=provider_order_id,
                provider_payment_id=provider_payment_id,
                outcome="REJECTED",
                detail=mismatch,
            )
            raise PaymentValidationError(mismatch)

        if event_type == "payment.captured":
            if str(payment_entity.get("status") or "").lower() != "captured":
                self._record_webhook_outcome(
                    db,
                    environment=order.environment,
                    event_id=event_id,
                    event_type=event_type,
                    provider_order_id=provider_order_id,
                    provider_payment_id=provider_payment_id,
                    outcome="REJECTED",
                    detail="payment.captured event did not carry status=captured.",
                )
                raise PaymentValidationError("Captured payment status is required.")

            event_row = EventModel(
                provider=PROVIDER_RAZORPAY,
                environment=order.environment,
                event_id=event_id,
                event_type=event_type,
                provider_order_id=provider_order_id,
                provider_payment_id=provider_payment_id,
                outcome="PROCESSED",
            )
            db.add(event_row)
            try:
                order, fulfillment_id, created = self._fulfill_captured_payment(
                    db,
                    order=order,
                    payment=payment_entity,
                    verified_via="webhook",
                )
            except IntegrityError:
                db.rollback()
                return {
                    "status": "duplicate",
                    "event_id": event_id,
                    "event_type": event_type,
                    "entitlement_granted": False,
                }
            self._maybe_send_receipt_email(db, order=order)
            return {
                "status": "processed",
                "event_id": event_id,
                "event_type": event_type,
                "order_id": order.id,
                "entitlement_id": fulfillment_id,
                "entitlement_granted": True,
                "entitlement_created": created,
            }

        event_row = EventModel(
            provider=PROVIDER_RAZORPAY,
            environment=order.environment,
            event_id=event_id,
            event_type=event_type,
            provider_order_id=provider_order_id,
            provider_payment_id=provider_payment_id,
            outcome="PROCESSED",
        )
        db.add(event_row)
        try:
            order = self._record_failed_payment(
                db,
                order=order,
                payment=payment_entity,
                verified_via="webhook",
            )
        except IntegrityError:
            db.rollback()
            return {
                "status": "duplicate",
                "event_id": event_id,
                "event_type": event_type,
                "entitlement_granted": False,
            }
        return {
            "status": "processed",
            "event_id": event_id,
            "event_type": event_type,
            "order_id": order.id,
            "entitlement_granted": False,
        }

    def _handle_refund_webhook(
        self,
        db: Session,
        *,
        payload: Dict[str, Any],
        event_id: str,
        event_type: str,
        active_env: str,
        webhook_env: str,
    ) -> Dict[str, Any]:
        refund_entity = (
            payload.get("payload", {}).get("refund", {}).get("entity")
            if isinstance(payload.get("payload"), dict)
            else None
        )
        if not isinstance(refund_entity, dict):
            refund_entity = {}
        provider_refund_id = str(refund_entity.get("id") or "").strip()
        provider_payment_id = str(refund_entity.get("payment_id") or "").strip()
        if not provider_refund_id or not provider_payment_id:
            self._record_webhook_outcome(
                db,
                environment=webhook_env,
                event_id=event_id,
                event_type=event_type,
                provider_order_id=None,
                provider_payment_id=provider_payment_id or None,
                outcome="REJECTED",
                detail="Refund webhook entity missing id or payment_id.",
            )
            raise PaymentValidationError("Refund webhook entity missing id or payment_id.")

        TxModel = self.models.transaction_model
        OrderModel = self.models.order_model
        RefundModel = self.models.refund_model
        EventModel = self.models.webhook_event_model

        tx = db.query(TxModel).filter_by(provider=PROVIDER_RAZORPAY, provider_payment_id=provider_payment_id).first()
        if not tx:
            return self._record_webhook_outcome(
                db,
                environment=webhook_env,
                event_id=event_id,
                event_type=event_type,
                provider_order_id=None,
                provider_payment_id=provider_payment_id,
                outcome="IGNORED",
                detail="No local transaction found for refund webhook.",
            )

        order = db.query(OrderModel).filter_by(id=tx.order_id).with_for_update().first()
        if not order or (active_env and order.environment != active_env):
            raise PaymentValidationError("Refund order environment mismatch.")

        refund = db.query(RefundModel).filter_by(provider=PROVIDER_RAZORPAY, provider_refund_id=provider_refund_id).first()
        status_map = {"refund.processed": "PROCESSED", "refund.failed": "FAILED", "refund.created": "PENDING"}
        target_status = status_map[event_type]
        amount_paise = int(refund_entity.get("amount") or order.amount_paise)
        now = _now()

        if refund is None:
            refund = RefundModel(
                order_id=order.id,
                transaction_id=tx.id,
                user_id=order.user_id,
                provider=PROVIDER_RAZORPAY,
                environment=order.environment,
                provider_refund_id=provider_refund_id,
                provider_payment_id=provider_payment_id,
                amount_paise=amount_paise,
                currency=str(refund_entity.get("currency") or order.currency).upper(),
                status=target_status,
                reason=None,
                raw_payload=_sanitize_snapshot(refund_entity),
                processed_at=now if target_status == "PROCESSED" else None,
            )
            db.add(refund)
            db.flush()
            if target_status in ("PENDING", "PROCESSED"):
                self._apply_refund_accounting(db, order=order, refund=refund, actor_id=None, reason="Webhook refund")
        else:
            if target_status == "PROCESSED":
                refund.status = "PROCESSED"
                refund.processed_at = refund.processed_at or now
            elif target_status == "FAILED" and refund.status != "PROCESSED":
                refund.status = "FAILED"
                order.refunded_paise = max(0, int(order.refunded_paise or 0) - int(refund.amount_paise))
                if order.refunded_paise == 0 and order.status in (ORDER_PARTIALLY_REFUNDED, ORDER_REFUNDED):
                    order.status = ORDER_CAPTURED
            refund.raw_payload = _sanitize_snapshot(refund_entity)

        db.add(
            EventModel(
                provider=PROVIDER_RAZORPAY,
                environment=order.environment,
                event_id=event_id,
                event_type=event_type,
                provider_order_id=order.provider_order_id,
                provider_payment_id=provider_payment_id,
                outcome="PROCESSED",
            )
        )
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            return {"status": "duplicate", "event_id": event_id, "event_type": event_type, "entitlement_granted": False}

        return {
            "status": "processed",
            "event_id": event_id,
            "event_type": event_type,
            "order_id": order.id,
            "refund_id": refund.id,
            "entitlement_granted": False,
        }

    def _apply_refund_accounting(
        self,
        db: Session,
        *,
        order: Any,
        refund: Any,
        actor_id: Optional[str],
        reason: Optional[str],
    ) -> None:
        RefundModel = self.models.refund_model
        total_refunded = sum(
            int(r.amount_paise)
            for r in db.query(RefundModel).filter_by(order_id=order.id).all()
            if r.status != "FAILED"
        )
        order.refunded_paise = min(order.amount_paise, total_refunded)
        is_full = order.refunded_paise >= order.amount_paise
        order.status = ORDER_REFUNDED if is_full else ORDER_PARTIALLY_REFUNDED
        self.fulfillment.on_payment_refunded(
            db,
            order=order,
            refund=refund,
            is_full_refund=is_full,
            actor_id=actor_id,
            reason=reason,
        )

    def _record_webhook_outcome(
        self,
        db: Session,
        *,
        environment: str,
        event_id: str,
        event_type: str,
        provider_order_id: Optional[str],
        provider_payment_id: Optional[str],
        outcome: str,
        detail: Optional[str] = None,
    ) -> Dict[str, Any]:
        EventModel = self.models.webhook_event_model
        db.add(
            EventModel(
                provider=PROVIDER_RAZORPAY,
                environment=environment,
                event_id=event_id,
                event_type=event_type,
                provider_order_id=provider_order_id,
                provider_payment_id=provider_payment_id,
                outcome=outcome,
                detail=detail[:500] if detail else None,
            )
        )
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            return {
                "status": "duplicate",
                "event_id": event_id,
                "event_type": event_type,
                "entitlement_granted": False,
            }
        return {
            "status": outcome.lower(),
            "event_id": event_id,
            "event_type": event_type,
            "entitlement_granted": False,
        }

    def _fulfill_captured_payment(
        self,
        db: Session,
        *,
        order: Any,
        payment: Dict[str, Any],
        verified_via: str,
    ) -> Tuple[Any, Optional[str], bool]:
        existing_fid = self.fulfillment.get_order_fulfillment_id(db, order=order)
        if existing_fid is not None:
            if order.status not in REFUNDABLE_STATUSES and order.status != ORDER_REFUNDED:
                order.status = ORDER_CAPTURED
                order.paid_at = order.paid_at or _now()
                order.failure_reason = None
            if not order.invoice_number:
                order.invoice_number = generate_invoice_number(order.id, order.environment, _aware(order.paid_at))
            db.commit()
            return order, existing_fid, False

        provider_payment_id = str(payment.get("id") or "").strip()
        if not provider_payment_id:
            raise PaymentValidationError("Payment ID is missing.")

        now = _now()
        TxModel = self.models.transaction_model
        tx = (
            db.query(TxModel)
            .filter_by(provider=PROVIDER_RAZORPAY, provider_payment_id=provider_payment_id)
            .first()
        )
        if tx is None:
            tx = TxModel(
                order_id=order.id,
                user_id=order.user_id,
                provider=PROVIDER_RAZORPAY,
                environment=order.environment,
                provider_payment_id=provider_payment_id,
                provider_order_id=order.provider_order_id or str(payment.get("order_id") or ""),
                amount_paise=order.amount_paise,
                currency=order.currency,
                status="CAPTURED",
                method=str(payment.get("method") or "") or None,
                verified_via=verified_via,
                raw_payload=_sanitize_snapshot(payment),
            )
            db.add(tx)
            db.flush()
        else:
            tx.status = "CAPTURED"
            tx.method = str(payment.get("method") or tx.method or "") or None
            tx.raw_payload = _sanitize_snapshot(payment)

        order.status = ORDER_CAPTURED
        order.paid_at = order.paid_at or now
        order.failure_reason = None
        if not order.invoice_number:
            order.invoice_number = generate_invoice_number(order.id, order.environment, order.paid_at)

        fulfillment_id = self.fulfillment.on_payment_captured(db, order=order, transaction=tx)

        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            OrderModel = self.models.order_model
            refreshed_order = db.get(OrderModel, order.id) or order
            existing = self.fulfillment.get_order_fulfillment_id(db, order=refreshed_order)
            if existing is not None:
                return refreshed_order, existing, False
            raise
        db.refresh(order)
        return order, fulfillment_id, True

    def _record_failed_payment(
        self,
        db: Session,
        *,
        order: Any,
        payment: Dict[str, Any],
        verified_via: str,
    ) -> Any:
        if order.status in REFUNDABLE_STATUSES or order.status == ORDER_REFUNDED:
            db.commit()
            return order

        provider_payment_id = str(payment.get("id") or "").strip()
        reason = (
            str(payment.get("error_description") or payment.get("error_reason") or "Payment failed.")
            .strip()[:500]
        )
        if provider_payment_id:
            TxModel = self.models.transaction_model
            tx = (
                db.query(TxModel)
                .filter_by(provider=PROVIDER_RAZORPAY, provider_payment_id=provider_payment_id)
                .first()
            )
            if tx is None:
                db.add(
                    TxModel(
                        order_id=order.id,
                        user_id=order.user_id,
                        provider=PROVIDER_RAZORPAY,
                        environment=order.environment,
                        provider_payment_id=provider_payment_id,
                        provider_order_id=order.provider_order_id or str(payment.get("order_id") or ""),
                        amount_paise=order.amount_paise,
                        currency=order.currency,
                        status="FAILED",
                        method=str(payment.get("method") or "") or None,
                        verified_via=verified_via,
                        raw_payload=_sanitize_snapshot(payment),
                    )
                )
            elif tx.status != "CAPTURED":
                tx.status = "FAILED"
                tx.raw_payload = _sanitize_snapshot(payment)

        order.status = ORDER_FAILED
        order.failure_reason = reason
        db.commit()
        db.refresh(order)
        return order

    def _build_invoice(self, db: Session, *, order: Any) -> InvoicePayload:
        UserModel = self.models.user_model
        TxModel = self.models.transaction_model
        user = db.get(UserModel, order.user_id)
        tx = (
            db.query(TxModel)
            .filter_by(order_id=order.id, status="CAPTURED")
            .order_by(TxModel.created_at.desc())
            .first()
        )
        issued_at = _aware(order.paid_at) or _aware(order.created_at) or _now()
        return InvoicePayload(
            invoice_number=order.invoice_number or generate_invoice_number(order.id, order.environment, issued_at),
            issued_at=issued_at,
            order_id=order.id,
            provider=order.provider,
            provider_order_id=order.provider_order_id,
            provider_payment_id=tx.provider_payment_id if tx else None,
            customer_name=(user.name if user and user.name else "") or "",
            customer_email=(user.email if user and user.email else "") or "",
            item_title=self.catalog.format_sku_name(order.plan),
            term_months=order.term_months,
            amount_paise=order.amount_paise,
            refunded_paise=int(getattr(order, "refunded_paise", 0) or 0),
            currency=order.currency,
            status=order.status,
            environment=order.environment,
            seller_name=self.seller_name,
            support_email=self.support_email,
            payment_method=tx.method if tx else None,
        )

    def _maybe_send_receipt_email(self, db: Session, *, order: Any, force: bool = False) -> bool:
        if not force and order.invoice_sent_at is not None:
            return False
        invoice = self._build_invoice(db, order=order)
        if not invoice.customer_email:
            return False
        try:
            sent = self.mailer.send_payment_receipt(
                invoice,
                html_body=render_invoice_html(invoice),
                text_body=render_invoice_text(invoice),
            )
        except Exception:
            return False
        if sent:
            order.invoice_sent_at = _now()
            db.commit()
            db.refresh(order)
        return bool(sent)

    def _send_refund_notice(
        self,
        db: Session,
        *,
        order: Any,
        refund_amount_paise: int,
        reason: Optional[str],
    ) -> bool:
        invoice = self._build_invoice(db, order=order)
        if not invoice.customer_email:
            return False
        html_body, text_body = render_refund_notice(
            invoice,
            refund_amount_paise=refund_amount_paise,
            reason=reason,
        )
        try:
            return bool(
                self.mailer.send_refund_notice(
                    invoice,
                    refund_amount_paise=refund_amount_paise,
                    reason=reason,
                    html_body=html_body,
                    text_body=text_body,
                )
            )
        except Exception:
            return False
