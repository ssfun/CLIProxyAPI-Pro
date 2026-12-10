import { QUOTA_TAB_ORDER } from '@/features/quota/constants';
import type { QuotaProviderType, QuotaStore } from '@/features/quota/providers/types';

export type ProQuotaProviderType = QuotaProviderType;

type QuotaMapName = Extract<keyof QuotaStore, `${string}Quota`>;
type QuotaSetterName = Extract<keyof QuotaStore, `set${string}Quota`>;

const QUOTA_PROVIDER_METADATA = {
  antigravity: { quotaMapName: 'antigravityQuota', setterName: 'setAntigravityQuota' },
  claude: { quotaMapName: 'claudeQuota', setterName: 'setClaudeQuota' },
  codex: { quotaMapName: 'codexQuota', setterName: 'setCodexQuota' },
  copilot: { quotaMapName: 'copilotQuota', setterName: 'setCopilotQuota' },
  devin: { quotaMapName: 'devinQuota', setterName: 'setDevinQuota' },
  'gemini-cli': { quotaMapName: 'geminiCliQuota', setterName: 'setGeminiCliQuota' },
  'google-ultra': { quotaMapName: 'googleUltraQuota', setterName: 'setGoogleUltraQuota' },
  kimi: { quotaMapName: 'kimiQuota', setterName: 'setKimiQuota' },
  meta: { quotaMapName: 'metaQuota', setterName: 'setMetaQuota' },
  plugin: { quotaMapName: 'pluginQuota', setterName: 'setPluginQuota' },
  xai: { quotaMapName: 'xaiQuota', setterName: 'setXaiQuota' },
} as const;

export const PRO_QUOTA_PROVIDER_TYPES: readonly ProQuotaProviderType[] = QUOTA_TAB_ORDER;
const activeProviders = new Set<string>(PRO_QUOTA_PROVIDER_TYPES);

export const isProQuotaProviderType = (provider: string): provider is ProQuotaProviderType =>
  activeProviders.has(provider);

export const getQuotaProviderMapName = (provider: ProQuotaProviderType) =>
  QUOTA_PROVIDER_METADATA[provider].quotaMapName satisfies QuotaMapName;

export const getQuotaProviderSetterName = (provider: ProQuotaProviderType) =>
  QUOTA_PROVIDER_METADATA[provider].setterName satisfies QuotaSetterName;
