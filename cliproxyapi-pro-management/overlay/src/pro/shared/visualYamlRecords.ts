import {
  isAlias,
  isCollection,
  isMap,
  isSeq,
  stringify,
  visit,
  type Document,
  type Node,
} from 'yaml';
import { resolveConfigNode } from '@/services/api/configYaml';

type ConfigDocument = ReturnType<typeof import('yaml').parseDocument>;

function containsCollectionKey(doc: Document, node: Node | null): boolean {
  let found = false;
  visit(node, {
    Pair(_, pair) {
      const key = isAlias(pair.key) ? pair.key.resolve(doc) : pair.key;
      if (isCollection(key)) {
        found = true;
        return visit.BREAK;
      }
    },
  });
  return found;
}

// An anchor may remain in the document after the editor replaces its last alias.
export function hasCollectionKey(doc: Document): boolean {
  return containsCollectionKey(doc, doc.contents);
}

const replacePath = ['requests', 'payload', 'replace'];

function malformedOperands(doc: ConfigDocument): boolean {
  const rules = resolveConfigNode(doc, replacePath);
  if (!isSeq(rules)) return false;
  return rules.items.some((_, index) => {
    const entries = resolveConfigNode(doc, [...replacePath, index, 'replacements']);
    if (isMap(entries)) return containsCollectionKey(doc, entries);
    if (!isSeq(entries)) return false;
    return entries.items.some((item) => {
      const entry = isAlias(item) ? item.resolve(doc) : item;
      return isMap(entry) && containsCollectionKey(doc, entry);
    });
  });
}

// Only the comparison documents are mutable. The server YAML, preview and
// editor AST retain all anchors. The native JSON converter checks the draft.
export function prepareReplacementComparison(before: ConfigDocument, after: ConfigDocument) {
  if (!hasCollectionKey(before)) return;
  // Validate the complete graph before removing any comparison-only nodes.
  before.toJS({ mapAsMap: true, maxAliasCount: 100 });
  after.toJS({ mapAsMap: true, maxAliasCount: 100 });
  if (malformedOperands(before)) {
    // Retain list semantics for concurrent edits. A null rule cannot equal a
    // valid replacement, even when the user clears the list entirely.
    const next = after.getIn(replacePath, true);
    if (next !== undefined && !isSeq(next)) throw new Error('Invalid payload.replace rules');
    before.setIn(replacePath, before.createNode([null]));
  }

  // Ignore only unchanged, standalone anchor definitions. Removing a node
  // still referenced elsewhere makes toJS fail closed on the dangling alias.
  if (!isMap(before.contents)) return;
  for (const { key, value } of [...before.contents.items]) {
    if (!isCollection(value) || !value.anchor || !containsCollectionKey(before, value)) continue;
    const peer = after.get(key, true);
    if (
      !isCollection(peer) ||
      peer.anchor !== value.anchor ||
      stringify(value) !== stringify(peer)
    ) {
      throw new Error('Cannot edit a shared YAML anchor with complex keys');
    }
    before.delete(key);
    after.delete(key);
  }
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
