#!/usr/bin/env bash
set -euo pipefail
exec python3 - "$@" <<'PY'
import ipaddress
import os
from pathlib import Path
import re
import subprocess
import sys


def git(*args):
    return subprocess.run(['git', *args], check=True, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL).stdout


def forbidden_path(path):
    name = path.rsplit(b'/', 1)[-1]
    return name == b'.env' or name.endswith(b'.pem')


def check(data, location):
    global found
    if b'\0' in data:
        return False
    s = data.decode('utf-8', 'replace')
    kinds = set()
    for match in re.finditer(r'(?<!\d)(?<!\d\.)\d{1,3}([._-])\d{1,3}\1\d{1,3}\1\d{1,3}(?!\d|\.\d)', s, re.ASCII):
        parts = re.split(r'[._-]', match.group())
        if match.group(1) != '.' and any(len(p) > 1 and p.startswith('0') for p in parts):
            continue
        if all(int(p) <= 255 for p in parts):
            ip = ipaddress.ip_address('.'.join(str(int(p)) for p in parts))
            if str(ip) not in ('127.0.0.1', '0.0.0.0') and not any(ip in ipaddress.ip_network(n) for n in ('192.0.2.0/24', '198.51.100.0/24', '203.0.113.0/24')):
                kinds.add('IPv4')
    for m in re.finditer(r'[\w.+%-]+@[\w.-]+\.[A-Za-z]{2,}', s, re.ASCII):
        addr = m.group().lower()
        if addr.split('@')[-1] not in ('example.com', 'example.org', 'example.net') and addr not in ('noreply@anthropic.com', 'noreply@github.com') and not addr.endswith('@users.noreply.github.com'):
            kinds.add('email')
    for m in re.finditer(r'(?<![\w/~/])/(?:home|Users)/(\$\{USER\}|\$USER|<user>|[A-Za-z0-9_.-]+)', s, re.ASCII):
        if m.group(1).rstrip('.') not in ('user', '<user>', '$USER', '${USER}'):
            kinds.add('home path')
    # Include compiler include flags and file URLs while retaining relative-path exclusions.
    for m in re.finditer(r'(?:-I|file://)/(?:home|Users)/(\$\{USER\}|\$USER|<user>|[A-Za-z0-9_.-]+)', s, re.ASCII):
        if m.group(1).rstrip('.') not in ('user', '<user>', '$USER', '${USER}'):
            kinds.add('home path')
    if re.search(r'-----BEGIN (?:[A-Z ]+ )?PRIVATE KEY-----|\bAKIA[0-9A-Z]{16}\b|\bghp_[A-Za-z0-9_]{20,}|\bgithub_pat_[A-Za-z0-9_]{20,}|\bsk-[A-Za-z0-9_-]{20,}', s, re.ASCII):
        kinds.add('secret')
    if any(word in s.casefold() for word in deny):
        kinds.add('denylist')
    for kind in sorted(kinds):
        print(f'{location}: {kind}')
        found = True
    return bool(kinds)

def restricted(location):
    global found
    print(f'{location}: restricted file')
    found = True

try:
    root = Path(os.fsdecode(git('rev-parse', '--show-toplevel').strip()))
    os.chdir(root)
    denyfile = root / 'local/privacy-denylist.txt'
    deny = [s.strip().casefold() for s in denyfile.read_text().splitlines() if s.strip() and not s.lstrip().startswith('#')] if denyfile.exists() else []
    found = False
    args = sys.argv[1:]
    if args and args[0] == '--history' and len(args) <= 2:
        ref = args[1] if len(args) == 2 else 'HEAD'
        commits = git('rev-list', ref, '--').splitlines()
        if not commits:
            raise ValueError('empty history')
        for commit in commits:
            c = commit.decode('ascii')
            check(git('show', '-s', '--format=%B%n%an%n%ae%n%cn%n%ce', c), f'commit {c}')
            paths = git('diff-tree', '--root', '-m', '--no-commit-id', '--name-only', '-r', '-z', c).split(b'\0')
            for i, path in enumerate(filter(None, paths), 1):
                hidden = check(path, f'commit {c} path {i} path')
                location = f'commit {c} file {i}' if hidden else f"commit {c} {path.decode('utf-8', 'backslashreplace')}"
                if forbidden_path(path):
                    restricted(location)
                    continue
                diff = git('show', '--format=', '--no-renames', '--no-ext-diff', '--no-color', '--no-textconv', '--text', '--unified=0', '--root', '--diff-merges=separate', c, '--', ':(literal)' + os.fsdecode(path))
                if b'\0' in diff:
                    continue
                in_hunk = False
                for line in diff.split(b'\n'):
                    if line.startswith(b'@@ '):
                        in_hunk = True
                    elif line.startswith(b'diff --git '):
                        in_hunk = False
                    elif in_hunk and line.startswith(b'+'):
                        check(line[1:], location)
    elif not args or args == ['--staged']:
        staged = bool(args)
        for i, path in enumerate(filter(None, git('ls-files', '-z').split(b'\0')), 1):
            hidden = check(path, f'file {i} path')
            location = f'file {i}' if hidden else path.decode('utf-8', 'backslashreplace')
            if forbidden_path(path):
                restricted(location)
                continue
            if staged:
                data = git('show', ':' + os.fsdecode(path))
            else:
                p = Path(os.fsdecode(path))
                if p.is_symlink():
                    data = os.fsencode(os.readlink(p))
                elif p.exists():
                    data = p.read_bytes()
                else:
                    continue
            check(data, location)
    else:
        raise ValueError('usage: privacy-check.sh [--staged | --history [ref]]')
    sys.exit(int(found))
except (OSError, subprocess.CalledProcessError, ValueError) as exc:
    print('privacy check failed: unable to inspect repository', file=sys.stderr)
    sys.exit(2)
PY
