import { afterEach, expect, test } from 'bun:test';
import { apiClient } from '../src/services/api/client';
import { loadUsageEventPage } from '../src/pro/modules/monitoring/features/hooks/useUsageData';

type Request = { params: Record<string, unknown> };
const defaults = (apiClient as unknown as {
  instance: { defaults: { adapter: (config: Request) => Promise<unknown> } };
}).instance.defaults;
const original = defaults.adapter;

afterEach(() => {
  defaults.adapter = original;
  apiClient.setConfig({ apiBase: '', managementKey: '' });
});

test('only an expired cursor retries once, using the original filters without a cursor', async () => {
  apiClient.setConfig({ apiBase: 'https://example.invalid', managementKey: 'example' });
  for (const mode of ['expired', 'twice', 'other', 'changed', 'aborted']) {
    const calls: Request['params'][] = [];
    const controller = new AbortController();
    defaults.adapter = async (config) => {
      calls.push(config.params);
      if (calls.length > 2) throw new Error('repeated recovery');
      if (calls.length === 2 && mode !== 'twice') {
        return { data: { matched_total: 7, page_cursor: 'fresh' }, status: 200, headers: {}, config };
      }
      if (mode === 'changed') apiClient.setConfig({ apiBase: 'https://other.invalid', managementKey: 'other' });
      if (mode === 'aborted') controller.abort();
      const error = mode === 'other' ? 'different_conflict' : 'usage_cursor_expired';
      throw { isAxiosError: true, config, response: { status: 409, data: { error } } };
    };
    const result = loadUsageEventPage({ cursor: 'stale', model: 'demo', limit: 20, signal: controller.signal });
    if (mode === 'expired') {
      expect(await result).toMatchObject({ resetPage: true, matchedTotal: 7, pageCursor: 'fresh' });
    } else {
      await expect(result).rejects.toBeDefined();
    }
    expect(calls[0]).toEqual({ cursor: 'stale', limit: 20 });
    expect(calls).toHaveLength(['expired', 'twice'].includes(mode) ? 2 : 1);
    if (calls.length === 2) {
      expect(calls[1]).toMatchObject({ direction: 'before', model: 'demo', limit: 20 });
      expect(calls[1]).not.toHaveProperty('cursor');
    }
  }
});
