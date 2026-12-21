#!/usr/bin/env python3
"""Project harness: one task queue, recorded verification, pull-request delivery, and a short resume view.

Installed by harness-bootstrap. Standard library only, Python 3.8+.
Start every session with `python3 scripts/harness.py status`; `-h` lists commands.
Agents do not need to read this file: `status`, `show ID` and `COMMAND -h` print what the loop needs.
"""
import argparse
try:
    import fcntl
except ImportError:  # Windows
    fcntl = None
import fnmatch
import hashlib
import json
import math
import os
import re
import signal
import stat
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

TASKS = 'docs/tasks'  # one JSON file per task, so two branches never edit the same file
LEGACY_TASKS = 'docs/tasks.json'  # the single queue file of earlier versions: read as it is, replaced at the next write
CONFIG = 'docs/config.json'
CHANGES = 'docs/changes/'
RUNS = 'docs/runs'
WRAPUP = RUNS + '/wrapup.json'
LOCK = 'docs/.harness.lock'
STATES = ('not_started', 'active', 'blocked', 'verified', 'passing', 'dropped')
TYPES = ('feat', 'fix', 'refactor', 'perf', 'docs', 'test', 'build', 'ci', 'chore')
SKIP_DIRS = {'.git', 'node_modules', '__pycache__', '.venv', 'venv', '.next', 'dist', 'build', 'target', 'coverage'}
TAIL_LINES = 30
LOW_RISK = 'low-risk'  # delivery.autoMerge: merge only the tasks that need no review
TASK_ID = re.compile(r'F\d{3,}')
RECORD = re.compile(rf'{TASKS}/F\d{{3,}}\.json')
EMPTY_TREE = '4b825dc642cb6eb9a060e54bf8d69288fbee4904'  # git's empty tree, the base for repos without commits
DEBUG_LEFTOVER = re.compile(r'console\.log\(|\bdebugger\b|breakpoint\(\)|pdb\.set_trace\(|binding\.pry|\bdbg!\(|\b(TODO|FIXME|XXX)\b')
# Agents kept doing these although written rules forbade them, so `verify` refuses them in the lines a task adds.
NARRATION = re.compile(r'^\s*(?:#|//|/\*|\*|--)\s+(?:step \d|(?:now|added|changed|updated|fixed|removed|replaced|refactored|moved)\b'
                       r'|end (?:of )?\w+\s*$)|^\s*(?:#|//|/\*|--)\s*[-=*#~]{4,}', re.I)
SILENCED = re.compile(r'type:\s*ignore|@ts-(?:ignore|nocheck|expect-error)|eslint-disable|#\s*noqa|pylint:\s*disable|//\s*nolint'
                      r'|\b(?:it|describe|test)\.(?:only|skip)\(|\bx(?:it|describe)\(|@(?:pytest\.mark|unittest)\.skip\b|\bt\.Skip\(')
BROAD_EXCEPT = r'\bexcept(?:\s+(?:Exception|BaseException)(?:\s+as\s+\w+)?)?\s*:'
SWALLOWED = re.compile(BROAD_EXCEPT + r'\s*pass\b|\bcatch\s*(?:\([^)]*\))?\s*\{\s*\}')
NEW_TEST = re.compile(r'^\s*(?:async\s+)?def test\w*\(|^\s*(?:it|test)\(\s*[\'"`]|^\s*func Test\w*\(|#\[test\]|@Test\b')
NOTES_DOC = re.compile(r'(?:^|[-_ .])(?:plans?|handoff|progress|summary|todo|notes|decisions?|adr|changes)(?:[-_ .]|$)', re.I)
CONSOLE_LOG = re.compile(r'console\.log\(')
DEBUG_STRICT = re.compile(r'\bdebugger\b|breakpoint\(\)|pdb\.set_trace\(')
TEST_FILE = re.compile(r'\.(test|spec)\.[^.]+$')
TEST_DIRS = frozenset(('scripts', 'tests', 'test', '__tests__', 'bin'))
BROAD_EXCEPT_LINE = re.compile(r'\s*' + BROAD_EXCEPT + r'\s*')
HUNK_START = re.compile(r'\+(\d+)')
PROSE = ('.md', '.txt', '.rst', '.adoc')
HOOKS = ('pre-commit', 'pre-push')
HOOK_SCRIPT = '''#!/bin/sh
# harness-bootstrap hook: git runs this file; the check itself is `harness.py hook {name}`
[ -f scripts/harness.py ] || exit 0
exec python3 scripts/harness.py hook {name}
'''


def is_path_rule(rule):
    """A must-not-change entry that names files (no spaces; contains / * or .) instead of a behavior."""
    return bool(re.fullmatch(r'\S+', rule)) and any(mark in rule for mark in '/*.')


def matches(name, patterns):
    """fnmatch, whose `*` also crosses `/`. As in .gitignore, `**/` may stand for no folder at all."""
    return any(fnmatch.fnmatch(name, pattern) or '**/' in pattern and fnmatch.fnmatch(name, pattern.replace('**/', ''))
               for pattern in patterns)


def is_globs(value):
    return isinstance(value, list) and all(isinstance(item, str) and item for item in value)


def changed_since(root, base):
    """Paths changed since commit `base` (committed, staged, unstaged, or untracked); None without git."""
    # -z: names as they are, never quoted. --no-renames: a moved file also counts at its old path.
    # --relative: paths from this folder, as the config writes them, also when it lies below the top of the repository.
    tracked = git(root, 'diff', '--name-only', '--no-renames', '--relative', '-z', base or EMPTY_TREE)
    untracked = git(root, 'ls-files', '--others', '--exclude-standard', '-z')
    if tracked is None or untracked is None:
        return None
    return sorted({name for name in (tracked + untracked).split('\0') if name and not bookkeeping(name)})


def _parse_diff(root, base='HEAD', untracked=None):
    """Single-pass scan of git diff + untracked files: returns (added, removed_tests, new_tracked_flag, untracked_names) or None."""
    # fixed prefixes and plain names, whatever the git settings of the user are
    diff = git(root, '-c', 'core.quotePath=false', 'diff', base, '--unified=0', '--no-color', '--no-ext-diff',
               '--src-prefix=a/', '--dst-prefix=b/')
    if diff is None and git(root, 'rev-parse', '--is-inside-work-tree') is None:
        return None
    found, path, old_path, line_number, removed_tests, has_new_tracked = [], None, '', 0, 0, False
    for line in (diff or '').splitlines():
        if line.startswith('+++ '):
            path = line[6:] if line.startswith('+++ b/') else None
        elif line.startswith('@@'):
            match = HUNK_START.search(line)
            line_number = int(match.group(1)) if match else 0
        elif line.startswith('+') and path:
            found.append((path, line_number, line[1:]))
            line_number += 1
        elif line.startswith('--- '):
            old_path = line[6:].rstrip('\t')
        elif line.startswith('-') and not line.startswith('---'):
            if NEW_TEST.search(line[1:]) and not old_path.endswith(PROSE):
                removed_tests += 1
        elif line.startswith('new file mode '):
            has_new_tracked = True
    if diff is not None:
        if untracked is None:
            raw = git(root, 'ls-files', '--others', '--exclude-standard', '-z') or ''
            names = [name for name in raw.split('\0') if name]
        else:
            names = untracked
    else:
        raw = git(root, 'ls-files', '--cached', '--others', '--exclude-standard', '-z') or ''
        names = [name for name in raw.split('\0') if name]
    for name in names:
        try:
            if (root / name).stat().st_size > 200_000:
                continue
            text = (root / name).read_text(encoding='utf-8')
        except (OSError, UnicodeDecodeError):
            continue
        found.extend((name, index, content) for index, content in enumerate(text.splitlines(), 1))
    return found, removed_tests, has_new_tracked, names


def added_lines(root, base='HEAD'):
    """(path, line number, text) for lines added since commit `base`, untracked files included; None without git."""
    parsed = _parse_diff(root, base)
    return None if parsed is None else parsed[0]


def code_lines(root, lines):
    runner = Path(__file__).resolve()
    allowed = {}
    result = []
    for name, line_number, text in lines:
        ok = allowed.get(name)
        if ok is None:
            ok = not bookkeeping(name) and not name.endswith(PROSE) and (root / name).resolve() != runner
            allowed[name] = ok
        if ok:
            result.append((name, line_number, text))
    return result


def careless_lines(root, lines, filtered=False):
    """'path:line: reason: text' for added lines that `verify` and `wrapup` refuse."""
    found, last, console_ok = [], (None, 0, ''), {}
    items = lines if filtered else code_lines(root, lines)
    for name, line_number, text in items:
        debug = False
        if DEBUG_LEFTOVER.search(text):
            if CONSOLE_LOG.search(text) and not DEBUG_STRICT.search(text):
                ok = console_ok.get(name)
                if ok is None:
                    ok = bool(TEST_DIRS.intersection(Path(name).parts) or TEST_FILE.search(name))
                    console_ok[name] = ok
                debug = not ok
            else:
                debug = True
        swallowed = SWALLOWED.search(text) or (
            text.strip() == 'pass' and last[:2] == (name, line_number - 1)
            and bool(BROAD_EXCEPT_LINE.fullmatch(last[2])))
        reason = ('debug leftover' if debug else 'comment narrates the code or the change' if NARRATION.search(text)
                  else 'silences a check or skips a test' if SILENCED.search(text)
                  else 'catches every error and ignores it' if swallowed else None)
        if reason:
            found.append(f'{name}:{line_number}: {reason}: {shorten(text.strip(), 70)}')
        last = (name, line_number, text)
    return found


def task_scan(root, task, untracked=None):
    """What `verify` refuses in the lines and files a task added since it started; None without git."""
    base = task['baseCommit']
    parsed = _parse_diff(root, base, untracked=untracked)
    if parsed is None:
        return None
    lines, removed_tests, has_new_tracked, untracked_names = parsed
    code = code_lines(root, lines)
    problems = careless_lines(root, code, filtered=True)
    # net count, so a test moved to another file is not a new one
    tests = sum(1 for _, _, text in code if NEW_TEST.search(text)) - removed_tests
    limit = None if task.get('type') == 'test' else 1 if task.get('type') == 'fix' else max(1, len(task.get('acceptance') or []))
    if limit is not None and tests > limit:
        problems.append(f'{tests} new tests, and this task allows {limit}: '
                        + ('a bug gets one regression test' if task.get('type') == 'fix' else 'one per acceptance line')
                        + '. Keep the test that shows the behavior and delete the others')
    new_names = set(untracked_names)
    if has_new_tracked:
        added_tracked = git(root, 'diff', '--name-only', '--diff-filter=A', '-z', base) or ''
        new_names.update(name for name in added_tracked.split('\0') if name)
    problems += [f'{name}: new notes or plan document; put notes in `note {task["id"]}` and the reason for a change in its commit message'
                 for name in sorted(new_names) if name.endswith(PROSE) and NOTES_DOC.search(Path(name).name)
                 and not name.startswith(CHANGES)]
    return problems


def uncommitted(root):
    status = git(root, 'status', '--porcelain', '--untracked-files=all')
    if status is None:
        return None
    return [line[3:] for line in status.splitlines() if not bookkeeping(line[3:].strip('"'))]


class Refused(Exception):
    """The command cannot proceed. code 1: refused or failed; code 2: invalid input or state."""

    def __init__(self, message, code=1):
        super().__init__(message)
        self.code = code


def now():
    return datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def read_json(path):
    try:
        return json.loads(path.read_text(encoding='utf-8'))
    except FileNotFoundError:
        raise Refused(f'missing {path}; install the harness first', 2)
    except (ValueError, UnicodeDecodeError) as error:
        raise Refused(f'{path} is not valid JSON: {error}', 2)


def write_json(path, data):
    descriptor, temporary = tempfile.mkstemp(prefix=path.name + '.', dir=path.parent)
    try:
        with os.fdopen(descriptor, 'w', encoding='utf-8') as handle:
            handle.write(json.dumps(data, indent=2, ensure_ascii=False) + '\n')
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':')).encode()).hexdigest()[:16]


def task_hash(task, version=3):
    keys = ('behavior', 'acceptance', 'verification')
    if version >= 3:
        keys += ('keep', 'dependsOn', 'refs', 'review', 'spec', 'plan', 'baseCommit')
    return digest({key: task.get(key) for key in keys})


def bookkeeping(name):
    return name in (LEGACY_TASKS, LOCK, 'docs/install.json') or name.startswith((RUNS + '/', TASKS + '/'))



def number(task):
    task_id = str(task.get('id', ''))
    return int(task_id[1:]) if TASK_ID.fullmatch(task_id) else 10 ** 9


