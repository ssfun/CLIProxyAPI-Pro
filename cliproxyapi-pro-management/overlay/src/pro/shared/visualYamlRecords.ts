import { isAlias, isCollection, isMap, isSeq, type Document } from 'yaml';

// Follow the same path as parsePayloadReplaceRules. All other documents keep
// the native toJS conversion, including its handling of non-replacement fields.
export function hasComplexReplacementKey(document: Document): boolean {
  const resolve = (value: unknown): unknown => (isAlias(value) ? value.resolve(document) : value);
  const field = (value: unknown, name: string) => {
    const node = resolve(value);
    return isMap(node) ? resolve(node.get(name, true)) : undefined;
  };
  const rules = field(field(field(document.contents, 'requests'), 'payload'), 'replace');
  if (!isSeq(rules)) return false;
  return rules.items.some((rule) => {
    const entries = field(rule, 'replacements');
    if (!isSeq(entries)) return false;
    return entries.items.some((item) => {
      const entry = resolve(item);
      return isMap(entry) && entry.items.some(({ key }) => isCollection(resolve(key)));
    });
  });
}

// Resolve aliases in YAML's Map representation first. The visual editor reads
// records, but still validates operands and writes changes against the source AST.
export function visualYamlRecords(root: unknown): unknown {
  const seen = new WeakMap<object, unknown>();

  function project(value: unknown): unknown {
    if (value === null || typeof value !== 'object') return value;
    if (seen.has(value)) return seen.get(value);
    if (Array.isArray(value)) {
      seen.set(value, value);
      value.forEach((child, index) => {
        value[index] = project(child);
      });
      return value;
    }
    if (!(value instanceof Map)) return value;

    const record = {};
    seen.set(value, record);
    for (const [key, child] of value) {
      // Collection keys have no record equivalent. Never merge them with
      // lookalike literal strings. The native AST check marks the rule invalid.
      if (key !== null && typeof key === 'object') continue;
      Object.defineProperty(record, key === null ? '' : String(key), {
        value: project(child),
        enumerable: true,
        configurable: true,
        writable: true,
      });
    }
    return record;
  }

  return project(root);
}
