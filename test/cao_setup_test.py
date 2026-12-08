#!/usr/bin/env python3
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import tomllib
import socket
import pwd
import unittest
from unittest import mock
import importlib.machinery
import importlib.util
import io
from contextlib import redirect_stdout

ROOT = Path(__file__).resolve().parents[1]

class SetupTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        base = Path(self.temp.name)
        self.repo = base / 'repo'
        (self.repo / 'bin').mkdir(parents=True)
        shutil.copy(ROOT / 'bin/cao-setup', self.repo / 'bin/cao-setup')
        shutil.copytree(ROOT / 'codex', self.repo / 'codex')
        shutil.copy(ROOT / 'local.env.example', self.repo / 'local.env.example')
        self.home = base / 'home'
        self.home.mkdir()
        self.stubs = base / 'stubs'
        self.stubs.mkdir()
        for name in ('codex', 'git'):
            path = self.stubs / name
            path.write_text('#!/bin/sh\nexit 0\n')
            path.chmod(0o755)
        self.env = {**os.environ, 'HOME': str(self.home), 'PATH': str(self.stubs)}
        account = pwd.getpwuid(os.getuid())
        name = account.pw_gecos.split(',')[0]
        self.candidates = list(dict.fromkeys(filter(None, [socket.gethostname(), name if name.casefold() != account.pw_name.casefold() else ''])))

    def run_setup(self, answers, *args):
        result = subprocess.run([sys.executable, str(self.repo / 'bin/cao-setup'), *args], input='\n'.join(answers) + '\n', text=True, capture_output=True, env=self.env)
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        return result.stdout

    def test_dry_run_does_not_write(self):
        out = self.run_setup([''] * 20, '--dry-run')
        self.assertFalse((self.repo / 'local.env').exists())
        self.assertFalse((self.repo / 'local').exists())
        self.assertIn('CAO_DEV_ROOT', out)
        self.assertIn('codex_sol_lead', out)
        self.assertNotIn('claude_opus_lead)', out)
        self.assertNotIn('agy_opus_lead)', out)

    def test_create_reject_paths_and_deduplicate(self):
        extra = self.home / 'workspace'
        answers = ['', '', 'y', '/', str(self.home), str(extra), '', 'y'] + ['n'] * len(self.candidates) + ['word', 'word', '', 'y']
        out = self.run_setup(answers)
        self.assertEqual(out.count('指定できません'), 2)
        self.assertIn('CAO_DEV_LEAD=codex_sol_lead', (self.repo / 'local.env').read_text())
        config = tomllib.loads((self.repo / 'local/codex/cao.config.toml').read_text())
        common = tomllib.loads((self.repo / 'codex/cao.config.toml').read_text())
        self.assertEqual(config['sandbox_workspace_write']['writable_roots'], [str(extra)])
        self.assertTrue(common.items() <= config.items())
        self.assertEqual((self.repo / 'local/privacy-denylist.txt').read_text(), 'word\n')

    def test_decline_changes_and_leave_external_link(self):
        envfile = self.repo / 'local.env'
        envfile.write_text('CAO_DEV_ROOT=/old\n')
        codexdir = self.home / '.codex'
        codexdir.mkdir()
        link = codexdir / 'cao.config.toml'
        external = self.home / 'external'
        external.write_text('external')
        link.symlink_to(external)
        answers = ['/new', '', 'n', str(self.home / 'other'), '', 'y'] + ['n'] * len(self.candidates) + ['']
        out = self.run_setup(answers)
        self.assertEqual(envfile.read_text(), 'CAO_DEV_ROOT=/old\n')
        self.assertEqual(link.resolve(), external)
        self.assertIn('./install.sh', out)

    def load_setup(self):
        loader = importlib.machinery.SourceFileLoader('cao_setup', str(self.repo / 'bin/cao-setup'))
        module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
        loader.exec_module(module)
        module.HOME = self.home
        return module

    def test_existing_temporary_link_is_preserved(self):
        setup = self.load_setup()
        codexdir = self.home / '.codex'
        codexdir.mkdir()
        link = codexdir / 'cao.config.toml'
        link.symlink_to(self.repo / 'codex/cao.config.toml')
        temp = codexdir / 'cao.config.toml.tmp-12345'
        temp.write_text('keep')
        with mock.patch.object(setup.os, 'getpid', return_value=12345), mock.patch('sys.argv', ['cao-setup']), mock.patch('builtins.input', side_effect=['', '', 'n', str(self.home / 'work'), '', 'y']), redirect_stdout(io.StringIO()):
            with self.assertRaises(FileExistsError):
                setup.main()
        self.assertEqual(temp.read_text(), 'keep')

    def test_existing_roots_are_normalized_and_unsafe_roots_removed(self):
        local = self.repo / 'local/codex/cao.config.toml'
        local.parent.mkdir(parents=True)
        local.write_text('[sandbox_workspace_write]\nwritable_roots = ["/", "~", "~/work/../safe"]\n')
        out = self.run_setup(['', '', 'n', '', '', 'y'] + ['n'] * len(self.candidates) + [''])
        roots = tomllib.loads(local.read_text())['sandbox_workspace_write']['writable_roots']
        self.assertEqual(roots, [str(self.home / 'safe')])
        self.assertIn('警告', out)

    def test_name_candidate_default_and_username_duplicate(self):
        setup = self.load_setup()
        account = mock.Mock(pw_name='sample', pw_gecos='Sample')
        with mock.patch.object(setup.pwd, 'getpwuid', return_value=account), mock.patch.object(setup.socket, 'gethostname', return_value='host-a'), mock.patch.object(setup.subprocess, 'run', return_value=mock.Mock(stdout='')), mock.patch('sys.argv', ['cao-setup', '--dry-run']), mock.patch('builtins.input', side_effect=[''] * 20) as answer, redirect_stdout(io.StringIO()):
            setup.main()
        self.assertFalse(any('Sample' in call.args[0] for call in answer.call_args_list))
        account.pw_gecos = 'Generic Name'
        with mock.patch.object(setup.pwd, 'getpwuid', return_value=account), mock.patch.object(setup.socket, 'gethostname', return_value='host-a'), mock.patch.object(setup.subprocess, 'run', return_value=mock.Mock(stdout='')), mock.patch('sys.argv', ['cao-setup', '--dry-run']), mock.patch('builtins.input', side_effect=[''] * 20) as answer, redirect_stdout(io.StringIO()) as output:
            setup.main()
        self.assertTrue(any('Generic Name [y/N]' in call.args[0] for call in answer.call_args_list))
        self.assertNotIn('+Generic Name', output.getvalue())

if __name__ == '__main__':
    unittest.main()
