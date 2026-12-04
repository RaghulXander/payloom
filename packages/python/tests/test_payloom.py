"""Standalone verification suite for the Payloom Python SDK."""

from __future__ import annotations

import hashlib
import hmac
import json
import unittest

from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import String, create_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, sessionmaker
from sqlalchemy.pool import StaticPool

from payloom import (
    OfferSpec,
    PayerInfo,
    PaymentCoreService,
    create_payloom_models,
    create_payments_router,
)

KEY_ID = "rzp_test_demo123"
KEY_SECRET = "demo_key_secret"
WEBHOOK_SECRET = "demo_webhook_secret"


def _checkout_sig(order_id: str, payment_id: str) -> str:
    return hmac.new(KEY_SECRET.encode(), f"{order_id}|{payment_id}".encode(), hashlib.sha256).hexdigest()


def _webhook_sig(raw: bytes) -> str:
    return hmac.new(WEBHOOK_SECRET.encode(), raw, hashlib.sha256).hexdigest()


class FakeAdapter:
    provider_name = "razorpay"

    def __init__(self):
        self.seq = 0
        self.payments = {}

    def create_order(self, *, amount_paise, currency, receipt, notes):
        self.seq += 1
        return {"id": f"order_demo_{self.seq}", "amount": amount_paise, "currency": currency, "receipt": receipt}

    def fetch_payment(self, payment_id):
        return self.payments[payment_id]

    def fetch_order_payments(self, provider_order_id):
        return [p for p in self.payments.values() if p.get("order_id") == provider_order_id]

    def create_refund(self, *, payment_id, amount_paise=None, notes=None, receipt=None):
        self.seq += 1
        return {
            "id": f"rfnd_demo_{self.seq}",
            "payment_id": payment_id,
            "amount": amount_paise or 10000,
            "currency": "INR",
            "status": "processed",
        }

    def fetch_refund(self, refund_id):
        return {"id": refund_id, "status": "processed"}

    def verify_checkout_signature(self, *, provider_order_id, provider_payment_id, signature):
        return hmac.compare_digest(_checkout_sig(provider_order_id, provider_payment_id), signature.strip().lower())


class DemoCatalog:
    def get_public_catalog(self):
        return {
            "provider": "razorpay",
            "configured": True,
            "environment": "test",
            "offers": [
                {
                    "plan": "PRO",
                    "plan_name": "Pro Plan",
                    "term_months": 3,
                    "amount_paise": 10000,
                    "currency": "INR",
                    "environment": "test",
                }
            ],
        }

    def resolve_offer(self, *, sku, term_months, payer):
        _ = payer
        if sku.upper() == "PRO" and term_months == 3:
            return OfferSpec(
                sku="PRO",
                title="Pro Plan",
                term_months=3,
                amount_paise=10000,
                currency="INR",
                environment="test",
                checkout_description="Pro Plan · 3 months (Test Mode)",
            )
        return None

    def format_sku_name(self, sku):
        return "Pro Plan" if sku == "PRO" else sku


class DemoFulfillment:
    def __init__(self):
        self.grants = {}
        self.revoked = set()

    def get_order_fulfillment_id(self, db, *, order):
        return self.grants.get(order.id)

    def on_payment_captured(self, db, *, order, transaction):
        fid = f"grant_{order.id}"
        self.grants[order.id] = fid
        return fid

    def on_payment_refunded(self, db, *, order, refund, is_full_refund, actor_id, reason):
        if is_full_refund:
            self.revoked.add(order.id)

    def get_post_capture_context(self, db, *, user_id):
        return {"access": {"user_id": user_id, "active": True}}


class DemoMailer:
    def __init__(self):
        self.receipts = []
        self.refunds = []

    def send_payment_receipt(self, invoice, *, html_body, text_body):
        self.receipts.append(invoice.invoice_number)
        return True

    def send_refund_notice(self, invoice, *, refund_amount_paise, reason, html_body, text_body):
        self.refunds.append((invoice.invoice_number, refund_amount_paise))
        return True


