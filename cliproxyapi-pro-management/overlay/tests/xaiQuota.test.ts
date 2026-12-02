import { afterEach, beforeEach, describe, expect, test } from 'bun:test';
import type { TFunction } from 'i18next';
import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import type { QuotaClassMap } from '@/features/quota/types';
import { PRO_XAI_CONFIG } from '@/pro/modules/quota/extensions/xaiQuotaAdapter';
import { ProXaiQuotaBody } from '@/pro/modules/quota/extensions/ProXaiQuotaBody';
import {
  XAI_FREE_QUOTA_PROBE_URL,
  mergeXaiBillingRuntimeState,
  normalizeXaiPlanType,
  parseXaiFreeQuotaProbe,
  resolveXaiPlanType,
  xaiFreeQuotaRemainingPercent,
} from '@/pro/modules/quota/extensions/xaiQuota';
import { apiCallApi, type ApiCallRequest, type ApiCallResult } from '@/services/api';
import {
  XAI_API_CHAT_URL,
  XAI_API_ME_URL,
  XAI_BILLING_MONTHLY_URL,
  XAI_BILLING_WEEKLY_URL,
  XAI_PAID_HEALTH_MODEL,
} from '@/utils/quota';

const t = ((key: string) => key) as unknown as TFunction;
const originalApiCallRequest = apiCallApi.request;
const quotaClasses = new Proxy({}, { get: (_target, key) => String(key) }) as QuotaClassMap;

const result = (
  statusCode: number,
  body: unknown = null,
  header: Record<string, string[]> = {}
): ApiCallResult => ({
  statusCode,
  hasStatusCode: true,
  header,
  bodyText: body === null ? '' : typeof body === 'string' ? body : JSON.stringify(body),
  body,
});

