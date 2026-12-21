#!/usr/bin/env python3
"""Report where the work of real projects goes: failed reviews, blocked tasks, and check time.

  python3 scripts/usage.py PROJECT [PROJECT ...]

Reads the task records and docs/runs/events.jsonl of each project and changes nothing.
"""
import json
import re
import statistics
import sys
from collections import Counter
from pathlib import Path

REVIEW = re.compile(r'\d{4}-\d\d-\d\d review (pass|fail) by ')


def load(root):
    """Task records of every harness version: one file per task, the single queue file, and the archive."""
    legacy = root / 'docs/tasks.json'
    tasks = json.loads(legacy.read_text(encoding='utf-8'))['tasks'] if legacy.exists() else []
    for folder in ('docs/tasks', 'docs/archive'):
        tasks += [json.loads(path.read_text(encoding='utf-8')) for path in sorted((root / folder).glob('F*.json'))]
    return tasks


def report(root):
    tasks = load(root)
    if not tasks:
        return [f'{root.name}: no tasks']
    states = Counter(task.get('state') for task in tasks)
    lines = [f'{root.name}: {len(tasks)} tasks, ' + ', '.join(f'{count} {state}' for state, count in states.most_common())]
    reviews = {task['id']: [found.group(1) for found in map(REVIEW.match, task.get('notes') or []) if found] for task in tasks}
    reviewed = {ident: results for ident, results in reviews.items() if results}
    failed = {ident: results.count('fail') for ident, results in reviewed.items() if 'fail' in results}
    lines.append(f'  reviews: {len(reviewed)} tasks reviewed, {len(failed)} failed at least once'
                 + (f', most rounds {max(failed.values())}' if failed else ''))
    lines += [f'  blocked: {task["id"]} {" ".join(str(task.get("blockedReason")).split())[:100]}'
              for task in tasks if task.get('state') == 'blocked']
    by_owner = [task['id'] for task in tasks if (task.get('delivery') or {}).get('mode') == 'merged']
    if by_owner:
        lines.append(f'  merged by the owner without all checks: {", ".join(by_owner)}')
    checks = [(task.get('evidence') or {}).get('checks') or [] for task in tasks]
    seconds = [sum(check.get('seconds') or 0 for check in group) for group in checks if group]
    if seconds:
        slowest = Counter()
        for check in (check for group in checks for check in group):
            slowest[check.get('id')] += check.get('seconds') or 0
        lines.append(f'  last verify of a task: median {statistics.median(seconds):.0f}s, longest {max(seconds):.0f}s; most time in '
                     + ', '.join(f'{ident} {total:.0f}s' for ident, total in slowest.most_common(3)))
    events = root / 'docs/runs/events.jsonl'
    if events.exists():
        rows = [json.loads(line) for line in events.read_text(encoding='utf-8').splitlines() if line.strip()]
        count, refused = Counter(row['command'] for row in rows), Counter(row['command'] for row in rows if row['exit'])
        lines.append('  commands (not 0): ' + ', '.join(f'{name} {total} ({refused[name]})' for name, total in count.most_common()))
    return lines


if __name__ == '__main__':
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    for name in sys.argv[1:]:
        print('\n'.join(report(Path(name).resolve())))