class PayloomSdkTests(unittest.TestCase):
    def setUp(self):
        class Base(DeclarativeBase):
            pass

        class DemoUser(Base):
            __tablename__ = "users"
            id: Mapped[str] = mapped_column(String(64), primary_key=True)
            name: Mapped[str] = mapped_column(String(120))
            email: Mapped[str] = mapped_column(String(254))

        self.models = create_payloom_models(Base, user_model=DemoUser)
        self.engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        Session = sessionmaker(bind=self.engine, expire_on_commit=False)
        self.db = Session()

        self.user = DemoUser(id="u1", name="Alex", email="alex@example.com")
        self.admin = DemoUser(id="admin1", name="Admin", email="admin@example.com")
        self.db.add_all([self.user, self.admin])
        self.db.commit()

        self.adapter = FakeAdapter()
        self.fulfillment = DemoFulfillment()
        self.mailer = DemoMailer()
        self.service = PaymentCoreService(
            models=self.models,
            catalog=DemoCatalog(),
            fulfillment=self.fulfillment,
            adapter_factory=lambda: self.adapter,
            environment_getter=lambda: "test",
            key_id_getter=lambda: KEY_ID,
            webhook_secret_getter=lambda: WEBHOOK_SECRET,
            checkout_configured_getter=lambda: True,
            mailer=self.mailer,
            seller_name="Acme Learning",
            support_email="support@acme.example",
        )

        app = FastAPI()

        def get_db():
            s = Session()
            try:
                yield s
            finally:
                s.close()

        router = create_payments_router(
            service_getter=lambda: self.service,
            get_db_dep=get_db,
            get_current_user_dep=lambda: self.user,
            get_current_admin_dep=lambda: self.admin,
            payer_from_user=lambda u: PayerInfo(user_id=u.id, name=u.name, email=u.email),
            is_staff_fn=lambda u: u.id == "admin1",
        )
        app.include_router(router)
        self.client = TestClient(app)

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def test_end_to_end_order_verify_invoice_webhook_and_refund(self):
        created = self.client.post("/api/payments/orders", json={"plan": "PRO", "term_months": 3})
        self.assertEqual(created.status_code, 201)
        order = created.json()["order"]
        rzp_order_id = order["provider_order_id"]

        pay_id = "pay_1"
        self.adapter.payments[pay_id] = {
            "id": pay_id,
            "order_id": rzp_order_id,
            "amount": 10000,
            "currency": "INR",
            "status": "captured",
            "method": "upi",
        }
        verified = self.client.post(
            "/api/payments/razorpay/verify",
            json={
                "local_order_id": order["id"],
                "razorpay_order_id": rzp_order_id,
                "razorpay_payment_id": pay_id,
                "razorpay_signature": _checkout_sig(rzp_order_id, pay_id),
            },
        )
        self.assertEqual(verified.status_code, 200)
        self.assertTrue(verified.json()["entitlement_granted"])
        self.assertEqual(len(self.mailer.receipts), 1)

        # Duplicate webhook alongside browser verify does not double-grant or double-email
        raw = json.dumps({"event": "payment.captured", "payload": {"payment": {"entity": self.adapter.payments[pay_id]}}}).encode()
        wh = self.client.post(
            "/api/payments/webhooks/razorpay",
            content=raw,
            headers={"X-Razorpay-Signature": _webhook_sig(raw), "X-Razorpay-Event-Id": "evt_1"},
        )
        self.assertEqual(wh.status_code, 200)
        self.assertEqual(len(self.mailer.receipts), 1)

        # Invoice HTML & admin refund
        inv = self.client.get(f"/api/payments/orders/{order['id']}/invoice")
        self.assertEqual(inv.status_code, 200)
        self.assertIn("Acme Learning", inv.json()["html"])

        refunded = self.client.post(f"/api/payments/admin/orders/{order['id']}/refund", json={"reason": "Test refund"})
        self.assertEqual(refunded.status_code, 200)
        self.assertEqual(refunded.json()["order"]["status"], "REFUNDED")
        self.assertIn(order["id"], self.fulfillment.revoked)
        self.assertEqual(len(self.mailer.refunds), 1)


if __name__ == "__main__":
    unittest.main()
