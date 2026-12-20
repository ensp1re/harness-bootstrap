#!/usr/bin/env python3
"""Run unittest tests/ in parallel across worker processes (stdlib only, Python 3.8+)."""
from concurrent.futures import ProcessPoolExecutor, as_completed
import os
import sys
import time
import unittest
from pathlib import Path

TESTS = Path(__file__).resolve().parents[1] / 'tests'


def _collect(suite):
    found = []
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            found.extend(_collect(item))
        else:
            found.append(item.id())
    return found


def _run_one(test_id):
    if str(TESTS) not in sys.path:
        sys.path.insert(0, str(TESTS))
    suite = unittest.defaultTestLoader.loadTestsFromName(test_id)
    result = unittest.TestResult()
    suite.run(result)
    problems = [(str(case), trace) for case, trace in result.failures + result.errors]
    problems.extend((str(case), 'unexpected success') for case in result.unexpectedSuccesses)
    return test_id, result.testsRun, problems


def main():
    started = time.monotonic()
    sys.path.insert(0, str(TESTS))
    ids = _collect(unittest.defaultTestLoader.discover(str(TESTS), pattern='test_*.py'))
    if not ids:
        print('no tests discovered', file=sys.stderr)
        return 1
    workers = min(len(ids), max(1, os.cpu_count() or 4))
    ran, problems = 0, []
    with ProcessPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(_run_one, test_id) for test_id in ids]
        for future in as_completed(futures):
            _, count, failed = future.result()
            ran += count
            problems.extend(failed)
    elapsed = time.monotonic() - started
    for case, trace in problems:
        print('=' * 70, file=sys.stderr)
        print(f'FAIL/ERROR: {case}', file=sys.stderr)
        print('-' * 70, file=sys.stderr)
        print(trace, file=sys.stderr)
    print(f'Ran {ran} tests in {elapsed:.3f}s ({workers} workers)')
    if problems:
        print(f'FAILED ({len(problems)} problem(s))', file=sys.stderr)
        return 1
    print('OK')
    return 0


if __name__ == '__main__':
    sys.exit(main())
