import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class ManagementV125CustomizationTests(unittest.TestCase):
    def test_native_visual_config_is_not_projected_to_legacy_paths(self):
        source = (ROOT / 'apply_customizations.py').read_text()
        self.assertNotIn('patch_visual_config_layout', source)
        self.assertFalse((ROOT / 'overlay/src/utils/visualConfigLayout.ts').exists())
        contract = (ROOT.parent / 'scripts/validation/contracts/management-upstream-modified-files.txt').read_text()
        self.assertIn('src/hooks/useVisualConfig.ts', contract)
        self.assertEqual(source.count("'src/hooks/useVisualConfig.ts'"), 1)
        self.assertIn('document.toJS({ mapAsMap: true })', source)

    def test_connection_probe_uses_pro_transport_without_downgrading_credentials(self):
        source = (ROOT / 'overlay/src/pro/authFiles/connectionTestApi.ts').read_text()
        self.assertIn("proApiClient.post<AuthFileConnectionTestResponse>('/auth-files/test'", source)
        self.assertNotIn("apiClient.post<AuthFileConnectionTestResponse>('/auth-files/test'", source)
        self.assertIn('/credentials/models?name=', source)
        self.assertIn('&purpose=connection-test', source)
        generator = (ROOT / 'apply_customizations.py').read_text()
        self.assertNotIn("target / 'src/services/api/authFiles.ts'", generator)
        contract = (ROOT.parent / 'scripts/validation/contracts/management-upstream-modified-files.txt').read_text()
        self.assertNotIn('src/services/api/authFiles.ts', contract)
