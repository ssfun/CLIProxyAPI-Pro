"""Reject a retired credits fixture only after recognizing native scoped waits."""
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


CORE = Path(__file__).with_name('core.sh')
PREFIX = 'func TestAntigravityManagerExecuteAndStream_ToppedUpCredits'
OLD = PREFIX + 'RecoverDuringQuotaCooldown(t *testing.T) {\n'
NEW = PREFIX + 'DoNotBypassQuotaCooldown(t *testing.T) {\n'
KEY = '\t\t\trefreshKey := antigravityCreditsRefreshKey(registered)\n'
WAIT = '\t\t\tif value, ok := antigravityCreditsHintRefreshByID.Load(refreshKey); ok {\n\t\t\t}\n'
# Both the initial denial and the post-top-up call must assert one total request.
COOLDOWN = (
    '\t\t\texec.updateAntigravityCreditsBalance(context.Background(), registered, "token")\n'
    '\t\t\tif loadCodeAssistCalls.Load() != callsBeforeTopUp+1 {\n\t\t\t}\n'
    '\t\t\tif errRun := run(context.Background()); errRun == nil ||\n'
    '\t\t\t\t!strings.Contains(errRun.Error(), "model_cooldown") || !strings.Contains(errRun.Error(), "Insufficient Google One AI credits balance.") {\n\t\t\t}\n'
) + '\t\t\tif got := generateCalls.Load(); got != 1 {\n\t\t\t}\n' * 2


class CreditsRefreshFixtureTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        source = CORE.read_text()
        marker = 'python3 - "${source_root}/internal/runtime/executor/antigravity_executor_credits_test.go" <<\'PY\'\n'
        if source.count(marker) != 1:
            raise AssertionError('expected one native credits fixture guard')
        cls.guard = source.split(marker, 1)[1].split('\nPY\n', 1)[0]

    def check(self, source):
        with tempfile.TemporaryDirectory() as temporary:
            target = Path(temporary) / 'credits_test.go'
            target.write_text(source)
            result = subprocess.run([sys.executable, '-', str(target)], input=self.guard,
                                    capture_output=True, text=True)
            self.assertEqual(target.read_text(), source)
            return result.returncode

    def test_both_known_scoped_layouts(self):
        self.assertEqual(self.check(OLD + KEY + WAIT * 3 + '}\n'), 0)
        self.assertEqual(self.check(NEW + KEY + WAIT + COOLDOWN + '}\n'), 0)

    def test_unscoped_unknown_and_ambiguous_layouts_are_not_retired(self):
        old = OLD + KEY + WAIT * 3 + '}\n'
        new = NEW + KEY + WAIT + COOLDOWN + '}\n'
        for source in (
            '', old + new, old + old, new + new,
            old.replace('Load(refreshKey)', 'Load(authID)', 1),
            new.replace('Load(refreshKey)', 'Load(authID)', 1),
            old.replace(KEY, ''), new.replace(KEY, ''),
            old.replace(WAIT, '', 1), new.replace(WAIT, '', 1),
            new + WAIT,
            new.replace('exec.updateAntigravityCreditsBalance', 'exec.otherRefresh'),
            new.replace('"model_cooldown"', '"another_error"'),
            new.replace('callsBeforeTopUp+1', 'callsBeforeTopUp'),
            new.replace('if got := generateCalls.Load(); got != 1 {', '', 1),
        ):
            with self.subTest(source=source[:100]):
                self.assertNotEqual(self.check(source), 0)


if __name__ == '__main__':
    unittest.main()