describe('xAI quota normalization', () => {
  test('recognizes plans only from a known monthly billing response', () => {
    expect(resolveXaiPlanType(null, false)).toBeUndefined();
    expect(resolveXaiPlanType(null, true)).toBe('free');
    expect(resolveXaiPlanType(0, true)).toBe('free');
    expect(resolveXaiPlanType(15_000, true)).toBe('supergrok');
    expect(resolveXaiPlanType(20_000, true)).toBe('paid-unknown');
    expect(resolveXaiPlanType(150_000, true)).toBe('supergrok-heavy');
    expect(resolveXaiPlanType(99_000, true)).toBe('paid-unknown');
  });

  test('normalizes every JWT-derived xAI plan', () => {
    expect(normalizeXaiPlanType('x_basic')).toBe('x-basic');
    expect(normalizeXaiPlanType('X-PREMIUM')).toBe('x-premium');
    expect(normalizeXaiPlanType('x_premium_plus')).toBe('x-premium-plus');
    expect(normalizeXaiPlanType('supergrok_lite')).toBe('supergrok-lite');
    expect(normalizeXaiPlanType('future-plan')).toBeUndefined();
  });

  test('preserves the newest runtime free-quota observation', () => {
    const incoming = {
      mode: 'billing' as const,
      periodType: 'monthly' as const,
      usagePercent: null,
      productUsage: [],
      monthlyLimitCents: 0,
      usedCents: null,
      includedUsedCents: null,
      onDemandCapCents: null,
      onDemandUsedCents: null,
      onDemandUsedPercent: null,
      usedPercent: null,
      planType: 'free' as const,
      freeQuota: { observedAt: 100, remainingTokens: 80 },
    };
    const previous = {
      ...incoming,
      planType: 'free' as const,
      freeQuota: { observedAt: 200, remainingTokens: 10 },
    };

    const merged = mergeXaiBillingRuntimeState(incoming, previous);
    expect(merged.planType).toBe('free');
    expect(merged.freeQuota?.remainingTokens).toBe(10);
  });

  test('does not carry a previous free quota into a paid plan', () => {
    const billing = {
      mode: 'billing' as const,
      periodType: 'monthly' as const,
      usagePercent: null,
      productUsage: [],
      monthlyLimitCents: 20_000,
      usedCents: null,
      includedUsedCents: null,
      onDemandCapCents: null,
      onDemandUsedCents: null,
      onDemandUsedPercent: null,
      usedPercent: null,
      planType: 'paid-unknown' as const,
    };
    const previous = {
      ...billing,
      planType: 'free' as const,
      freeQuota: { observedAt: 200, remainingTokens: 10 },
    };

    expect(mergeXaiBillingRuntimeState(billing, previous).freeQuota).toBeUndefined();
  });

  test('derives free-token availability and handles exhaustion', () => {
    expect(xaiFreeQuotaRemainingPercent({
      freeQuota: { usedTokens: 25, limitTokens: 100 },
    })).toBe(75);
    expect(xaiFreeQuotaRemainingPercent({ freeQuota: { exhausted: true } })).toBe(0);
  });

  test('parses a fresh free quota from rate-limit headers', () => {
    expect(
      parseXaiFreeQuotaProbe(
        result(200, { id: 'response-1' }, {
          'X-RateLimit-Limit-Tokens': ['1000'],
          'x-ratelimit-remaining-tokens': ['760'],
          'x-ratelimit-limit-requests': ['20'],
          'x-ratelimit-remaining-requests': ['19'],
        }),
        XAI_PAID_HEALTH_MODEL,
        1234
      )
    ).toEqual({
      source: 'rate_limit_headers',
      windowKind: 'rolling_24h',
      usedTokens: 240,
      limitTokens: 1000,
      remainingTokens: 760,
      limitRequests: 20,
      remainingRequests: 19,
      observedAt: 1234,
      exhausted: false,
      model: XAI_PAID_HEALTH_MODEL,
    });
  });

  test('parses a free-usage-exhausted response', () => {
    const body =
      'subscription:free-usage-exhausted used all the included free usage for model grok-4.5, tokens (actual/limit): 1000/1000';
    expect(parseXaiFreeQuotaProbe(result(429, body), 'fallback', 5678)).toMatchObject({
      source: 'free_usage_exhausted',
      usedTokens: 1000,
      limitTokens: 1000,
      remainingTokens: 0,
      observedAt: 5678,
      exhausted: true,
      model: 'grok-4.5',
    });
  });

  test('uses only provider errors as exhaustion evidence in successful streams', () => {
    const quote = 'data: {"type":"response.output_text.delta","delta":"used all the included free usage; tokens (actual/limit): 1/2"}';
    expect(parseXaiFreeQuotaProbe(result(200, quote), 'grok')).toBeNull();
    const failure = 'data: {"type":"response.failed","response":{"error":{"code":"subscription:free-usage-exhausted","message":"tokens (actual/limit): 100/100"}}}';
    expect(parseXaiFreeQuotaProbe(result(200, quote + '\n\n' + failure), 'grok')).toMatchObject({
      exhausted: true, usedTokens: 100, limitTokens: 100,
    });
  });

  test('renders the free-token row only for the Free plan', () => {
    const billing = {
      mode: 'billing' as const,
      periodType: 'monthly' as const,
      usagePercent: null,
      productUsage: [],
      monthlyLimitCents: 0,
      usedCents: null,
      includedUsedCents: null,
      onDemandCapCents: null,
      onDemandUsedCents: null,
      onDemandUsedPercent: null,
      usedPercent: null,
      freeQuota: { model: 'grok-4.5', usedTokens: 25, limitTokens: 100 },
    };
    const render = (planType: 'free' | 'paid-unknown' | 'x-premium') =>
      renderToStaticMarkup(createElement(ProXaiQuotaBody, {
        quota: { status: 'success', billing: { ...billing, planType } },
        classes: quotaClasses,
      }));

    expect(render('free')).toContain('grok-4.5');
    expect(render('paid-unknown')).not.toContain('grok-4.5');
    expect(render('x-premium')).toContain('xai_quota.plan_x_premium');
  });

  test('keeps a pending free-token row visible before the first trusted probe', () => {
    const markup = renderToStaticMarkup(createElement(ProXaiQuotaBody, {
      quota: {
        status: 'success',
        billing: {
          mode: 'billing',
          periodType: 'monthly',
          usagePercent: null,
          productUsage: [],
          monthlyLimitCents: 0,
          usedCents: null,
          includedUsedCents: null,
          onDemandCapCents: null,
          onDemandUsedCents: null,
          onDemandUsedPercent: null,
          usedPercent: null,
          planType: 'free',
        },
      },
      classes: quotaClasses,
    }));

    expect(markup).toContain('xai_quota.free_quota');
    expect(markup).toContain('grok-4.5');
    expect(markup).toContain('xai_quota.free_quota_pending');
  });
});

