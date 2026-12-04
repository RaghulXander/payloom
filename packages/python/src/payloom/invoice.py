"""Invoice generation and pluggable receipt email delivery."""

from __future__ import annotations

import html
from datetime import datetime, timezone
from typing import Optional

import requests

from payloom.contracts import InvoicePayload


def format_currency(amount_paise: int, currency: str) -> str:
    code = (currency or "INR").upper()
    major = amount_paise / 100.0
    symbol = "₹" if code == "INR" else f"{code} "
    if amount_paise % 100 == 0:
        return f"{symbol}{int(major):,}"
    return f"{symbol}{major:,.2f}"


def generate_invoice_number(order_id: str, environment: str, issued_at: Optional[datetime] = None) -> str:
    ts = issued_at or datetime.now(timezone.utc)
    prefix = "INV-TEST" if environment == "test" else "INV"
    short = (order_id or "").replace("-", "")[:6].upper() or "000000"
    return f"{prefix}-{ts.strftime('%Y%m%d')}-{short}"


def render_invoice_html(invoice: InvoicePayload) -> str:
    esc = html.escape
    total_str = format_currency(invoice.amount_paise, invoice.currency)
    refunded_str = format_currency(invoice.refunded_paise, invoice.currency)
    test_banner = (
        '<p style="padding:10px 14px;border:1px solid #d97706;background:#fef3c7;color:#92400e;'
        'border-radius:8px;font-size:13px;font-weight:600;">'
        'RAZORPAY TEST MODE RECEIPT — NO REAL CHARGE WAS MADE</p>'
        if invoice.environment == "test"
        else ""
    )
    refund_row = (
        f'<tr><td style="padding:8px 0;color:#64748b;">Refunded</td>'
        f'<td style="padding:8px 0;text-align:right;font-weight:600;">-{esc(refunded_str)}</td></tr>'
        if invoice.refunded_paise > 0
        else ""
    )
    return f"""<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><title>{esc(invoice.invoice_number)} — {esc(invoice.seller_name)}</title></head>
<body style="font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',sans-serif;background:#f8fafc;color:#0f172a;margin:0;padding:24px;">
  <div style="max-width:640px;margin:0 auto;background:#ffffff;border:1px solid #e2e8f0;border-radius:16px;padding:28px;">
    {test_banner}
    <div style="display:flex;justify-content:space-between;align-items:flex-start;border-bottom:1px solid #e2e8f0;padding-bottom:16px;">
      <div>
        <h1 style="margin:0;font-size:20px;">{esc(invoice.seller_name)}</h1>
        <p style="margin:4px 0 0;font-size:13px;color:#475569;">Payment Invoice / Receipt</p>
      </div>
      <div style="text-align:right;font-size:13px;">
        <div style="font-weight:700;">{esc(invoice.invoice_number)}</div>
        <div style="color:#64748b;">{esc(invoice.issued_at.strftime('%d %b %Y, %H:%M UTC'))}</div>
      </div>
    </div>
    <div style="margin:18px 0;font-size:14px;line-height:1.5;">
      <div><strong>Billed to:</strong> {esc(invoice.customer_name or invoice.customer_email)}</div>
      <div style="color:#475569;">{esc(invoice.customer_email)}</div>
      <div style="margin-top:8px;color:#475569;">
        Order ref: <code>{esc(invoice.provider_order_id or invoice.order_id)}</code>
        {f' · Payment ref: <code>{esc(invoice.provider_payment_id)}</code>' if invoice.provider_payment_id else ''}
      </div>
    </div>
    <table style="width:100%;border-collapse:collapse;font-size:14px;border-top:1px solid #e2e8f0;border-bottom:1px solid #e2e8f0;">
      <thead>
        <tr>
          <th style="text-align:left;padding:10px 0;color:#475569;font-weight:600;">Description</th>
          <th style="text-align:right;padding:10px 0;color:#475569;font-weight:600;">Amount</th>
        </tr>
      </thead>
      <tbody>
        <tr>
          <td style="padding:10px 0;">{esc(invoice.item_title)} ({invoice.term_months} months)</td>
          <td style="padding:10px 0;text-align:right;font-weight:600;">{esc(total_str)}</td>
        </tr>
        {refund_row}
      </tbody>
    </table>
    <p style="margin:18px 0 0;font-size:12px;color:#64748b;">
      Status: <strong>{esc(invoice.status)}</strong>{f' · Method: {esc(invoice.payment_method)}' if invoice.payment_method else ''}<br>
      Questions or refund requests? Contact <a href="mailto:{esc(invoice.support_email)}">{esc(invoice.support_email)}</a>.
    </p>
  </div>
</body>
</html>"""


