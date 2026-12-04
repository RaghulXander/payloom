"""Thin Razorpay Orders, Payments, Refunds, and HMAC-SHA256 adapter."""

from __future__ import annotations

import hashlib
import hmac
from typing import Any, Dict, List, Optional

import requests

from payloom.contracts import PaymentGatewayError


class RazorpayAdapter:
    """Provider adapter for Razorpay REST v1 and HMAC-SHA256 verification."""

    provider_name = "razorpay"

    def __init__(
        self,
        *,
        key_id: str,
        key_secret: str,
        base_url: str = "https://api.razorpay.com/v1",
        timeout_seconds: float = 10.0,
    ) -> None:
        self.key_id = key_id
        self.key_secret = key_secret
        self.base_url = base_url.rstrip("/")
        self.timeout_seconds = timeout_seconds

    def _request(
        self,
        method: str,
        path: str,
        *,
        json_body: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        url = f"{self.base_url}{path}"
        try:
            response = requests.request(
                method,
                url,
                auth=(self.key_id, self.key_secret),
                json=json_body,
                timeout=self.timeout_seconds,
            )
        except requests.RequestException as exc:
            raise PaymentGatewayError(
                "Could not reach Razorpay. Please try again in a moment.",
                status_code=502,
            ) from exc

        try:
            data = response.json()
        except ValueError:
            data = {}

        if not 200 <= response.status_code < 300:
            err = data.get("error") if isinstance(data, dict) else None
            description = (
                err.get("description")
                if isinstance(err, dict) and err.get("description")
                else "Razorpay returned an error while processing the payment."
            )
            raise PaymentGatewayError(str(description), status_code=502)

        if not isinstance(data, dict):
            raise PaymentGatewayError("Unexpected response from Razorpay.", status_code=502)
        return data

    def create_order(
        self,
        *,
        amount_paise: int,
        currency: str,
        receipt: str,
        notes: Dict[str, str],
    ) -> Dict[str, Any]:
        return self._request(
            "POST",
            "/orders",
            json_body={
                "amount": amount_paise,
                "currency": currency,
                "receipt": receipt,
                "notes": notes,
            },
        )

    def fetch_payment(self, payment_id: str) -> Dict[str, Any]:
        return self._request("GET", f"/payments/{payment_id}")

    def fetch_order_payments(self, provider_order_id: str) -> List[Dict[str, Any]]:
        data = self._request("GET", f"/orders/{provider_order_id}/payments")
        items = data.get("items")
        return list(items) if isinstance(items, list) else []

    def create_refund(
        self,
        *,
        payment_id: str,
        amount_paise: Optional[int] = None,
        notes: Optional[Dict[str, str]] = None,
        receipt: Optional[str] = None,
    ) -> Dict[str, Any]:
        body: Dict[str, Any] = {}
        if amount_paise is not None:
            body["amount"] = amount_paise
        if notes:
            body["notes"] = notes
        if receipt:
            body["receipt"] = receipt
        return self._request("POST", f"/payments/{payment_id}/refund", json_body=body)

    def fetch_refund(self, refund_id: str) -> Dict[str, Any]:
        return self._request("GET", f"/refunds/{refund_id}")

    def verify_checkout_signature(
        self,
        *,
        provider_order_id: str,
        provider_payment_id: str,
        signature: str,
    ) -> bool:
        if not self.key_secret or not provider_order_id or not provider_payment_id or not signature:
            return False
        payload = f"{provider_order_id}|{provider_payment_id}".encode("utf-8")
        expected = hmac.new(
            self.key_secret.encode("utf-8"),
            payload,
            hashlib.sha256,
        ).hexdigest()
        return hmac.compare_digest(expected, signature.strip().lower())

    @staticmethod
    def verify_webhook_signature(
        *,
        raw_body: bytes,
        signature: str,
        webhook_secret: str,
    ) -> bool:
        if not webhook_secret or not signature:
            return False
        expected = hmac.new(
            webhook_secret.encode("utf-8"),
            raw_body,
            hashlib.sha256,
        ).hexdigest()
        return hmac.compare_digest(expected, signature.strip().lower())
