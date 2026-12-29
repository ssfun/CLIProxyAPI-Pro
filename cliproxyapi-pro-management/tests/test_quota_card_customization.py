import importlib.util
import tempfile
import unittest
from pathlib import Path


MODULE_PATH = Path(__file__).resolve().parents[1] / 'apply_customizations.py'
SPEC = importlib.util.spec_from_file_location('apply_customizations', MODULE_PATH)
assert SPEC and SPEC.loader
CUSTOMIZATIONS = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(CUSTOMIZATIONS)


QUOTA_CARD_SOURCE = """import { getQuotaDisplayName } from '@/utils/quota/identity';
        ) : quota && !retainedClaudeUsage ? (
          <adapter.Body
            quota={quota}
            classes={quotaClasses}
            planItems={claudePlanItems}
            afterPlan={entry.type === 'codex' ? codexAfterPlan : claudeAfterPlan}
          />
        ) : !retainedClaudeUsage ? (
        {loading && retainedClaudeUsage && <div role="status">Loading</div>}
        {retainedClaudeUsage && quota && (
          <adapter.Body
            quota={quota}
            classes={quotaClasses}
            planItems={claudePlanItems}
            afterPlan={claudeAfterPlan}
          />
        )}
"""

AUTH_FILE_QUOTA_SECTION_SOURCE = """import { bindQuotaClasses } from '@/features/quota/types';
      ) : quota && !retainedClaudeUsage ? (
        <adapter.Body quota={quota} classes={compactQuotaClasses} />
      ) : !retainedClaudeUsage ? (
      {retainedClaudeUsage && quota && <adapter.Body quota={quota} classes={compactQuotaClasses} />}
"""


QUOTA_ACTIONS_SOURCE = """import { getStatusFromError } from '@/utils/quota';

export function useQuotaActions() {
  const refresh = () => adapter.buildSuccessState(data);
  const reset = () => adapter.buildSuccessState(data);
  return { refresh, reset };
}
"""

QUOTA_BATCH_SOURCE = """import { getStatusFromError } from '@/utils/quota';

export function useQuotaBatchLoader() {
  return adapter.buildSuccessState(result.data);
}
"""


