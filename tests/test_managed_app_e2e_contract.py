"""Linux-runnable contract tests for the managed Forge App E2E fixture.

The fixture itself (scripts/orchestrator/managed_app_e2e.py) only runs on
Windows CI, so its contract used to drift silently: the Forge renamed
analysisMode and retired the dedicated scope while the fixture still
asserted both. These tests pin the current contract on the fixture's
assertion helpers, so the next drift fails here first, on Linux.
"""
import importlib.util
import unittest
from pathlib import Path


def _load_fixture():
    root = Path(__file__).resolve().parents[1]
    path = root / 'scripts' / 'orchestrator' / 'managed_app_e2e.py'
    spec = importlib.util.spec_from_file_location('managed_app_e2e', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_FIXTURE = _load_fixture()


def _current_status():
    return {
        'autonomousExecution': False,
        'analysisAvailable': False,
        'analysisMode': 'gpt_via_ordax_mcp',
        'engine': 'passive-app',
    }


def _current_projects():
    return {'projects': []}


class ManagedAppE2eContractTests(unittest.TestCase):
    def test_fresh_profile_passes(self):
        _FIXTURE.assert_fresh_profile(_current_status(), _current_projects())

    def test_fresh_profile_rejects_old_analysis_mode(self):
        status = _current_status()
        status['analysisMode'] = 'gpt_via_forge_mcp'
        with self.assertRaisesRegex(RuntimeError, 'managed_fixture_state_mismatch'):
            _FIXTURE.assert_fresh_profile(status, _current_projects())

    def test_fresh_profile_rejects_seeded_project(self):
        projects = {'projects': [{'id': 'p1', 'name': 'OrdaX OS'}],
                    'projectScope': {'mode': 'dedicated'}}
        with self.assertRaisesRegex(RuntimeError, 'managed_fixture_state_mismatch'):
            _FIXTURE.assert_fresh_profile(_current_status(), projects)

    def test_fresh_profile_rejects_project_scope_in_status(self):
        status = _current_status()
        status['projectScope'] = {'mode': 'dedicated'}
        with self.assertRaisesRegex(RuntimeError, 'managed_fixture_state_mismatch'):
            _FIXTURE.assert_fresh_profile(status, _current_projects())

    def test_fresh_profile_rejects_active_engine(self):
        status = _current_status()
        status['autonomousExecution'] = True
        with self.assertRaisesRegex(RuntimeError, 'managed_fixture_state_mismatch'):
            _FIXTURE.assert_fresh_profile(status, _current_projects())

    def test_fresh_profile_rejects_non_dict_payloads(self):
        with self.assertRaisesRegex(RuntimeError, 'managed_fixture_state_mismatch'):
            _FIXTURE.assert_fresh_profile(None, _current_projects())
        with self.assertRaisesRegex(RuntimeError, 'managed_fixture_state_mismatch'):
            _FIXTURE.assert_fresh_profile(_current_status(), None)

    def test_renewed_profile_uses_renewal_reason(self):
        with self.assertRaisesRegex(RuntimeError, 'managed_fixture_renewal_mismatch'):
            _FIXTURE.assert_renewed_fresh_profile({'analysisMode': 'app_owned'}, {'projects': []})
        _FIXTURE.assert_renewed_fresh_profile(_current_status(), _current_projects())

    def test_product_status_passes_and_rejects_old_mode(self):
        _FIXTURE.assert_product_status(_current_status())
        status = _current_status()
        status['analysisMode'] = 'gpt_via_forge_mcp'
        with self.assertRaisesRegex(RuntimeError, 'managed_fixture_product_execution_mismatch'):
            _FIXTURE.assert_product_status(status)

    def test_product_status_rejects_missing_status(self):
        with self.assertRaisesRegex(RuntimeError, 'managed_fixture_product_execution_mismatch'):
            _FIXTURE.assert_product_status(None)


if __name__ == '__main__':
    unittest.main()
