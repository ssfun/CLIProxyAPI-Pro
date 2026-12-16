"""Count actual upstream calls across the supported auth execution layouts."""
import ast
import unittest
from pathlib import Path


PATCHER = Path(__file__).resolve().parents[2] / 'cliproxyapi-pro-core/patches/apply_upstream_patches.py'


def initial_attempt(method, guarded):
    source = '\t\t\tvar preRefreshExecErr error\n'
    if guarded:
        source += (
            '\t\t\tvar resp cliproxyexecutor.Response\n'
            '\t\t\terrExec := errIntercept\n'
            '\t\t\tif errExec == nil {\n'
            f'\t\t\t\tresp, errExec = executor.{method}(execCtx, auth, execReq, execOpts)\n'
            '\t\t\t}\n'
        )
    else:
        source += f'\t\t\tresp, errExec := executor.{method}(execCtx, auth, execReq, execOpts)\n'
    return source + '\t\t\tsyncActiveAuth()\n'


def upstream(guarded):
    source = ''
    for method in ('Execute', 'CountTokens'):
        source += (
            f'// Initial {method} invocation.\n'
            '\t\t\texecCtx = refreshExecCtx(withUpstreamAttemptProvider(syncMetadataSessionToContext(execCtx, execOpts.Metadata), provider))\n'
            '\t\t\texecutionSeq := m.nextExecutionSeq()\n'
            '\t\t\tstartExec := time.Now()\n'
            + initial_attempt(method, guarded)
            + '\t\t\terrExec = markUpstreamExecutionAttemptFromContext(execCtx, errExec)\n'
            '\t\t\terrExec = markAttemptProvider(errExec, provider)\n'
        )
    return source


STREAM_SETUP = '''\t\tvar cancelAttempt context.CancelFunc
\t\tvar attemptCleaned bool
\t\tstartAttempt := func(parent context.Context) context.Context {
\t\t\tif cancelAttempt != nil {
\t\t\t\tcancelAttempt()
\t\t\t}
\t\t\tvar attemptCtx context.Context
\t\t\tattemptCtx, cancelAttempt = context.WithCancel(parent)
\t\t\tattemptCtx = m.withExecutionAuthRefresh(attemptCtx, executionAuthRefreshOptions{
\t\t\t\tephemeral: ephemeralResult,
\t\t\t\tonAuthUpdated: func(updated *Auth) {
\t\t\t\t\tif updated != nil {
\t\t\t\t\t\tactiveAuth.Store(updated.Clone())
\t\t\t\t\t}
\t\t\t\t},
\t\t\t})
\t\t\tattemptCleaned = false
\t\t\treturn attemptCtx
\t\t}
'''
STREAM_RETRIES = '''\t\t\t\t\tattemptCtx = startAttempt(execCtx)
\t\t\t\t\tstartRetry := time.Now()
\t\t\t\t\tstreamResult, errStream = executor.ExecuteStream(attemptCtx, auth, execReq, execOpts)
\t\t\t\t\tsyncActiveAuth()
\t\t\t\t\tattemptCtx = startAttempt(execCtx)
\t\t\t\t\tstartRetry := time.Now()
\t\t\t\t\tretryStream, retryErr := executor.ExecuteStream(attemptCtx, auth, execReq, execOpts)
\t\t\t\t\tsyncActiveAuth()
'''


def stream_upstream(guarded, *, timed=False):
    initial = '\t\tattemptCtx := startAttempt(execCtx)\n\t\tstartStream := time.Now()\n'
    retries = STREAM_RETRIES
    if timed:
        initial += '\t\tattemptStart := startStream\n'
        retries = retries.replace('startRetry := time.Now()\n',
                                  'startRetry := time.Now()\n\t\t\t\t\tattemptStart = startRetry\n')
    if guarded:
        initial += (
            '\t\tvar streamResult *cliproxyexecutor.StreamResult\n'
            '\t\terrStream := errIntercept\n'
            '\t\tif errStream == nil {\n'
            '\t\t\tstreamResult, errStream = executor.ExecuteStream(attemptCtx, auth, execReq, execOpts)\n'
            '\t\t}\n'
        )
    else:
        initial += '\t\tstreamResult, errStream := executor.ExecuteStream(attemptCtx, auth, execReq, execOpts)\n'
    return STREAM_SETUP + initial + '\t\tsyncActiveAuth()\n' + retries