def git(root, *args):
    try:
        result = subprocess.run(['git', *args], cwd=root, capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return result.stdout if result.returncode == 0 else None


def git_or_refuse(root, *args):
    try:
        result = subprocess.run(['git', *args], cwd=root, capture_output=True, text=True, timeout=300)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise Refused(f'git {" ".join(args)} failed: {error}')
    if result.returncode != 0:
        raise Refused(f'git {" ".join(args)} failed: {(result.stderr or result.stdout).strip()[-400:]}')
    return result.stdout


def gh(root, *args):
    try:
        return subprocess.run(['gh', *args], cwd=root, capture_output=True, text=True, timeout=300,
                              env=dict(os.environ, GH_PROMPT_DISABLED='1'))
    except (OSError, subprocess.TimeoutExpired) as error:
        return subprocess.CompletedProcess(['gh', *args], 127, '', str(error))


def current_branch(root):
    return (git(root, 'branch', '--show-current') or '').strip()


def pid_alive(pid):
    if not isinstance(pid, int) or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except PermissionError:
        return True
    except OSError:
        return False
    return True


class Lock:
    """Single writer for the task files, shared by the worktrees of one repository. Other commands wait for it."""

    def __init__(self, root, common_dir=None):
        shared = (git(root, 'rev-parse', '--git-common-dir') or '').strip() if common_dir is None else common_dir
        self.common_dir = shared  # one lock for every worktree: they share the queue
        self.path = root / shared / 'harness.lock' if shared else root / LOCK
        self.handle = None

    def owner(self):
        try:
            return int(self.path.read_text().strip() or 0)
        except (OSError, ValueError):
            return 0

    def __enter__(self):
        deadline = time.monotonic() + float(os.environ.get('HARNESS_LOCK_SECONDS', '30'))
        while True:
            if fcntl:  # the system drops this lock when the process ends, so no lock is ever left behind
                self.handle = self.handle or open(self.path, 'a+')
                try:
                    fcntl.flock(self.handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    self.handle.seek(0)
                    self.handle.truncate()
                    self.handle.write(str(os.getpid()))
                    self.handle.flush()
                    return self
                except OSError:
                    pass
            else:  # no file locks on this system: a pid file, taken over when its process is gone
                try:
                    handle = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                    os.write(handle, str(os.getpid()).encode())
                    os.close(handle)
                    return self
                except FileExistsError:
                    if not pid_alive(self.owner()):
                        self.path.unlink(missing_ok=True)
                        continue
            if time.monotonic() > deadline:
                if self.handle:
                    self.handle.close()
                raise Refused(f'another harness command (pid {self.owner()}) is writing; retry when it ends')
            time.sleep(0.05)

    def __exit__(self, *exc):
        if self.handle:
            self.handle.close()  # closing releases it; the file stays, so that nobody locks a file that was deleted
        else:
            self.path.unlink(missing_ok=True)


def contained(root, value, label):
    if not isinstance(value, str) or not value or Path(value).is_absolute():
        raise Refused(f'{CONFIG}: {label} must be a relative repository path', 2)
    target = (root / value).resolve()
    if target != root and root not in target.parents:
        raise Refused(f'{CONFIG}: {label} is outside the repository', 2)
    return target


def validate_config(root, config):
    if config.get('schemaVersion') != 2 or not isinstance(config.get('checks'), list):
        raise Refused(f'{CONFIG}: schemaVersion 2 and a checks list are required', 2)
    seen = set()
    for check in config['checks']:
        if not isinstance(check, dict):
            raise Refused(f'{CONFIG}: each check must be an object', 2)
        ident, argv = check.get('id'), check.get('argv')
        if not isinstance(ident, str) or not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9_-]*', ident) or ident in ('keep', 'scan'):
            raise Refused(f'{CONFIG}: invalid check id {ident!r} (keep and scan are reserved)', 2)
        if ident in seen:
            raise Refused(f'{CONFIG}: duplicate check {ident}', 2)
        seen.add(ident)
        if not isinstance(argv, list) or not argv or not all(isinstance(part, str) and part.strip() and '\0' not in part for part in argv):
            raise Refused(f'{CONFIG}: {ident} needs a non-empty argv list of non-empty strings', 2)
        cwd = contained(root, check.get('cwd', '.'), f'{ident} cwd')
        if not cwd.is_dir():
            raise Refused(f'{CONFIG}: {ident} cwd does not exist', 2)
        for key in ('required', 'precommit', 'wrapup'):
            if key in check and not isinstance(check[key], bool):
                raise Refused(f'{CONFIG}: {ident} {key} must be boolean', 2)
        if not is_globs(check.get('paths', [])):
            raise Refused(f'{CONFIG}: {ident} paths must be a list of file globs', 2)
        timeout = check.get('timeoutSeconds', 900)
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not math.isfinite(timeout) or timeout <= 0:
            raise Refused(f'{CONFIG}: {ident} timeoutSeconds must be positive and finite', 2)
        if 'package' in check:
            contained(root, check['package'], f'{ident} package')
        if 'script' in check and (not isinstance(check['script'], str) or not check['script'].strip()):
            raise Refused(f'{CONFIG}: {ident} script must be non-empty', 2)
    paths = config.get('fingerprintPaths', [])
    if not isinstance(paths, list):
        raise Refused(f'{CONFIG}: fingerprintPaths must be a list', 2)
    for entry in paths:
        contained(root, entry, 'fingerprint path')
    settings = config.get('delivery', {})
    if not isinstance(settings, dict) or settings.get('mode', 'pr') not in ('pr', 'local'):
        raise Refused(f'{CONFIG}: delivery mode must be pr or local', 2)
    if not isinstance(settings.get('autoPublish', False), bool):
        raise Refused(f'{CONFIG}: autoPublish must be boolean', 2)
    if not isinstance(settings.get('autoMerge', False), bool) and settings['autoMerge'] != LOW_RISK:
        raise Refused(f'{CONFIG}: autoMerge must be true, false or "{LOW_RISK}"', 2)
    review = config.get('review', {})
    if not isinstance(review, dict) or not is_globs(review.get('paths', [])):
        raise Refused(f'{CONFIG}: review.paths must be a list of file globs', 2)
    if settings.get('autoMerge') == LOW_RISK and not review.get('paths'):
        raise Refused(f'{CONFIG}: autoMerge "{LOW_RISK}" needs review.paths, which say what is not low risk', 2)
    wait = settings.get('checksWaitSeconds', 90)
    if isinstance(wait, bool) or not isinstance(wait, (int, float)) or not math.isfinite(wait) or wait < 0:
        raise Refused(f'{CONFIG}: checksWaitSeconds must be non-negative and finite', 2)
    if settings.get('merge', 'squash') not in ('squash', 'merge', 'rebase'):
        raise Refused(f'{CONFIG}: unknown merge method', 2)
    docs_limits = config.get('docs')
    if docs_limits is not None:
        if not isinstance(docs_limits, dict):
            raise Refused(f'{CONFIG}: docs must be an object of positive numeric limits', 2)
        for key, value in docs_limits.items():
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
                raise Refused(f'{CONFIG}: docs.{key} must be positive and finite', 2)


def package_command(root, check):
    """Resolve simple npm/pnpm/yarn/bun scripts; refuse ambiguous workspace invocations.

    Use cwd plus `manager run script` instead of recursive/optional script commands.
    """
    argv = check['argv']
    manager = Path(argv[0]).name
    package, script = check.get('package'), check.get('script')
    if manager not in ('npm', 'pnpm', 'yarn', 'bun'):
        if package is not None or script is not None:
            raise Refused('package/script metadata requires a package-manager script command', 2)
        return None
    args = argv[1:]
    directory = root / check.get('cwd', '.')
    if args[:1] == ['--filter']:
        if manager != 'pnpm' or len(args) < 3:
            raise Refused('use cwd with a single package script', 2)
        selector, args = args[1], args[2:]
        candidates = []
        listed = git(root, 'ls-files', '-z', '--cached', '--others', '--exclude-standard', '--', 'package.json', '*/package.json')
        manifests = [name for name in listed.split('\0') if name] if listed is not None \
            else [name for name in walk(root, ['.']) if Path(name).name == 'package.json']
        for name in manifests:
            path = root / name
            try:
                data = json.loads(path.read_text())
            except (ValueError, OSError):
                continue
            if isinstance(data, dict) and (data.get('name') == selector or
                    path.parent.resolve() == (directory / selector).resolve()):
                candidates.append(path.parent)
        if len(candidates) != 1:
            raise Refused(f'package filter {selector!r} must resolve to exactly one local package', 2)
        directory = candidates[0]
    if not args or args[0].startswith('-'):
        raise Refused('use cwd and an explicit package command; optional or recursive checks can silently skip work', 2)
    manager_args = args[:args.index('--')] if '--' in args else args
    if any(arg.startswith('-') for arg in manager_args):
        raise Refused('optional or recursive script checks can silently skip work; use one cwd per check', 2)
    if args[0] in ('run', 'run-script'):
        if len(args) < 2 or args[1].startswith('-'):
            raise Refused('package script name is missing', 2)
        actual = args[1]
    elif args[0] in ('test', 'start', 'build', 'lint', 'e2e', 'typecheck') or manager in ('pnpm', 'yarn') and args[0] not in ('exec', 'dlx', 'install'):
        actual = args[0]
    else:
        if package is not None or script is not None:
            raise Refused('package metadata must describe the executed script', 2)
        return None
    resolved = contained(root, directory.relative_to(root).as_posix(), 'package')
    if package is not None and contained(root, package, 'package') != resolved or script is not None and script != actual:
        raise Refused('package/script metadata does not match argv', 2)
    manifest = read_json(resolved / 'package.json')
    scripts = manifest.get('scripts') if isinstance(manifest, dict) else None
    command = scripts.get(actual) if isinstance(scripts, dict) else None
    if not isinstance(command, str) or not command.strip():
        raise Refused(f'missing package script {actual!r} in {resolved.relative_to(root)}/package.json', 2)
    return resolved, actual


def load_tasks(root, folder=TASKS):
    """The tasks in docs/tasks/ID.json, or in the docs/tasks.json of an earlier version."""
    folder, legacy = root / folder, root / LEGACY_TASKS
    files = sorted(folder.glob('*.json')) if folder.is_dir() else []
    if not legacy.exists():
        tasks = [read_json(path) for path in files]
        for path, task in zip(files, tasks):
            if not isinstance(task, dict) or task.get('id') != path.stem:
                raise Refused(f'{path}: expected one task object whose "id" is {path.stem}', 2)
        return tasks
    if files:
        raise Refused(f'both {LEGACY_TASKS} and {TASKS}/ hold tasks: keep the folder, and delete {LEGACY_TASKS} '
                      'once nothing in it is missing from the folder', 2)
    data = read_json(legacy)
    if not isinstance(data, dict) or data.get('schemaVersion') not in (1, 2):
        raise Refused(f'{LEGACY_TASKS}: missing or unsupported schemaVersion (this runner reads 1 and 2)', 2)
    tasks = data.get('tasks')
    if not isinstance(tasks, list) or not all(isinstance(task, dict) for task in tasks):
        raise Refused(f'{LEGACY_TASKS}: "tasks" must be a list of objects', 2)
    return tasks


def queue_at(root, ref):
    """The tasks stored at a git ref, read with two git calls however many there are; None when it holds none."""
    listed = git(root, 'ls-tree', '-r', '--name-only', ref, '--', TASKS, LEGACY_TASKS)
    names = [name for name in (listed or '').splitlines() if name == LEGACY_TASKS or RECORD.fullmatch(name)]
    if not names:
        return None
    try:
        out = subprocess.run(['git', 'cat-file', '--batch'], cwd=root, capture_output=True, timeout=30,
                             input=''.join(f'{ref}:{name}\n' for name in names).encode()).stdout
        tasks, at = [], 0
        for name in names:
            end = out.index(b'\n', at)
            size = int(out[at:end].split()[2])
            value = json.loads(out[end + 1:end + 1 + size])
            at = end + 2 + size
            tasks += value['tasks'] if name == LEGACY_TASKS else [value]
        return tasks
    except (OSError, subprocess.TimeoutExpired, ValueError, IndexError, KeyError, TypeError):
        raise Refused(f'cannot read the task queue at {ref}')


def _task_key(task):
    return json.dumps(task, sort_keys=True, separators=(',', ':'))


def blob_digest(path, algo='sha1', buf=None):
    """Git-compatible blob digest with POSIX exec mode, streamed in 64 KB chunks for O(1) memory."""
    try:
        st = os.lstat(path)
    except OSError:
        return None
    if stat.S_ISLNK(st.st_mode):
        try:
            target = os.fsencode(os.readlink(path))
        except OSError:
            return 'unreadable'
        h = hashlib.new(algo)
        h.update(f'blob {len(target)}\0'.encode())
        h.update(target)
        return f'120000:{h.hexdigest()}'
    if stat.S_ISREG(st.st_mode):
        mode = '100755' if (st.st_mode & 0o100) else '100644'
        mv = memoryview(buf if buf is not None else bytearray(65536))
        for _ in range(2):
            h = hashlib.new(algo)
            h.update(f'blob {st.st_size}\0'.encode())
            total = 0
            try:
                with open(path, 'rb') as handle:
                    while True:
                        count = handle.readinto(mv)
                        if not count:
                            break
                        h.update(mv[:count])
                        total += count
            except OSError:
                return 'unreadable'
            if total == st.st_size:
                return f'{mode}:{h.hexdigest()}'
            try:
                st = os.lstat(path)
            except OSError:
                return 'unreadable'
        return 'unreadable'
    return None


class State:
    def __init__(self, root, common_dir=None):
        self.root = root
        self.tasks = load_tasks(root)
        path = root / CONFIG
        self.config = read_json(path)
        if not isinstance(self.config, dict):
            raise Refused(f'{CONFIG}: expected an object', 2)
        validate_config(self.root, self.config)
        self._common_dir = common_dir
        self._delivery = None
        self._config_hash = None
        self._files_hash = None
        self._file_digests = None
        self._hash_algo = 'sha1'
        self._untracked = None
        self._changed = {}
        self._weakened = {}
        self._branch = None
        self._branches_elsewhere = None
        self._base_states = {}
        self._elsewhere = None
        self._loaded = {}
        if not (root / LEGACY_TASKS).exists():
            for task in self.tasks:
                tid = task.get('id')
                if isinstance(tid, str):
                    self._loaded[tid] = (root / TASKS / f'{tid}.json', _task_key(task))
        settings = delivery(self)
        self.base, self.queue = settings['base'], self.waiting_room(settings)
        if self.queue:
            tracked, waiting = {task.get('id') for task in self.tasks}, load_tasks(self.queue, '.')
            for task in waiting:
                tid = task.get('id')
                if isinstance(tid, str):
                    self._loaded[tid] = (self.queue / f'{tid}.json', _task_key(task))
            self.tasks += waiting
            for task in [task for task in waiting if task.get('id') in tracked]:
                # the base branch gained a task with this number after this one was queued
                renumber(self, task)

    def common_dir(self):
        if self._common_dir is None:
            self._common_dir = (git(self.root, 'rev-parse', '--git-common-dir') or '').strip()
        return self._common_dir

    def is_git(self):
        return bool(self.common_dir())

    def branch(self):
        if self._branch is None:
            self._branch = current_branch(self.root)
        return self._branch

    def config_hash(self):
        if self._config_hash is None:
            self._config_hash = digest(self.config)
        return self._config_hash

    def untracked(self):
        if self._untracked is None:
            if not self.is_git():
                return None
            raw = git(self.root, 'ls-files', '--others', '--exclude-standard', '-z')
            if raw is None:
                return None
            self._untracked = [name for name in raw.split('\0') if name]
        return self._untracked

    def changed_since(self, base):
        if base not in self._changed:
            if not self.is_git():
                self._changed[base] = None
            else:
                tracked = git(self.root, 'diff', '--name-only', '--no-renames', '--relative', '-z', base or EMPTY_TREE)
                others = self.untracked()
                if tracked is None or others is None:
                    self._changed[base] = None
                else:
                    names = {name for name in tracked.split('\0') if name and not bookkeeping(name)}
                    names.update(name for name in others if not bookkeeping(name))
                    self._changed[base] = sorted(names)
        return self._changed[base]

    def waiting_room(self, settings):
        """Where tasks wait until `start`: the repository's shared git folder, so every worktree sees one queue and
        no commit or cleanup of a working tree takes a queued task along. None while tasks are committed with the
        harness itself: before the harness is on origin's base branch, and with local delivery."""
        if settings['mode'] != 'pr' or not settings['hasOrigin']:
            return None
        shared = self.common_dir()
        on_base = shared and git(self.root, 'cat-file', '-e', f'refs/remotes/origin/{settings["base"]}:{CONFIG}') is not None
        return self.root / shared / 'harness-queue' if shared and on_base else None

    def task(self, task_id):
        for task in self.tasks:
            if task.get('id') == task_id:
                return task
        raise Refused(f'no task {task_id}', 2)

    def checks(self):
        return {check['id']: check for check in self.config['checks']}

    def with_state(self, *states):
        return sorted((task for task in self.tasks if task.get('state') in states), key=number)

    def satisfied(self, dependency):
        if (self.root / 'docs/archive' / f'{dependency}.json').exists():
            return True
        here = next((task for task in self.tasks if task.get('id') == dependency), None)
        theirs = (self.base_states(self.base) or {}).get(dependency)
        if here and not (here.get('state') == 'not_started' and same_task(theirs, here)):
            return here.get('state') == 'passing' and not stale_reason(self, here) and not unmerged(self, here)
        # merged from another worktree or clone: this working tree has no record yet, or an old copy of it
        return (theirs or {}).get('state') == 'passing'

    def known(self, task_id):
        """A task this working tree does not hold: on origin's base branch, or on a task branch of its own."""
        return task_id in (self.base_states(self.base) or {}) or task_id in self.elsewhere()

    def elsewhere(self):
        """Ids of tasks this working tree shows as not started while they moved on somewhere else: on a branch of
        their own, or in the record on origin's base branch."""
        if self._elsewhere is None:
            theirs = self.base_states(self.base) or {}
            self._elsewhere = {re.search(r'/(f\d+)-', name).group(1).upper() for name in branches_elsewhere(self)} | {
                task['id'] for task in self.with_state('not_started')
                if same_task(theirs.get(task['id']), task) and theirs[task['id']].get('state') != 'not_started'}
        return self._elsewhere

    def ready(self):
        return [task for task in self.with_state('not_started') if task.get('id') not in self.elsewhere()
                and all(self.satisfied(dep) for dep in task.get('dependsOn') or [])]

    def base_states(self, base):
        """The task records on origin's base branch as of the last fetch, by id; None when it holds no tasks."""
        if base not in self._base_states:
            settings = delivery(self)
            if settings['mode'] != 'pr' or not settings['hasOrigin']:
                self._base_states[base] = None
            else:
                try:
                    tasks = queue_at(self.root, f'refs/remotes/origin/{base}')
                except Refused:
                    tasks = None
                self._base_states[base] = None if tasks is None else {task.get('id'): task for task in tasks}
        return self._base_states[base]

    def forget_base(self):
        self._base_states, self._elsewhere, self._branches_elsewhere = {}, None, None

    def forget_files(self):
        self._files_hash, self._file_digests, self._untracked, self._changed, self._weakened = None, None, None, {}, {}

    def file_digest(self, name):
        return blob_digest(self.root / name, algo=self._hash_algo)

    def file_digests(self):
        if self._file_digests is not None:
            return self._file_digests
        extra = (walk(self.root, self.config.get('fingerprintPaths') or [])
                 + [CONFIG, 'scripts/harness.py', 'AGENTS.md']
                 + walk(self.root, ['docs']))
        buf = bytearray(65536)
        digests = {}
        staged = None
        if self.is_git():
            try:
                proc = subprocess.run(['git', 'ls-files', '--stage', '-z'], cwd=self.root,
                                      capture_output=True, timeout=30)
                if proc.returncode == 0:
                    staged = proc.stdout
            except (OSError, subprocess.TimeoutExpired):
                staged = None
        if staged is not None:
            algo = 'sha1'
            to_hash = set()
            for entry in staged.split(b'\0'):
                if not entry:
                    continue
                meta, name_b = entry.split(b'\t', 1)
                name = name_b.decode('utf-8', 'surrogateescape')
                if bookkeeping(name):
                    continue
                parts = meta.split()
                mode, oid, stage = parts[0].decode(), parts[1].decode(), parts[2].decode()
                if len(oid) == 64:
                    algo = 'sha256'
                if stage != '0' or mode == '160000':
                    to_hash.add(name)
                else:
                    digests[name] = f'{mode}:{oid}'
            self._hash_algo = algo
            diff_cmd = ['git', *(('-c', 'core.filemode=true') if os.name != 'nt' else ()),
                        'diff-files', '--name-only', '--relative', '-z']
            try:
                dirty = subprocess.run(diff_cmd, cwd=self.root, capture_output=True, timeout=30)
                if dirty.returncode == 0:
                    for item in dirty.stdout.split(b'\0'):
                        if item:
                            name = item.decode('utf-8', 'surrogateescape')
                            if not bookkeeping(name):
                                to_hash.add(name)
                else:
                    to_hash.update(digests)
            except (OSError, subprocess.TimeoutExpired):
                to_hash.update(digests)
            for name in self.untracked() or ():
                if not bookkeeping(name):
                    to_hash.add(name)
            for name in extra:
                if name not in digests and not bookkeeping(name):
                    to_hash.add(name)
            for name in to_hash:
                value = blob_digest(self.root / name, algo=algo, buf=buf)
                if value is None:
                    digests.pop(name, None)
                else:
                    digests[name] = value
        else:
            names = walk(self.root, ['.']) + extra
            for name in sorted(set(names)):
                if bookkeeping(name):
                    continue
                value = blob_digest(self.root / name, algo=self._hash_algo, buf=buf)
                if value is not None:
                    digests[name] = value
        self._file_digests = digests
        return digests

    def files_hash(self):
        if self._files_hash is None:
            self._files_hash = digest(self.file_digests())
        return self._files_hash

    def save(self):
        migrating = (self.root / LEGACY_TASKS).exists()
        for task in self.tasks:
            if not TASK_ID.fullmatch(str(task.get('id', ''))):
                raise Refused(f'task id {task.get("id")!r} must look like F001', 2)
            name = f'{task["id"]}.json'
            path = self.root / TASKS / name
            # a task waits outside the working tree until `start` gives it a branch
            if self.queue and not migrating and not path.exists() and not task.get('branch') \
                    and task.get('state') in ('not_started', 'blocked', 'dropped'):
                path = self.queue / name
            elif self.queue:
                (self.queue / name).unlink(missing_ok=True)
            key = _task_key(task)
            prev = None if migrating else self._loaded.get(task['id'])
            if prev == (path, key) and path.exists():
                continue
            path.parent.mkdir(parents=True, exist_ok=True)
            if not path.exists() or read_json(path) != task:
                write_json(path, task)
            self._loaded[task['id']] = (path, key)
        (self.root / LEGACY_TASKS).unlink(missing_ok=True)


def walk(root, entries):
    names = []
    for entry in entries:
        base = root / entry
        if base.is_file():
            names.append(Path(entry).as_posix())
        for directory, subdirs, files in os.walk(base):
            rel_dir = Path(directory).relative_to(root).as_posix()
            subdirs[:] = [name for name in subdirs if name not in SKIP_DIRS
                          and not (rel_dir == 'docs' and name in ('runs', 'tasks'))]
            prefix = '' if rel_dir == '.' else rel_dir + '/'
            names.extend(prefix + name for name in files)
    return names


def stale_reason(state, task):
    """Why recorded evidence no longer supports the task's state, or None."""
    evidence = task.get('evidence') or {}
    if task.get('state') == 'passing':
        if evidence.get('version') in (2, 3) and evidence.get('taskHash') != task_hash(task, evidence['version']):
            return 'definition changed after done'
        return None
    if task.get('state') != 'verified':
        return None
    if evidence.get('version') != 3:
        return 'evidence predates this harness version'
    if evidence.get('taskHash') != task_hash(task):
        return 'definition changed after verify'
    if evidence.get('configHash') != state.config_hash():
        return 'config changed after verify'
    if evidence.get('filesHash') != state.files_hash():
        return 'files changed after verify'
    return None


def require_dependencies(state, task):
    waiting = [dep for dep in task.get('dependsOn') or [] if not state.satisfied(dep)]
    if waiting:
        raise Refused(f'{task["id"]} waits on {", ".join(waiting)}, which must be passing first')


def verification_reason(state, task):
    require_dependencies(state, task)
    evidence = task.get('evidence') or {}
    if evidence.get('status') != 'passed':
        return 'verification has not passed'
    return stale_reason(state, dict(task, state='verified'))


def find_cycle(tasks):
    graph = {task.get('id'): list(task.get('dependsOn') or []) for task in tasks}
    visiting, finished = [], set()

    def visit(node):
        if node in finished or node not in graph:
            return None
        if node in visiting:
            return visiting[visiting.index(node):] + [node]
        visiting.append(node)
        for dependency in graph[node]:
            cycle = visit(dependency)
            if cycle:
                return cycle
        visiting.pop()
        finished.add(node)
        return None

    for node in graph:
        cycle = visit(node)
        if cycle:
            return cycle
    return None


def problems(state):
    found = []
    checks = state.checks()
    for check in state.config.get('checks') or []:
        argv = check.get('argv') if isinstance(check, dict) else None
        if not isinstance(check, dict) or not check.get('id') or not isinstance(argv, list) or not argv \
                or not all(isinstance(part, str) for part in argv):
            found.append(f'{CONFIG}: each check needs an "id" and a non-empty "argv" list of strings')
    for entry in state.config.get('fingerprintPaths') or []:
        target = (state.root / entry).resolve()
        if target != state.root and state.root not in target.parents:
            found.append(f'{CONFIG}: fingerprint path {entry!r} is outside the repository')
        elif not target.exists():
            found.append(f'{CONFIG}: fingerprint path {entry!r} does not exist')
    seen = set()
    for task in state.tasks:
        task_id = task.get('id')
        if not isinstance(task_id, str) or not TASK_ID.fullmatch(task_id):
            found.append(f'task id {task_id!r} must look like F001')
            continue
        if task_id in seen:
            found.append(f'{task_id}: duplicate id')
        seen.add(task_id)
        if task.get('state') not in STATES:
            found.append(f'{task_id}: unknown state {task.get("state")!r}')
        if not task.get('behavior'):
            found.append(f'{task_id}: behavior is empty')
        for check_id in task.get('verification') or []:
            if check_id not in checks:
                found.append(f'{task_id}: check {check_id!r} is not defined in {CONFIG}')
        if task.get('state') == 'blocked' and not task.get('blockedReason'):
            found.append(f'{task_id}: blocked without a reason')
    for task in state.tasks:
        for dependency in task.get('dependsOn') or []:
            if dependency not in seen and not state.satisfied(dependency) and not state.known(dependency):
                found.append(f'{task.get("id")}: depends on unknown task {dependency}')
    in_progress = state.with_state('active', 'verified')
    if len(in_progress) > 1:
        found.append('more than one task in progress (active or verified): ' + ', '.join(t['id'] for t in in_progress))
    cycle = find_cycle(state.tasks)
    if cycle:
        found.append('dependency cycle: ' + ' -> '.join(cycle))
    return found


def run_order(state, task, changed=None):
    """The task's own checks, then the required ones. Given the changed files, a required check that declares
    `paths` is left out when none of them matches."""
    order = list(task.get('verification') or [])
    order += [check['id'] for check in state.config.get('checks') or []
              if isinstance(check, dict) and check.get('required') and check.get('id') not in order
              and (changed is None or not check.get('paths') or any(matches(name, check['paths']) for name in changed))]
    return order


def input_hash(digests, check):
    """Digest of the files a check declares in `paths`. None without `paths`: such a check always runs."""
    paths = check.get('paths')
    return digest({name: value for name, value in digests.items() if matches(name, paths)}) if paths else None


def check_line(result):
    timing = ' (reused: its files did not change)' if result.get('reused') else f' {result.get("seconds")}s'
    return f'{result.get("id")}: {result.get("outcome")} exit {result.get("exit")}{timing} {result.get("log") or ""}'.rstrip()


def tail(path):
    try:
        lines = path.read_text(encoding='utf-8', errors='replace').rstrip().splitlines()
    except OSError:
        return '(log unreadable)'
    return '\n'.join(lines[-TAIL_LINES:])


def run_check(root, check, log_path):
    started = time.monotonic()

    def result(outcome, code):
        return {'id': check['id'], 'outcome': outcome, 'exit': code,
                'seconds': round(time.monotonic() - started, 1), 'log': log_path.relative_to(root).as_posix()}

    with open(log_path, 'wb') as log:
        log.write(('$ ' + ' '.join(check['argv']) + '\n').encode())
        log.flush()
        try:
            package_command(root, check)
        except Refused as error:
            log.write(f'{error}\n'.encode())
            return result('invalid-command', 2)
        try:
            process = subprocess.Popen(check['argv'], cwd=root / check.get('cwd', '.'), stdout=log,
                                       stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, start_new_session=True)
        except OSError as error:
            log.write(f'cannot start: {error}\n'.encode())
            return result('missing-command', 127)
        try:
            code = process.wait(timeout=check.get('timeoutSeconds', 900))
        except subprocess.TimeoutExpired:
            stop(process)
            return result('timeout', 124)
        except BaseException:
            stop(process)
            raise
    if code == 0:  # nothing reads the log of a passed check
        log_path.unlink()
        return dict(result('passed', 0), log='')
    return result('failed', code)


def stop(process):
    try:
        if hasattr(os, 'killpg'):
            os.killpg(process.pid, signal.SIGKILL)
        else:
            process.kill()
    except OSError:
        pass
    process.wait()


def evidence_line(task):
    evidence = task.get('evidence') or {}
    status, when = evidence.get('status'), evidence.get('at', '?')
    if not status:
        return 'no verify yet'
    if status == 'merged':
        return f'merged by the owner at {when}' + (
            f'; checks without a pass: {", ".join(evidence["notPassed"])}' if evidence.get('notPassed') else '')
    if status == 'running':
        return f'verify running since {when}' if pid_alive(evidence.get('pid')) else f'verify interrupted at {when}'
    failed = [check for check in evidence.get('checks') or [] if check.get('outcome', 'passed') != 'passed']
    if status == 'failed' and failed:
        return f'verify failed at {when}: ' + '; '.join(
            f'{check.get("id")} {check.get("outcome")} (log {check.get("log")})' for check in failed)
    return f'verify {status} at {when}'


def shorten(text, width=90):
    text = ' '.join(str(text).split())
    return text if len(text) <= width else text[:width - 3] + '...'


def delivery(state):
    """How finished work reaches the base branch: 'pr' (branch, pull request, merge) needs an origin remote."""
    if state._delivery is not None:
        return state._delivery
    config = state.config.get('delivery')
    config = config if isinstance(config, dict) else {}
    root = state.root
    wanted = config.get('mode') or ('local' if config.get('requirePR') is False else 'pr')
    base = config.get('base') or config.get('defaultBranch')
    if not base:
        if wanted == 'pr':
            remote_head = (git(root, 'symbolic-ref', '--short', 'refs/remotes/origin/HEAD') or '').strip()
            base = remote_head.split('/', 1)[1] if '/' in remote_head else 'main'
        else:
            base = 'main'
    has_origin = (git(root, 'remote', 'get-url', 'origin') is not None) if wanted == 'pr' else False
    state._delivery = {'mode': wanted, 'wanted': wanted, 'hasOrigin': has_origin, 'base': base,
            'autoMerge': config.get('autoMerge') if config.get('autoMerge') in (True, LOW_RISK) else False,
            'autoPublish': config.get('autoPublish') is True,
            'merge': config.get('merge') if config.get('merge') in ('squash', 'merge', 'rebase') else 'squash',
            # one `done` call waits this long, below the 2-minute command limit common in agent tools
            'wait': float(config.get('checksWaitSeconds', 90)),
            'poll': float(os.environ.get('HARNESS_POLL_SECONDS', '10')),
            'register': float(os.environ.get('HARNESS_CHECKS_REGISTER_SECONDS', '60'))}
    return state._delivery


def same_task(theirs, ours):
    """Two records of one task, not two tasks that got the same number in two clones. Records written before
    tasks carried a `uid` have none on either side; for those the number alone decides, as it did then."""
    return bool(theirs) and theirs.get('uid') == ours.get('uid')


def closed_by_owner(task):
    """The owner merged its pull request by hand, and `done` recorded that."""
    return (task.get('delivery') or {}).get('mode') == 'merged'


def unmerged(state, task):
    """A passing task whose delivery has not reached origin's base branch yet (as of the last fetch)."""
    info = task.get('delivery') or {}
    if task.get('state') != 'passing' or info.get('mode') != 'pr':
        return False
    theirs = (state.base_states(info.get('base') or 'main') or {}).get(task.get('id'))
    return not same_task(theirs, task) or theirs.get('state') != 'passing'


def refresh(state):
    """With pull requests, fetch origin first, so that merges and task branches made elsewhere are known."""
    settings = delivery(state)
    if settings['mode'] == 'pr' and settings['hasOrigin']:
        git_or_refuse(state.root, 'fetch', '--quiet', 'origin')
        state.forget_base()


STOP_WORDS = frozenset({'a', 'an', 'the', 'is', 'are', 'was', 'were', 'be', 'to', 'of', 'in', 'on', 'for', 'with',
                        'and', 'or', 'gets', 'get', 'has', 'have', 'that', 'this', 'it', 'its', 's'})


def branch_name(task):
    raw_words = re.findall(r'[a-z0-9]+', str(task.get('behavior') or '').lower())
    slug = '-'.join(raw_words)
    if len(slug) > 32:
        words = [w for w in raw_words if w not in STOP_WORDS] or raw_words
        picked = []
        for word in words[:3]:
            candidate = '-'.join(picked + [word])
            if picked and len(candidate) > 32:
                break
            picked.append(word)
        slug = '-'.join(picked)
    return f'{task.get("type") or "feat"}/{str(task.get("id")).lower()}-{slug or "task"}'


TASK_BRANCH = re.compile(rf'(?:{"|".join(TYPES)})/(f\d{{3,}})-.+')


def branches_elsewhere(state):
    """Task branches, local or fetched from origin, whose task this queue does not know or shows as not started."""
    if state._branches_elsewhere is not None:
        return state._branches_elsewhere
    if not state.is_git():
        state._branches_elsewhere = []
        return state._branches_elsewhere
    here, known = state.branch(), {task.get('id'): task.get('state') for task in state.tasks}
    ref_roots = ('refs/heads', 'refs/remotes/origin') if delivery(state)['hasOrigin'] else ('refs/heads',)
    refs = git(state.root, 'for-each-ref', '--format=%(refname:lstrip=2)', *ref_roots) or ''
    found = set()
    for ref in refs.split():
        name = ref[len('origin/'):] if ref.startswith('origin/') else ref
        match = TASK_BRANCH.fullmatch(name)
        if match and name != here and known.get(match.group(1).upper(), 'not_started') == 'not_started':
            found.add(name)
    state._branches_elsewhere = sorted(found)
    return state._branches_elsewhere


def ensure_hooks(root):
    """Make git run `hook pre-commit` and `hook pre-push`: in .husky/ when husky runs the hooks (those files are
    committed, so every clone that installs dependencies gets them), else in this clone's .git/hooks. Returns notes."""
    custom = (git(root, 'config', '--get', 'core.hooksPath') or '').strip()
    husky = custom.startswith('.husky')
    if custom and not husky:
        return [f'note: git hooks come from {custom}; add `python3 scripts/harness.py hook pre-commit` and '
                f'`... hook pre-push` to that setup']
    location = '.husky' if husky else (git(root, 'rev-parse', '--git-path', 'hooks') or '').strip()
    if not location:
        return []
    directory = Path(location) if Path(location).is_absolute() else root / location
    notes = []
    for name in HOOKS:
        hook, line = directory / name, f'python3 scripts/harness.py hook {name}'
        text = hook.read_text(encoding='utf-8', errors='replace') if hook.exists() else ''
        if line in text:
            continue
        if husky and text:
            lines = text.rstrip('\n').split('\n')
            # the push check goes first so it reads the pushed refs; after a shebang line, if there is one
            at = (1 if lines[0].startswith('#!') else 0) if name == 'pre-push' else len(lines)
            text = '\n'.join(lines[:at] + [line] + lines[at:]) + '\n'
        elif husky:
            text = f'#!/bin/sh\n{line}\n'
        elif text and 'harness-bootstrap' not in text:
            notes.append(f'note: kept the existing {name} hook in {location}; add `{line}` to it')
            continue
        else:
            text = HOOK_SCRIPT.format(name=name)
        directory.mkdir(parents=True, exist_ok=True)
        hook.write_text(text, encoding='utf-8')
        hook.chmod(0o755)
    return notes


def worktree_branches(root, here=None):
    """Branches checked out in the other worktrees of this repository."""
    listed = git(root, 'worktree', 'list', '--porcelain') or ''
    current = current_branch(root) if here is None else here
    return {line[len('branch refs/heads/'):] for line in listed.splitlines()
            if line.startswith('branch refs/heads/')} - {current}


def worktree_of(root, branch):
    """This folder in the worktree that has the branch checked out, or None."""
    for entry in (git(root, 'worktree', 'list', '--porcelain') or '').split('\n\n'):
        lines = entry.splitlines()
        if f'branch refs/heads/{branch}' in lines:
            return Path(lines[0][len('worktree '):]) / (git(root, 'rev-parse', '--show-prefix') or '').strip()
    return None


def next_id(state):
    """One above every number in use: tasks here, on origin's base branch, in docs/archive, and in task branch names."""
    used = [number(task) for task in state.tasks if number(task) < 10 ** 9]
    used += [int(path.stem[1:]) for path in (state.root / 'docs/archive').glob('F*.json') if TASK_ID.fullmatch(path.stem)]
    used += [int(key[1:]) for key in state.base_states(delivery(state)['base']) or {} if TASK_ID.fullmatch(str(key))]
    refs = git(state.root, 'for-each-ref', '--format=%(refname)', 'refs/heads', 'refs/remotes') or ''
    used += [int(found) for found in re.findall(rf'/(?:{"|".join(TYPES)})/f(\d{{3,}})-', refs)]
    return max(used, default=0) + 1


def renumber(state, task, taken=()):
    """Give a task a fresh id, because another branch or clone used its number first. The tasks of this clone that
    wait for it follow; the tasks that came from the base branch keep pointing at the base branch's task."""
    old, on_base = task['id'], state.base_states(state.base) or {}
    new = f'F{max([next_id(state), *(int(key[1:]) + 1 for key in taken if TASK_ID.fullmatch(str(key)))]):03d}'
    for other in state.tasks:
        if old in (other.get('dependsOn') or []) and not same_task(on_base.get(other.get('id')), other):
            other['dependsOn'] = [new if dep == old else dep for dep in other['dependsOn']]
    task['id'] = new
    waiting = state.queue / f'{old}.json' if state.queue else None
    (waiting if waiting and waiting.exists() else state.root / TASKS / f'{old}.json').unlink(missing_ok=True)
    state.save()  # saved and said now, not at the end of the command: a later refusal must not lose the task
    print(f'note: another branch already uses {old}; this task is now {new}', file=sys.stderr)


def reconcile_queue(state, target, current_task):
    """Before a switch to `target`: keep local queue edits, take what changed there, refuse when both changed a task."""
    ancestor = (git(state.root, 'merge-base', 'HEAD', target) or '').strip()
    if not ancestor:
        raise Refused('cannot reconcile task queues without a common ancestor')
    base, remote = queue_at(state.root, ancestor) or [], queue_at(state.root, target) or []
    base_ids, theirs = {item['id'] for item in base}, {item['id']: item for item in remote}
    for ours in state.tasks:  # two clones queued different tasks under one number: the one not yet started moves
        if ours['id'] in theirs and ours['id'] not in base_ids and ours != theirs[ours['id']] \
                and ours.get('state') == 'not_started' and not ours.get('branch'):
            renumber(state, ours, theirs)

    def choose(old, ours, theirs, label):
        if ours == old:
            return theirs
        if theirs == old or ours == theirs:
            return ours
        raise Refused(f'concurrent task queue edits to {label}; reconcile {TASKS}/{label}.json with {target} before starting')

    base_tasks, local_tasks, remote_tasks = ({item['id']: item for item in tasks} for tasks in (base, state.tasks, remote))
    merged = []
    for ident in dict.fromkeys([*remote_tasks, *local_tasks]):
        ours = local_tasks.get(ident)
        if ours is not None and ours is not current_task and unmerged(state, ours):
            # Delivered on its own branch: its record reaches the base branch with its own pull request.
            if git(state.root, 'status', '--porcelain', '--', f'{TASKS}/{ident}.json'):
                raise Refused(f'{ident} has an uncommitted record: commit it on its branch before starting another task')
            value = remote_tasks.get(ident)
        elif ours is not None and closed_by_owner(ours) \
                and same_task(remote_tasks.get(ident), ours):
            # closed here after the owner merged it: the base branch has the earlier record, or one closed elsewhere
            value = remote_tasks[ident] if remote_tasks[ident].get('state') == 'passing' else ours
        else:
            value = choose(base_tasks.get(ident), ours, remote_tasks.get(ident), ident)
        if value is not None:
            merged.append(value)
    selected = next((item for item in merged if item['id'] == current_task['id']), None)
    if selected != current_task:
        raise Refused(f'{current_task["id"]} changed on {target}; reconcile before starting')
    # Keep the caller's task object; subsequent transitions must edit the reconciled queue.
    state.tasks = [current_task if item['id'] == current_task['id'] else item for item in merged]
    require_dependencies(state, current_task)


def prepare_branch(state, task, settings, fresh):
    """Put the working tree on the task's branch, cut from origin's base."""
    root, base = state.root, settings['base']
    dirty = uncommitted(root) or []
    # The definition of a new feature is written before its first task has a branch: it goes along to that branch.
    defined = [] if task.get('branch') or TASK_BRANCH.fullmatch(state.branch()) else \
        [name for name in dirty if name == 'docs/PROJECT.md' or name.startswith(CHANGES)]
    dirty = [name for name in dirty if name not in defined]
    if dirty:
        raise Refused(f'uncommitted changes: {", ".join(dirty[:5])}; commit them on their own task branch, stash, '
                      f'or discard them before switching to {task["id"]}')
    notes = [f'note: {", ".join(defined)} moved to this branch; commit with the task'] if defined else []
    remote = (git(root, 'rev-parse', '--verify', '--quiet', f'refs/remotes/origin/{base}') or '').strip()
    if not remote:
        raise Refused(f'origin has no {base} branch yet: commit the harness on {base} and push it once with '
                      f'`HARNESS_BASE_PUSH=1 git push -u origin {base}`, the only direct push; then `start` again')
    if git(root, 'cat-file', '-e', f'refs/remotes/origin/{base}:{CONFIG}') is None:
        raise Refused(f'origin/{base} has no {CONFIG}: merge the harness into {base} through its own pull request first')
    if git(root, 'cat-file', '-e', f'refs/remotes/origin/{base}:{LEGACY_TASKS}') is not None:
        # The first task on this runner replaces the single queue file with one file per task. A second branch
        # would do the same, and the two could not merge.
        busy = [other['id'] for other in state.tasks if other is not task and unmerged(state, other)] \
            + [found for found in branches_elsewhere(state) if found != task.get('branch') and (
                found in worktree_branches(root) or all(git(root, 'cat-file', '-e', f'{ref}:{LEGACY_TASKS}') is None
                                                        for ref in (found, f'origin/{found}')))]
        if busy:
            raise Refused(f'origin/{base} still has {LEGACY_TASKS}: {busy[0]} replaces it and must be merged first')
    taken = [found for found in branches_elsewhere(state) if f'/{task["id"].lower()}-' in found]
    if taken and not task.get('branch'):
        if same_task((state.base_states(base) or {}).get(task['id']), task):
            raise Refused(f'{task["id"]} is in progress on {taken[0]}: continue it there '
                          f'(`git switch {taken[0]}`, or the worktree that holds that branch)')
        renumber(state, task)
    name = task.get('branch')
    local = bool(name) and git(root, 'rev-parse', '--verify', '--quiet', f'refs/heads/{name}') is not None
    remote_branch = bool(name) and git(root, 'rev-parse', '--verify', '--quiet', f'refs/remotes/origin/{name}') is not None
    # an existing task branch holds its own records: only this task follows there
    resuming = not fresh and bool(name) and name != base and (local or remote_branch)
    target = (name if local else f'origin/{name}') if resuming else f'origin/{base}'
    runner = os.path.relpath(Path(__file__).resolve(), root)
    if git(root, 'cat-file', '-e', f'{target}:{LEGACY_TASKS}') is not None and \
            (git(root, 'rev-parse', f'{target}:{runner}') or '').strip() != (git(root, 'hash-object', runner) or '').strip():
        raise Refused(f'{target} has another version of the runner and still keeps {LEGACY_TASKS}, which this '
                      'runner replaces: merge the harness upgrade into it first')
    if resuming:
        command = ['switch', name] if local else ['switch', '-c', name, '--track', f'origin/{name}']
    else:
        reconcile_queue(state, target, task)  # may give the task a new number, so before its branch is named
        stem = name = branch_name(task)
        counter = 2
        while git(root, 'rev-parse', '--verify', '--quiet', f'refs/heads/{name}') is not None or \
                git(root, 'rev-parse', '--verify', '--quiet', f'refs/remotes/origin/{name}') is not None:
            name, counter = f'{stem}-{counter}', counter + 1
        command = ['switch', '-c', name, f'origin/{base}']
    unpushed = (git(root, 'rev-list', '--count', f'origin/{base}..{base}') or '0').strip()
    if unpushed not in ('', '0'):
        notes.append(f'note: local {base} has {unpushed} commits that are not on origin; they are not part of this branch')
    if state.branch() != name:
        # A record that is untracked here and tracked there would stop the switch; the copy in memory is newer.
        there = (git(root, 'ls-tree', '-r', '--name-only', target, '--', TASKS) or '').splitlines()
        hidden = [found for found in (git(root, 'ls-files', '--others', '--exclude-standard', '--', TASKS) or '').splitlines()
                  if found in there]
        carried = hidden
        if resuming:
            # Records git tracks and this working tree edited follow in memory, when the branch has them too.
            edited = [line[3:] for line in (git(root, 'status', '--porcelain', '--untracked-files=no', '--', TASKS)
                                            or '').splitlines() if not line.endswith(f'/{task["id"]}.json')]
            closed = {f'{TASKS}/{other["id"]}.json' for other in state.tasks if closed_by_owner(other)}
            lost = [found for found in edited if found not in there and found not in closed]
            if lost:
                raise Refused(f'{lost[0]} has uncommitted edits and {name} has no such record: commit them on the '
                              'branch of that task first')
            carried = hidden + edited
        for path in (TASKS, LEGACY_TASKS):  # the queue is held in memory and written back after the switch
            git(root, 'checkout', '--', path)
        for found in hidden:
            (root / found).unlink()
        try:
            git_or_refuse(root, *command)
        except Refused:
            state._loaded.clear()
            state.save()
            raise
        state._branch = name
        state._branches_elsewhere = None
        state._elsewhere = None
        state._loaded.clear()
        state.forget_files()
        if resuming:
            keep = {item['id']: item for item in state.tasks
                    if item is task or f'{TASKS}/{item["id"]}.json' in carried
                    or state.queue and (state.queue / f'{item["id"]}.json').exists()}
            state.tasks = [item for item in load_tasks(root) if item.get('id') not in keep] + list(keep.values())
            state.save()  # before a refusal can end the command: the records taken out of the way are back
            require_dependencies(state, task)
    task['branch'] = name
    task.pop('initial', None)  # written by earlier runners
    # the fork point, so a reused branch is not blamed for what changed on the base branch since
    task['baseCommit'] = (git(root, 'merge-base', 'HEAD', f'refs/remotes/origin/{base}') or remote).strip()
    return notes + [f'branch: {name}']


def next_step(state, found):
    if found:
        return 'fix the problems above (`validate` lists them)'
    active = state.with_state('active')
    if active:
        task = active[0]
        evidence = task.get('evidence') or {}
        if evidence.get('status') == 'running' and not pid_alive(evidence.get('pid')):
            return f'`verify {task["id"]}` again; the last run was interrupted'
        if evidence.get('status') == 'failed':
            return f'fix the failing check, then `verify {task["id"]}`'
        return f'implement {task["id"]}, then `verify {task["id"]}`'
    verified = state.with_state('verified')
    if verified:
        task = verified[0]
        reason = stale_reason(state, task)
        if reason:
            return f'`verify {task["id"]}` again ({reason})'
        return after_verify(state, task)
    waiting = [task for task in state.with_state('passing') if unmerged(state, task)]
    ready = state.ready()
    settings = delivery(state)
    if waiting and (not ready or any(may_merge(state, task, settings) for task in waiting)):
        return f'`done {waiting[0]["id"]}` to check its pull request and merge status'
    if ready:
        return f'`start {ready[0]["id"]}`'
    if state.with_state('blocked'):
        return 'every remaining task is blocked or waiting; resolve a blocker or add work. `done ID` closes a task whose ' \
               'pull request the owner merged'
    if state.with_state('not_started'):
        return 'remaining tasks wait on dependencies that are not passing; see `list`'
    return 'the queue is empty: add the next task or stop'


def cmd_status(root, args):
    state = State(root)
    found = problems(state)
    here, elsewhere = None, []
    if not state.is_git():
        print('git: not a repository')
    else:
        here = state.branch() or 'detached'
        head = (git(root, 'rev-parse', '--short', 'HEAD') or '').strip() or 'no commits'
        changed = (git(root, 'status', '--porcelain') or '').splitlines()
        print(f'git: {here} @ {head}, ' + (f'{len(changed)} uncommitted paths' if changed else 'clean'))
        settings = delivery(state)
        approval = 'commit and push need no approval' if settings['autoPublish'] else 'ask before commit and push'
        if settings['mode'] == 'pr':
            merge = {True: 'merges after the checks pass', False: 'waits for the owner to merge',
                     LOW_RISK: 'merges after the checks pass, or waits for the owner when the task needs a review'}[settings['autoMerge']]
            print(f'delivery: pull requests into {settings["base"]}; {approval}; `done` {merge}')
            elsewhere, held = branches_elsewhere(state), worktree_branches(root, here=state.branch())
            if set(elsewhere) & held:
                print('in progress in other worktrees: ' + ', '.join(sorted(set(elsewhere) & held)[:3]))
            elsewhere = [name for name in elsewhere if name not in held]  # a queue that lives on a task branch is not shown here
            if elsewhere:
                print('task branches this queue does not show: ' + ', '.join(elsewhere[:3])
                      + '; the task was started there, so its queue is newer')
        else:
            print(f'delivery: local; {approval}')
        if settings['mode'] == 'pr' and not settings['hasOrigin']:
            print('delivery blocked: origin is missing; configure it before PR delivery')
    try:
        last = json.loads((root / WRAPUP).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        last = None
    if isinstance(last, dict):
        print(f'last wrapup: {"clean" if last.get("clean") else "not clean"} at {last.get("at")}'
              + ''.join(f'; {problem}' for problem in (last.get('problems') or [])[:3])
              + (f'; note: {last["note"]}' if last.get('note') else ''))
    by_state = {name: [] for name in STATES}
    for task in sorted(state.tasks, key=number):
        bucket = by_state.get(task.get('state'))
        if bucket is not None:
            bucket.append(task)
    in_progress = sorted(by_state['active'] + by_state['verified'], key=number)
    checks = state.checks()
    for task in in_progress:
        print(f'{task["state"]}: {task["id"]} {task.get("behavior")}')
        if task.get('branch'):
            print(f'  branch: {task["branch"]}' + (f' (you are on {here}: `git switch {task["branch"]}`)'
                                                     if here and here != task['branch'] else ''))
        for index, item in enumerate(task.get('acceptance') or [], 1):
            print(f'  accept {index}: {item}')
        for check_id in run_order(state, task):
            argv = checks.get(check_id, {}).get('argv')
            print(f'  check {check_id}: ' + (' '.join(argv) if argv else f'MISSING from {CONFIG}'))
        if task.get('keep'):
            print('  must not change: ' + '; '.join(task['keep']))
        if task.get('refs'):
            print('  refs: ' + ', '.join(task['refs']))
        reason = stale_reason(state, task)
        print('  last: ' + evidence_line(task) + (f' [stale: {reason}]' if reason else ''))
        if needs_review(state, task):
            print('  review: ' + review_line(state, task))
        if (task.get('failedVerifies') or 0) >= 2:
            print(f'  failed verifies in a row: {task["failedVerifies"]}')
        for note in (task.get('notes') or [])[-3:]:
            print(f'  note: {note}')
    for task in by_state['passing']:
        if unmerged(state, task):
            print(f'waiting for merge: {task["id"]} on {task["delivery"].get("branch")}; '
                  f'`done {task["id"]}` checks the pull request and merge status')
    ready = state.ready()
    ready_ids = {task.get('id') for task in ready}
    if ready:
        print('ready: ' + '; '.join(f'{task["id"]} {task.get("behavior")}' for task in ready[:3])
              + (f' (+{len(ready) - 3} more)' if len(ready) > 3 else ''))
    waiting = [task for task in by_state['not_started']
               if task.get('id') not in ready_ids and task['id'] not in state.elsewhere()]
    if waiting:
        print('waiting: ' + '; '.join(
            f'{task["id"]} on ' + ', '.join(dep for dep in task.get('dependsOn') or [] if not state.satisfied(dep))
            for task in waiting[:3]) + (f' (+{len(waiting) - 3} more)' if len(waiting) > 3 else ''))
    for task in by_state['blocked']:
        print(f'blocked: {task["id"]} {task.get("blockedReason")}')
    dropped = {task['id'] for task in by_state['dropped']}
    for task in sorted(by_state['not_started'] + by_state['blocked'], key=number):
        gone = [dep for dep in task.get('dependsOn') or [] if dep in dropped]
        if gone:
            print(f'attention: {task["id"]} depends on dropped {", ".join(gone)}; `edit {task["id"]} --after ...`')
    for task in by_state['passing']:
        reason = stale_reason(state, task)
        if reason:
            print(f'attention: {task["id"]} passing but {reason}; `reopen {task["id"]}` or restore the definition')
    for legacy in ('docs/handoff.json', 'docs/SESSION_HANDOFF.md', 'docs/PLAN.md'):
        if (root / legacy).exists():
            print(f'attention: legacy {legacy}; move what is still true into task notes or docs/PROJECT.md, then delete it')
    changes_dir = root / 'docs/changes'
    if changes_dir.is_dir() and not in_progress and not ready and not waiting and not by_state['blocked']:
        stale_changes = sorted(path.name for path in changes_dir.glob('*.md'))
        if stale_changes:
            print(f'attention: finished change spec(s) in docs/changes/: {", ".join(stale_changes)}; '
                  'promote durable rules to docs/PROJECT.md and delete them')
    for problem in found:
        print(f'problem: {problem}')
    counts = {name: len(by_state[name]) for name in STATES}
    print('tasks: ' + ', '.join(f'{count} {name.replace("_", " ")}' for name, count in counts.items() if count) if state.tasks else 'tasks: none')
    if elsewhere and not in_progress:
        print(f'next: `git switch {elsewhere[0]}`, then `status` there')
    else:
        print('next: ' + next_step(state, found))
    return 0


def cmd_list(root, args):
    state = State(root)
    hidden = {}
    for task in sorted(state.tasks, key=number):
        if task.get('state') in ('passing', 'dropped') and not args.all:
            hidden[task['state']] = hidden.get(task['state'], 0) + 1
            continue
        waits = [dep for dep in task.get('dependsOn') or [] if not state.satisfied(dep)]
        extra = f' [waits on {", ".join(waits)}]' if waits and task.get('state') == 'not_started' else ''
        if task.get('state') == 'blocked':
            extra = f' [{task.get("blockedReason")}]'
        refs = f' ({", ".join(task["refs"])})' if task.get('refs') else ''
        print(f'{task.get("id")} {task.get("state", "?"):<11} {shorten(task.get("behavior"), 80)}{refs}{extra}')
    if hidden:
        print('(' + ', '.join(f'{count} {name}' for name, count in hidden.items()) + ' hidden; `list --all` shows them)')
    if not state.tasks:
        print('no tasks')
    return 0


def cmd_show(root, args):
    state = State(root)
    task = state.task(args.id)
    checks = state.checks()
    print(f'{task["id"]} [{task.get("state")}] {task.get("type") or "feat"}: {task.get("behavior")}')
    for key, label in (('dependsOn', 'depends on'), ('refs', 'refs')):
        if task.get(key):
            print(f'{label}: ' + ', '.join(task[key]))
    for row in referenced_rows(root, task.get('refs') or []):
        print(f'  {row}')
    if task.get('keep'):
        print('must not change: ' + '; '.join(task['keep']))
    for key in ('branch', 'spec', 'plan', 'blockedReason', 'baseCommit'):
        if task.get(key):
            print(f'{key}: {task[key]}')
    if needs_review(state, task) or (task.get('evidence') or {}).get('review'):
        print('review: ' + review_line(state, task))
    for index, item in enumerate(task.get('acceptance') or [], 1):
        print(f'accept {index}: {item}')
    for check_id in run_order(state, task):
        argv = checks.get(check_id, {}).get('argv')
        own = '' if check_id in (task.get('verification') or []) else ' (required)'
        print(f'check {check_id}: ' + (' '.join(argv) if argv else 'MISSING') + own)
    evidence = task.get('evidence') or {}
    print('last: ' + evidence_line(task))
    for check in evidence.get('checks') or []:
        print('  ' + check_line(check))
    for index, proof in (evidence.get('proof') or {}).items():
        print(f'proof {index}: {proof}')
    if evidence.get('changedDuringRun'):
        print('  checks changed files: ' + ', '.join(evidence['changedDuringRun']))
    if evidence.get('commit'):
        print(f'  done at commit {evidence["commit"]}')
    if unmerged(state, task):
        print(f'delivery: waiting for merge of {task["delivery"].get("branch")}')
    reason = stale_reason(state, task)
    if reason:
        print(f'stale: {reason}')
    for note in task.get('notes') or []:
        print(f'note: {note}')
    return 0


def clear_or(values):
    return [] if values == ['none'] else values


def check_references(state, task_id, checks=None, deps=None):
    known = state.checks()
    unknown = [check for check in checks or [] if check not in known]
    if unknown:
        raise Refused(f'unknown check {", ".join(unknown)}; defined in {CONFIG}: {", ".join(known) or "none yet"}', 2)
    ids = {task.get('id') for task in state.tasks}
    missing = [dep for dep in deps or []
               if dep == task_id or (dep not in ids and not state.satisfied(dep) and not state.known(dep))]
    if missing:
        raise Refused(f'invalid dependency {", ".join(missing)}', 2)


def cmd_add(root, args):
    with Lock(root) as lock:
        state = State(root, common_dir=lock.common_dir)
        check_references(state, None, args.check, args.after)
        task = {'id': f'F{next_id(state):03d}', 'type': args.type, 'behavior': args.behavior, 'acceptance': args.accept,
                'dependsOn': args.after, 'state': 'not_started', 'verification': args.check,
                'refs': args.ref, 'keep': args.keep, 'review': args.review, 'notes': [],
                'blockedReason': None, 'evidence': None, 'uid': os.urandom(8).hex()}
        state.tasks.append(task)
        state.save()
    print(f'added {task["id"]}: {args.behavior}')
    return 0


def cmd_edit(root, args):
    with Lock(root) as lock:
        state = State(root, common_dir=lock.common_dir)
        task = state.task(args.id)
        before = task_hash(task)
        if args.behavior is not None:
            task['behavior'] = args.behavior
        if args.type is not None:
            task['type'] = args.type
        if args.accept:
            task['acceptance'] = args.accept
        if args.check:
            check_references(state, task['id'], checks=clear_or(args.check))
            task['verification'] = clear_or(args.check)
        if args.after:
            check_references(state, task['id'], deps=clear_or(args.after))
            task['dependsOn'] = clear_or(args.after)
        if args.ref:
            task['refs'] = clear_or(args.ref)
        if args.keep:
            task['keep'] = clear_or(args.keep)
        if args.review is not None:
            task['review'] = args.review == 'on'
        cycle = find_cycle(state.tasks)
        if cycle:
            raise Refused('dependency cycle: ' + ' -> '.join(cycle), 2)
        state.save()
    print(f'updated {task["id"]}')
    if task_hash(task) != before and task.get('state') == 'verified':
        print(f'its verification no longer matches the definition: `verify {task["id"]}` again')
    if task_hash(task) != before and task.get('state') == 'passing':
        print(f'it is passing under the old definition: `reopen {task["id"]} --reason ...` if code must change')
    return 0


def transition(root, task_id, change):
    with Lock(root) as lock:
        state = State(root, common_dir=lock.common_dir)
        task = state.task(task_id)
        message = change(state, task)
        state.save()
    print(message)
    return 0


def head_commit(root):
    """The commit work starts from; must-not-change paths are compared against it."""
    return (git(root, 'rev-parse', 'HEAD') or '').strip() or None


def begin_work(state, task, fresh):
    """Switch to the task's branch (pull-request delivery) or record the starting commit, then check the git hooks."""
    settings = delivery(state)
    if settings['mode'] == 'pr':
        if not settings['hasOrigin']:
            raise Refused('pull-request delivery needs an origin remote; set delivery.mode to local only with user authorization')
        notes = prepare_branch(state, task, settings, fresh)
    else:
        notes = []
        if fresh or not task.get('baseCommit'):  # a restart keeps the commit the task began from, and so what it changed
            task['baseCommit'] = head_commit(state.root)
    if state.is_git():
        notes += ensure_hooks(state.root)
    return notes


def cmd_start(root, args):
    def change(state, task):
        if task.get('state') not in ('not_started', 'blocked'):
            hint = f' (use `reopen {task["id"]}`)' if task.get('state') in ('verified', 'passing') else ''
            raise Refused(f'{task["id"]} is {task.get("state")}{hint}')
        busy = state.with_state('active', 'verified')
        if busy:
            raise Refused(f'{busy[0]["id"]} is {busy[0]["state"]}; finish it (`verify`, commit, `done`) or `block` it first')
        refresh(state)
        waiting = [dep for dep in task.get('dependsOn') or [] if not state.satisfied(dep)]
        if waiting:
            raise Refused(f'{task["id"]} waits on {", ".join(waiting)}, which must be passing first')
        notes = begin_work(state, task, fresh=False)
        task['state'], task['blockedReason'] = 'active', None
        lines = [f'  accept {index}: {item}' for index, item in enumerate(task.get('acceptance') or [], 1)]
        lines += ['  must not change: ' + '; '.join(task['keep'])] if task.get('keep') else []
        lines += [f'  {row}' for row in referenced_rows(state.root, task.get('refs') or [])]
        return '\n'.join([f'started {task["id"]}: {task.get("behavior")}', *lines, *notes,
                          f'next: implement it, then `verify {task["id"]}`'])
    return transition(root, args.id, change)


def cmd_block(root, args):
    def change(state, task):
        if task.get('state') not in ('not_started', 'active'):
            raise Refused(f'{task["id"]} is {task.get("state")}; only not_started or active tasks can be blocked')
        task['state'], task['blockedReason'] = 'blocked', args.reason
        task.setdefault('notes', []).append(f'{now()[:10]} blocked: {args.reason}')
        return f'blocked {task["id"]}: {args.reason}'
    return transition(root, args.id, change)


def cmd_reopen(root, args):
    def change(state, task):
        if task.get('state') not in ('verified', 'passing'):
            raise Refused(f'{task["id"]} is {task.get("state")}; reopen applies to verified or passing tasks')
        busy = [other for other in state.with_state('active', 'verified') if other is not task]
        if busy:
            raise Refused(f'{busy[0]["id"]} is {busy[0]["state"]}; finish or block it first')
        refresh(state)
        notes = begin_work(state, task, fresh=task.get('state') == 'passing' and not unmerged(state, task))
        task['state'] = 'active'
        task.pop('delivery', None)
        task.setdefault('notes', []).append(f'{now()[:10]} reopened: {args.reason}')
        return '\n'.join([f'reopened {task["id"]}', *notes,
                          f'next: change what the reason requires, then `verify {task["id"]}`'])
    return transition(root, args.id, change)


def cmd_note(root, args):
    def change(state, task):
        task.setdefault('notes', []).append(f'{now()[:10]} {args.text}')
        return f'noted on {task["id"]}'
    return transition(root, args.id, change)


def require_task_branch(state, task, settings):
    """In pull-request delivery, work on the task's own branch, never on the base branch."""
    if settings['mode'] != 'pr':
        return
    if not settings['hasOrigin']:
        raise Refused('pull-request delivery needs an origin remote; local delivery requires explicit configuration')
    here, expected = state.branch(), task.get('branch')
    if expected and here != expected:
        raise Refused(f'{task["id"]} is built on {expected}, but you are on {here or "a detached HEAD"}: `git switch {expected}`')
    if not expected and here == settings['base']:
        raise Refused(f'{task["id"]} has no task branch and you are on {settings["base"]}: '
                      f'`git switch -c {branch_name(task)}`, then run the command again')
    task['branch'] = expected or here


def cmd_verify(root, args):
    with Lock(root) as lock:
        common_dir = lock.common_dir
        state = State(root, common_dir=common_dir)
        task = state.task(args.id)
        others = [other['id'] for other in state.with_state('active', 'verified') if other is not task]
        if task.get('state') not in ('active', 'verified') or others:
            raise Refused(f'{task["id"]} is {task.get("state")}; verify runs on the task in progress'
                          + (f' ({", ".join(others)} is in progress)' if others else ' (`start` it first)'))
        require_task_branch(state, task, delivery(state))
        require_dependencies(state, task)
        checks = state.checks()
        order = run_order(state, task, state.changed_since(task['baseCommit']) if task.get('baseCommit') else None)
        missing = [check_id for check_id in order if check_id not in checks]
        if missing:
            raise Refused(f'checks not defined in {CONFIG}: {", ".join(missing)}', 2)
        if not order:
            raise Refused(f'no check covers this change: name one with `edit {task["id"]} --check ...`, '
                          f'or add a required check to {CONFIG}')
        skipped = [check_id for check_id in run_order(state, task) if check_id not in order]
        previous = task.get('evidence') or {}
        if previous.get('status') == 'running' and pid_alive(previous.get('pid')):
            raise Refused(f'verify of {task["id"]} is already running (pid {previous["pid"]})')
        manual = not needs_review(state, task)
        if args.proof and task.get('state') == 'verified' and not stale_reason(state, task):
            task['evidence']['proof'] = parse_proof(args.proof, task, manual=manual)
            state.save()
            print(f'proof recorded for {task["id"]}; nothing changed since the checks passed, so they did not run again')
            print('next: ' + after_verify(state, task))
            return 0
        started, definition = now(), task_hash(task)
        configuration = state.config_hash()
        try:  # without --proof, the proof recorded earlier stays while the task is unchanged and its checks still run
            earlier = [f'{key}={value}' for key, value in (previous.get('proof') or {}).items()
                       if previous.get('taskHash') == definition]
            proof = parse_proof(args.proof or earlier, task, order, manual) if args.proof or earlier else {}
        except Refused:
            if args.proof:
                raise
            proof = {}
        task['evidence'] = {'version': 3, 'status': 'running', 'at': started, 'pid': os.getpid()}
        state.save()
    runs = root / RUNS
    runs.mkdir(parents=True, exist_ok=True)
    stamp = started.replace('-', '').replace(':', '')
    before = state.file_digests()
    # A check that declares `paths` is not run again while those files, and the config, are as they were when it passed.
    earlier = {item.get('id'): item for item in previous.get('checks') or []} \
        if previous.get('configHash') == configuration else {}
    results = []
    for check_id in order:
        inputs, old = input_hash(before, checks[check_id]), earlier.get(check_id) or {}
        if inputs and old.get('outcome') == 'passed' and old.get('inputs') == inputs:
            results.append(dict(old, seconds=0.0, reused=True))
        else:
            result = run_check(root, checks[check_id], runs / f'{task["id"]}-{stamp}-{check_id}.log')
            results.append(dict(result, inputs=inputs) if inputs else result)
    state.forget_files()
    path_rules = [rule for rule in task.get('keep') or [] if is_path_rule(rule)]
    if path_rules:
        touched = state.changed_since(task.get('baseCommit'))
        if touched is None:
            results.append({'id': 'keep', 'outcome': 'failed', 'exit': 1, 'seconds': 0.0,
                            'log': f'{RUNS}/{task["id"]}-{stamp}-keep.log'})
            (root / results[-1]['log']).write_text('cannot check must-not-change paths: git or the starting commit is unavailable\n')
        else:
            hits = [f'{name} (matches {rule})' for name in touched for rule in path_rules if matches(name, [rule])]
            keep_log = runs / f'{task["id"]}-{stamp}-keep.log'
            if hits:
                keep_log.write_text(''.join(f'changed a must-not-change path: {hit}\n' for hit in hits), encoding='utf-8')
            results.append({'id': 'keep', 'outcome': 'failed' if hits else 'passed', 'exit': 1 if hits else 0,
                            'seconds': 0.0, 'log': keep_log.relative_to(root).as_posix() if hits else ''})
    problems = task_scan(root, task, untracked=state.untracked()) if task.get('baseCommit') else None
    if problems:
        scan_log = runs / f'{task["id"]}-{stamp}-scan.log'
        scan_log.write_text(''.join(problem + '\n' for problem in problems), encoding='utf-8')
        results.append({'id': 'scan', 'outcome': 'failed', 'exit': 1, 'seconds': 0.0,
                        'log': scan_log.relative_to(root).as_posix()})
    with Lock(root, common_dir=common_dir):
        state = State(root, common_dir=common_dir)
        task = state.task(args.id)
        if (task.get('evidence') or {}).get('at') != started or task.get('state') not in ('active', 'verified'):
            raise Refused(f'{task["id"]} changed while its checks ran (now {task.get("state")}); '
                          f'this result was not recorded, logs are in {RUNS}/')
        after = state.file_digests()
        changed = sorted(name for name in set(before) | set(after) if before.get(name) != after.get(name))
        passed = not changed and all(result['outcome'] == 'passed' for result in results)
        try:
            require_dependencies(state, task)
        except Refused as error:
            passed = False
            print(f'verification rejected: {error}')
        if task_hash(task) != definition or state.config_hash() != configuration:
            passed = False
            print('verification rejected: task, config or files changed during checks')
        task['evidence'] = {'version': 3, 'status': 'passed' if passed else 'failed', 'at': started,
                            'checks': results, 'taskHash': definition, 'filesHash': state.files_hash(),
                            'configHash': configuration, 'proof': proof}
        if previous.get('review'):  # a review stays valid until a file it covers changes
            task['evidence']['review'] = previous['review']
        if changed:
            task['evidence']['changedDuringRun'] = changed[:20]
        task['state'] = 'verified' if passed else 'active'
        task['failedVerifies'] = 0 if passed else int(task.get('failedVerifies') or 0) + 1
        state.save()
    seconds = sum(result['seconds'] for result in results)
    if passed:
        print(f'verify {task["id"]}: passed ({len(results)} checks, {seconds:.1f}s)')
    else:
        print(f'verify {task["id"]}: FAILED')
    for result in results:
        print('  ' + check_line(result))
    if skipped:
        print('  not run, no changed file matches their paths: ' + ', '.join(skipped))
    if task.get('baseCommit') and state.changed_since(task['baseCommit']) == []:
        print(f'note: {task["id"]} changed no file. If the behavior already existed, `drop {task["id"]}` instead of proving it')
    if changed:
        print('verification rejected: inputs changed during checks: ' + ', '.join(changed[:5]))
    for result in [result for result in results if result['outcome'] != 'passed'][:2]:
        print(f'--- last {TAIL_LINES} lines of {result["log"]} ---\n{tail(root / result["log"])}')
    if not passed and task['failedVerifies'] >= 3:
        print(f'{task["failedVerifies"]} failed verifies in a row: if you have no new idea, '
              f'`note {task["id"]} "what you tried"` and `block {task["id"]} --reason "..."`')
    print('next: ' + (after_verify(state, task) if passed else f'fix the cause, then `verify {task["id"]}`'))
    return 0 if passed else 1


def parse_proof(items, task, checks=None, manual=False):
    proof = {}
    if checks is None:
        checks = [check['id'] for check in (task.get('evidence') or {}).get('checks', [])
                  if check.get('outcome') == 'passed' and check.get('exit') == 0 and check['id'] not in ('keep', 'scan')]
    if manual:  # outside review paths a line may rest on a command the agent ran, said plainly instead of pinned on a check
        checks = [*checks, 'manual']
    for item in items:
        index, separator, text = item.partition('=')
        if not separator or not index.strip().isdigit() or not text.strip():
            raise Refused(f'--proof takes "N=<test or check that proves criterion N>", got {item!r}', 2)
        index = str(int(index))
        if not 1 <= int(index) <= len(task.get('acceptance') or []):
            raise Refused(f'unknown acceptance criterion {index}', 2)
        if index in proof:
            raise Refused(f'duplicate proof for criterion {index}', 2)
        if text.strip().split(':', 1)[0] not in checks:
            raise Refused(f'proof must name an executed passing check'
                          + (' or start with `manual:`' if manual else '') + f': {text.strip()!r}', 2)
        proof[index] = text.strip()
    missing = [str(n) for n in range(1, len(task.get('acceptance') or []) + 1) if str(n) not in proof]
    if missing:
        raise Refused(f'name what proves each acceptance criterion: add --proof for {", ".join(missing)} '
                      f'(`show {task["id"]}` lists them)')
    return proof


def owner_merged(state, task):
    """The merged pull request of a task the harness did not deliver itself, or None."""
    root, branch = state.root, task.get('branch')
    pr = pull_request(root, branch) if branch else None
    head = (pr or {}).get('headRefOid')
    if not head or pr.get('state') != 'MERGED':
        return None
    if git(root, 'cat-file', '-e', head) is None:  # the owner added commits before merging, and the branch is gone
        git(root, 'fetch', '--quiet', 'origin', f'refs/pull/{pr["number"]}/head')
    if task.get('baseCommit') and git(root, 'merge-base', '--is-ancestor', head, task['baseCommit']) is not None:
        return None  # the task was reopened after that merge
    if git(root, 'rev-parse', '--verify', '--quiet', f'refs/heads/{branch}') is not None:
        folder = worktree_of(root, branch)
        later = git(root, 'diff', '--name-only', '-z', f'{head}...refs/heads/{branch}')
        if later is None or any(name and not bookkeeping(name) for name in later.split('\0')) \
                or folder and uncommitted(folder):
            print(f'note: {pr["url"]} is merged, but {branch} has work that is not in it', file=sys.stderr)
            return None
    return pr


def close_merged(state, task, pr):
    """Record what the owner merged, and which checks never passed. The record travels with the next pull request."""
    passed = {check.get('id') for check in (task.get('evidence') or {}).get('checks') or [] if check.get('outcome') == 'passed'}
    changed = None
    if task.get('baseCommit') and git(state.root, 'cat-file', '-e', pr['headRefOid']) is not None:
        names = git(state.root, 'diff', '--name-only', '--no-renames', '--relative', '-z', f'{task["baseCommit"]}...{pr["headRefOid"]}')
        changed = None if names is None else [name for name in names.split('\0') if name]
    missing = [check_id for check_id in run_order(state, task, changed) if check_id not in passed]
    task['state'], task['blockedReason'] = 'passing', None
    task['delivery'] = {'mode': 'merged', 'branch': task['branch'], 'url': pr['url']}
    task['evidence'] = dict(task.get('evidence') or {}, version=3, status='merged', at=now(), doneAt=now(),
                            taskHash=task_hash(task), notPassed=missing)
    task.setdefault('notes', []).append(f'{now()[:10]} merged by the owner: {pr["url"]}'
                                        + (f'; checks without a pass: {", ".join(missing)}' if missing else ''))
    state.save()
    print(f'{task["id"]} closed: the owner merged {pr["url"]}')
    if missing:
        print(f'checks without a pass: {", ".join(missing)}; run `check {" ".join(missing)}` when they can run')
    print(f'the record in {TASKS}/ goes with the next pull request')
    print('next: ' + next_step(state, []))
    return 0


def cmd_done(root, args):
    resumed = merged = False
    with Lock(root) as lock:
        common_dir = lock.common_dir
        state = State(root, common_dir=common_dir)
        task = state.task(args.id)
        settings = delivery(state)
        info = task.get('delivery') or {}
        if task.get('state') == 'passing' and info.get('mode') == 'pr':
            pr = pull_request(root, info.get('branch'))
            merged, resumed = bool(pr and pr.get('state') == 'MERGED'), True
            if not merged:
                require_task_branch(state, task, settings)
                reason = verification_reason(state, task)
                if settings['mode'] != 'pr' or reason:
                    raise Refused(f'{task["id"]} needs fresh verification before delivery: '
                                  f'{reason or "delivery mode changed"}; reopen, verify and review again')
                parse_proof([f'{key}={value}' for key, value in task['evidence'].get('proof', {}).items()], task, manual=True)
                if (task.get('review') or task['evidence'].get('review')) and not review_passed(state, task):
                    raise Refused('pending delivery needs a fresh independent review')
                if uncommitted(root):
                    raise Refused('commit the verified change before resuming delivery')
        else:
            if task.get('state') in ('active', 'blocked', 'verified') and settings['mode'] == 'pr' and settings['hasOrigin']:
                git(root, 'fetch', '--quiet', 'origin')
                state.forget_base()
                pr = owner_merged(state, task)
                if pr:
                    return close_merged(state, task, pr)
            if task.get('state') != 'verified':
                raise Refused(f'{task["id"]} is {task.get("state")}; `verify {task["id"]}` must pass first')
            proof = parse_proof(args.proof or [f'{key}={value}' for key, value in
                                (task.get('evidence') or {}).get('proof', {}).items()], task,
                                manual=not needs_review(state, task))
            reason = verification_reason(state, task)
            if reason:
                raise Refused(f'{task["id"]} evidence is stale ({reason}); run `verify {task["id"]}` again')
            if needs_review(state, task) and (not review_passed(state, task) or proof != task['evidence'].get('proof')):
                raise Refused(f'{task["id"]} is not reviewed: ' + review_step(state, task))
            commit = None
            pending = uncommitted(root)
            if pending is not None:
                if pending:
                    raise Refused('commit the verified change first; uncommitted: ' + ', '.join(pending[:5])
                                  + (' ...' if len(pending) > 5 else ''))
                commit = (git(root, 'rev-parse', '--short', 'HEAD') or '').strip() or None
            if settings['mode'] == 'pr':
                require_task_branch(state, task, settings)
                if task['branch'] == settings['base']:
                    raise Refused(f'{task["id"]} is on {settings["base"]}, which changes only through pull requests: '
                                  f'`git switch -c {branch_name(task)}`, then `done {task["id"]}` again')
                git(root, 'fetch', '--quiet', 'origin')
                state.forget_base()
                theirs = (state.base_states(settings['base']) or {}).get(task['id'])
                if theirs and not same_task(theirs, task):  # another clone delivered a different task under this number
                    renumber(state, task)
                task['delivery'] = {'mode': 'pr', 'branch': task['branch'], 'base': settings['base']}
            task['state'] = 'passing'
            task['evidence'].update({'commit': commit, 'doneAt': now(), 'proof': proof})
            state.save()
            if settings['mode'] != 'pr':
                ready = state.ready()
                print(f'{task["id"]} passing' + (f' at {commit}' if commit else ''))
                q_refs = [ref for ref in task.get('refs') or [] if re.fullmatch(r'Q-\d+', str(ref))]
                if q_refs:
                    print(f'note: if this answered {", ".join(q_refs)}, delete them from docs/PROJECT.md')
                print('next: ' + (f'`start {ready[0]["id"]}`' if ready else '`status`')
                      + f'; commit {TASKS}/ with your next change')
                return 0
    if merged:
        base = info.get('base') or settings['base']
        if state.branch() != info.get('branch') or info.get('branch') == base:
            print(f'{args.id} is already merged into {base}')
            return 0
        return finish_merge(root, args.id, info['branch'], base, pr['url'], pr.get('headRefOid'), common_dir=common_dir)
    return deliver(root, task['id'], settings, resumed, state=state)


def task_commits(root, base, branch):
    """(subject, body) of the commits the pull request delivers, oldest first, without the runner's own."""
    log = git(root, 'log', '--no-merges', '--reverse', '--format=%s%x1f%b%x1e',
              f'refs/remotes/origin/{base}..refs/heads/{branch}') or ''
    commits = [entry.strip('\n').split('\x1f', 1) for entry in log.split('\x1e') if entry.strip()]
    return [(subject, body.strip()) for subject, body in commits if not re.fullmatch(r'chore: mark \S+ passing', subject)]


def pr_title(task, commits):
    title = commits[0][0] if commits else f'{task.get("type") or "feat"}: {task.get("behavior") or task["id"]}'
    return shorten(title, 72)


def weaker_section(weaker):
    return ['', '## Weaker checks', ''] + [f'- {item}' for item in weaker]


def pr_body(task, commits, head, weaker=()):
    """Concise pull request description: summary from commit bodies, plus a short test plan."""
    summary = '\n\n'.join(body for _, body in commits if body) or shorten(task.get('behavior') or '', 200)
    lines = ['## Summary', '', summary]
    if len(commits) > 1:
        lines += ['', '## Changes', ''] + [f'- {subject}' for subject, _ in commits]
    checks = (task.get('evidence') or {}).get('checks') or []
    passed = [check.get('id') for check in checks if check.get('outcome') == 'passed']
    failed = [f'{check.get("id")} ({check.get("outcome")})' for check in checks if check.get('outcome') != 'passed']
    if passed or failed:
        lines += ['', '## Test plan', '']
        if passed:
            lines.append(f'- [x] `{"`, `".join(passed)}` passed (`{head[:7]}`)')
        for item in failed:
            lines.append(f'- [ ] {item}')
    if weaker:
        lines += weaker_section(weaker)
    return '\n'.join(lines) + '\n'


def pull_request(root, branch):
    shown = gh(root, 'pr', 'view', branch, '--json', 'number,url,state,headRefOid,body')
    if shown.returncode != 0:
        return None
    try:
        return json.loads(shown.stdout)
    except ValueError:
        return None


def wait_for_checks(root, number_, settings):
    """('pass' | 'fail' | 'pending', checks) or ('error', gh output) once nothing is pending or this call's wait is over."""
    started = time.monotonic()
    workflows = root / '.github/workflows'
    expect_checks = workflows.is_dir() and any('pull_request' in path.read_text(encoding='utf-8', errors='replace')
                                               for path in workflows.glob('*.y*ml'))
    while True:
        result = gh(root, 'pr', 'checks', str(number_), '--json', 'name,bucket,link')
        elapsed = time.monotonic() - started
        try:
            checks = json.loads(result.stdout)
        except ValueError:
            if 'no checks reported' not in result.stderr:  # not logged in, network, rate limit: never read as "no checks"
                return 'error', (result.stderr or result.stdout).strip()[-400:]
            checks = []
        if not checks:
            if expect_checks and elapsed < min(settings['register'], settings['wait']):
                time.sleep(settings['poll'])
                continue
            return 'pending', [{'name': 'CI checks have not been reported'}]
        if not isinstance(checks, list) or not all(isinstance(check, dict) for check in checks):
            return 'error', 'invalid checks response'
        if result.returncode not in (0, 1, 8):
            return 'error', (result.stderr or result.stdout).strip()[-400:]
        failed = [check for check in checks if check.get('bucket') not in ('pass', 'pending')]
        pending = [check for check in checks if check.get('bucket') == 'pending']
        if failed:
            return 'fail', failed
        if not pending:
            return 'pass', checks
        if elapsed >= settings['wait']:
            return 'pending', pending
        time.sleep(settings['poll'])


def deliver(root, task_id, settings, resumed, state=None):
    """Push the task branch, open its pull request, wait for the checks, and merge the verified commit."""
    state = state or State(root)
    common_dir = state.common_dir()
    task = state.task(task_id)
    info = task['delivery']
    branch, base = info['branch'], info.get('base') or settings['base']
    try:
        own = f'{TASKS}/{task_id}.json'
        # While the base branch still has the single queue file, this branch replaces it with a file for every task.
        migrating = git(root, 'cat-file', '-e', f'refs/remotes/origin/{base}:{LEGACY_TASKS}') is not None
        # `git add -A` may have committed the records of tasks that were queued here. They belong to their own
        # branches: two branches that both add one file cannot merge.
        added = git(root, 'diff', '--name-only', '--no-renames', '-z', '--diff-filter=A',
                    f'refs/remotes/origin/{base}...HEAD', '--', TASKS) or ''
        fork = (git(root, 'merge-base', f'refs/remotes/origin/{base}', 'HEAD') or '').strip()

        def record_at(ref, name):
            return git(root, 'rev-parse', '--verify', '--quiet', f'{ref}:./{name}')

        # The record of a task the owner merged by hand has no pull request of its own left, so it goes along here.
        # One that changed on the base branch since this branch started would conflict: a later branch takes it.
        on_base = state.base_states(base) or {}
        by_owner = {f'{TASKS}/{other["id"]}.json': on_base.get(other['id']) or {} for other in state.tasks if closed_by_owner(other)}
        closed = {name for name, theirs in by_owner.items() if theirs.get('state') != 'passing'
                  and record_at(fork, name) == record_at(f'refs/remotes/origin/{base}', name)}
        swept = [] if migrating else [name for name in added.split('\0')
                                      if name != own and name not in closed and RECORD.fullmatch(name)]
        committed_here = False
        if state.branch() == branch:
            for name in swept:
                git_or_refuse(root, 'rm', '--cached', '--quiet', '--ignore-unmatch', '--', name)
            # Edits to records git already tracks go along, except the record of a task that has a branch of its
            # own: that one reaches the base branch with its own pull request.
            apart = {f'{TASKS}/{other["id"]}.json' for other in state.tasks if other is not task and other.get('branch')
                     and (other.get('state') in ('active', 'blocked', 'verified') or unmerged(state, other))}
            apart |= by_owner.keys() - closed
            if migrating:
                git(root, 'add', '-A', '--', TASKS)
            else:  # `git add -A` may have committed such an edit on this branch: the pull request leaves it out
                for name in (git(root, 'diff', '--name-only', '--no-renames', '-z', '--diff-filter=M',
                                 f'refs/remotes/origin/{base}...HEAD', '--', TASKS) or '').split('\0'):
                    if name in apart:
                        git_or_refuse(root, 'reset', '--quiet', fork, '--', name)
            staged_names = {name for name in (git(root, 'diff', '--name-only', '-z', '--', TASKS) or '').split('\0')
                            if name and name not in apart}
            staged_names |= {own} | closed
            git_or_refuse(root, 'add', '--', *sorted(staged_names))
            if git(root, 'ls-files', '--error-unmatch', LEGACY_TASKS) is not None:
                git_or_refuse(root, 'add', '-A', '--', LEGACY_TASKS)
            if git(root, 'diff', '--cached', '--quiet') is None:
                git_or_refuse(root, 'commit', '--quiet', '-m', f'chore: mark {task_id} passing')
                committed_here = True
        if committed_here:
            current = State(root, common_dir=common_dir)
            reason = verification_reason(current, current.task(task_id))
            if reason:
                raise Refused(f'fresh verification needed: {reason}')
        git_or_refuse(root, 'push', '--quiet', '-u', 'origin', f'{branch}:{branch}')
    except Refused as error:
        print(f'{task_id} is passing locally but not delivered: {error}')
        print(f'next: fix the push problem, then `done {task_id}` again')
        return 1
    head = (git(root, 'rev-parse', f'refs/heads/{branch}') or '').strip()
    import shutil
    if not shutil.which('gh'):
        print(f'{task_id} is pushed to {branch}, but the GitHub CLI (gh) is not installed: '
              f'install it, run `gh auth login`, then `done {task_id}` again')
        return 1
    pr = pull_request(root, branch)
    if resumed and pr is not None and pr.get('state') == 'CLOSED':
        print(f'{pr["url"]} was closed without merging. Ask the user why, then `reopen {task_id} --reason "..."` '
              f'to change the work (and `drop` it after reopening if it is not wanted)')
        return 1
    if pr is None or pr.get('state') == 'CLOSED':
        body = root / RUNS / f'{task_id}-pull-request.md'
        body.parent.mkdir(parents=True, exist_ok=True)
        commits = task_commits(root, base, branch)
        body.write_text(pr_body(task, commits, head, weakened(state, task)), encoding='utf-8')
        created = gh(root, 'pr', 'create', '--base', base, '--head', branch, '--title', pr_title(task, commits),
                     '--body-file', str(body))
        if created.returncode != 0:
            print(f'could not open a pull request: {(created.stderr or created.stdout).strip()[-400:]}')
            print(f'next: fix that (for example `gh auth login`), then `done {task_id}` again')
            return 1
        pr = pull_request(root, branch)
        if pr is None:
            print(f'opened a pull request for {branch}, but could not read it back; run `done {task_id}` again')
            return 1
    print(f'pull request: {pr["url"]}')
    if pr.get('state') != 'MERGED':
        unsaid = [item for item in weakened(state, task) if f'- {item}' not in (pr.get('body') or '').splitlines()]
        if unsaid:  # the checks got weaker after the pull request was opened
            body = root / RUNS / f'{task_id}-pull-request.md'
            body.parent.mkdir(parents=True, exist_ok=True)
            body.write_text('\n'.join([(pr.get('body') or '').rstrip(), *weaker_section(unsaid)]) + '\n', encoding='utf-8')
            edited = gh(root, 'pr', 'edit', str(pr['number']), '--body-file', str(body))
            if edited.returncode != 0:
                print(f'could not add the weaker checks to the pull request: {(edited.stderr or edited.stdout).strip()[-400:]}')
                print(f'next: fix that, then `done {task_id}` again')
                return 1
        outcome, checks = wait_for_checks(root, pr['number'], settings)
        if outcome == 'error':
            print(f'could not read the checks: {checks}')
            print(f'next: fix that (for example `gh auth login`), then `done {task_id}` again')
            return 1
        if outcome == 'fail':
            names = ', '.join(f'{check.get("name")} ({check.get("link")})' for check in checks)
            with Lock(root, common_dir=common_dir):
                state = State(root, common_dir=common_dir)
                failed = state.task(task_id)
                failed['state'] = 'active'
                failed.setdefault('notes', []).append(f'{now()[:10]} checks failed on {pr["url"]}: {names}')
                state.save()
            print(f'checks failed: {names}')
            print(f'{task_id} is active again. next: read the failure (the link, or `gh run view RUN_ID --log-failed`), fix it, commit, '
                  f'`verify {task_id}`, then `done {task_id} --proof ...`')
            return 1
        if outcome == 'pending':
            print('checks are still running: ' + ', '.join(check.get('name', '?') for check in checks))
            print(f'next: `done {task_id}` again to check delivery')
            return 1
        print('checks: ' + (', '.join(f'{check.get("name")} {check.get("bucket")}' for check in checks) or 'none reported'))
        current = State(root, common_dir=common_dir)
        reason = verification_reason(current, current.task(task_id))
        if reason:
            raise Refused(f'fresh verification needed before merge: {reason}')
        if pr.get('headRefOid') != head:
            raise Refused('pull request head differs from the verified branch')
        if not may_merge(current, current.task(task_id), settings):
            ready = current.ready()
            print('checks passed; waiting for the owner to merge')
            print('next: tell the user' + (f', then `start {ready[0]["id"]}`' if ready else f'; `done {task_id}` again after the merge'))
            return 0
        attempt = gh(root, 'pr', 'merge', str(pr['number']), f'--{settings["merge"]}', '--delete-branch',
                     '--match-head-commit', head)
        # the exit code is not the answer: a merge queue exits 0 without merging, and gh can fail after merging
        pr = pull_request(root, str(pr['number'])) or pr
        if pr.get('state') != 'MERGED':
            detail = (attempt.stderr or attempt.stdout).strip()[-400:] or 'GitHub accepted the merge request'
            print(f'{task_id} is not merged yet: {detail}')
            print(f'next: a required approval needs the user; a conflict needs `git merge origin/{base}`, `reopen {task_id}`, '
                  f'verify and `done`; a merge queue or new checks need `done {task_id}` again later')
            return 1
    return finish_merge(root, task_id, branch, base, pr['url'], pr.get('headRefOid'), common_dir=common_dir)


def may_merge(state, task, settings):
    """Whether `done` may merge without the owner. A task cannot give itself that right."""
    weaker = weakened(state, task)
    if not settings['autoMerge'] or AUTO_MERGE_ON in weaker:
        return False
    return settings['autoMerge'] is True or not (
        task.get('review') or (task.get('evidence') or {}).get('review') or weaker or risky_paths(state, task) != [])


def finish_merge(root, task_id, branch, base, url, merged_head, common_dir=None):
    """Clean up only the exact branch head GitHub confirmed merged, preserving later user work."""
    local_head = (git(root, 'rev-parse', '--verify', '--quiet', f'refs/heads/{branch}') or '').strip()
    if local_head and (not merged_head or local_head != merged_head):
        raise Refused('PR is merged, but the local branch has later or unconfirmed commits; preserve and reconcile it manually')
    if uncommitted(root):
        raise Refused('PR is merged, but local files have edits; preserve and reconcile before switching to base')
    if git(root, 'status', '--porcelain', '--untracked-files=no', '--', f'{TASKS}/{task_id}.json', LEGACY_TASKS):
        raise Refused('PR is merged, but local task state has edits; preserve and reconcile them before switching to base')
    here = current_branch(root)
    held = base in worktree_branches(root, here=here)  # another worktree has the base branch: this one follows origin, detached
    if held:
        git(root, 'fetch', '--quiet', 'origin', base)
        pulled = git(root, 'switch', '--detach', f'refs/remotes/origin/{base}')
        if pulled is not None:
            here = ''
    else:
        if here != base:
            if git(root, 'switch', base) is not None or git(root, 'switch', '-c', base, f'origin/{base}') is not None:
                here = base
        pulled = git(root, 'pull', '--ff-only', '--quiet', 'origin', base)
    if here != branch:
        if pulled is not None and here in (base, ''):
            git(root, 'branch', '-D', branch)
        git(root, 'branch', '-D', '-r', f'origin/{branch}')
    print(f'{task_id} merged into {base}' + (f': {url}' if url else ''))
    if held:
        print(f'note: {base} is checked out in another worktree; this one is now at origin/{base}, without a branch'
              if pulled is not None else f'note: could not move to origin/{base}; run `git switch --detach origin/{base}`')
    elif here != base:
        print(f'note: could not switch to {base}; run `git switch {base}` and `git pull --ff-only origin {base}`')
    elif pulled is None:
        print(f'note: could not fast-forward local {base}; run `git pull --ff-only origin {base}`')
    ready = State(root, common_dir=common_dir).ready()
    changes_dir = root / 'docs/changes'
    if not ready and changes_dir.is_dir() and any(changes_dir.glob('*.md')):
        print('note: delete finished spec(s) in docs/changes/ and keep only durable invariants in docs/PROJECT.md')
    print('next: ' + (f'`start {ready[0]["id"]}`' if ready else '`status`'))
    return 0


def cmd_check(root, args):
    state = State(root)
    checks = state.checks()
    selected = args.ids or [check['id'] for check in checks.values() if check.get('required')]
    if not selected:
        raise Refused('no required checks configured; declare them in docs/config.json', 2)
    if args.since and not args.ids:
        changed = state.changed_since(args.since)
        if changed is None:
            print(f'cannot read the changes since {args.since}: running every required check')
        else:
            selected = run_order(state, {}, changed)
            print('not run, no changed file matches their paths: '
                  + (', '.join(sorted(set(run_order(state, {})) - set(selected))) or 'none'))
    unknown = set(selected) - set(checks)
    if unknown:
        raise Refused('unknown checks: ' + ', '.join(sorted(unknown)), 2)
    before, configuration = state.file_digests(), state.config_hash()
    runs = root / RUNS
    runs.mkdir(parents=True, exist_ok=True)
    stamp = time.time_ns()
    results = [run_check(root, checks[ident], runs / f'check-{stamp}-{ident}.log') for ident in dict.fromkeys(selected)]
    for result in results:
        print(f'{result["id"]}: {result["outcome"]}' + (f' (log {result["log"]})' if result['log'] else ''))
        if result['outcome'] != 'passed':
            print(tail(root / result['log']))
    after = State(root, common_dir=state.common_dir())
    changed = before != after.file_digests() or configuration != after.config_hash()
    if changed:
        print('check failed: inputs changed during checks')
    return int(changed or any(result['outcome'] != 'passed' for result in results))


def cmd_validate(root, args):
    found = problems(State(root))
    for problem in found:
        print(problem)
    print('ok' if not found else f'{len(found)} problem(s)')
    return 1 if found else 0


def cmd_drop(root, args):
    def change(state, task):
        if task.get('state') in ('passing', 'dropped'):
            raise Refused(f'{task["id"]} is {task.get("state")}; drop applies to unfinished tasks')
        task['state'], task['blockedReason'] = 'dropped', None
        task.setdefault('notes', []).append(f'{now()[:10]} dropped: {args.reason}')
        waiting = [other['id'] for other in state.tasks if task['id'] in (other.get('dependsOn') or [])
                   and other.get('state') not in ('passing', 'dropped')]
        return f'dropped {task["id"]}' + (f'\nstill depending on it: {", ".join(waiting)} (`edit ID --after ...`)' if waiting else '')
    return transition(root, args.id, change)


def risky_paths(state, task):
    """Files the task changed that are on the review paths of docs/config.json. None when review paths are set
    but the changes cannot be read (no git, or no starting commit): then a review is required."""
    patterns = (state.config.get('review') or {}).get('paths') or []
    if not patterns:
        return []
    changed = state.changed_since(task['baseCommit']) if task.get('baseCommit') else None
    return None if changed is None else [name for name in changed if matches(name, patterns)]


AUTO_MERGE_ON = 'automatic merge turned on'


def weakened(state, task):
    """How the task made its own checks weaker since it started. New checks and tests are not listed."""
    base = task.get('baseCommit')
    if not base or not state.is_git():
        return []
    if base not in state._weakened:
        settings = delivery(state)
        # after `git merge origin/main` the branch also holds what others changed: compare with what was merged in
        fork = (git(state.root, 'merge-base', 'HEAD', f'refs/remotes/origin/{settings["base"]}') or '').strip() \
            if settings['mode'] == 'pr' else ''
        state._weakened[base] = _weakened(state, fork or base)
    return state._weakened[base]


def _weakened(state, base):
    # ponytail: tests are counted, so a test replaced by a weaker one is not seen; compare test names if that happens
    parsed = _parse_diff(state.root, base, untracked=state.untracked())
    gone = parsed[1] - sum(1 for _, _, text in code_lines(state.root, parsed[0]) if NEW_TEST.search(text)) if parsed else 0
    found = [f'{gone} tests removed'] if gone > 0 else []
    if 'scripts/harness.py' in (state.changed_since(base) or []):
        found.append('scripts/harness.py changed')

    def before(name):
        try:
            value = json.loads(git(state.root, 'show', f'{base}:./{name}') or '{}')
        except ValueError:
            value = {}
        return value if isinstance(value, dict) else {}

    old, checks = before(CONFIG), state.checks()
    for check in old.get('checks') or []:
        if not check.get('required'):
            continue
        now_ = checks.get(check.get('id')) or {}
        if not now_.get('required'):
            found.append(f'check {check.get("id")} is no longer required')
        elif any(now_.get(key) != check.get(key) for key in ('argv', 'cwd', 'paths')):
            found.append(f'check {check["id"]} has another command or other paths')
        else:
            try:
                folder, script = package_command(state.root, now_) or (None, None)
            except Refused:  # `verify` reports a command that cannot run
                continue
            if folder:
                manifest = (folder / 'package.json').relative_to(state.root).as_posix()
                earlier = (before(manifest).get('scripts') or {}).get(script)
                if earlier and earlier != read_json(folder / 'package.json')['scripts'][script]:
                    found.append(f'check {check["id"]} runs another script in {manifest}')
    left = (state.config.get('review') or {}).get('paths') or []
    found += [f'review path {path} removed' for path in (old.get('review') or {}).get('paths') or [] if path not in left]
    merge = delivery(state)['autoMerge']
    if old and merge and merge != (old.get('delivery') or {}).get('autoMerge') and (old.get('delivery') or {}).get('autoMerge') is not True:
        found.append(AUTO_MERGE_ON)
    return found


def needs_review(state, task):
    return bool(task.get('review') or task.get('state') in ('active', 'verified')
                and (risky_paths(state, task) != [] or weakened(state, task)))


def review_hash(state, task):
    """Digest of the files a review covers: the changed files on review paths, or every changed file when the
    task changed none of those. Without git or a starting commit it covers every file."""
    changed = state.changed_since(task['baseCommit']) if task.get('baseCommit') else None
    if changed is None:
        return state.files_hash()
    patterns = (state.config.get('review') or {}).get('paths') or []
    scope = [name for name in changed if matches(name, patterns)] if patterns else []
    covered = {name: state.file_digest(name) for name in scope or changed}
    weaker = weakened(state, task)
    return digest(dict(covered, weakened=weaker) if weaker else covered)


def review_passed(state, task):
    review = (task.get('evidence') or {}).get('review') or {}
    return (review.get('result') == 'pass' and review.get('scopeHash') == review_hash(state, task)
            and review.get('taskHash') == task_hash(task) and review.get('configHash') == state.config_hash()
            and review.get('proofHash') == digest((task.get('evidence') or {}).get('proof')))


def review_line(state, task):
    review = (task.get('evidence') or {}).get('review')
    if not review:
        return 'required, not done yet'
    stale = ' [stale: reviewed files, proof or task changed]' if review.get('result') == 'pass' and not review_passed(state, task) else ''
    return f'{review.get("result")} by {review.get("by")} at {review.get("at")}: {review.get("summary")}{stale}'


def review_step(state, task):
    risky = risky_paths(state, task)
    weaker = weakened(state, task)
    why = 'review paths are set and the changed files cannot be read' if risky is None \
        else f'{risky[0]} is on a review path' if risky else 'the task asks for one' if task.get('review') or not weaker else ''
    if weaker:
        why += ('; ' if why else '') + 'the task weakens its own checks: ' + ', '.join(weaker)
    again = ' The earlier reviewer can check only what changed since.' if (task.get('evidence') or {}).get('review') else ''
    return (f'get an independent review ({why}): a reviewer that did not write the code reads `show {task["id"]}` '
            f'and the diff, then records `review {task["id"]} --pass|--fail --summary "file:line: problem"`. It fails '
            f'only for wrong behavior, a security or data problem, or proof that does not hold.{again}')


def after_verify(state, task):
    """What a verified task still needs: proof for its acceptance lines, a review, then delivery."""
    unproven = bool(task.get('acceptance')) and not (task.get('evidence') or {}).get('proof')
    if needs_review(state, task) and not review_passed(state, task):
        first = f'record what proves each acceptance line, `verify {task["id"]} --proof "1=CHECK: what it showed"`, then ' if unproven else ''
        return first + review_step(state, task)
    pr = ('. The pull request takes its title and text from your commits: subject `type: what changed`, '
          'body why and what changed') if delivery(state)['mode'] == 'pr' else ''
    return f'commit, then `done {task["id"]}' + (' --proof "1=CHECK: what it showed"`' if unproven else '`') + pr


def referenced_rows(root, refs):
    """The table rows or bulleted IDs under docs/ that a task refers to, so reading the task needs no other file."""
    if not refs:
        return []
    patterns = [re.compile(rf'(?:\|\s*{re.escape(ref)}\s*\||^\s*[-*]\s*(?:\*\*)?{re.escape(ref)}(?:\*\*)?\s*[:\-–—])')
                for ref in refs]
    lines = []
    for path in sorted((root / 'docs').rglob('*.md')):
        if RUNS not in path.relative_to(root).as_posix():
            try:
                lines += path.read_text(encoding='utf-8').splitlines()
            except (OSError, UnicodeDecodeError):
                pass
    return [line.strip() for pattern in patterns for line in lines if pattern.match(line)]


def cmd_review(root, args):
    if args.result is None:
        raise Refused('give --pass or --fail', 2)

    def change(state, task):
        if task.get('state') != 'verified':
            raise Refused(f'{task["id"]} is {task.get("state")}; review a task after `verify {task["id"]}` passes')
        reason = stale_reason(state, task)
        if reason:
            raise Refused(f'{task["id"]} evidence is stale ({reason}); `verify {task["id"]}` again before the review')
        proof = parse_proof(args.proof or [f'{key}={value}' for key, value in
                            task['evidence'].get('proof', {}).items()], task, manual=not needs_review(state, task))
        task['evidence']['proof'] = proof
        task['evidence']['review'] = {'result': args.result, 'by': args.by, 'summary': args.summary,
                                      'at': now(), 'scopeHash': review_hash(state, task), 'taskHash': task_hash(task),
                                      'configHash': state.config_hash(), 'proofHash': digest(proof)}
        task.setdefault('notes', []).append(f'{now()[:10]} review {args.result} by {args.by}: {args.summary}')
        if args.result == 'fail':
            task['state'] = 'active'
            failed = sum(' review fail by ' in note for note in task['notes'])
            return (f'review failed for {task["id"]}; it is active again\nnext: fix the findings, `verify {task["id"]}`, '
                    'then ask the same reviewer to check the fix'
                    + (f'\n{failed} failed reviews: stop and ask the user how to proceed' if failed >= 3 else ''))
        return f'review passed for {task["id"]}\nnext: commit, then `done {task["id"]} --proof ...`'
    return transition(root, args.id, change)


def cmd_wrapup(root, args):
    state = State(root)
    in_progress = state.with_state('active', 'verified')
    if in_progress and not args.note:
        raise Refused(f'{in_progress[0]["id"]} is {in_progress[0]["state"]}: add --note "what is done, what is next" '
                      'so the next session can continue', 2)
    checks = state.checks()
    selected = [check['id'] for check in state.config.get('checks') or []
                if isinstance(check, dict) and check.get('id') and check.get('wrapup')]
    runs = root / RUNS
    runs.mkdir(parents=True, exist_ok=True)
    stamp = now().replace('-', '').replace(':', '')
    results = [run_check(root, checks[check_id], runs / f'wrapup-{stamp}-{check_id}.log') for check_id in selected]
    found = [f'{result["id"]} {result["outcome"]} (log {result["log"]})' for result in results if result['outcome'] != 'passed']
    lines = added_lines(root)
    leftovers = None if lines is None else careless_lines(root, lines)
    found += (leftovers or [])[:10]
    pending = uncommitted(root) or []
    if pending and not args.note:
        found.append(f'{len(pending)} uncommitted paths and no --note explaining them')
    settings = delivery(state)
    if settings['mode'] == 'pr' and pending and state.branch() == settings['base']:
        found.append(f'uncommitted changes on {settings["base"]}, which changes only through pull requests; move them to a task')
    common_dir = state.common_dir()
    with Lock(root, common_dir=common_dir):
        state = State(root, common_dir=common_dir)
        for task in state.with_state('active', 'verified'):
            task.setdefault('notes', []).append(f'{now()[:10]} {args.note}')
        state.save()
    # kept in this working tree only: a shared file would conflict as soon as two branches end a session
    write_json(root / WRAPUP, {'at': now(), 'clean': not found, 'problems': found[:10], 'note': args.note})
    for result in results:
        print('  ' + check_line(result))
    if leftovers is None:
        print('added lines were not checked: this is not a git repository')
    if pending:
        print('uncommitted: ' + ', '.join(pending[:5]) + (' ...' if len(pending) > 5 else ''))
    for problem in found:
        print(f'problem: {problem}')
    print('wrapup: clean' if not found else f'wrapup: not clean ({len(found)} problems); fix them or leave them for the next session')
    return 0 if not found else 1


def cmd_hook(root, args):
    """Git runs `pre-commit` and `pre-push` through the hooks that `start` installs; `install` sets them up by hand."""
    if args.name == 'install':
        if git(root, 'rev-parse', '--is-inside-work-tree') is None:
            raise Refused('not a git repository')
        for note in ensure_hooks(root):
            print(note)
        print('hooks: pre-commit runs the checks marked "precommit"; pre-push blocks pushes to the base branch')
        return 0
    if not (root / CONFIG).exists():
        return 0
    if args.name == 'pre-push':
        if os.environ.get('HARNESS_BASE_PUSH') == '1':
            return 0
        load_tasks(root)
        config = read_json(root / CONFIG)
        if not isinstance(config, dict):
            raise Refused(f'{CONFIG}: expected an object', 2)
        validate_config(root, config)
        dcfg = config.get('delivery') if isinstance(config.get('delivery'), dict) else {}
        mode = dcfg.get('mode') or ('local' if dcfg.get('requirePR') is False else 'pr')
        if mode != 'pr':
            return 0
        base = dcfg.get('base') or dcfg.get('defaultBranch')
        if not base:
            remote_head = (git(root, 'symbolic-ref', '--short', 'refs/remotes/origin/HEAD') or '').strip()
            base = remote_head.split('/', 1)[1] if '/' in remote_head else 'main'
        for line in sys.stdin:  # one line per ref: <local ref> <local sha> <remote ref> <remote sha>
            fields = line.split()
            if len(fields) == 4 and fields[2] == f'refs/heads/{base}':
                print(f'Blocked by the harness: {base} changes only through pull requests. '
                      'Finish the task with: python3 scripts/harness.py done ID', file=sys.stderr)
                return 1
        return 0
    load_tasks(root)
    config = read_json(root / CONFIG)
    if not isinstance(config, dict):
        raise Refused(f'{CONFIG}: expected an object', 2)
    validate_config(root, config)
    selected = [check for check in config.get('checks') or []
                if isinstance(check, dict) and check.get('precommit') and check.get('id') and check.get('argv')]
    if not selected:
        return 0
    runs = root / RUNS
    runs.mkdir(parents=True, exist_ok=True)
    stamp = now().replace('-', '').replace(':', '')
    results = [run_check(root, check, runs / f'precommit-{stamp}-{check["id"]}.log') for check in selected]
    failed = [result for result in results if result['outcome'] != 'passed']
    for result in failed:
        print(f'pre-commit: {result["id"]} {result["outcome"]} (exit {result["exit"]}), log {result["log"]}\n'
              + tail(root / result['log']), file=sys.stderr)
    if failed:
        print('fix it and commit again; never skip this hook with --no-verify', file=sys.stderr)
    return 1 if failed else 0


def parser():
    top = argparse.ArgumentParser(prog='harness.py', description=__doc__.splitlines()[0])
    top.add_argument('--root', type=Path, default=Path(__file__).resolve().parent.parent,
                     help='repository root (default: the parent of this script\'s folder)')
    sub = top.add_subparsers(dest='command', metavar='COMMAND')
    sub.required = True

    def command(name, handler, help_text, *arguments):
        item = sub.add_parser(name, help=help_text, description=help_text)
        for flags, options in arguments:
            item.add_argument(*flags, **options)
        item.set_defaults(handler=handler)

    task_id = (['id'], {'help': 'task id, e.g. F001'})
    many = {'action': 'append', 'default': []}
    keep_help = 'what must not change while the task is built: a path glob such as public/* or a behavior (repeat)'
    type_help = 'kind of change; names the branch and the pull request title'
    command('check', cmd_check, 'run declared required checks (same command locally and in CI)',
            (['ids'], {'nargs': '*', 'help': 'optional specific check IDs'}),
            (['--since'], {'metavar': 'REF', 'help': 'for pull requests: skip the required checks whose `paths` match no '
                                                     'file changed since REF, such as origin/main'}))
    command('status', cmd_status, 'where things stand and the next step; start every session here')
    command('list', cmd_list, 'one line per open task', (['--all'], {'action': 'store_true', 'help': 'include passing and dropped tasks'}))
    command('show', cmd_show, 'full detail, evidence and notes for one task', task_id)
    command('add', cmd_add, 'queue a task',
            (['behavior'], {'help': 'observable outcome, one sentence'}),
            (['--type'], {'choices': TYPES, 'default': 'feat', 'help': type_help}),
            (['--accept'], dict(many, help='acceptance criterion (repeat)')),
            (['--check'], dict(many, help='check id from docs/config.json (repeat)')),
            (['--after'], dict(many, help='task id this depends on (repeat)')),
            (['--ref'], dict(many, help='related id in docs, e.g. INV-1 or Q-1 (repeat)')),
            (['--keep'], dict(many, help=keep_help)),
            (['--review'], {'action': 'store_true', 'help': 'require an independent review before done, also when '
                                                            'the task changes no review path of docs/config.json'}))
    command('edit', cmd_edit, 'change a task; each list option replaces the list ("none" clears it)', task_id,
            (['--behavior'], {}), (['--type'], {'choices': TYPES, 'help': type_help}),
            (['--accept'], dict(many)), (['--check'], dict(many)),
            (['--after'], dict(many)), (['--ref'], dict(many)), (['--keep'], dict(many, help=keep_help)),
            (['--review'], {'choices': ['on', 'off'], 'help': 'require an independent review before done'}))
    command('review', cmd_review, 'record an independent review of a verified task', task_id,
            (['--pass'], {'dest': 'result', 'action': 'store_const', 'const': 'pass'}),
            (['--fail'], {'dest': 'result', 'action': 'store_const', 'const': 'fail'}),
            (['--summary'], {'required': True, 'help': 'findings, with evidence'}),
            (['--proof'], dict(many, help='N=check-id: evidence; defaults to verified proof')),
            (['--by'], {'default': 'reviewer', 'help': 'who reviewed, e.g. subagent or a name'}))
    command('wrapup', cmd_wrapup, 'end-of-session check: checks marked "wrapup", debug leftovers, uncommitted work',
            (['--note'], {'help': 'what is done and what is next; required while a task is in progress'}))
    command('start', cmd_start, 'make a ready task active on its own branch (one task in progress at a time)', task_id)
    command('verify', cmd_verify, 'run the task checks plus the required checks that cover the change, and record the result', task_id,
            (['--proof'], dict(many, help='N=check-id: evidence, after the checks passed (repeat for each criterion); '
                                          'outside review paths, N=manual: the command you ran and what it printed')))
    command('done', cmd_done, 'finish a verified, committed task: push, pull request, checks, merge', task_id,
            (['--proof'], dict(many, help='N=check-id: evidence for acceptance criterion N (one per criterion)')))
    command('block', cmd_block, 'stop a task that cannot proceed', task_id, (['--reason'], {'required': True}))
    command('drop', cmd_drop, 'remove an unfinished task from the plan, keeping its record', task_id,
            (['--reason'], {'required': True}))
    command('reopen', cmd_reopen, 'return a verified or passing task to active', task_id, (['--reason'], {'required': True}))
    command('note', cmd_note, 'append a short dated note: decision, finding, or next step', task_id, (['text'], {}))
    command('validate', cmd_validate, 'check the task files and docs/config.json for structural problems')
    command('hook', cmd_hook, 'git hooks: pre-commit runs the checks marked "precommit", pre-push blocks pushes to the '
            'base branch; `hook install` sets them up (`start` does it too)', (['name'], {'choices': ('install',) + HOOKS}))
    return top


def record(root, args, code, seconds):
    """One line per command in the ignored run folder: where the time of a task goes."""
    if not (root / CONFIG).exists():
        return
    try:
        (root / RUNS).mkdir(parents=True, exist_ok=True)
        with open(root / RUNS / 'events.jsonl', 'a', encoding='utf-8') as log:
            log.write(json.dumps({'at': now(), 'command': args.command, 'task': getattr(args, 'id', None),
                                  'seconds': round(seconds, 1), 'exit': code}) + '\n')
    except OSError:
        pass


def main(argv=None):
    args = parser().parse_args(argv)
    root = args.root.resolve()
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))  # lets run_check stop the check's process group
    started = time.monotonic()
    try:
        code = args.handler(root, args)
    except Refused as error:
        print(f'error: {error}', file=sys.stderr)
        code = error.code
    record(root, args, code, time.monotonic() - started)
    return code


if __name__ == '__main__':
    sys.exit(main())