class QuotaCardCustomizationTest(unittest.TestCase):
    def setUp(self) -> None:
        CUSTOMIZATIONS._writes.clear()

    def test_preserves_native_plan_slots_and_guards(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            target = Path(temp_dir)
            card = target / 'src/features/quota/components/QuotaCard.tsx'
            auth = target / 'src/features/authFiles/components/AuthFileQuotaSection.tsx'
            for path, source in ((card, QUOTA_CARD_SOURCE), (auth, AUTH_FILE_QUOTA_SECTION_SOURCE)):
                path.parent.mkdir(parents=True)
                path.write_text(source)
            CUSTOMIZATIONS.patch_quota_cards_latest(target)
            CUSTOMIZATIONS.flush_writes()
            for path in (card, auth):
                source = path.read_text()
                self.assertEqual(source.count('<adapter.Body'), 2)
                self.assertEqual(source.count('<QuotaCachedTime '), 2)
                self.assertIn(') : quota && !retainedClaudeUsage ? (', source)
                self.assertIn('{retainedClaudeUsage && quota && (', source)
            normal, retained = card.read_text().split('{retainedClaudeUsage && quota && (')
            self.assertIn("afterPlan={entry.type === 'codex' ? codexAfterPlan : claudeAfterPlan}", normal)
            self.assertIn('afterPlan={claudeAfterPlan}', retained)
            self.assertNotIn('codexAfterPlan', retained)
            self.assertEqual(card.read_text().count('planItems={claudePlanItems}'), 2)
            self.assertIn('{loading && retainedClaudeUsage && <div role="status">Loading</div>}', normal)

    def test_rejects_changed_card_layout_before_flush(self) -> None:
        for which in ('card', 'auth'):
            for token, replacement in (
                ('<adapter.Body', ''), ('<adapter.Body', '<adapter.Body <adapter.Body'),
                ('quota={quota}', 'quota={other}'), ('retainedClaudeUsage && quota &&', 'retainedClaudeUsage &&'),
                (') : quota && !retainedClaudeUsage', ') : quota'),
            ):
                with self.subTest(component=which, token=token), tempfile.TemporaryDirectory() as tmp:
                    CUSTOMIZATIONS._writes.clear()
                    target = Path(tmp)
                    originals = {}
                    for key, relative, source in (
                        ('card', 'quota/components/QuotaCard.tsx', QUOTA_CARD_SOURCE),
                        ('auth', 'authFiles/components/AuthFileQuotaSection.tsx', AUTH_FILE_QUOTA_SECTION_SOURCE),
                    ):
                        path = target / 'src/features' / relative
                        path.parent.mkdir(parents=True)
                        if key == which:
                            source = source.replace(token, replacement, 1)
                        path.write_text(source)
                        originals[path] = source
                    with self.assertRaises(RuntimeError):
                        CUSTOMIZATIONS.patch_quota_cards_latest(target)
                    for path, source in originals.items():
                        self.assertEqual(path.read_text(), source)

    def test_adds_cached_time_to_quota_renderers(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            target = Path(temp_dir)
            quota_dir = target / 'src/features/quota/components'
            auth_dir = target / 'src/features/authFiles/components'
            quota_dir.mkdir(parents=True)
            auth_dir.mkdir(parents=True)
            quota_path = quota_dir / 'QuotaCard.tsx'
            auth_path = auth_dir / 'AuthFileQuotaSection.tsx'
            quota_path.write_text(QUOTA_CARD_SOURCE)
            auth_path.write_text(AUTH_FILE_QUOTA_SECTION_SOURCE)

            CUSTOMIZATIONS.patch_quota_cards_latest(target)
            CUSTOMIZATIONS.flush_writes()

            quota_source = quota_path.read_text()
            auth_source = auth_path.read_text()
            self.assertIn("import { QuotaCachedTime } from '@/pro/modules/quota';", quota_source)
            self.assertIn('<QuotaCachedTime quotaStatus={status} cachedAt={quota.cachedAt} />', quota_source)
            self.assertIn("import { QuotaCachedTime } from '@/pro/modules/quota';", auth_source)
            self.assertIn("<QuotaCachedTime quotaStatus={quotaStatus} cachedAt={'cachedAt' in quota ? quota.cachedAt : undefined} />", auth_source)

            CUSTOMIZATIONS.patch_quota_cards_latest(target)
            CUSTOMIZATIONS.flush_writes()
            self.assertEqual(quota_source, quota_path.read_text())
            self.assertEqual(auth_source, auth_path.read_text())

    def test_timestamps_success_states_at_adapter_registry_without_changing_hooks(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            target = Path(temp_dir)
            hooks_dir = target / 'src/features/quota/hooks'
            hooks_dir.mkdir(parents=True)
            actions_path = hooks_dir / 'useQuotaActions.ts'
            batch_path = hooks_dir / 'useQuotaBatchLoader.ts'
            providers_path = target / 'src/features/quota/providers/index.ts'
            providers_path.parent.mkdir(parents=True)
            providers_path.write_text("import { useQuotaStore } from '@/stores';\n\nexport const QUOTA_ADAPTERS = {};\n\nexport type QuotaMapUpdater = (\n")
            actions_path.write_text(QUOTA_ACTIONS_SOURCE)
            batch_path.write_text(QUOTA_BATCH_SOURCE)

            CUSTOMIZATIONS.patch_quota_success_timestamps(target)
            CUSTOMIZATIONS.flush_writes()

            actions = actions_path.read_text()
            batch = batch_path.read_text()
            providers = providers_path.read_text()
            self.assertEqual(QUOTA_ACTIONS_SOURCE, actions)
            self.assertEqual(QUOTA_BATCH_SOURCE, batch)
            self.assertIn("import { withQuotaCachedAt } from '@/pro/shared/quotaState';", providers)
            self.assertIn('for (const adapter of Object.values(QUOTA_ADAPTERS))', providers)
            self.assertIn('adapter.buildSuccessState = (data) => withQuotaCachedAt(buildSuccessState(data));', providers)
            self.assertNotIn("providers/antigravity/data", providers)

            CUSTOMIZATIONS.patch_quota_success_timestamps(target)
            CUSTOMIZATIONS.flush_writes()
            self.assertEqual(actions, actions_path.read_text())
            self.assertEqual(batch, batch_path.read_text())
            self.assertEqual(providers, providers_path.read_text())


if __name__ == '__main__':
    unittest.main()
