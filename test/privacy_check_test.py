import os
from pathlib import Path
import subprocess
import tempfile
import unittest

CHECK = Path(__file__).with_name('privacy-check.sh').resolve()

class PrivacyCheckTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.repo = Path(self.tmp.name)
        self.git('init', '-q')
        self.env = dict(os.environ, GIT_AUTHOR_NAME='Tester', GIT_COMMITTER_NAME='Tester',
                        GIT_AUTHOR_EMAIL='test@example.com', GIT_COMMITTER_EMAIL='test@example.com')

    def git(self, *args):
        return subprocess.run(['git', *args], cwd=self.repo, env=getattr(self, 'env', None), check=True, capture_output=True)

    def check(self, *args):
        return subprocess.run(['bash', str(CHECK), *args], cwd=self.repo, capture_output=True, text=True)

    def write(self, value, name='日本語 file.txt'):
        (self.repo / name).write_text(value)
        self.git('add', name)

    def test_detection_and_redaction(self):
        values = ['.'.join(['8', '8', '8', '8']), '-'.join(['8'] * 4), '_'.join(['8'] * 4),
                  'person' + '@' + 'private.invalid', '/home/' + 'person', '/Users/' + 'person',
                  '-----BEGIN ' + 'PRIVATE KEY-----', 'AK' + 'IA' + 'A' * 16,
                  'gh' + 'p_' + 'a' * 36, 'github' + '_pat_' + 'a' * 30, 's' + 'k-' + 'a' * 24]
        for value in values:
            with self.subTest(kind=value[:2]):
                self.write(value)
                result = self.check()
                self.assertEqual(result.returncode, 1)
                self.assertNotIn(value, result.stdout + result.stderr)

    def test_allowed_values_and_binary(self):
        self.write('127.0.0.1 0.0.0.0 192.0.2.1 198.51.100.1 203-0-113-5\n'
                   'test@example.com test@example.org test@example.net noreply@anthropic.com\n'
                   '123@users.noreply.github.com /home/user /home/<user> 2026-11-18 1.2.3\n'
                   '$tmp/home/projects/app\n')
        (self.repo / 'binary').write_bytes(b'\0' + b'.'.join([b'8'] * 4))
        self.git('add', 'binary')
        self.assertEqual(self.check().returncode, 0)

    def test_index_and_history(self):
        value = '.'.join(['8'] * 4)
        self.write(value)
        (self.repo / '日本語 file.txt').write_text('clean')
        self.assertEqual(self.check().returncode, 0)
        self.assertEqual(self.check('--staged').returncode, 1)
        self.git('commit', '-qm', 'first')
        self.git('add', '日本語 file.txt')
        self.git('commit', '-qm', 'remove')
        self.assertEqual(self.check().returncode, 0)
        self.assertEqual(self.check('--history').returncode, 1)
        self.assertNotEqual(self.check('--history', 'nonexistent').returncode, 0)

    def test_history_metadata_and_paths(self):
        value = 'person' + '@' + 'private.invalid'
        self.write('clean', name=value)
        self.env['GIT_AUTHOR_EMAIL'] = value
        self.git('commit', '-qm', 'message ' + value)
        result = self.check('--history')
        self.assertEqual(result.returncode, 1)
        self.assertNotIn(value, result.stdout + result.stderr)
        self.assertIn('path: email', result.stdout)

    def test_denylist(self):
        self.write('MixedCase')
        (self.repo / 'local').mkdir()
        (self.repo / 'local' / 'privacy-denylist.txt').write_text('# comment\n\nmixedcase\n')
        result = self.check()
        self.assertEqual(result.returncode, 1)
        self.assertNotIn('MixedCase', result.stdout + result.stderr)

    def test_boundaries_and_placeholders(self):
        ip = '.'.join(['8'] * 4)
        for value in (ip + '.', ip + '.nip.io', 'ip-' + '-'.join(['8'] * 4) + '.ec2.internal',
                      'パスは/home/' + 'person', 'file:///home/' + 'person', '-I/home/' + 'person/include',
                      '鍵は' + 'AK' + 'IA' + 'A' * 16 + 'です', '鍵は' + 'gh' + 'p_' + 'a' * 24,
                      '鍵は' + 's' + 'k-' + 'a' * 24, '.'.join(['008'] * 4)):
            with self.subTest(value=value):
                self.write(value)
                result = self.check()
                self.assertEqual(result.returncode, 1)
                self.assertIn('日本語 file.txt:', result.stdout)
        for value in ('2026-11-30-01-02', '８.８.８.８', '/home/user.', '(/home/user)',
                      '/home/user。', '/home/userに置く', '/home/$USER', '/home/${USER}',
                      '$tmp/home/x', '~/home/x', 'メールはnoreply@anthropic.com', 'noreply@github.com'):
            with self.subTest(value=value):
                self.write(value)
                self.assertEqual(self.check().returncode, 0)

    def test_history_added_lines_and_locations(self):
        ip = '.'.join(['8'] * 4)
        self.write('++' + ip + '\nclean\r' + ip)
        self.git('commit', '-qm', 'first')
        sha = self.git('rev-parse', 'HEAD').stdout.decode().strip()
        self.git('config', 'color.ui', 'always')
        result = self.check('--history')
        self.assertEqual(result.returncode, 1)
        self.assertIn(f'commit {sha} 日本語 file.txt: IPv4', result.stdout)
        self.assertNotIn(ip, result.stdout)

    def test_history_metadata_fields(self):
        for field in ('AUTHOR_EMAIL', 'COMMITTER_EMAIL', 'AUTHOR_NAME', 'COMMITTER_NAME'):
            with self.subTest(field=field):
                self.write('clean')
                (self.repo / 'local').mkdir(exist_ok=True)
                (self.repo / 'local' / 'privacy-denylist.txt').write_text('forbiddenword\n')
                self.env['GIT_' + field] = 'forbiddenword'
                self.git('commit', '--allow-empty', '-qm', 'clean')
                self.env['GIT_' + field] = 'test@example.com' if field.endswith('EMAIL') else 'Tester'
                self.assertIn('denylist', self.check('--history').stdout)
                self.git('checkout', '--orphan', 'branch' + field)
                self.git('rm', '-q', '-f', '日本語 file.txt')

    def test_symlink_contents_and_broken_link(self):
        ip = '.'.join(['8'] * 4)
        (self.repo / 'link').symlink_to(ip)
        self.git('add', 'link')
        result = self.check()
        self.assertEqual(result.returncode, 1)
        self.assertIn('link: IPv4', result.stdout)
        self.assertNotIn(ip, result.stdout)

    def test_restricted_files_do_not_stop_other_checks(self):
        ip = '.'.join(['8'] * 4)
        self.write(ip, 'data.txt')
        blob = self.git('hash-object', '-w', 'data.txt').stdout.decode().strip()
        for name in ('.' + 'env', 'private.' + 'pem'):
            self.git('update-index', '--add', '--cacheinfo', '100644', blob, name)
        for args in ((), ('--staged',)):
            result = self.check(*args)
            self.assertEqual(result.returncode, 1)
            self.assertIn('.env: restricted file', result.stdout)
            self.assertIn('private.pem: restricted file', result.stdout)
            self.assertIn('data.txt: IPv4', result.stdout)
        self.git('commit', '-qm', 'first')
        result = self.check('--history')
        self.assertEqual(result.returncode, 1)
        self.assertIn('.env: restricted file', result.stdout)
        self.assertIn('private.pem: restricted file', result.stdout)
        self.assertIn('data.txt: IPv4', result.stdout)

    def test_history_each_added_line_variant(self):
        ip = '.'.join(['8'] * 4)
        for index, content in enumerate(('++' + ip, 'clean\r' + ip)):
            with self.subTest(index=index):
                self.write(content, 'data.txt')
                self.git('commit', '-qm', 'change')
                sha = self.git('rev-parse', 'HEAD').stdout.decode().strip()
                self.assertIn(f'commit {sha} data.txt: IPv4', self.check('--history').stdout)

    def test_non_utf8_path_display(self):
        name = b'invalid-\xff.txt'
        path = os.fsencode(self.repo) + b'/' + name
        with open(path, 'wb') as f:
            f.write(b'.'.join([b'8'] * 4))
        self.git('add', os.fsdecode(name))
        for args in ((), ('--staged',)):
            result = self.check(*args)
            self.assertEqual(result.returncode, 1)
            self.assertIn(r'invalid-\xff.txt: IPv4', result.stdout)
        self.git('commit', '-qm', 'first')
        sha = self.git('rev-parse', 'HEAD').stdout.decode().strip()
        self.assertIn(f'commit {sha} ' + r'invalid-\xff.txt: IPv4', self.check('--history').stdout)

    def test_history_merge_with_combined_config(self):
        self.write('base', 'base.txt')
        self.git('commit', '-qm', 'base')
        self.git('checkout', '-qb', 'side')
        self.write('side', 'side.txt')
        self.git('commit', '-qm', 'side')
        self.git('checkout', '-q', '-')
        self.write('main', 'main.txt')
        self.git('commit', '-qm', 'main')
        self.git('merge', '--no-commit', '--no-ff', 'side')
        self.write('.'.join(['8'] * 4), 'merge.txt')
        self.git('commit', '-qm', 'merge')
        sha = self.git('rev-parse', 'HEAD').stdout.decode().strip()
        self.git('config', 'log.diffMerges', 'combined')
        self.assertIn(f'commit {sha} merge.txt: IPv4', self.check('--history').stdout)

    def test_history_skips_binary_diff(self):
        (self.repo / 'binary').write_bytes(b'\0\n' + b'.'.join([b'8'] * 4))
        self.git('add', 'binary')
        self.git('commit', '-qm', 'binary')
        result = self.check('--history')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_history_diff_attributes(self):
        ip = '.'.join(['8'] * 4)
        self.write('*.txt -diff\n', '.gitattributes')
        self.write(ip, 'data.txt')
        self.git('commit', '-qm', 'first')
        self.assertIn('data.txt: IPv4', self.check('--history').stdout)

if __name__ == '__main__':
    unittest.main()
