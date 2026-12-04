import { useCallback, useState } from 'react';
import type { PayloomClient } from './client';
import { launchRazorpayCheckout } from './checkout';
import type { PaymentActionResponse, PaymentOrder } from './types';

export interface CheckoutNotice {
  tone: 'success' | 'warning' | 'danger';
  text: string;
}

export function usePayloomCheckout<TAccess = Record<string, unknown>>({
  api,
  itemLabel,
  onCaptured,
  onOrdersChanged,
}: {
  api: PayloomClient;
  itemLabel: string;
  onCaptured?: (result: PaymentActionResponse<TAccess>) => void | Promise<void>;
  onOrdersChanged?: () => void | Promise<void>;
}) {
  const [recentOrder, setRecentOrder] = useState<PaymentOrder | null>(null);
  const [busy, setBusy] = useState<'checkout' | 'verify' | 'reconcile' | 'invoice' | null>(null);
  const [notice, setNotice] = useState<CheckoutNotice | null>(null);

  const startCheckout = useCallback(
    async (plan: string, termMonths: number) => {
      setBusy('checkout');
      setNotice(null);
      try {
        await launchRazorpayCheckout<TAccess>({
          api,
          plan,
          termMonths,
          onOrderCreated: (order) => {
            setRecentOrder(order);
            setBusy(null);
          },
          onVerifying: () => {
            setBusy('verify');
            setNotice(null);
          },
          onCaptured: async (result) => {
            setRecentOrder(result.order);
            await onCaptured?.(result);
            await onOrdersChanged?.();
            setBusy(null);
            setNotice({
              tone: 'success',
              text: `${itemLabel} is now active.${
                result.order.invoice_number ? ` Receipt ${result.order.invoice_number} issued.` : ''
              }`,
            });
          },
          onDismissed: (order) => {
            if (order) setRecentOrder(order);
            setBusy(null);
            setNotice({
              tone: 'warning',
              text: 'Checkout closed. Your purchase remains pending until payment confirmation arrives.',
            });
          },
          onFailed: (message) => {
            setBusy(null);
            setNotice({ tone: 'danger', text: message });
            void onOrdersChanged?.();
          },
        });
      } catch (err) {
        setBusy(null);
        setNotice({
          tone: 'danger',
          text: err instanceof Error ? err.message : 'Could not start Razorpay Checkout.',
        });
      }
    },
    [api, itemLabel, onCaptured, onOrdersChanged],
  );

  const reconcileOrder = useCallback(
    async (orderId: string) => {
      setBusy('reconcile');
      setNotice(null);
      try {
        const result = await api.reconcileOrder<TAccess>(orderId);
        setRecentOrder(result.order);
        if (result.entitlement_granted) {
          await onCaptured?.(result);
          setNotice({
            tone: 'success',
            text: `${itemLabel} payment confirmed.`,
          });
        } else if (result.order.status === 'FAILED') {
          setNotice({
            tone: 'danger',
            text: result.order.failure_reason || 'The payment failed. No access was granted.',
          });
        } else {
          setNotice({
            tone: 'warning',
            text: 'Payment is still pending with Razorpay. Check again shortly.',
          });
        }
      } catch (err) {
        setNotice({
          tone: 'danger',
          text: err instanceof Error ? err.message : 'Could not check payment status.',
        });
      } finally {
        setBusy(null);
      }
    },
    [api, itemLabel, onCaptured],
  );

  const openInvoice = useCallback(
    async (orderId: string) => {
      setBusy('invoice');
      try {
        const res = await api.getInvoice(orderId);
        const blob = new Blob([res.html], { type: 'text/html;charset=utf-8' });
        const url = URL.createObjectURL(blob);
        const win = window.open(url, '_blank', 'noopener,noreferrer');
        if (!win) {
          const link = document.createElement('a');
          link.href = url;
          link.download = `${res.invoice.invoice_number}.html`;
          link.click();
        }
        setTimeout(() => URL.revokeObjectURL(url), 30000);
      } catch (err) {
        setNotice({
          tone: 'danger',
          text: err instanceof Error ? err.message : 'Could not load invoice.',
        });
      } finally {
        setBusy(null);
      }
    },
    [api],
  );

  return {
    busy,
    notice,
    recentOrder,
    setRecentOrder,
    setNotice,
    startCheckout,
    reconcileOrder,
    openInvoice,
  };
}