class AuthAttemptPatchContractTest(unittest.TestCase):
    def setUp(self):
        tree = ast.parse(PATCHER.read_text())
        operations = [node for node in tree.body if isinstance(node, ast.For)
                      and isinstance(node.target, ast.Name) and node.target.id == 'attempt_method']
        self.assertEqual(len(operations), 1)
        helpers = [node for node in tree.body if isinstance(node, ast.FunctionDef)
                   and node.name == 'replace_once']
        self.operation = compile(ast.Module(body=operations, type_ignores=[]), str(PATCHER), 'exec')
        self.helpers = compile(ast.Module(body=helpers, type_ignores=[]), str(PATCHER), 'exec')

    def replay(self, source):
        pending = {}
        path = Path('conductor_execution.go')
        env = {'Path': Path, 'auth_conductor': path,
               'read': lambda target: pending.get(target, source),
               'write': lambda target, content: pending.__setitem__(target, content)}
        exec(self.helpers, env)
        exec(self.operation, env)
        return pending.get(path, source)

    def test_direct_layout_keeps_calls_and_auth_refresh(self):
        source = upstream(guarded=False)
        patched = self.replay(source)
        self.assertEqual(patched.count('coreusage.NextAttemptContext(execCtx)'), 2)
        for method in ('Execute', 'CountTokens'):
            self.assertIn(
                '\t\t\texecCtx = coreusage.NextAttemptContext(execCtx)\n'
                f'\t\t\tresp, errExec := executor.{method}(execCtx, auth, execReq, execOpts)\n'
                '\t\t\tsyncActiveAuth()\n', patched,
            )
        self.assertEqual(patched.replace('\t\t\texecCtx = coreusage.NextAttemptContext(execCtx)\n', ''), source)
        self.assertEqual(self.replay(patched), patched)

    def test_route_failure_guard_allocates_attempt_only_when_executor_runs(self):
        source = upstream(guarded=True)
        patched = self.replay(source)
        self.assertEqual(patched.count('coreusage.NextAttemptContext(execCtx)'), 2)
        for method in ('Execute', 'CountTokens'):
            self.assertIn(
                '\t\t\terrExec := errIntercept\n'
                '\t\t\tif errExec == nil {\n'
                '\t\t\t\texecCtx = coreusage.NextAttemptContext(execCtx)\n'
                f'\t\t\t\tresp, errExec = executor.{method}(execCtx, auth, execReq, execOpts)\n'
                '\t\t\t}\n'
                '\t\t\tsyncActiveAuth()\n', patched,
            )
        self.assertEqual(patched.replace('\t\t\t\texecCtx = coreusage.NextAttemptContext(execCtx)\n', ''), source)
        self.assertEqual(self.replay(patched), patched)

    def test_unknown_or_ambiguous_layout_fails(self):
        direct = upstream(guarded=False)
        guarded = upstream(guarded=True)
        patched = self.replay(guarded)
        for source in (
            '', direct + direct, guarded + guarded, direct + guarded,
            patched + patched, patched + guarded,
            guarded.replace('if errExec == nil {', 'if errIntercept == nil {'),
            guarded.replace('\t\t\tsyncActiveAuth()\n', ''),
            guarded.replace('var preRefreshExecErr error', 'var previousError error'),
            guarded.replace('\t\t\tif errExec == nil {\n',
                            '\t\t\texecCtx = coreusage.NextAttemptContext(execCtx)\n\t\t\tif errExec == nil {\n'),
        ):
            with self.subTest(source=source[:80]):
                with self.assertRaises(SystemExit):
                    self.replay(source)


