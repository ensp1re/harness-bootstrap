#!/usr/bin/env python3
"""Check Markdown doc budgets, local links, template slots, stale Q-/A- rows, and dead repo paths."""
import json
import math
import re
import sys
from pathlib import Path
from urllib.parse import unquote

DEFAULTS = {
    'agentsMaxBytes': 4_000,
    'agentsMaxLines': 80,
    'projectMaxBytes': 8_000,
    'projectMaxLines': 150,
    'fileMaxBytes': 12_000,
    'fileMaxLines': 200,
    'totalMaxBytes': 32_000,
    'maxLineChars': 240,
}
FILLED = frozenset(('AGENTS.md', 'docs/PROJECT.md', 'docs/RESEARCH.md'))
EPHEMERAL_PREFIXES = ('docs/runs', 'docs/tasks', 'docs/changes')
SLOT = re.compile(r'<(?![a-z][\w-]*(?:\s+[\w-]+=|\s*/?>)|/|!|https?:|mailto:)[^<>\n]+>')
CODE_SPAN = re.compile(r'`([^`\n]*)`')
LINK = re.compile(r'\]\(([^)\s]+)\)')
SCHEME = re.compile(r'\w+:')
URL = re.compile(r'https?://\S+')
DECISION = re.compile(r'\|\s*(D-\d+)\s*\|')
QUESTION_ID = re.compile(r'\bQ-\d+\b')
ASSUMPTION_ID = re.compile(r'\bA-\d+\b')
ANSWERED_Q = re.compile(r'\b(?:answered|resolved)\b|\bDone\s*\(', re.I)
NOT_ANSWERED_Q = re.compile(r'\b(?:not(?:\s+yet)?|un)\s*answered\b', re.I)
SETTLED_A = re.compile(r'\|\s*(?:passed|checked|invalid|proven|disproven)\b', re.I)
MANAGED = re.compile(r'<!--\s*(BEGIN|END):')  # a block another tool writes and restores, such as `next dev`
BAD_PATH_CHARS = re.compile(r'[\s*?<>{}\[\]$~=():,\'";|&!…]|\.\.|://')


