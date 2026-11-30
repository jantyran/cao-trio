"""Exercise liveness against a temporary patched service and simulated herdr."""
import importlib.util
import asyncio
import atexit
import os
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

STATE = tempfile.TemporaryDirectory(prefix='pane-liveness-db-')
atexit.register(STATE.cleanup)
os.environ['CAO_HOME_DIR'] = STATE.name

ROOT = Path(__file__).resolve().parents[1]
PATCH = ROOT / 'patches/cao-2.5.4-herdr-pane-liveness.patch'
SOURCE = Path(importlib.util.find_spec('cli_agent_orchestrator').origin).parent / 'services/herdr_inbox_service.py'

class LivenessTest(unittest.TestCase):
    patched = True
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        target = Path(cls.tmp.name) / 'services/herdr_inbox_service.py'
        target.parent.mkdir()
        shutil.copy2(SOURCE, target)
        reverse = subprocess.run(['patch', '--dry-run', '-R', '--forward', '-F0', '-p1', '-i', str(PATCH)], cwd=cls.tmp.name, capture_output=True)
        if reverse.returncode == 0:
            subprocess.run(['patch', '--batch', '-R', '-F0', '-p1', '-i', str(PATCH)], cwd=cls.tmp.name, check=True, capture_output=True)
        if cls.patched:
            subprocess.run(['patch', '--batch', '-F0', '-p1', '-i', str(PATCH)], cwd=cls.tmp.name, check=True, capture_output=True)
        spec = importlib.util.spec_from_file_location('pane_liveness_test_service', target)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        cls.service_class = module.HerdrInboxService
        from cli_agent_orchestrator.clients import database
        database.init_db()

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def setUp(self):
        self.service = self.service_class()
        self.snapshot = {'workspaces': [{'workspace_id': 'w1', 'label': 'session'}, {'workspace_id': 'w2', 'label': 'other'}], 'tabs': [{'workspace_id': 'w1', 'label': 'leader'}], 'panes': [{'workspace_id': 'w1', 'label': 'worker'}, {'workspace_id': 'w2', 'label': 'elsewhere'}, {'workspace_id': 'w1'}]}
        self.response = None
        self.failure = None
        self.snapshot_calls = 0
        self.mock = patch('subprocess.run', side_effect=self.herdr)
        self.mock.start()
        self.addCleanup(self.mock.stop)

    def herdr(self, args, **kwargs):
        kind = args[-2:]
        if kind == ['api', 'snapshot']:
            self.snapshot_calls += 1
        fail = self.failure and (kind != ['api', 'snapshot'] or self.snapshot_calls > 1)
        if fail:
            if self.failure == 'rc':
                return subprocess.CompletedProcess(args, 1, '', 'failed')
            if self.failure == 'timeout':
                raise subprocess.TimeoutExpired(args, 10)
            if self.failure == 'json':
                return subprocess.CompletedProcess(args, 0, '{', '')
            if self.failure == 'shape':
                data = {'result': {'snapshot': {**self.snapshot, 'panes': {}}, 'tabs': self.snapshot['tabs'], 'panes': {}}}
                return subprocess.CompletedProcess(args, 0, json.dumps(data), '')
            if self.failure == 'workspace':
                data = {'result': {'snapshot': {**self.snapshot, 'panes': [{'label': 'worker'}]}, 'tabs': self.snapshot['tabs'], 'panes': [{'label': 'worker'}]}}
                return subprocess.CompletedProcess(args, 0, json.dumps(data), '')
        if self.response is not None:
            data = self.response
        elif kind == ['api', 'snapshot']:
            data = {'result': {'snapshot': self.snapshot}}
        elif kind == ['tab', 'list']:
            data = {'result': {'tabs': self.snapshot['tabs']}}
        else:
            data = {'result': {'panes': self.snapshot['panes']}}
        return subprocess.CompletedProcess(args, 0, json.dumps(data), '')

    def test_startup_and_reconcile_preserve_live_and_delete_closed(self):
        from cli_agent_orchestrator.clients import database
        for operation in ('_startup_db_cleanup', '_reconcile'):
            with self.subTest(operation=operation):
                self.service = self.service_class()
                for terminal_id in ('worker-id', 'closed-id', 'leader-id'):
                    if database.get_terminal_metadata(terminal_id):
                        database.delete_terminal(terminal_id)
                for terminal_id, label in (('worker-id', 'worker'), ('closed-id', 'closed'), ('leader-id', 'leader')):
                    database.create_terminal(terminal_id, 'session', label, 'codex')
                asyncio.run(getattr(self.service, operation)())
                self.assertIsNotNone(database.get_terminal_metadata('worker-id'))
                self.assertIsNotNone(database.get_terminal_metadata('leader-id'))
                self.assertIsNone(database.get_terminal_metadata('closed-id'))

    def exercise(self, operation, label='worker', failure=None, resolution=None):
        from cli_agent_orchestrator.clients import database
        from unittest.mock import Mock
        self.service = self.service_class()
        self.failure = failure
        self.snapshot_calls = 0
        database.create_terminal('case-id', 'session', label, 'codex')
        self.addCleanup(database.delete_terminal, 'case-id')
        if operation in ('stale', 'closed_event'):
            self.service._pane_to_terminal['old'] = 'case-id'
            self.service._terminal_to_pane['case-id'] = 'old'
        backend = Mock()
        backend.get_pane_id.return_value = 'new'
        if resolution == 'error':
            backend.get_pane_id.side_effect = RuntimeError('lookup failed')
        with patch('cli_agent_orchestrator.backends.registry.get_backend', return_value=backend), patch('cli_agent_orchestrator.services.terminal_service.delete_terminal', side_effect=lambda tid: database.delete_terminal(tid)):
            if operation == 'startup':
                asyncio.run(self.service._startup_db_cleanup())
            elif operation in ('reconcile', 'stale'):
                asyncio.run(self.service._reconcile())
            elif operation == 'cleanup':
                self.service._cleanup_closed_session('session')
            else:
                self.service._handle_lifecycle_event('pane.closed', {'pane_id': 'old'})
        exists = database.get_terminal_metadata('case-id') is not None
        if exists:
            database.delete_terminal('case-id')
        return exists

    def test_each_path_live_and_closed(self):
        for operation in ('startup', 'reconcile', 'stale', 'cleanup', 'closed_event'):
            for label, expected in (('worker', True), ('closed', False), ('leader', True)):
                with self.subTest(operation=operation, label=label):
                    self.assertEqual(self.exercise(operation, label), expected)

    def test_unknown_liveness_preserves_records(self):
        for operation in ('startup', 'reconcile', 'stale', 'cleanup', 'closed_event'):
            for failure in ('rc', 'timeout', 'json', 'shape', 'workspace'):
                with self.subTest(operation=operation, failure=failure):
                    self.assertTrue(self.exercise(operation, failure=failure))

    def test_other_workspace_does_not_keep_record(self):
        self.assertFalse(self.exercise('reconcile', label='elsewhere'))

    def test_stale_remap_and_failed_lookup(self):
        self.assertTrue(self.exercise('stale'))
        self.assertEqual(self.service._terminal_to_pane['case-id'], 'new')
        self.assertTrue(self.exercise('stale', resolution='error'))
        self.assertEqual(self.service._terminal_to_pane['case-id'], 'old')

    def test_live_pane_is_scoped_and_included(self):
        self.assertEqual(self.service._fresh_live_tab_labels_for_session('session'), {'leader', 'worker'})
        self.assertIn('worker', self.service._live_tab_labels())
        self.assertNotIn('elsewhere', self.service._fresh_live_tab_labels_for_session('session'))

    def test_labeled_pane_requires_workspace(self):
        for workspace in (None, '', 3):
            with self.subTest(workspace=workspace):
                self.snapshot['panes'] = [{'workspace_id': workspace, 'label': 'worker'}]
                self.assertIsNone(self.service._fresh_live_tab_labels_for_session('session'))
                self.assertIsNone(self.service._live_tab_labels())

    def test_stale_live_pane_resolution_error_retains_row_and_mapping(self):
        from cli_agent_orchestrator.clients import database
        from unittest.mock import Mock
        database.create_terminal('stale-id', 'session', 'worker', 'codex')
        self.addCleanup(database.delete_terminal, 'stale-id')
        self.service._pane_to_terminal['old'] = 'stale-id'
        self.service._terminal_to_pane['stale-id'] = 'old'
        backend = Mock()
        backend.get_pane_id.side_effect = RuntimeError('lookup failed')
        with patch('cli_agent_orchestrator.backends.registry.get_backend', return_value=backend):
            asyncio.run(self.service._reconcile())
        self.assertIsNotNone(database.get_terminal_metadata('stale-id'))
        self.assertEqual(self.service._pane_to_terminal.get('old'), 'stale-id')
        self.assertEqual(self.service._terminal_to_pane.get('stale-id'), 'old')

    def test_stale_closed_pane_is_deleted_by_stale_path(self):
        from cli_agent_orchestrator.clients import database
        from unittest.mock import Mock
        database.create_terminal('stale-id', 'session', 'worker', 'codex')
        self.addCleanup(database.delete_terminal, 'stale-id')
        self.service._pane_to_terminal['old'] = 'stale-id'
        self.service._terminal_to_pane['stale-id'] = 'old'
        backend = Mock()
        original = self.herdr
        def omit_pane(args, **kwargs):
            if args[-2:] == ['pane', 'list']:
                return subprocess.CompletedProcess(args, 0, json.dumps({'result': {'panes': []}}), '')
            return original(args, **kwargs)
        with patch('subprocess.run', side_effect=omit_pane), \
             patch('cli_agent_orchestrator.backends.registry.get_backend', return_value=backend), \
             patch('cli_agent_orchestrator.services.terminal_service.delete_terminal', side_effect=lambda tid: database.delete_terminal(tid)):
            asyncio.run(self.service._reconcile())
        self.assertIsNone(database.get_terminal_metadata('stale-id'))
        self.assertNotIn('old', self.service._pane_to_terminal)
        self.assertNotIn('stale-id', self.service._terminal_to_pane)
        backend.get_pane_id.assert_not_called()

    def test_list_failure_logs_kind_rc_and_stderr(self):
        original = self.herdr
        def fail_pane(args, **kwargs):
            if args[-2:] == ['pane', 'list']:
                return subprocess.CompletedProcess(args, 7, '', 'pane failure')
            return original(args, **kwargs)
        with patch('subprocess.run', side_effect=fail_pane), self.assertLogs(level='WARNING') as logs:
            self.assertIsNone(self.service._live_tab_labels())
        self.assertIn('pane list failed (rc=7): pane failure', ' '.join(logs.output))

    def test_invalid_result_shape_fails_closed(self):
        self.response = {'result': []}
        with self.assertLogs(level='WARNING'):
            self.assertIsNone(self.service._live_tab_labels())

    def test_malformed_panes_fail_closed(self):
        for panes in (None, {}, [3], [{'workspace_id': 'w1', 'label': 2}]):
            with self.subTest(panes=panes):
                self.snapshot['panes'] = panes
                self.assertIsNone(self.service._fresh_live_tab_labels_for_session('session'))
                self.assertIsNone(self.service._live_tab_labels())

class BeforeLivenessTest(unittest.TestCase):
    setUpClass = classmethod(LivenessTest.setUpClass.__func__)
    tearDownClass = classmethod(LivenessTest.tearDownClass.__func__)
    setUp = LivenessTest.setUp
    herdr = LivenessTest.herdr
    exercise = LivenessTest.exercise
    patched = False

    def test_before_deletes_live_pane_record(self):
        self.assertFalse(self.exercise('reconcile'))

if __name__ == '__main__':
    unittest.main()
