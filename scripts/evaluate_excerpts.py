"""Measure fixed fact ranges disclosed by lexical search and context, offline.

No model calls. Reference-guided reads measure a reproducible recovery procedure,
not an agent's ability to discover missing facts. Timing is not a pass threshold.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import platform
import subprocess
import tempfile
import time

from jsonschema import Draft202012Validator

from evaluate_lexical import ROOT, require

MODES = ('search', 'context')


def validate_dataset(dataset):
    documents = dataset['documents']
    for name in documents:
        path = PurePosixPath(name)
        require(name and not path.is_absolute() and '..' not in path.parts
                and ':' not in name and '\\' not in name, 'unsafe fixture path')
    task_ids = set()
    for task in dataset['tasks']:
        require(task['id'] not in task_ids, 'duplicate task ID')
        task_ids.add(task['id'])
        fact_ids = set()
        require(task['facts'], 'task needs at least one fact')
        for fact in task['facts']:
            require(fact['id'] not in fact_ids, 'duplicate fact ID')
            fact_ids.add(fact['id'])
            raw = documents[fact['path']].encode('utf-8')
            start, end = fact['byte_start'], fact['byte_end']
            require(0 <= start < end <= len(raw), 'invalid fact range')
            require(raw[start:end] == fact['text'].encode('utf-8'), 'fact range/text mismatch')
        for mode in MODES:
            require(set(task['baseline_covered'][mode]) <= fact_ids, 'unknown baseline fact')


def audit_range(piece, raw, content_hash, generation, expected_generation):
    start, end = piece['byte_start'], piece['byte_end']
    require(0 <= start <= end <= len(raw), 'invalid disclosed range')
    require(raw[start:end] == piece['text'].encode('utf-8'), 'disclosed text mismatch')
    require(hashlib.sha256(raw).hexdigest() == content_hash, 'hash mismatch')
    require(generation == expected_generation, 'generation mismatch')


def covered_facts(facts, ranges):
    """Union adjacent/overlapping ranges, but never bridge undisclosed gaps."""
    merged = {}
    for path, start, end in sorted(ranges):
        spans = merged.setdefault(path, [])
        if spans and start <= spans[-1][1]:
            spans[-1][1] = max(end, spans[-1][1])
        else:
            spans.append([start, end])
    return sorted(fact['id'] for fact in facts
                  if any(start <= fact['byte_start'] and end >= fact['byte_end']
                         for start, end in merged.get(fact['path'], [])))


def evaluate(binary, dataset, dataset_hash, evidence=False):
    validate_dataset(dataset)
    validator = Draft202012Validator(json.loads(
        (ROOT / 'schemas/response.schema.json').read_text(encoding='utf-8')))
    calls, rows, regressions = [], [], []
    with tempfile.TemporaryDirectory(prefix='okf-excerpts-') as temporary:
        work = Path(temporary)
        bundle = work / 'book'
        bundle.mkdir()
        env = dict(os.environ, OKF_HOME=str(work / 'home'))
        for name, raw in dataset['documents'].items():
            target = bundle / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(raw.encode('utf-8'))

        def run(*args):
            started = time.perf_counter()
            result = subprocess.run([str(binary), '--format', 'json', *args],
                                    cwd=work, env=env, capture_output=True, timeout=60)
            elapsed = (time.perf_counter() - started) * 1000
            allowed = (0, 7) if evidence and args[0] in MODES else (0,)
            require(result.returncode in allowed, (args, result.stdout, result.stderr))
            require(not result.stderr, result.stderr)
            response = json.loads(result.stdout)
            validator.validate(response)
            calls.append({'args': args, 'exit_code': result.returncode,
                          'elapsed_ms': elapsed, 'response': response})
            return response

        info = run('build-info')['data']
        run('bundle', 'add', 'book', '--path', str(bundle))
        generation = run('sync', 'book', '--max-scan', '10000')['data']['generation']
        bundle.rename(work / 'offline')
        for task in dataset['tasks']:
            facts = task['facts']
            expected_paths = {fact['path'] for fact in facts}
            for mode in MODES:
                command = ['search', task['query']] if mode == 'search' else ['context', '--query', task['query']]
                response = run(*command, '--lexical', '--bundle', 'book', '--limit', '5',
                               '--max-scan', '1000', '--budget-bytes', '16384', *(['--evidence'] if evidence else []))
                require(response['page']['total'] is not None, 'incomplete scan')
                require(not response['page']['has_more'], 'fixture exceeds result budget')
                ranges = []
                primary_bytes = 0
                items = response['data']['items']
                for item in items:
                    snippet = item['snippet']
                    path = snippet['path']
                    audit_range(snippet, dataset['documents'][path].encode('utf-8'),
                                item['content_sha256'], item['generation'], generation)
                    ranges.append((path, snippet['byte_start'], snippet['byte_end']))
                    primary_bytes += snippet['byte_end'] - snippet['byte_start']
                    if evidence:
                        extra = item['evidence']
                        item_ranges = [(snippet['byte_start'], snippet['byte_end'])]
                        for piece in extra['fragments']:
                            require(piece['path'] == path, 'fragment changed document')
                            audit_range(piece, dataset['documents'][path].encode('utf-8'),
                                        piece['content_sha256'], piece['generation'], generation)
                            start, end = piece['byte_start'], piece['byte_end']
                            require(all(end <= a or start >= b for a, b in item_ranges), 'duplicate disclosed bytes')
                            item_ranges.append((start, end))
                            ranges.append((path, start, end))
                        require(sum(b - a for a, b in item_ranges) == extra['text_bytes_used'], 'evidence byte accounting mismatch')
                        require(extra['text_bytes_used'] <= extra['text_bytes_limit'], 'evidence budget exceeded')
                covered = covered_facts(facts, ranges)
                lost = sorted(set(task['baseline_covered'][mode]) - set(covered))
                if lost:
                    regressions.append({'task': task['id'], 'mode': mode, 'lost_facts': lost})
                paths = {path for path, _, _ in ranges}
                require(expected_paths <= paths, f"document recall regression: {task['id']}/{mode}")
                # Read missing-fact documents in path order, from byte zero until
                # EOF. The evaluator knows the reference facts; this is not an agent.
                missing_paths = sorted({f['path'] for f in facts if f['id'] not in covered})
                read_calls, read_bytes = 0, 0
                recovery_ranges = list(ranges)
                for path in missing_paths:
                    cursor, offset = None, 0
                    raw = dataset['documents'][path].encode('utf-8')
                    while True:
                        options = ['--cursor', cursor] if cursor else []
                        read = run('read', '@book/' + path, '--indexed', '--generation', generation,
                                   '--budget-bytes', '4096', *options)
                        piece = read['data']['document']
                        require(piece['path'] == path, 'read path mismatch')
                        audit_range(piece, raw, piece['content_sha256'],
                                    piece['generation'], generation)
                        require(piece['byte_start'] == offset and piece['byte_end'] > offset,
                                'read does not advance contiguously')
                        offset = piece['byte_end']
                        read_calls += 1
                        read_bytes += len(piece['text'].encode('utf-8'))
                        recovery_ranges.append((path, piece['byte_start'], offset))
                        if not read['page']['has_more']:
                            require(offset == len(raw), 'read ended before EOF')
                            break
                        next_cursor = read['page']['next_cursor']
                        require(next_cursor and next_cursor != cursor, 'read cursor did not advance')
                        cursor = next_cursor
                recovered = covered_facts(facts, recovery_ranges)
                require(len(recovered) == len(facts), 'indexed reads did not recover facts')
                rows.append({'task': task['id'], 'mode': mode, 'paths': sorted(paths),
                             'document_recall_at_5': len(paths & expected_paths) / len(expected_paths),
                             'covered_facts': covered, 'missing_facts': sorted({f['id'] for f in facts} - set(covered)),
                             'fact_coverage': len(covered) / len(facts),
                             'snippet_text_bytes': primary_bytes,
                             'disclosed_text_bytes': sum(end - start for _, start, end in ranges),
                             'disclosed_item_bytes': response['budget']['content_bytes_used'],
                             'reference_read_calls': read_calls, 'reference_read_bytes': read_bytes,
                             'recovered_fact_coverage': len(recovered) / len(facts)})
    summary = {}
    for mode in MODES:
        selected = [row for row in rows if row['mode'] == mode]
        summary[mode] = {metric: sum(row[metric] for row in selected) / len(selected)
                         for metric in ('document_recall_at_5', 'fact_coverage', 'snippet_text_bytes', 'disclosed_text_bytes',
                                        'disclosed_item_bytes', 'reference_read_calls', 'reference_read_bytes')}
    return {'description': dataset['description'], 'baseline': dataset['baseline'], 'evidence_enabled': evidence,
            'dataset_sha256': dataset_hash, 'binary_sha256': hashlib.sha256(binary.read_bytes()).hexdigest(),
            'build_info': info, 'platform': platform.platform(),
            'budgets': {'limit': 5, 'max_scan': 1000, 'item_bytes': 16384, 'read_bytes_per_call': 4096},
            'recovery_policy': 'Reference-guided full indexed reads of missing-fact documents; not agent performance',
            'summary': summary, 'regressions': regressions, 'rows': rows, 'calls': calls}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('binary', type=Path)
    parser.add_argument('output', type=Path)
    parser.add_argument('--dataset', type=Path, default=ROOT / 'fixtures/evaluation/excerpts.json')
    parser.add_argument('--require-no-regression', action='store_true')
    parser.add_argument('--evidence', action='store_true', help='Evaluate optional multi-window and source disclosure at the same output budget')
    args = parser.parse_args()
    data = args.dataset.read_bytes()
    report = evaluate(args.binary.resolve(), json.loads(data), hashlib.sha256(data).hexdigest(), args.evidence)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print(json.dumps(report['summary'], ensure_ascii=False, indent=2))
    if args.require_no_regression:
        require(not report['regressions'], report['regressions'])


if __name__ == '__main__':
    main()
