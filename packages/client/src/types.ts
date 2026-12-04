export type PaymentEnvironment = 'test' | 'live';

export type PaymentOrderStatus =
  | 'CREATED'
  | 'PENDING'
  | 'CAPTURED'
  | 'FAILED'
  | 'PARTIALLY_REFUNDED'
  | 'REFUNDED';

export interface PaymentOffer {
  plan: string;
  plan_name: string;
  term_months: number;
  amount_paise: number;
  currency: string;
  environment: PaymentEnvironment;
}

export interface PaymentCatalogResponse {
  provider: 'razorpay';
  configured: boolean;
  environment: PaymentEnvironment | null;
  offers: PaymentOffer[];
}

export interface PaymentRefund {
  id: string;
  order_id: string;
  provider_refund_id: string;
  provider_payment_id: string;
  amount_paise: number;
  currency: string;
  status: 'PENDING' | 'PROCESSED' | 'FAILED';
  reason: string | null;
  processed_at: string | null;
  created_at: string | null;
}

export interface PaymentOrder {
  id: string;
  provider: 'razorpay';
  environment: PaymentEnvironment;
  plan: string;
  plan_name: string;
  term_months: number;
  amount_paise: number;
  refunded_paise: number;
  currency: string;
  receipt: string;
  provider_order_id: string | null;
  status: PaymentOrderStatus;
  invoice_number: string | null;
  invoice_sent_at: string | null;
  failure_reason: string | null;
  paid_at: string | null;
  created_at: string | null;
  entitlement_id: string | null;
  customer?: { id: string; name: string; email: string } | null;
  refunds?: PaymentRefund[];
}

export interface RazorpayCheckoutPayload {
  key_id: string;
  provider_order_id: string;
  amount_paise: number;
  currency: string;
  name: string;
  description: string;
  prefill: {
    name: string;
    email: string;
  };
}

export interface CreatePaymentOrderResponse {
  order: PaymentOrder;
  checkout: RazorpayCheckoutPayload;
}

export interface VerifyRazorpayPaymentRequest {
  local_order_id: string;
  razorpay_order_id: string;
  razorpay_payment_id: string;
  razorpay_signature: string;
}

export interface PaymentActionResponse<TAccess = Record<string, unknown>> {
  order: PaymentOrder;
  entitlement_granted: boolean;
  entitlement_created?: boolean;
  access?: TAccess | null;
}

export interface PaymentInvoice {
  invoice_number: string;
  issued_at: string;
  order_id: string;
  provider: string;
  provider_order_id: string | null;
  provider_payment_id: string | null;
  customer_name: string;
  customer_email: string;
  item_title: string;
  term_months: number;
  amount_paise: number;
  refunded_paise: number;
  currency: string;
  status: PaymentOrderStatus;
  environment: PaymentEnvironment;
  seller_name: string;
  support_email: string;
  payment_method: string | null;
  notes: string | null;
}

export interface PaymentInvoiceResponse {
  invoice: PaymentInvoice;
  html: string;
  text: string;
}

export interface AdminPaymentOrdersResponse {
  orders: PaymentOrder[];
  total: number;
  page: number;
  limit: number;
}