describe('xAI free quota forced refresh', () => {
  let requests: ApiCallRequest[];

  beforeEach(() => {
    requests = [];
  });

  afterEach(() => {
    apiCallApi.request = originalApiCallRequest;
  });

  const installFreeBillingMock = (probeResult: ApiCallResult, source: boolean | 'missing' = true) => {
    apiCallApi.request = async (payload) => {
      requests.push(payload);
      if (payload.url === XAI_BILLING_WEEKLY_URL) {
        return result(200, { config: { currentPeriod: { type: 'weekly' } } });
      }
      if (payload.url === XAI_BILLING_MONTHLY_URL) {
        return result(200, { config: { monthlyLimit: { val: 0 }, used: { val: 0 } } });
      }
      if (payload.url === XAI_FREE_QUOTA_PROBE_URL) {
        return source === 'missing' ? probeResult : { ...probeResult, xaiCliQuotaSource: source };
      }
      throw new Error(`Unexpected URL: ${payload.url}`);
    };
  };

  test('forces an executor request and returns its fresh quota snapshot', async () => {
    installFreeBillingMock(
      result(200, { id: 'response-1' }, {
        'x-ratelimit-limit-tokens': ['1000'],
        'x-ratelimit-remaining-tokens': ['700'],
      })
    );

    const summary = await PRO_XAI_CONFIG.fetchQuota(
      { name: 'free.json', type: 'xai', auth_index: 'xai:free' },
      t
    );

    expect(requests.map((request) => request.url)).toContain(XAI_FREE_QUOTA_PROBE_URL);
    expect(
      requests
        .filter((request) =>
          request.url === XAI_BILLING_WEEKLY_URL || request.url === XAI_BILLING_MONTHLY_URL
        )
        .every((request) => request.useExecutor === true)
    ).toBe(true);
    const probe = requests.find((request) => request.url === XAI_FREE_QUOTA_PROBE_URL);
    expect(probe).toMatchObject({ method: 'POST', useExecutor: true });
    expect(probe?.url).toBe('https://cli-chat-proxy.grok.com/v1/responses');
    expect(probe?.url).not.toContain('api.x.ai');
    expect(probe?.header).toMatchObject({
      accept: 'text/event-stream',
      'x-xai-token-auth': 'xai-grok-cli',
    });
    expect(JSON.parse(probe?.data ?? '{}')).toMatchObject({
      model: XAI_PAID_HEALTH_MODEL,
      input: [
        {
          role: 'user',
          content: [{ type: 'input_text', text: 'ping' }],
        },
      ],
      instructions: 'You are a helpful assistant. Reply briefly.',
      max_output_tokens: 1,
      stream: true,
      store: false,
    });
    expect(summary).toMatchObject({
      planType: 'free',
      freeQuota: {
        source: 'rate_limit_headers',
        usedTokens: 300,
        limitTokens: 1000,
        remainingTokens: 700,
      },
    });
  });

  test.each([
    { using_api: true, metadata: { using_api: false } },
    { usingApi: 'YES' },
    { raw: { credential: { using_api: 'on' } } },
    { attributes: { usingApi: 1 } },
  ])('routes official credentials directly to paid health (%j)', async (route) => {
    apiCallApi.request = async (payload) => {
      requests.push(payload);
      if (payload.url === XAI_API_ME_URL) return result(200, { user_id: 'official-user' });
      if (payload.url === XAI_API_CHAT_URL) return result(200, { choices: [] });
      throw new Error(`Unexpected URL: ${payload.url}`);
    };

    const summary = await PRO_XAI_CONFIG.fetchQuota(
      { name: 'official.json', type: 'xai', auth_index: 'xai:official', ...route },
      t
    );

    expect(requests.map((request) => request.url).sort()).toEqual(
      [XAI_API_CHAT_URL, XAI_API_ME_URL].sort()
    );
    expect(requests.every((request) => request.useExecutor === true)).toBe(true);
    expect(requests.some((request) => request.url.includes('/billing'))).toBe(false);
    expect(summary).toMatchObject({
      mode: 'paid-health',
      planType: 'paid',
      healthStatus: 'chat-ok',
      userId: 'official-user',
    });
  });

  test('honors the effective CLI route when a legacy nested paid-pool hint disagrees', async () => {
    installFreeBillingMock(result(200, {}, {
      'x-ratelimit-limit-tokens': ['100'], 'x-ratelimit-remaining-tokens': ['60'],
    }));
    const summary = await PRO_XAI_CONFIG.fetchQuota({
      name: 'mixed.json', auth_index: 'mixed', using_api: false, prefix: 'paid',
      metadata: { oauth: { usingApi: 'yes' } },
    }, t);
    expect(summary.freeQuota?.remainingTokens).toBe(60);
    expect(requests.some(({ url }) => url === XAI_API_ME_URL)).toBe(false);
  });

  test.each([false, 'missing'] as const)('retains billing when free quota origin is %s', async (source) => {
    installFreeBillingMock(result(200, {}, {
      'x-ratelimit-limit-tokens': ['100'], 'x-ratelimit-remaining-tokens': ['60'],
    }), source);
    const summary = await PRO_XAI_CONFIG.fetchQuota({name: 'free.json', auth_index: 'free'}, t);
    expect(summary.planType).toBe('free');
    expect(summary.monthlyLimitCents).toBe(0);
    expect(summary.freeQuota).toBeUndefined();
  });

  test.each([true, false, 'missing'] as const)('preserves a provider 401 when free quota origin is %s', async (source) => {
    installFreeBillingMock(result(401, { error: 'credential expired' }), source);
    await expect(PRO_XAI_CONFIG.fetchQuota({ name: 'free.json', auth_index: 'free' }, t))
      .rejects.toMatchObject({ status: 401, message: '401 credential expired' });
  });

  test.each([true, false])('keeps the known credential tier on official health and billing fallback (official=%s)', async (official) => {
    apiCallApi.request = async ({ url }) => url.includes('/billing')
      ? result(503, 'billing unavailable')
      : result(200, url === XAI_API_ME_URL ? { user_id: 'fixture' } : { choices: [] });
    const summary = await PRO_XAI_CONFIG.fetchQuota({
      name: 'free.json', auth_index: 'fixture', using_api: official, plan_type: 'free',
    }, t);
    expect(summary).toMatchObject({ mode: 'paid-health', healthStatus: 'chat-ok', planType: 'free' });
    const markup = renderToStaticMarkup(createElement(ProXaiQuotaBody, {
      quota: PRO_XAI_CONFIG.buildSuccessState(summary), classes: quotaClasses,
    }));
    expect(markup).toContain('xai_quota.plan_free');
    expect(markup).not.toContain('xai_quota.plan_paid');
  });

  test('prefers the server-derived JWT plan over zero monthly billing', async () => {
    installFreeBillingMock(result(500, 'free probe must not run'));

    const summary = await PRO_XAI_CONFIG.fetchQuota(
      {
        name: 'premium.json',
        type: 'xai',
        auth_index: 'xai:premium',
        plan_type: 'x-premium',
      },
      t
    );

    expect(summary).toMatchObject({ planType: 'x-premium', monthlyLimitCents: 0 });
    expect(requests.some((request) => request.url === XAI_FREE_QUOTA_PROBE_URL)).toBe(false);
  });

  test('accepts a 429 exhaustion response as the current quota snapshot', async () => {
    installFreeBillingMock(
      result(429, 'subscription:free-usage-exhausted tokens (actual/limit): 1000/1000')
    );

    const summary = await PRO_XAI_CONFIG.fetchQuota(
      { name: 'exhausted.json', type: 'xai', auth_index: 'xai:exhausted' },
      t
    );

    expect(summary.freeQuota).toMatchObject({ exhausted: true, remainingTokens: 0 });
  });

  test('fails instead of returning stale quota when the forced probe has no quota data', async () => {
    installFreeBillingMock(result(200, { id: 'response-without-rate-limit-headers' }));

    await expect(
      PRO_XAI_CONFIG.fetchQuota({ name: 'stale.json', type: 'xai', auth_index: 'xai:stale' }, t)
    ).rejects.toThrow('xai_quota.empty_data');
  });
});
