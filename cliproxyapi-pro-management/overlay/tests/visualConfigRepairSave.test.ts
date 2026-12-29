import { expect, spyOn, test } from 'bun:test';
import { runVisualConfig } from './helpers/visualConfig';
import { apiClient } from '../src/services/api/client';
import { applyConfigPatch, buildConfigPatch } from '../src/services/api/configPatch';
import {
  buildConfigSaveDraft,
  hasTrustedProxiesChange,
  readCommercialModeFromYaml,
} from '../src/features/config/hooks/useConfigDocument';

const source = (
  entries: string,
  prefix = ''
) => `${prefix}server: {commercial-mode: true, trusted-proxies: [localhost]}
unknown: private
requests:
  payload:
    replace:
      - models: [{name: '*'}]
        target: {role: user, positions: [1]}
        replacements: ${entries}
---
tail: preserved
`;

function resetAndEdit(yaml: string) {
  const [rule] = runVisualConfig(yaml).visualValues.payloadReplaceRules;
  expect(rule.invalid).toBe(true);
  const reset = {
    id: rule.id,
    models: [],
    target: { role: 'user', positions: '1', all: false },
    replacements: [{ id: 'fresh', from: '', to: '' }],
  };
  const editor = runVisualConfig(yaml, [
    { payloadReplaceRules: [reset] },
    {
      payloadReplaceRules: [
        {
          ...reset,
          models: rule.models,
          replacements: [{ id: 'fresh', from: 'hello', to: 'world' }],
        },
      ],
    },
  ]);
  return buildConfigSaveDraft(yaml, yaml, false, 'visual', editor.applyVisualChangesToYaml);
}

test.each([
  ['entry anchor', source('[&bad {[a,b]: x}, *bad]')],
  ['value anchor', source('[{[a,b]: &text x}, {ok: *text}]')],
  ['wrong container', source('{[a,b]: x}')],
  ['list alias', source('*entries', 'entries: &entries [{[a,b]: x}]\n')],
  ['map key', source('*entries', 'entries: &entries [{{a: b}: x}]\n')],
])('reset, preview, submit and reopen %s', async (_, yaml) => {
  const warning = spyOn(process, 'emitWarning');
  const patch = spyOn(apiClient, 'patch').mockResolvedValue({});
  try {
    const draft = resetAndEdit(yaml);
    expect(draft).toContain('tail: preserved');
    expect(readCommercialModeFromYaml(yaml)).toBe(true);
    expect(hasTrustedProxiesChange(yaml, draft)).toBe(false);
    const plan = buildConfigPatch(yaml, draft);
    expect(plan.deletions).toEqual([]);
    expect(plan.emptyMaps).toBeUndefined();
    await applyConfigPatch(plan, apiClient.getConnectionRevision());
    expect(patch.mock.calls).toEqual([
      [
        '/config',
        {
          requests: {
            payload: {
              replace: [
                {
                  models: [{ name: '*' }],
                  target: { role: 'user', positions: [1], all: false },
                  replacements: [{ hello: 'world' }],
                },
              ],
            },
          },
        },
      ],
    ]);
    const reopened = runVisualConfig(draft);
    expect(reopened.visualHasPayloadValidationErrors).toBe(false);
    expect(reopened.visualValues.payloadReplaceRules[0].replacements[0]).toMatchObject({
      from: 'hello',
      to: 'world',
    });
    expect(buildConfigPatch(draft, draft)).toEqual({ patch: {}, deletions: [] });
    expect(warning).not.toHaveBeenCalled();
  } finally {
    patch.mockRestore();
    warning.mockRestore();
  }
});

test('reject changing external complex data, unsafe keys or unrepaired rules', () => {
  const yaml = source('*entries', 'entries: &entries [{[a,b]: x}]\n');
  const draft = resetAndEdit(yaml);
  expect(() => buildConfigPatch(yaml, draft.replace(': x', ': changed'))).toThrow();
  expect(() => buildConfigPatch(yaml, yaml)).toThrow();
  expect(() =>
    buildConfigPatch(yaml, draft.replace('unknown: private', 'unknown: {1: bad}'))
  ).toThrow();
  expect(() =>
    buildConfigPatch(yaml, draft.replace('unknown: private', 'unknown: 9007199254740993'))
  ).toThrow();
  expect(() => buildConfigPatch('{}', draft)).toThrow();
});

test('remove only the malformed rule list', () => {
  const yaml = source('[{[a,b]: x}]');
  const draft = runVisualConfig(yaml, [{ payloadReplaceRules: [] }]).applyVisualChangesToYaml(yaml);
  expect(buildConfigPatch(yaml, draft)).toEqual({
    patch: {},
    deletions: [['requests', 'payload', 'replace']],
  });
});
