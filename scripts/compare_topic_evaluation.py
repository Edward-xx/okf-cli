"""Compare frozen topic evaluation plans without removing failed or unrun cells."""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import statistics


def read(path):
    return json.loads(path.read_text(encoding='utf-8'))


def load(plan):
    report = read(plan / 'report.json')
    if hashlib.sha256((plan / 'grades.json').read_bytes()).hexdigest() != report['grading_sha256']:
        raise ValueError('grading changed after report generation')
    grades = {r['id']: r for r in read(plan / 'grades.json')['rows']}
    rows = {}
    for r in report['runs']:
        raw = read(plan / 'runs' / r['id'] / 'result.json')
        grade = grades.get(r['id'])
        if grade and hashlib.sha256((plan / 'runs' / r['id'] / 'result.json').read_bytes()).hexdigest() != grade['result_sha256']:
            raise ValueError('result changed after grading')
        if any(raw[k] != r[k] for k in ('id', 'task', 'arm', 'repeat', 'status')):
            raise ValueError('report does not match result')
        key = (r['task'], r['arm'], r['repeat'])
        if key in rows:
            raise ValueError('duplicate evaluation cell')
        rows[key] = r | {'cli_calls': len(raw['trace']), 'grade': grades.get(r['id'], {})}
    return report, rows


def metrics(rows):
    values = list(rows.values())
    def ratio(field, numerator, selected=None):
        measured = [r[field] for r in (values if selected is None else selected) if r.get(field) is not None]
        total = sum(v['total'] for v in measured)
        return {'numerator': sum(v[numerator] for v in measured), 'denominator': total}
    return {
        'runs': len(values), 'graded': sum(r['success'] is not None for r in values),
        'successes': sum(r['success'] is True for r in values),
        'statuses': dict(Counter(r['status'] for r in values)),
        'failures': dict(Counter(r.get('failure_kind') for r in values if r.get('failure_kind'))),
        'required_facts': ratio('required_facts', 'correct'),
        'answer_task_required_facts': ratio('required_facts', 'correct',
            [r for r in values if r.get('grade', {}).get('expected_decision') == 'answer']),
        'citation_integrity': ratio('citation_integrity', 'valid'),
        'citation_support': ratio('citation_support', 'supported'),
        'unsupported_claims': ratio('unsupported_claims', 'unsupported'),
        'mean_cli_calls': statistics.mean(r['cli_calls'] for r in values),
        'mean_disclosed_bytes': statistics.mean(r['disclosed_bytes'] for r in values),
        'mean_elapsed_seconds': statistics.mean(r['elapsed_seconds'] for r in values),
        'tokens': sum(r['tokens'] for r in values) if all(r['tokens'] is not None for r in values) else None,
    }


def compare(baseline, candidate):
    left, a = load(baseline)
    right, b = load(candidate)
    if set(a) != set(b) or not a:
        raise ValueError('paired plans must contain exactly the same nonempty task/arm/repeat cells')
    ca, cb = read(baseline / 'config.json'), read(candidate / 'config.json')
    for key in sorted(set(ca) | set(cb)):
        if ca.get(key) != cb.get(key):
            raise ValueError(f'paired configuration differs: {key}')
    manifests = [read(plan / 'manifest.json') for plan in (baseline, candidate)]
    if (manifests[0]['harness'] != manifests[1]['harness']
            or manifests[0].get('adapter_files', {}) != manifests[1].get('adapter_files', {})):
        raise ValueError('guidance comparison requires identical harness and adapter snapshots')
    if read(baseline / 'protocol.json') != read(candidate / 'protocol.json'):
        raise ValueError('paired protocols differ')
    if read(baseline / 'binary-snapshot.json')['sha256'] != read(candidate / 'binary-snapshot.json')['sha256']:
        raise ValueError('paired binaries differ')
    ma, mb = metrics(a), metrics(b)
    issues = []
    if not left['complete'] or not right['complete']:
        issues.append('incomplete_grading')
    semantic_quality_comparable = all(r['status'] == 'answered' for r in [*a.values(), *b.values()])
    if not semantic_quality_comparable:
        issues.append('operational_or_budget_failure_prevents_clean_quality_comparison')
    if mb['successes'] < ma['successes']:
        issues.append('task_success_regression')
    fa, fb = ma['required_facts'], mb['required_facts']
    if fa['denominator'] != fb['denominator'] or fb['numerator'] < fa['numerator']:
        issues.append('required_fact_regression_or_missing_grades')
    fa, fb = ma['answer_task_required_facts'], mb['answer_task_required_facts']
    if fa['denominator'] != fb['denominator'] or fb['numerator'] < fa['numerator']:
        issues.append('answer_task_fact_regression_or_missing_grades')
    for field in ('citation_integrity', 'citation_support'):
        if mb[field]['numerator'] != mb[field]['denominator']:
            issues.append(field + '_failure')
    if mb['unsupported_claims']['numerator']:
        issues.append('unsupported_claims')
    regressions = []
    for key in sorted(a):
        gb = b[key]['grade']
        for dimension in ('trust_correct', 'conflicts_preserved', 'abstention_appropriate'):
            if gb.get('dimensions', {}).get(dimension) == 'fail':
                issues.append(dimension + '_failure')
        if a[key]['success'] is True and b[key]['success'] is not True:
            regressions.append({'task': key[0], 'arm': key[1], 'repeat': key[2],
                                'baseline': a[key]['id'], 'candidate': b[key]['id']})
    if regressions:
        issues.append('paired_task_regression')
    return {'baseline': str(baseline), 'candidate': str(candidate), 'intervention': 'topic-guidance',
            'semantic_quality_comparable': semantic_quality_comparable,
            'baseline_metrics': ma, 'candidate_metrics': mb,
            'assistant_quality_gate_met': not issues, 'gate_issues': sorted(set(issues)),
            'human_review_complete': left['human_review_complete'] and right['human_review_complete'],
            'paired_regressions': regressions,
            'paired_improvements': [{'task': k[0], 'arm': k[1], 'repeat': k[2]} for k in sorted(a)
                                    if a[k]['success'] is False and b[k]['success'] is True],
            'limitations': 'Authored repeated tasks, not independent new samples. '
                + 'Skill guidance comparison with identical configuration and harness. '
                + 'No statistical or general improvement claim.'}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('baseline', type=Path)
    parser.add_argument('candidate', type=Path)
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    result = compare(args.baseline, args.candidate)
    with args.output.open('x', encoding='utf-8') as stream:
        json.dump(result, stream, ensure_ascii=False, indent=2)
        stream.write('\n')
    print(f'Comparison saved: {args.output}; assistant gate={result["assistant_quality_gate_met"]}')
