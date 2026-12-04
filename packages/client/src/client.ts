import type {
  AdminPaymentOrdersResponse,
  CreatePaymentOrderResponse,
  PaymentActionResponse,
  PaymentCatalogResponse,
  PaymentInvoiceResponse,
  PaymentOrder,
  PaymentRefund,
  VerifyRazorpayPaymentRequest,
} from './types';

export class PayloomApiError extends Error {
  constructor(
    message: string,
    public readonly status: number,
    public readonly data?: unknown,
  ) {
    super(message);
    this.name = 'PayloomApiError';
  }
}

export interface PayloomClientConfig {
  /** Base origin (e.g. "https://api.example.com" or "" for same-origin proxy). */
  baseUrl?: string;
  /** Route prefix mounted on FastAPI (default: "/api/payments"). */
  prefix?: string;
  /** Async or sync Bearer token provider for authenticated endpoints. */
  getAccessToken?: () => string | null | undefined | Promise<string | null | undefined>;
  /** Extra headers merged into every request. */
  headers?: Record<string, string>;
  /** Custom fetch implementation (defaults to globalThis.fetch). */
  fetchFn?: typeof fetch;
}

export class PayloomClient {
  private readonly baseUrl: string;
  private readonly prefix: string;
  private readonly getAccessToken?: PayloomClientConfig['getAccessToken'];
  private readonly extraHeaders: Record<string, string>;
  private readonly fetchFn: typeof fetch;

  constructor(config: PayloomClientConfig = {}) {
    this.baseUrl = (config.baseUrl ?? '').replace(/\/+$/, '');
    this.prefix = '/' + (config.prefix ?? '/api/payments').replace(/^\/+|\/+$/g, '');
    this.getAccessToken = config.getAccessToken;
    this.extraHeaders = config.headers ?? {};
    this.fetchFn = config.fetchFn ?? globalThis.fetch.bind(globalThis);
  }

  private async request<T>(path: string, init: RequestInit = {}): Promise<T> {
    const token = this.getAccessToken ? await this.getAccessToken() : null;
    const headers: Record<string, string> = {
      'Content-Type': 'application/json',
      ...this.extraHeaders,
      ...(init.headers as Record<string, string> | undefined),
    };
    if (token) {
      headers.Authorization = `Bearer ${token}`;
    }

    const res = await this.fetchFn(`${this.baseUrl}${this.prefix}${path}`, {
      ...init,
      headers,
      credentials: init.credentials ?? 'include',
    });

    const text = await res.text();
    let parsed: unknown = null;
    if (text) {
      try {
        parsed = JSON.parse(text);
      } catch {
        parsed = { detail: text };
      }
    }

    if (!res.ok) {
      const detail =
        parsed && typeof parsed === 'object' && 'detail' in parsed && typeof (parsed as { detail?: unknown }).detail === 'string'
          ? (parsed as { detail: string }).detail
          : `Request failed with status ${res.status}`;
      throw new PayloomApiError(detail, res.status, parsed);
    }

    return parsed as T;
  }

  public getCatalog(): Promise<PaymentCatalogResponse> {
    return this.request<PaymentCatalogResponse>('/catalog', { method: 'GET' });
  }

  public listOrders(): Promise<{ orders: PaymentOrder[] }> {
    return this.request<{ orders: PaymentOrder[] }>('/orders', { method: 'GET' });
  }

  public getInvoice(orderId: string): Promise<PaymentInvoiceResponse> {
    return this.request<PaymentInvoiceResponse>(`/orders/${encodeURIComponent(orderId)}/invoice`, {
      method: 'GET',
    });
  }

  public createOrder(plan: string, termMonths: number): Promise<CreatePaymentOrderResponse> {
    return this.request<CreatePaymentOrderResponse>('/orders', {
      method: 'POST',
      body: JSON.stringify({ plan, term_months: termMonths }),
    });
  }

  public dismissOrder<TAccess = Record<string, unknown>>(orderId: string): Promise<PaymentActionResponse<TAccess>> {
    return this.request<PaymentActionResponse<TAccess>>(`/orders/${encodeURIComponent(orderId)}/dismiss`, {
      method: 'POST',
    });
  }

  public reconcileOrder<TAccess = Record<string, unknown>>(orderId: string): Promise<PaymentActionResponse<TAccess>> {
    return this.request<PaymentActionResponse<TAccess>>(`/orders/${encodeURIComponent(orderId)}/reconcile`, {
      method: 'POST',
    });
  }

  public verifyRazorpay<TAccess = Record<string, unknown>>(
    payload: VerifyRazorpayPaymentRequest,
  ): Promise<PaymentActionResponse<TAccess>> {
    return this.request<PaymentActionResponse<TAccess>>('/razorpay/verify', {
      method: 'POST',
      body: JSON.stringify(payload),
    });
  }

  public adminListOrders(params?: {
    status?: string;
    environment?: string;
    search?: string;
    page?: number;
    limit?: number;
  }): Promise<AdminPaymentOrdersResponse> {
    const query = new URLSearchParams();
    if (params?.status) query.set('status', params.status);
    if (params?.environment) query.set('environment', params.environment);
    if (params?.search) query.set('search', params.search);
    if (params?.page) query.set('page', String(params.page));
    if (params?.limit) query.set('limit', String(params.limit));
    const qs = query.toString() ? `?${query.toString()}` : '';
    return this.request<AdminPaymentOrdersResponse>(`/admin/orders${qs}`, { method: 'GET' });
  }

  public adminRefundOrder(
    orderId: string,
    payload?: { amount_paise?: number; reason?: string },
  ): Promise<{ order: PaymentOrder; refund: PaymentRefund }> {
    return this.request<{ order: PaymentOrder; refund: PaymentRefund }>(
      `/admin/orders/${encodeURIComponent(orderId)}/refund`,
      {
        method: 'POST',
        body: JSON.stringify(payload ?? {}),
      },
    );
  }

  public adminResendInvoice(orderId: string): Promise<{ order: PaymentOrder; sent: boolean }> {
    return this.request<{ order: PaymentOrder; sent: boolean }>(
      `/admin/orders/${encodeURIComponent(orderId)}/resend-invoice`,
      { method: 'POST' },
    );
  }
}
