#!/usr/bin/env python3
"""Check local Markdown links and the canonical project decision register."""
import re
import sys
from pathlib import Path
from urllib.parse import unquote

MAX_BYTES = 40_000  # about 10,000 tokens: an agent that opens a larger file pays for much it does not need
FILLED = ('AGENTS.md', 'docs/PROJECT.md', 'docs/RESEARCH.md')  # written from templates whose <slots> must be filled in
SLOT = re.compile(r'<(?![a-z][\w-]*(?:\s+[\w-]+=|\s*/?>)|/|!|https?:|mailto:)[^<>\n]+>')


def check(root):
    errors, decisions = [], {}
    files = [root / 'AGENTS.md', *sorted((root / 'docs').rglob('*.md'))]
    for path in files:
        if not path.is_file() or 'runs' in path.relative_to(root).parts:
            continue
        text = path.read_text(encoding='utf-8')
        if len(text.encode('utf-8')) > MAX_BYTES:
            errors.append(f'{path.relative_to(root)}: {len(text.encode("utf-8"))} bytes, over {MAX_BYTES}: '
                          'move one area into its own file and link it')
        fenced = False
        for number, line in enumerate(text.splitlines(), 1):
            if line.lstrip().startswith(('```', '~~~')):
                fenced = not fenced
            if fenced:
                continue
            if path.relative_to(root).as_posix() in FILLED:
                for slot in SLOT.findall(re.sub(r'`[^`]*`', '', line)):
                    errors.append(f'{path.relative_to(root)}:{number}: template placeholder {slot} left in: '
                                  'fill it in for this project or delete the line')
            for link in re.findall(r'\]\(([^)\s]+)\)', line):
                target = unquote(link.split('#', 1)[0])
                if target and not re.match(r'\w+:', target) and '<' not in target and not (path.parent / target).exists():
                    errors.append(f'{path.relative_to(root)}:{number}: broken link {link}')
            match = re.match(r'\|\s*(D-\d+)\s*\|', line)
            if match:
                ident = match[1]
                if ident in decisions:
                    errors.append(f'{path.relative_to(root)}:{number}: duplicate decision {ident}')
                if path != root / 'docs/PROJECT.md':
                    errors.append(f'{path.relative_to(root)}:{number}: {ident} belongs in docs/PROJECT.md')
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
