import type { TFunction } from 'i18next';
import type { AuthFileItem, XaiBillingSummary, XaiQuotaState } from '@/types';
import { getApiCallErrorMessage } from '@/services/api/apiCall';
import { proApiCall, proApiClient } from '@/pro/shared/proManagementTransport';
import { useQuotaStore } from '@/stores';
import {
  XAI_PAID_HEALTH_MODEL,
  XAI_REQUEST_HEADERS,
  createStatusError,
} from '@/utils/quota';
import { XAI_CONFIG, requestXaiPaidHealth } from '@/features/quota/providers/xai/data';
import type { QuotaProviderData } from '@/features/quota/providers/types';
import { isRecord } from '@/utils/helpers';
import { normalizeAuthIndex } from '@/utils/authIndex';
import {
  XAI_FREE_QUOTA_PROBE_URL,
  mergeXaiBillingRuntimeState,
  normalizeXaiPlanType,
  parseXaiFreeQuotaProbe,
  resolveXaiPlanType,
  isXaiMonthlyBillingKnown,
} from './xaiQuota';

const REQUEST_TIMEOUT_MS = 15_000;
type XaiQuotaObservation = XaiBillingSummary & { quotaIdentityFingerprint?: string };

const nestedAuthKeys = ['metadata', 'attributes', 'oauth', 'raw', 'credential', 'auth'] as const;

function xaiFileWithEffectiveRoute(file: AuthFileItem): AuthFileItem {
  if (typeof file.using_api === 'boolean' && !nestedAuthKeys.some((key) => isRecord(file[key]))) {
    return file;
  }

  // Older servers can return conflicting route hints. Give the native paid-tier
  // classifier one effective flag while preserving nested prefixes and tokens.
  let legacyOfficial = false;
  function normalize(record: Record<string, unknown>, depth: number): Record<string, unknown> {
    const { using_api, usingApi, ...normalized } = record;
    const value = using_api ?? usingApi;
    if (value === true || value === 1 || (typeof value === 'string' && /^(true|1|yes|y|on)$/i.test(value.trim()))) {
      legacyOfficial = true;
    }
    if (depth < 2) {
      for (const key of nestedAuthKeys) {
        const child = record[key];
        if (isRecord(child)) normalized[key] = normalize(child, depth + 1);
      }
    }
    return normalized;
  }

  const normalized = normalize(file, 0);
  return { ...file, ...normalized, using_api: typeof file.using_api === 'boolean' ? file.using_api : legacyOfficial };
}

async function requestXaiFreeQuota(authIndex: string, t: TFunction) {
  const result = await proApiCall.request(
    {
      authIndex,
      method: 'POST',
      url: XAI_FREE_QUOTA_PROBE_URL,
      header: {
        ...XAI_REQUEST_HEADERS,
        accept: 'text/event-stream',
        'Content-Type': 'application/json',
      },
      data: JSON.stringify({
        model: XAI_PAID_HEALTH_MODEL,
        input: [{ role: 'user', content: [{ type: 'input_text', text: 'ping' }] }],
        instructions: 'You are a helpful assistant. Reply briefly.',
        max_output_tokens: 1,
        stream: true,
        store: false,
      }),
      useExecutor: true,
    },
    { timeout: REQUEST_TIMEOUT_MS }
  );
  if (result.xaiCliQuotaSource === false) throw new Error(t('xai_quota.empty_data'));
  const quota = parseXaiFreeQuotaProbe(result, XAI_PAID_HEALTH_MODEL);
  if (quota) return quota;
  if (result.statusCode < 200 || result.statusCode >= 300) {
    throw createStatusError(getApiCallErrorMessage(result), result.statusCode);
  }
  throw new Error(t('xai_quota.empty_data'));
}

async function fetchProXaiQuota(file: AuthFileItem, t: TFunction): Promise<XaiQuotaObservation> {
  const revision = proApiClient.getConnectionRevision();
  // Bind before any request: auth-file data may change while requests are pending.
  const quotaIdentityFingerprint = typeof file.quota_identity_fingerprint === 'string'
    ? file.quota_identity_fingerprint.trim() || undefined
    : undefined;
  const cached = useQuotaStore.getState().xaiQuota[file.name];
  const previous = quotaIdentityFingerprint && cached?.quotaIdentityFingerprint === quotaIdentityFingerprint
    ? cached.billing
    : undefined;
  const observed = (billing: XaiBillingSummary): XaiQuotaObservation => {
    proApiClient.assertConnectionRevision(revision);
    return { ...billing, quotaIdentityFingerprint };
  };
  const authIndex = normalizeAuthIndex(file.auth_index ?? file.authIndex);
  const routedFile = xaiFileWithEffectiveRoute(file);
  if (authIndex && routedFile.using_api === true) {
    const billing = await requestXaiPaidHealth(authIndex);
    return observed(mergeXaiBillingRuntimeState(billing, previous));
  }

  const billing = await XAI_CONFIG.fetchQuota(routedFile, t);
  if (billing.mode === 'paid-health') {
    return observed(mergeXaiBillingRuntimeState(billing, previous));
  }

  const planType =
    normalizeXaiPlanType(file.plan_type ?? file.planType) ??
    resolveXaiPlanType(billing.monthlyLimitCents, isXaiMonthlyBillingKnown(billing));
  const merged = mergeXaiBillingRuntimeState({ ...billing, planType }, previous);
  if (planType !== 'free') return observed(merged);

  if (!authIndex) return observed(merged);
  proApiClient.assertConnectionRevision(revision);
  const freeQuota = await requestXaiFreeQuota(authIndex, t);
  return observed({ ...merged, freeQuota });
}

export const PRO_XAI_CONFIG: QuotaProviderData<XaiQuotaState, XaiQuotaObservation> = {
  ...XAI_CONFIG,
  fetchQuota: fetchProXaiQuota,
  buildSuccessState: (observation) => {
    const { quotaIdentityFingerprint, ...billing } = observation;
    return { status: 'success', billing, quotaIdentityFingerprint };
  },
};