class AuthStreamAttemptPatchContractTest(unittest.TestCase):
    def setUp(self):
        tree = ast.parse(PATCHER.read_text())
        start = next(i for i, node in enumerate(tree.body) if isinstance(node, ast.Assign)
                     and any(isinstance(target, ast.Name) and target.id == 'direct_stream_attempt' for target in node.targets))
        end = next(i for i, node in enumerate(tree.body[start:], start)
                   if isinstance(node, ast.Expr) and isinstance(node.value, ast.Call)
                   and isinstance(node.value.func, ast.Name) and node.value.func.id == 'replace_all_exact') + 1
        helpers = [node for node in tree.body if isinstance(node, ast.FunctionDef)
                   and node.name == 'replace_all_exact']
        self.operation = compile(ast.Module(body=tree.body[start:end], type_ignores=[]), str(PATCHER), 'exec')
        self.helpers = compile(ast.Module(body=helpers, type_ignores=[]), str(PATCHER), 'exec')

    def replay(self, source):
        pending = {}
        path = Path('conductor_stream.go')
        self.queued = []
        env = {'Path': Path, 'auth_conductor_stream': path,
               'read': lambda target: pending.get(target, source),
               'write': lambda target, content: pending.__setitem__(target, content),
               'queue_go_source': self.queued.append}
        exec(self.helpers, env)
        exec(self.operation, env)
        return pending.get(path, source)

    def test_direct_layout_keeps_all_three_attempts(self):
        source = stream_upstream(guarded=False)
        patched = self.replay(source)
        self.assertEqual(patched.count('context.WithCancel(coreusage.NextAttemptContext(parent))'), 1)
        self.assertEqual(patched.replace('coreusage.NextAttemptContext(parent)', 'parent'), source)
        self.assertEqual(self.queued, [])
        self.assertEqual(self.replay(patched), patched)

    def test_guarded_layout_preserves_cancel_refresh_and_retry_contexts(self):
        conditional_counter = ('\t\t\tif errIntercept == nil {\n'
                               '\t\t\t\tparent = coreusage.NextAttemptContext(parent)\n'
                               '\t\t\t}\n')
        for timed in (False, True):
            with self.subTest(timed=timed):
                source = stream_upstream(guarded=True, timed=timed)
                patched = self.replay(source)
                self.assertEqual(patched.count(conditional_counter), 1)
                self.assertLess(patched.index(conditional_counter), patched.index('context.WithCancel(parent)'))
                self.assertLess(patched.index('context.WithCancel(parent)'), patched.index('m.withExecutionAuthRefresh('))
                self.assertEqual(patched.replace(conditional_counter, ''), source)
                self.assertEqual(self.queued, ['sdk/cliproxy/auth/conductor_route_attempt_pro_test.go'])
                self.assertEqual(self.replay(patched), patched)

    def test_inconsistent_stream_attempt_timing_fails(self):
        timed = stream_upstream(guarded=True, timed=True)
        retry = '\t\t\t\t\tattemptStart = startRetry\n'
        for source in (
            timed.replace('\t\tattemptStart := startStream\n', ''),
            timed.replace(retry, '', 1),
            timed.replace(retry, retry + retry, 1),
            timed.replace(retry, '\t\t\t\t\tattemptStart = startStream\n'),
            timed.replace(retry, '', 1) + retry,
        ):
            with self.subTest(source=source):
                with self.assertRaises(SystemExit):
                    self.replay(source)

    def test_unknown_partial_or_extra_stream_attempt_fails(self):
        direct = stream_upstream(guarded=False)
        guarded = stream_upstream(guarded=True)
        for source in (
            '', direct + guarded, guarded + guarded,
            guarded.replace('errStream := errIntercept', 'errStream := anotherError'),
            guarded.replace('m.withExecutionAuthRefresh(', 'm.unknownRefresh('),
            guarded.replace('context.WithCancel(parent)', 'context.WithCancel(coreusage.NextAttemptContext(parent))'),
            guarded.replace(STREAM_RETRIES, ''),
            guarded + '\t\tattemptCtx = startAttempt(execCtx)\n',
            guarded + '\t\t_, _ = executor.ExecuteStream(attemptCtx, auth, execReq, execOpts)\n',
        ):
            with self.subTest(source=source[:80]):
                with self.assertRaises(SystemExit):
                    self.replay(source)


if __name__ == '__main__':
    unittest.main()
