"""Compare persisted bm25-v1 with raw scanning; optionally measure local costs.

Synthetic offline corpus. Timings include process startup, are machine-specific,
and are not CI pass thresholds. RSS is sampled, not an exact peak measurement.
"""
import argparse
from contextlib import closing
import hashlib
import json
import math
import os
from pathlib import Path
import platform
import sqlite3
import statistics
import tempfile

from jsonschema import Draft202012Validator
from measure import run_measured

ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('binary', type=Path)
    parser.add_argument('output', type=Path)
    parser.add_argument('--benchmark', action='store_true')
    parser.add_argument('--baseline', type=Path, help='pre-index binary for sync cost comparison')
    parser.add_argument('--repeats', type=int, default=7)
    args = parser.parse_args()
    assert args.repeats >= 2
    binary = args.binary.resolve()
    validator = Draft202012Validator(json.loads((ROOT / 'schemas/response.schema.json').read_text(encoding='utf-8')))
    report = {'binary_sha256': hashlib.sha256(binary.read_bytes()).hexdigest(),
              'platform': platform.platform(), 'comparisons': 0, 'benchmarks': []}
    if args.baseline:
        args.baseline = args.baseline.resolve()
        report['baseline_sha256'] = hashlib.sha256(args.baseline.read_bytes()).hexdigest()

    with tempfile.TemporaryDirectory(prefix='okf-bm25-index-') as temporary:
        work = Path(temporary)
        env = dict(os.environ, OKF_HOME=str(work / 'home'))

        def run(argv, executable=binary):
            result, elapsed, peak = run_measured([str(executable), '--format', 'json', *argv], cwd=work, env=env, timeout=180)
            assert not result.stderr and result.returncode in (0, 7), (argv, result.stdout, result.stderr)
            response = json.loads(result.stdout)
            validator.validate(response)
            return response, {'elapsed_ms': elapsed, 'sampled_peak_rss_bytes': peak}

        for name in ('book', 'other'):
            bundle = work / name
            (bundle / 'services').mkdir(parents=True)
            for i in range(32):
                raw = ('---\ntype: ' + ('Service' if i % 3 == 0 else 'Note') +
                       '\ntags: [' + ('keep' if i % 2 else 'skip') + ']\n'
                       'stale_after: 2020-01-01T00:00:00Z\n---\n' +
                       ('refreshToken 中国语言 İ x needle' if i % 5 == 0 else 'unrelated billing material') +
                       '\n\nDetails needle[^n].\n\n[^n]: original source.\n' * (i % 3))
                (bundle / 'services' / f'{i:03}.md').write_bytes(raw.encode())
            run(['bundle', 'add', name, '--path', str(bundle)])
            run(['sync', name])
        # Remove sources: both paths must remain fully offline.
        for name in ('book', 'other'):
            (work / name).rename(work / (name + '-offline'))

        def paired(argv):
            scan, _ = run(argv)
            indexed, _ = run([*argv, '--lexical-index'])
            for field in ('data', 'budget', 'diagnostics'):
                assert scan.get(field) == indexed.get(field), (field, argv, scan, indexed)
            for field in ('total', 'returned', 'has_more'):
                assert scan['page'].get(field) == indexed['page'].get(field), argv
            assert scan['bundles'] == [{k: v for k, v in entry.items() if k != 'lexical_index'} for entry in indexed['bundles']]
            assert [x for x in scan['next'] if x['operation'] == 'read'] == [x for x in indexed['next'] if x['operation'] == 'read']
            report['comparisons'] += 1
            return indexed

        for mode in ('search', 'context'):
            for query in ('refresh_token', '中国语言', 'İ x', 'unknown', 'needle billing'):
                for extra in ([], ['--max-scan', '5'], ['--type', 'Service'], ['--tag', 'keep'],
                              ['--dir', 'services', '--max-scan', '17'], ['--evidence'],
                              ['--expiry', 'expired'], ['--trust', 'unverified']):
                    argv = ([mode, query] if mode == 'search' else [mode, '--query', query])
                    paired([*argv, '--bundle', 'book', '--bundle', 'other', '--lexical',
                            '--as-of', '2030-01-01T00:00:00Z', '--budget-bytes', '65536', *extra])

        base = ['search', 'needle', '--bundle', 'book', '--bundle', 'other', '--lexical',
                '--as-of', '2030-01-01T00:00:00Z']
        expected = paired([*base, '--limit', '100', '--budget-bytes', '65536'])['data']['items']
        for flag in ([], ['--lexical-index']):
            page, _ = run([*base, *flag, '--budget-bytes', '1'])
            assert not page['data']['items']
            items = []
            while page['page'].get('next_cursor'):
                page, _ = run([*base, *flag, '--limit', '7', '--budget-bytes', '65536',
                               '--cursor', page['page']['next_cursor']])
                items.extend(page['data']['items'])
            assert items == expected
        # Mixed backends use a single global statistics collection.
        database = work / 'home' / 'content.sqlite'
        with closing(sqlite3.connect(database)) as sql:
            with sql:
                key = sql.execute('SELECT bundle FROM lexical_snapshots ORDER BY bundle LIMIT 1').fetchone()[0]
                sql.execute('DELETE FROM lexical_snapshots WHERE bundle=?', (key,))
        paired([*base, '--limit', '100', '--budget-bytes', '65536'])
        first, _ = run([*base, '--lexical-index', '--limit', '1'])
        for name in ('book', 'other'):
            (work / (name + '-offline')).rename(work / name)
            run(['sync', name])
        resumed, _ = run([*base, '--lexical-index', '--limit', '100', '--budget-bytes', '65536',
                           '--cursor', first['page']['next_cursor']])
        assert first['data']['items'] + resumed['data']['items'] == expected

        if args.benchmark:
            for count in (1000, 5000):
                corpus = work / f'perf{count}'
                corpus.mkdir()
                for i in range(count):
                    raw = '---\ntype: Note\n---\n' + ('needle ' if i % 100 == 0 else '') + 'common ordinary material ' * 120
                    (corpus / f'{i:05}.md').write_bytes(raw.encode())
                env['OKF_HOME'] = str(work / f'perf-home-{count}')
                old = args.baseline or binary
                alias = f'perf{count}'
                run(['bundle', 'add', alias, '--path', str(corpus)], old)
                measurements = {'documents': count, 'sync': {}, 'queries': []}
                for label, executable in [('baseline', old), ('indexed', binary)]:
                    response, timing = run(['sync', alias, '--max-scan', str(count + 10), '--timeout-ms', '120000'], executable)
                    assert response['status'] == 'ok' and response['data']['published'], response
                    # Include SQLite sidecars, if present, in disk costs.
                    timing['sqlite_bytes'] = sum(p.stat().st_size for p in Path(env['OKF_HOME']).rglob('*') if p.is_file() and '.sqlite' in p.name)
                    measurements['sync'][label] = timing
                for query in ('needle', 'common', 'absent'):
                    argv = ['search', query, '--bundle', alias, '--lexical', '--limit', '5', '--as-of', '2030-01-01T00:00:00Z']
                    indexed = paired(argv)
                    samples = {'scan': [], 'persisted': []}
                    for iteration in range(args.repeats):
                        # Alternate execution order to reduce cache/order bias.
                        order = ('scan', 'persisted') if iteration % 2 == 0 else ('persisted', 'scan')
                        for label in order:
                            _, timing = run(argv + (['--lexical-index'] if label == 'persisted' else []))
                            samples[label].append(timing)
                    summaries = {}
                    for label, values in samples.items():
                        times = sorted(v['elapsed_ms'] for v in values)
                        summaries[label] = {'p50_ms': statistics.median(times),
                                            'p95_ms': times[math.ceil(.95 * len(times)) - 1],
                                            'max_sampled_rss_bytes': max(v['sampled_peak_rss_bytes'] for v in values)}
                    measurements['queries'].append({'query': query, 'samples': samples, 'summary': summaries,
                                                    'observations': indexed['bundles']})
                report['benchmarks'].append(measurements)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print(f"Persisted BM25: {report['comparisons']} exact response comparisons passed")


if __name__ == '__main__':
    main()