def load_limits(root):
    limits = dict(DEFAULTS)
    config_path = root / 'docs/config.json'
    if not config_path.is_file():
        return limits
    try:
        data = json.loads(config_path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return limits
    docs = data.get('docs') if isinstance(data, dict) else None
    if isinstance(docs, dict):
        for key in DEFAULTS:
            value = docs.get(key)
            if not isinstance(value, bool) and isinstance(value, (int, float)) and math.isfinite(value) and value > 0:
                limits[key] = int(value)
    return limits


def file_limits(rel, limits):
    if rel == 'AGENTS.md':
        return limits['agentsMaxBytes'], limits['agentsMaxLines']
    if rel == 'docs/PROJECT.md':
        return limits['projectMaxBytes'], limits['projectMaxLines']
    return limits['fileMaxBytes'], limits['fileMaxLines']


def is_checked_repo_path(token, top_dirs):
    clean = token.rstrip('/')
    if not clean or '/' not in clean or clean.startswith(('/', '@')) or BAD_PATH_CHARS.search(clean):
        return False
    first = clean.split('/', 1)[0]
    if first not in top_dirs:
        return False
    if any(clean == prefix or clean.startswith(prefix + '/') for prefix in EPHEMERAL_PREFIXES):
        return False
    base_name = clean.rsplit('/', 1)[-1]
    if base_name == '.env' or (base_name.startswith('.env.') and base_name not in ('.env.example', '.env.sample', '.env.template')):
        return False
    return True


def check(root):
    limits = load_limits(root)
    errors, decisions, exists_cache = [], {}, {}
    project_md = root / 'docs/PROJECT.md'
    top_dirs = {entry.name for entry in root.iterdir() if entry.is_dir() and entry.name != '.git'} if root.is_dir() else set()
    docs_dir = root / 'docs'
    files = [root / 'AGENTS.md', *(sorted(docs_dir.rglob('*.md')) if docs_dir.is_dir() else [])]
    total_docs_bytes = 0
    for path in files:
        if not path.is_file():
            continue
        rel_path = path.relative_to(root)
        if 'runs' in rel_path.parts:
            continue
        raw = path.read_bytes()
        rel = rel_path.as_posix()
        if rel.startswith('docs/'):
            total_docs_bytes += len(raw)
        max_bytes, max_lines = file_limits(rel, limits)
        text = raw.decode('utf-8')
        lines = text.splitlines()
        if len(raw) > max_bytes:
            errors.append(f'{rel}: {len(raw)} bytes, over {max_bytes}: '
                          'prune prose that code, schemas or tests already enforce instead of splitting into more files')
        if len(lines) > max_lines:
            errors.append(f'{rel}: {len(lines)} lines, over {max_lines}: '
                          'prune prose that code, schemas or tests already enforce')
        check_slots = rel in FILLED or rel.startswith('docs/changes/')
        parent = path.parent
        fenced = managed = False
        section = ''
        for number, line in enumerate(lines, 1):
            stripped = line.lstrip()
            if stripped.startswith(('```', '~~~')):
                fenced = not fenced
                continue
            if fenced:
                continue
            if stripped.startswith('#'):
                section = stripped.lstrip('#').strip().lower()
            marker = MANAGED.match(stripped)
            if marker:
                managed = marker[1] == 'BEGIN'
            visible = URL.sub('', line)
            if not managed and len(visible) > limits['maxLineChars']:
                errors.append(f'{rel}:{number}: {len(visible)} chars, over {limits["maxLineChars"]}: '
                              'keep rules short (1-2 lines) instead of packing essays into one line or table row')
            if check_slots and '<' in line:
                for slot in SLOT.findall(CODE_SPAN.sub('', line)):
                    errors.append(f'{rel}:{number}: template placeholder {slot} left in: '
                                  'fill it in for this project or delete the line')
            if '](' in line:
                for link in LINK.findall(line):
                    target = unquote(link.split('#', 1)[0])
                    if target and not SCHEME.match(target) and '<' not in target:
                        key = (parent, target)
                        ok = exists_cache.get(key)
                        if ok is None:
                            ok = (parent / target).exists()
                            exists_cache[key] = ok
                        if not ok:
                            errors.append(f'{rel}:{number}: broken link {link}')
            if '`' in line:
                for token in CODE_SPAN.findall(line):
                    if token and is_checked_repo_path(token, top_dirs):
                        clean = token.rstrip('/')
                        key = (root, clean)
                        ok = exists_cache.get(key)
                        if ok is None:
                            ok = (root / clean).exists()
                            exists_cache[key] = ok
                        if not ok:
                            errors.append(f'{rel}:{number}: dead repo path `{token}` (not found on disk)')
            if 'open question' in section and QUESTION_ID.search(line):
                if ANSWERED_Q.search(line) and not NOT_ANSWERED_Q.search(line):
                    errors.append(f'{rel}:{number}: closed question left in Open questions: '
                                  'delete it once answered and promote any durable rule to Invariants')
            if section == 'assumptions' and ASSUMPTION_ID.search(line) and SETTLED_A.search(line):
                errors.append(f'{rel}:{number}: settled assumption left in Assumptions: '
                              'delete it and keep only durable invariants')
            if '|' in line:
                match = DECISION.match(line)
                if match:
                    ident = match[1]
                    if ident in decisions:
                        errors.append(f'{rel}:{number}: duplicate decision {ident}')
                    if path != project_md:
                        errors.append(f'{rel}:{number}: {ident} belongs in docs/PROJECT.md')
                    decisions[ident] = path
    if total_docs_bytes > limits['totalMaxBytes']:
        errors.append(f'docs/: {total_docs_bytes} bytes across Markdown files, over {limits["totalMaxBytes"]}: '
                      'delete prose that duplicates code, schemas or tests')
    return errors


def main():
    root = Path(__file__).resolve().parents[1]
    errors = check(root)
    for error in errors:
        print(error)
    print(f'docs-check: {len(errors)} errors')
    return bool(errors)


if __name__ == '__main__':
    sys.exit(main())
