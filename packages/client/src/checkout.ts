import type { PayloomClient } from './client';
import type { PaymentActionResponse, PaymentOrder } from './types';

export interface RazorpayModalInstance {
  open: () => void;
  on: (event: string, cb: (payload: { error?: { description?: string } }) => void) => void;
}

export interface RazorpayGlobalConstructor {
  new (options: Record<string, unknown>): RazorpayModalInstance;
}

const RAZORPAY_SCRIPT_SRC = 'https://checkout.razorpay.com/v1/checkout.js';
let razorpayScriptPromise: Promise<void> | null = null;

function getRazorpayConstructor(): RazorpayGlobalConstructor | undefined {
  if (typeof window === 'undefined') return undefined;
  return (window as unknown as { Razorpay?: RazorpayGlobalConstructor }).Razorpay;
}

export function loadRazorpayCheckoutScript(): Promise<void> {
  if (typeof window === 'undefined' || typeof document === 'undefined') {
    return Promise.reject(new Error('Checkout requires a browser environment.'));
  }
  if (getRazorpayConstructor()) return Promise.resolve();
  if (razorpayScriptPromise) return razorpayScriptPromise;

  razorpayScriptPromise = new Promise<void>((resolve, reject) => {
    const existing = document.querySelector<HTMLScriptElement>(
      `script[src="${RAZORPAY_SCRIPT_SRC}"]`,
    );
    if (existing) {
      existing.addEventListener('load', () => resolve(), { once: true });
      existing.addEventListener(
        'error',
        () => {
          razorpayScriptPromise = null;
          reject(new Error('Could not load Razorpay Checkout.'));
        },
        { once: true },
      );
      return;
    }

    const script = document.createElement('script');
    script.src = RAZORPAY_SCRIPT_SRC;
    script.async = true;
    script.onload = () => resolve();
    script.onerror = () => {
      razorpayScriptPromise = null;
      reject(new Error('Could not load Razorpay Checkout.'));
    };
    document.head.appendChild(script);
  });

  return razorpayScriptPromise;
}

export function formatCurrencyAmount(paise: number, currency = 'INR', locale = 'en-IN'): string {
  const major = paise / 100;
  return new Intl.NumberFormat(locale, {
    style: 'currency',
    currency,
    maximumFractionDigits: Number.isInteger(major) ? 0 : 2,
  }).format(major);
}

export interface LaunchRazorpayCheckoutOptions<TAccess = Record<string, unknown>> {
  api: PayloomClient;
  plan: string;
  termMonths: number;
  onOrderCreated?: (order: PaymentOrder) => void;
  onVerifying?: () => void;
  onCaptured?: (result: PaymentActionResponse<TAccess>) => void | Promise<void>;
  onDismissed?: (order: PaymentOrder | null) => void;
  onFailed?: (message: string) => void;
}

export async function launchRazorpayCheckout<TAccess = Record<string, unknown>>({
  api,
  plan,
  termMonths,
  onOrderCreated,
  onVerifying,
  onCaptured,
  onDismissed,
  onFailed,
}: LaunchRazorpayCheckoutOptions<TAccess>): Promise<PaymentOrder> {
  const [{ order, checkout }] = await Promise.all([
    api.createOrder(plan, termMonths),
    loadRazorpayCheckoutScript(),
  ]);
  onOrderCreated?.(order);

  const RazorpayCtor = getRazorpayConstructor();
  if (!RazorpayCtor) {
    throw new Error('Razorpay Checkout is unavailable in this browser.');
  }

  const rzp = new RazorpayCtor({
    key: checkout.key_id,
    amount: checkout.amount_paise,
    currency: checkout.currency,
    name: checkout.name,
    description: checkout.description,
    order_id: checkout.provider_order_id,
    prefill: checkout.prefill,
    notes: {
      local_order_id: order.id,
      plan: order.plan,
      term_months: String(order.term_months),
    },
    handler: async (paymentResponse: {
      razorpay_order_id?: string;
      razorpay_payment_id?: string;
      razorpay_signature?: string;
    }) => {
      onVerifying?.();
      try {
        const razorpayOrderId = paymentResponse.razorpay_order_id ?? '';
        const razorpayPaymentId = paymentResponse.razorpay_payment_id ?? '';
        const razorpaySignature = paymentResponse.razorpay_signature ?? '';
        if (!razorpayOrderId || !razorpayPaymentId || !razorpaySignature) {
          throw new Error('Razorpay returned an incomplete payment response.');
        }
        const result = await api.verifyRazorpay<TAccess>({
          local_order_id: order.id,
          razorpay_order_id: razorpayOrderId,
          razorpay_payment_id: razorpayPaymentId,
          razorpay_signature: razorpaySignature,
        });
        await onCaptured?.(result);
      } catch (err) {
        onFailed?.(
          err instanceof Error
            ? err.message
            : 'Payment verification failed. Existing access is unchanged.',
        );
      }
    },
    modal: {
      ondismiss: async () => {
        let updated: PaymentOrder | null = order;
        try {
          const res = await api.dismissOrder<TAccess>(order.id);
          updated = res.order;
        } catch {
          // Non-fatal: order remains PENDING server-side.
        }
        onDismissed?.(updated);
      },
    },
  });

  rzp.on('payment.failed', (failure) => {
    const reason = failure?.error?.description || 'Payment failed in Razorpay.';
    onFailed?.(`${reason} No entitlement was granted.`);
  });

  rzp.open();
  return order;
}
