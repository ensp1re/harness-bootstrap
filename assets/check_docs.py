#!/usr/bin/env python3
"""Check local Markdown links and the canonical project decision register."""
import re
import sys
from pathlib import Path
from urllib.parse import unquote

MAX_BYTES = 40_000  # about 10,000 tokens: an agent that opens a larger file pays for much it does not need
FILLED = frozenset(('AGENTS.md', 'docs/PROJECT.md', 'docs/RESEARCH.md'))  # written from templates whose <slots> must be filled in
SLOT = re.compile(r'<(?![a-z][\w-]*(?:\s+[\w-]+=|\s*/?>)|/|!|https?:|mailto:)[^<>\n]+>')
CODE_SPAN = re.compile(r'`[^`]*`')
LINK = re.compile(r'\]\(([^)\s]+)\)')
SCHEME = re.compile(r'\w+:')
DECISION = re.compile(r'\|\s*(D-\d+)\s*\|')


def check(root):
    errors, decisions, exists_cache = [], {}, {}
    project_md = root / 'docs/PROJECT.md'
    files = [root / 'AGENTS.md', *sorted((root / 'docs').rglob('*.md'))]
    for path in files:
        if not path.is_file():
            continue
        rel_path = path.relative_to(root)
        if 'runs' in rel_path.parts:
            continue
        raw = path.read_bytes()
        rel = rel_path.as_posix()
        if len(raw) > MAX_BYTES:
            errors.append(f'{rel}: {len(raw)} bytes, over {MAX_BYTES}: '
                          'move one area into its own file and link it')
        text = raw.decode('utf-8')
        check_slots = rel in FILLED
        parent = path.parent
        fenced = False
        for number, line in enumerate(text.splitlines(), 1):
            if line.lstrip().startswith(('```', '~~~')):
                fenced = not fenced
            if fenced:
                continue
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
            if '|' in line:
                match = DECISION.match(line)
                if match:
                    ident = match[1]
                    if ident in decisions:
                        errors.append(f'{rel}:{number}: duplicate decision {ident}')
                    if path != project_md:
                        errors.append(f'{rel}:{number}: {ident} belongs in docs/PROJECT.md')
                    decisions[ident] = path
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
