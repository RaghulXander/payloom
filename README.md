# Payloom

Reusable, plug-and-play payments infrastructure for **FastAPI + SQLAlchemy** backends and **design-agnostic TypeScript/React** frontends.

Originally built for Razorpay Test & Live Mode, Payloom separates provider mechanics, ledger persistence, webhook deduplication, invoices, and refunds from your host application's pricing catalogue, access rules, and UI design.

## Repository Layout

```text
payloom/
├── packages/
│   ├── python/                 # `payloom` Python SDK (FastAPI + SQLAlchemy)
│   └── client/                 # `@raghulxander/payloom-client` headless TS/React client
├── LICENSE
└── README.md
```

---

## 1. Python Backend SDK (`packages/python`)

### Install from GitHub

```sh
pip install "git+https://github.com/RaghulXander/payloom.git@v0.1.1#subdirectory=packages/python"
```

### Capabilities

- **Provider Adapter (`RazorpayAdapter`)**: Order creation, payment fetch, order-payment reconciliation, full/partial refunds, checkout HMAC-SHA256 verification, and raw-body webhook HMAC-SHA256 verification.
- **SQLAlchemy Models Factory (`create_payloom_models`)**: Generates `PayOrder`, `PayTransaction`, `PayRefund`, and `PayWebhookEvent` tables bound to your app's `Base` and `users` table (or supply your own models via `PaymentModels`).
- **Host Hooks (`CatalogResolver`, `FulfillmentHook`, `ReceiptMailer`)**:
  - `CatalogResolver`: Server-authoritative SKU/plan pricing and active environment gating (`test` vs `live`).
  - `FulfillmentHook`: Atomic access/credit grant inside the capture transaction and revocation/audit on refund.
  - `ReceiptMailer`: Built-in `ResendReceiptMailer` + HTML/text invoice & refund notice templates (`invoice_sent_at` guarded so duplicate webhooks never double-email).
- **FastAPI Router Factory (`create_payments_router`)**:
  - `GET /catalog`, `GET /orders`, `GET /orders/{order_id}/invoice`
  - `POST /orders`, `POST /orders/{order_id}/dismiss`, `POST /orders/{order_id}/reconcile`, `POST /razorpay/verify`, `POST /webhooks/razorpay`
  - Admin order management: `GET /admin/orders`, `POST /admin/orders/{order_id}/refund`, `POST /admin/orders/{order_id}/resend-invoice`

---

## 2. TypeScript / React Headless Client (`packages/client`)

Design-agnostic API client + Razorpay Checkout state controller. Bring your own pricing cards, buttons, modals, and admin tables.

### Install from GitHub Packages (free for private repos)

1. In the consuming project's `.npmrc` (and your user `~/.npmrc` with a GitHub token that has `read:packages`):

```ini
@raghulxander:registry=https://npm.pkg.github.com
//npm.pkg.github.com/:_authToken=${GITHUB_PACKAGES_TOKEN}
```

2. Install the client package:

```sh
bun add @raghulxander/payloom-client
# or: npm install @raghulxander/payloom-client
```

### Framework-Agnostic Usage

```ts
import { PayloomClient, launchRazorpayCheckout } from '@raghulxander/payloom-client';

const payloom = new PayloomClient({
  baseUrl: process.env.NEXT_PUBLIC_API_URL ?? '',
  getAccessToken: () => currentJwtToken,
});

await launchRazorpayCheckout({
  api: payloom,
  plan: 'PRO_PLAN',
  termMonths: 3,
  onCaptured: async (result) => {
    console.log('Unlocked!', result.order.invoice_number);
  },
  onDismissed: () => {
    console.log('Checkout closed — order stays PENDING');
  },
  onFailed: (message) => {
    console.error(message);
  },
});
```

### Headless React Hook Usage

```tsx
import { PayloomClient } from '@raghulxander/payloom-client';
import { usePayloomCheckout } from '@raghulxander/payloom-client/react';

const payloom = new PayloomClient({ baseUrl: '', getAccessToken: () => token });

export function CustomBuyButton() {
  const { busy, notice, startCheckout, openInvoice } = usePayloomCheckout({
    api: payloom,
    itemLabel: 'Pro Plan',
    onAccessRefresh: () => refetchProfile(),
  });

  return (
    <button disabled={busy !== null} onClick={() => void startCheckout('PRO_PLAN', 3)}>
      {busy ? 'Processing...' : 'Buy Pro Plan'}
    </button>
  );
}
```
