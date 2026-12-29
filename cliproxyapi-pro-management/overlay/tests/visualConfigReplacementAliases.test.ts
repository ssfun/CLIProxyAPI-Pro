import { expect, spyOn, test } from 'bun:test';
import { createElement, useState } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { useVisualConfig } from '../src/hooks/useVisualConfig';

const config = (entries: string, prefix = '') => `${prefix}requests:
  payload:
    replace:
      - models: [{name: '*'}]
        target: {role: user, positions: [1]}
        replacements: ${entries}
`;

test.each([
  ['entry anchor', config('[&bad {[a,b]: x}, *bad]')],
  ['value anchor', config('[{[a,b]: &text x}, {ok: *text}]')],
  ['key anchor', config('[{&key [a,b]: x}, {*key : y}]')],
  ['list alias', config('*entries', 'entries: &entries [{[a,b]: x}]\n')],
  ['map key', config('*entries', 'entries: &entries [{{a: b}: x}]\n')],
  ['literal collision', config('[{[a,b]: x}, {"[ a, b ]": literal}]')],
])('visual config preserves invalid replacement state for %s', (_, source) => {
  const warning = spyOn(process, 'emitWarning');
  const repaired = config('[&pair {__proto__: literal}, *pair]');
  function Editor() {
    const editor = useVisualConfig();
    const [phase, setPhase] = useState(0);
    if (phase === 0) {
      expect(editor.loadVisualValuesFromYaml(source)).toEqual({ ok: true });
      setPhase(1);
    } else if (phase === 1) {
      const rule = editor.visualValues.payloadReplaceRules[0];
      expect(rule.invalid).toBe(true);
      expect(rule.replacements[0].from).toBe('');
      expect(() => editor.applyVisualChangesToYaml(source)).toThrow('Invalid payload.replace rules');
      expect(editor.loadVisualValuesFromYaml(repaired)).toEqual({ ok: true });
      setPhase(2);
    } else {
      const rule = editor.visualValues.payloadReplaceRules[0];
      expect(rule.invalid).toBeUndefined();
      expect(rule.replacements.map(({ from, to }) => [from, to])).toEqual([
        ['__proto__', 'literal'],
        ['__proto__', 'literal'],
      ]);
      expect(editor.applyVisualChangesToYaml(repaired)).toContain('*pair');
    }
    return null;
  }
  try {
    renderToStaticMarkup(createElement(Editor));
    expect(warning).not.toHaveBeenCalled();
  } finally {
    warning.mockRestore();
  }
});
