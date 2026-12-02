"""Native Antigravity recovery checks shared by patch preflight and its HTTP gate."""
import re


def go_function(source, name):
    # These gofmt declarations end at a closing brace in column zero.
    functions = re.findall(rf'^func {re.escape(name)}\([^\n]*\{{\n.*?^\}}$', source, re.MULTILINE | re.DOTALL)
    if len(functions) != 1:
        raise SystemExit(f'unsupported credits recovery layout: expected one {name} function, found {len(functions)}')
    return functions[0]


def require_native_credits_recovery(source):
    body = go_function(source, 'clearAntigravityCreditsFailureState')
    home = ('\tif client, homeMode, errClient := currentAntigravityKVClient(); homeMode {\n'
            '\t\tclearAntigravityCreditsFailureStateHomeKV(auth, client, errClient)\n\t\treturn\n\t}\n')
    clear = ('\tif cliproxyauth.ClearAntigravityCreditsUnavailableHintForAuthChecked(auth, hadFailure) {\n'
             '\t\tantigravityCreditsBalanceByAuth.Delete(key)\n\t}\n')
    if (body.count(home) != 1 or body.count(clear) != 1
            or 'ok && hint.Known && !hint.Available {' in body
            or 'SetAntigravityCreditsHintForAuth(auth, cliproxyauth.AntigravityCreditsHint{})' in body
            or 'CompareAndSwapAntigravityCreditsHintForAuth' in body):
        raise SystemExit('unsupported credits recovery layout in clearAntigravityCreditsFailureState')
