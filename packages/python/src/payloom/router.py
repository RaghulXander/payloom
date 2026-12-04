"""Reusable FastAPI router factory for payments, invoices, webhooks, and admin order management."""

from __future__ import annotations

from typing import Any, Callable, Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from payloom.contracts import PaymentGatewayError
from payloom.service import PaymentCoreService


class CreateOrderRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    plan: str = Field(..., min_length=2, max_length=32)
    term_months: int = Field(..., ge=1, le=36)


class VerifyRazorpayRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    local_order_id: str = Field(..., min_length=1, max_length=64)
    razorpay_order_id: str = Field(..., min_length=1, max_length=128)
    razorpay_payment_id: str = Field(..., min_length=1, max_length=128)
    razorpay_signature: str = Field(..., min_length=1, max_length=256)


class RefundOrderRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    amount_paise: Optional[int] = Field(default=None, ge=1)
    reason: Optional[str] = Field(default=None, max_length=500)


def _http_error(exc: PaymentGatewayError) -> HTTPException:
    return HTTPException(status_code=exc.status_code, detail=str(exc))


def create_payments_router(
    *,
    service_getter: Callable[[], PaymentCoreService],
    get_db_dep: Callable[..., Any],
    get_current_user_dep: Callable[..., Any],
    get_current_admin_dep: Callable[..., Any],
    payer_from_user: Callable[[Any], Any],
    is_staff_fn: Callable[[Any], bool],
    prefix: str = "/api/payments",
) -> APIRouter:
    """Build a plug-and-play FastAPI router wired to host auth and DB dependencies."""

    router = APIRouter(prefix=prefix, tags=["Payments"])

    @router.get("/catalog")
    def get_payment_catalog():
        return service_getter().get_catalog()

    @router.get("/orders")
    def list_payment_orders(
        response: Response,
        current_user: Any = Depends(get_current_user_dep),
        db: Session = Depends(get_db_dep),
    ):
        response.headers["Cache-Control"] = "private, no-store"
        return {"orders": service_getter().list_orders(db, user_id=current_user.id)}

    @router.get("/orders/{order_id}/invoice")
    def get_payment_invoice(
        order_id: str,
        response: Response,
        current_user: Any = Depends(get_current_user_dep),
        db: Session = Depends(get_db_dep),
    ):
        response.headers["Cache-Control"] = "private, no-store"
        try:
            return service_getter().get_invoice(
                db,
                user_id=current_user.id,
                is_staff=is_staff_fn(current_user),
                local_order_id=order_id,
            )
        except PaymentGatewayError as exc:
            raise _http_error(exc) from None

    @router.post("/orders", status_code=201)
    def create_payment_order(
        payload: CreateOrderRequest,
        response: Response,
        current_user: Any = Depends(get_current_user_dep),
        db: Session = Depends(get_db_dep),
    ):
        response.headers["Cache-Control"] = "private, no-store"
        try:
            return service_getter().create_order(
                db,
                payer=payer_from_user(current_user),
                sku=payload.plan,
                term_months=payload.term_months,
            )
        except PaymentGatewayError as exc:
            raise _http_error(exc) from None

    @router.post("/orders/{order_id}/dismiss")
    def dismiss_payment_order(
        order_id: str,
        response: Response,
        current_user: Any = Depends(get_current_user_dep),
        db: Session = Depends(get_db_dep),
    ):
        response.headers["Cache-Control"] = "private, no-store"
        try:
            return service_getter().dismiss_order(
                db,
                user_id=current_user.id,
                local_order_id=order_id,
            )
        except PaymentGatewayError as exc:
            raise _http_error(exc) from None

    @router.post("/orders/{order_id}/reconcile")
    def reconcile_payment_order(
        order_id: str,
        response: Response,
        current_user: Any = Depends(get_current_user_dep),
        db: Session = Depends(get_db_dep),
    ):
        response.headers["Cache-Control"] = "private, no-store"
        try:
            return service_getter().reconcile_order(
                db,
                user_id=current_user.id,
                is_staff=is_staff_fn(current_user),
                local_order_id=order_id,
            )
        except PaymentGatewayError as exc:
            raise _http_error(exc) from None

    @router.post("/razorpay/verify")
    def verify_razorpay_checkout(
        payload: VerifyRazorpayRequest,
        response: Response,
        current_user: Any = Depends(get_current_user_dep),
        db: Session = Depends(get_db_dep),
    ):
        response.headers["Cache-Control"] = "private, no-store"
        try:
            return service_getter().verify_checkout(
                db,
                user_id=current_user.id,
                local_order_id=payload.local_order_id,
                razorpay_order_id=payload.razorpay_order_id,
                razorpay_payment_id=payload.razorpay_payment_id,
                razorpay_signature=payload.razorpay_signature,
            )
        except PaymentGatewayError as exc:
            raise _http_error(exc) from None

    @router.post("/webhooks/razorpay")
    async def razorpay_webhook(
        request: Request,
        x_razorpay_signature: Optional[str] = Header(default=None, alias="X-Razorpay-Signature"),
        x_razorpay_event_id: Optional[str] = Header(default=None, alias="X-Razorpay-Event-Id"),
        db: Session = Depends(get_db_dep),
    ):
        raw_body = await request.body()
        try:
            return service_getter().handle_webhook(
                db,
                raw_body=raw_body,
                signature=x_razorpay_signature or "",
                event_id_header=x_razorpay_event_id,
            )
        except PaymentGatewayError as exc:
            raise _http_error(exc) from None

    # --- Admin Order Management ------------------------------------------------
    @router.get("/admin/orders")
    def admin_list_payment_orders(
        response: Response,
        status: Optional[str] = Query(default="ALL"),
        environment: Optional[str] = Query(default=None),
        search: Optional[str] = Query(default=None, max_length=120),
        page: int = Query(default=1, ge=1),
        limit: int = Query(default=25, ge=1, le=100),
        _current_admin: Any = Depends(get_current_admin_dep),
        db: Session = Depends(get_db_dep),
    ):
        response.headers["Cache-Control"] = "private, no-store"
        return service_getter().admin_list_orders(
            db,
            status=status,
            environment=environment,
            search=search,
            page=page,
            limit=limit,
        )

    @router.post("/admin/orders/{order_id}/refund")
    def admin_refund_payment_order(
        order_id: str,
        payload: RefundOrderRequest,
        response: Response,
        current_admin: Any = Depends(get_current_admin_dep),
        db: Session = Depends(get_db_dep),
    ):
        response.headers["Cache-Control"] = "private, no-store"
        try:
            return service_getter().initiate_refund(
                db,
                local_order_id=order_id,
                actor_id=current_admin.id,
                amount_paise=payload.amount_paise,
                reason=payload.reason,
            )
        except PaymentGatewayError as exc:
            raise _http_error(exc) from None

    @router.post("/admin/orders/{order_id}/resend-invoice")
    def admin_resend_payment_invoice(
        order_id: str,
        response: Response,
        _current_admin: Any = Depends(get_current_admin_dep),
        db: Session = Depends(get_db_dep),
    ):
        response.headers["Cache-Control"] = "private, no-store"
        try:
            return service_getter().resend_invoice(db, local_order_id=order_id)
        except PaymentGatewayError as exc:
            raise _http_error(exc) from None

    return router
