"""Require native atomic credits cleanup before the generator writes any files."""
import ast
import sys
import unittest
from pathlib import Path


PATCHER = Path(__file__).resolve().parents[2] / 'cliproxyapi-pro-core/patches/apply_upstream_patches.py'
sys.path.insert(0, str(PATCHER.parent))
from antigravity_credits_contract import require_native_credits_recovery

EXECUTOR = Path('core/internal/runtime/executor/antigravity_executor_credits.go')
AUTH = Path('core/sdk/cliproxy/auth/antigravity_credits.go')
LEGACY = '''\tdefer unlock()
\t_, hadFailure := antigravityCreditsFailureByAuth.LoadAndDelete(key)
\tif hint, ok := cliproxyauth.GetAntigravityCreditsHintForAuth(auth); ok && hint.Known && !hint.Available {
\t\tif hadFailure || !cliproxyauth.IsAntigravityCreditsHintFresh(hint, time.Now()) {
\t\t\tcliproxyauth.SetAntigravityCreditsHintForAuth(auth, cliproxyauth.AntigravityCreditsHint{})
\t\t}
\t}
'''
NATIVE = '''func clearAntigravityCreditsFailureState(auth *cliproxyauth.Auth) {
\tif auth == nil || strings.TrimSpace(auth.ID) == "" {
\t\treturn
\t}
\tif client, homeMode, errClient := currentAntigravityKVClient(); homeMode {
\t\tclearAntigravityCreditsFailureStateHomeKV(auth, client, errClient)
\t\treturn
\t}
\tkey, unlock, current := lockAntigravityCreditsScope(auth)
\tif !current {
\t\treturn
\t}
\tdefer unlock()
\t_, hadFailure := antigravityCreditsFailureByAuth.LoadAndDelete(key)
\tif cliproxyauth.ClearAntigravityCreditsUnavailableHintForAuthChecked(auth, hadFailure) {
\t\tantigravityCreditsBalanceByAuth.Delete(key)
\t}
}
'''
AUTH_HELPER = '''func ClearAntigravityCreditsUnavailableHintForAuthChecked(auth *Auth, clearFresh bool) bool {
\tunlock, current := lockAntigravityCreditsHintScope(auth)
\tif !current {
\t\treturn false
\t}
\tdefer unlock()
\tscope := AntigravityCreditsScope(auth)
\thint, ok, err := getAntigravityCreditsHintRequired(context.Background(), auth.ID, scope)
\tif err != nil || !ok || !hint.Known || hint.Available {
\t\treturn false
\t}
\tif clearFresh || !IsAntigravityCreditsHintFresh(hint, time.Now()) {
\t\treturn setAntigravityCreditsHint(auth.ID, AntigravityCreditsHint{}, scope)
\t}
\treturn false
}
'''


class CreditsRecoveryPatchContractTest(unittest.TestCase):
    def setUp(self):
        tree = ast.parse(PATCHER.read_text())
        def assignment(node, name):
            return isinstance(node, ast.Assign) and any(
                isinstance(target, ast.Name) and target.id == name for target in node.targets)
        start = next(i for i, node in enumerate(tree.body) if assignment(node, 'antigravity_credits'))
        end = next(i for i, node in enumerate(tree.body[start:], start) if assignment(node, 'server_tunnel_test'))
        helpers = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == 'replace_once']
        self.operation = compile(ast.Module(body=tree.body[start:end], type_ignores=[]), str(PATCHER), 'exec')
        self.helpers = compile(ast.Module(body=helpers, type_ignores=[]), str(PATCHER), 'exec')

    def replay(self, executor, auth=''):
        source = {EXECUTOR: executor, AUTH: auth}
        self.pending, self.queued = {}, []
        env = {'Path': Path, 'ROOT': Path('core'), 'require_native_credits_recovery': require_native_credits_recovery,
               'read': lambda target: self.pending.get(target, source[target]),
               'write': lambda target, content: self.pending.__setitem__(target, content),
               'queue_go_source': self.queued.append}
        exec(self.helpers, env)
        exec(self.operation, env)
        return source | self.pending

    def test_native_atomic_implementations_remain_unchanged_without_legacy_sources(self):
        for clock in ('time.Now()', 'antigravityCreditsNow()'):
            with self.subTest(clock=clock):
                helper = AUTH_HELPER.replace('time.Now()', clock)
                result = self.replay(NATIVE, helper)
                self.assertEqual(result, {EXECUTOR: NATIVE, AUTH: helper})
                self.assertEqual(self.pending, {})
                self.assertEqual(self.queued, [])

    def test_unavailable_hint_check_in_another_function_is_allowed(self):
        reader = 'func creditsAvailable() bool {\n\tif ok && hint.Known && !hint.Available {\n\t\treturn false\n\t}\n\treturn true\n}\n'
        self.assertEqual(self.replay(reader + NATIVE, AUTH_HELPER)[EXECUTOR], reader + NATIVE)

    def test_unknown_mixed_or_partial_layouts_fail_without_writes_or_sources(self):
        for executor, auth in (
            ('', AUTH_HELPER), (LEGACY, ''), (NATIVE.replace('\tdefer unlock()', LEGACY + '\tdefer unlock()'), AUTH_HELPER),
            (NATIVE.replace('\tdefer unlock()', '\tif ok && hint.Known && !hint.Available {\n\t\treturn\n\t}\n\tdefer unlock()'), AUTH_HELPER),
            (NATIVE.replace('func clearAntigravityCreditsFailureState(', 'func anotherFunction('), AUTH_HELPER),
            (NATIVE + NATIVE, AUTH_HELPER), (LEGACY + LEGACY, ''),
            (LEGACY.replace('cliproxyauth.SetAntigravityCreditsHintForAuth', 'anotherSetter'), ''),
            (NATIVE.replace('clearAntigravityCreditsFailureStateHomeKV(auth, client, errClient)', ''), AUTH_HELPER),
            (NATIVE.replace('\t\tantigravityCreditsBalanceByAuth.Delete(key)\n', ''), AUTH_HELPER),
            (NATIVE, ''), (NATIVE, AUTH_HELPER + AUTH_HELPER),
            (NATIVE, AUTH_HELPER.replace('\tdefer unlock()\n', '')),
            (NATIVE, AUTH_HELPER.replace('time.Now()', 'anotherClock()')),
            (NATIVE, AUTH_HELPER.replace(' || hint.Available', '')),
        ):
            with self.subTest(executor=executor[:60], auth=auth[:60]):
                with self.assertRaises(SystemExit):
                    self.replay(executor, auth)
                self.assertEqual(self.pending, {})
                self.assertEqual(self.queued, [])


if __name__ == '__main__':
    unittest.main()
