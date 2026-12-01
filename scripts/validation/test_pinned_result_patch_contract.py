"""Preserve upstream result semantics while adding guarded diagnostic commits."""
import ast
import unittest
from pathlib import Path


PATCHER = Path(__file__).resolve().parents[2] / 'cliproxyapi-pro-core/patches/apply_upstream_patches.py'
NATIVE_HEADER = '''// MarkResult records an execution result and notifies hooks.
func (m *Manager) MarkResult(ctx context.Context, result Result) {
\t_ = m.markResult(ctx, result)
}

// markResult records an execution result, notifies hooks, and reports whether
// this result marked the credential as InferenceVerified.
func (m *Manager) markResult(ctx context.Context, result Result) bool {
'''
NATIVE_BODY = '''\tif result.AuthID == "" {
\t\treturn false
\t}
\tif m != nil {
\t\tif policy := m.ResultPolicy(); policy != nil {
\t\t\tresult = policy.ApplyResultPolicy(ctx, result)
\t\t\tif result.AuthID == "" {
\t\t\t\treturn false
\t\t\t}
\t\t}
\t}
\tmodelKey := canonicalModelKey(result.Model)
\trejectsToken := !result.Success && (result.Error == nil || result.Error.Code != ErrorCodeForceCooldown) && !shouldSkipCredentialCooldown(result.Error) && (statusCodeFromResult(result.Error) == http.StatusUnauthorized || isUnauthorizedError(result.Error))

\treleaseMutation := m.lockAuthMutation(result.AuthID)
\tdefer releaseMutation()
\tm.mu.Lock()
\tif auth, ok := m.auths[result.AuthID]; ok && auth != nil {
\t\t_ = m.persistLocked(ctx, auth)
\t\tauthSnapshot = auth.Clone()
\t\tif trackCooldownState {
\t\t\tcooldownStateChanged = true
\t\t}
\t}
\tm.mu.Unlock()
\treturn appliedVerification
}
'''
NATIVE = NATIVE_HEADER + NATIVE_BODY
NATIVE_819 = NATIVE.replace(
    'result.Error.Code != ErrorCodeForceCooldown)',
    '(result.Error.Code != ErrorCodeForceCooldown && result.Error.Code != ErrorCodeAlternateTokenUnauthorized '
    '&& result.Error.Code != ErrorCodeTerminalUnauthorized && result.Error.Code != antigravityTerminalOAuthGrantCode))',
)
LEGACY = '''// MarkResult records an execution result and notifies hooks.
func (m *Manager) MarkResult(ctx context.Context, result Result) {
''' + NATIVE_BODY.replace('return false', 'return').replace('\treturn appliedVerification\n', '')


class PinnedResultPatchContractTest(unittest.TestCase):
    def setUp(self):
        tree = ast.parse(PATCHER.read_text())
        start = next(i for i, node in enumerate(tree.body)
                     if isinstance(node, ast.Assign)
                     and any(isinstance(target, ast.Name) and target.id == 'native_mark_result_layout'
                             for target in node.targets))
        end = next(i for i, node in enumerate(tree.body[start:], start)
                   if isinstance(node, ast.Expr) and isinstance(node.value, ast.Call)
                   and any(isinstance(arg, ast.Constant) and arg.value == 'markPinnedResultCommitted(pinnedCommit, result)'
                           for arg in node.value.args)) + 1
        helpers = [node for node in tree.body
                   if isinstance(node, ast.FunctionDef) and node.name == 'replace_once']
        self.operation = compile(ast.Module(body=tree.body[start:end], type_ignores=[]), str(PATCHER), 'exec')
        self.helpers = compile(ast.Module(body=helpers, type_ignores=[]), str(PATCHER), 'exec')

    def replay(self, source):
        pending = {}
        path = Path('conductor_cooldown.go')
        env = {'Path': Path, 'auth_conductor': path,
               'read': lambda target: pending.get(target, source),
               'write': lambda target, content: pending.__setitem__(target, content)}
        exec(self.helpers, env)
        exec(self.operation, env)
        return pending.get(path, source)

    def test_native_verification_return_and_wrapper_are_preserved(self):
        for source in (NATIVE, NATIVE_819):
            with self.subTest(v819=source == NATIVE_819):
                patched = self.replay(source)
                self.assertIn(NATIVE_HEADER, patched)
                self.assertIn('\treturn appliedVerification\n', patched)
                self.assertNotIn('return authSnapshot != nil', patched)
                self.assertEqual(patched.count('func (m *Manager) MarkResult('), 1)
                self.assertEqual(patched.count('func (m *Manager) markResult('), 1)
                self.assertEqual(self.replay(patched), patched)

    def test_native_token_rejection_exclusions_are_preserved(self):
        for source in (NATIVE, NATIVE_819):
            with self.subTest(v819=source == NATIVE_819):
                expression = next(line for line in source.splitlines() if line.startswith('\trejectsToken := '))
                patched = self.replay(source)
                self.assertEqual([line for line in patched.splitlines() if line.startswith('\trejectsToken := ')], [expression])
                self.assertLess(patched.index(expression), patched.index('if !pinnedResultIdentityMatches('))

    def test_capture_precedes_policy_and_commit_follows_locked_snapshot(self):
        for source in (NATIVE, NATIVE_819, LEGACY):
            with self.subTest(native=source == NATIVE):
                patched = self.replay(source)
                self.assertLess(patched.index('capturePinnedResultBinding(result)'), patched.index('policy.ApplyResultPolicy(ctx, result)'))
                self.assertLess(patched.index('pinnedCommit, ctx := takePinnedResultCommit(ctx)'), patched.index('policy.ApplyResultPolicy(ctx, result)'))
                self.assertLess(patched.index('policy.ApplyResultPolicy(ctx, result)'), patched.index('if !pinnedBinding.matches(result)'))
                self.assertLess(patched.index('m.mu.Lock()'), patched.index('if !pinnedResultIdentityMatches(result, m.auths[result.AuthID])'))
                self.assertLess(patched.index('if !pinnedResultIdentityMatches(result, m.auths[result.AuthID])'), patched.index('if auth, ok := m.auths[result.AuthID]'))
                self.assertLess(patched.index('authSnapshot = auth.Clone()'), patched.index('markPinnedResultCommitted(pinnedCommit, result)'))
                self.assertLess(patched.index('markPinnedResultCommitted(pinnedCommit, result)'), patched.rindex('m.mu.Unlock()'))

    def test_legacy_void_result_stays_void(self):
        patched = self.replay(LEGACY)
        self.assertNotIn('return false', patched)
        self.assertNotIn('func (m *Manager) markResult(', patched)
        self.assertEqual(patched.count('func (m *Manager) MarkResult('), 1)
        self.assertEqual(self.replay(patched), patched)

    def test_unknown_or_duplicated_native_layout_fails(self):
        for source in ('', NATIVE + NATIVE,
                       NATIVE.replace('reports whether', 'reports an unknown outcome'),
                       NATIVE.replace('authSnapshot = auth.Clone()', 'authSnapshot = anotherAuth.Clone()'),
                       NATIVE.replace('\tdefer releaseMutation()\n', ''),
                       NATIVE.replace('\tmodelKey := canonicalModelKey(result.Model)\n', ''),
                       NATIVE_819.replace(' && result.Error.Code != ErrorCodeAlternateTokenUnauthorized', ''),
                       NATIVE_819.replace(' && result.Error.Code != antigravityTerminalOAuthGrantCode', '')):
            with self.subTest(source=source[:60]):
                with self.assertRaises(SystemExit):
                    self.replay(source)


if __name__ == '__main__':
    unittest.main()