def render_invoice_text(invoice: InvoicePayload) -> str:
    total_str = format_currency(invoice.amount_paise, invoice.currency)
    lines = [
        f"{invoice.seller_name} — Payment Invoice ({invoice.invoice_number})",
        "=" * 56,
    ]
    if invoice.environment == "test":
        lines.append("[RAZORPAY TEST MODE — NO REAL CHARGE]")
    lines.extend(
        [
            f"Issued: {invoice.issued_at.strftime('%d %b %Y, %H:%M UTC')}",
            f"Customer: {invoice.customer_name or invoice.customer_email} <{invoice.customer_email}>",
            f"Plan / Item: {invoice.item_title} ({invoice.term_months} months)",
            f"Amount Paid: {total_str}",
        ]
    )
    if invoice.refunded_paise > 0:
        lines.append(f"Refunded: {format_currency(invoice.refunded_paise, invoice.currency)}")
    lines.extend(
        [
            f"Order Ref: {invoice.provider_order_id or invoice.order_id}",
            f"Payment Ref: {invoice.provider_payment_id or '-'}",
            f"Status: {invoice.status}",
            f"Support: {invoice.support_email}",
        ]
    )
    return "\n".join(lines)


def render_refund_notice(
    invoice: InvoicePayload,
    *,
    refund_amount_paise: int,
    reason: Optional[str],
) -> tuple[str, str]:
    esc = html.escape
    refund_str = format_currency(refund_amount_paise, invoice.currency)
    reason_line = f"Reason: {reason}" if reason else "Processed via Razorpay"
    text_body = "\n".join(
        [
            f"{invoice.seller_name} — Refund Confirmation",
            f"Invoice: {invoice.invoice_number}",
            f"Item: {invoice.item_title} ({invoice.term_months} months)",
            f"Refund Amount: {refund_str}",
            reason_line,
            f"Support: {invoice.support_email}",
        ]
    )
    html_body = (
        f"<p>A refund of <strong>{esc(refund_str)}</strong> has been initiated for invoice "
        f"<strong>{esc(invoice.invoice_number)}</strong> ({esc(invoice.item_title)}).</p>"
        f"<p>{esc(reason_line)}</p>"
        f"<p>Questions? Contact <a href=\"mailto:{esc(invoice.support_email)}\">{esc(invoice.support_email)}</a>.</p>"
    )
    return html_body, text_body


class NoopReceiptMailer:
    """Default no-op mailer when transactional email is not configured."""

    def send_payment_receipt(self, invoice: InvoicePayload, *, html_body: str, text_body: str) -> bool:
        return False

    def send_refund_notice(
        self,
        invoice: InvoicePayload,
        *,
        refund_amount_paise: int,
        reason: Optional[str],
        html_body: str,
        text_body: str,
    ) -> bool:
        return False


class ResendReceiptMailer:
    """Sends payment invoices and refund notices via Resend REST API."""

    def __init__(
        self,
        *,
        api_key: str,
        from_email: str,
        reply_to: str,
        timeout_seconds: float = 8.0,
    ) -> None:
        self.api_key = api_key
        self.from_email = from_email
        self.reply_to = reply_to
        self.timeout_seconds = timeout_seconds

    def _send(self, *, to_email: str, subject: str, html_body: str, text_body: str) -> bool:
        if not self.api_key or not self.from_email or not to_email:
            return False
        try:
            res = requests.post(
                "https://api.resend.com/emails",
                headers={"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"},
                json={
                    "from": self.from_email,
                    "to": [to_email],
                    "reply_to": self.reply_to,
                    "subject": subject,
                    "html": html_body,
                    "text": text_body,
                },
                timeout=self.timeout_seconds,
            )
            return 200 <= res.status_code < 300
        except requests.RequestException:
            return False

    def send_payment_receipt(self, invoice: InvoicePayload, *, html_body: str, text_body: str) -> bool:
        env_prefix = "[Test Mode] " if invoice.environment == "test" else ""
        subject = f"{env_prefix}{invoice.seller_name} · Payment receipt {invoice.invoice_number}"
        return self._send(
            to_email=invoice.customer_email,
            subject=subject,
            html_body=html_body,
            text_body=text_body,
        )

    def send_refund_notice(
        self,
        invoice: InvoicePayload,
        *,
        refund_amount_paise: int,
        reason: Optional[str],
        html_body: str,
        text_body: str,
    ) -> bool:
        env_prefix = "[Test Mode] " if invoice.environment == "test" else ""
        subject = f"{env_prefix}{invoice.seller_name} · Refund confirmation ({invoice.invoice_number})"
        return self._send(
            to_email=invoice.customer_email,
            subject=subject,
            html_body=html_body,
            text_body=text_body,
        )
