"""Create human grading worksheets and paired reports; never infer semantic success."""
import argparse
import itertools
from pathlib import Path
import statistics

from agent_evaluation import read, write, sha
from agent_citation_audit import citation_supported

DIMENSIONS = ('task_complete', 'trust_correct', 'conflicts_preserved', 'abstention_appropriate')


def failure_kind(status, success):
    if status is None:
        return None
    if status.startswith('not_run_') or status == 'missing_result':
        return 'not_executed'
    if status in ('run_budget_exhausted', 'usage_limit', 'cost_limit'):
        return 'budget'
    if status != 'answered':
        return 'operational'
    return 'task' if success is False else None


def worksheet(directory, output):
    tasks = {t['id']: t for t in read(directory / 'prepared/grading.json')['tasks']}
    rows = []
    for path in sorted((directory / 'runs').glob('*/result.json')):
        result = read(path)
        task = tasks[result['task']]
        rows.append({'id': result['id'], 'result_sha256': sha(path),
                     'required_claims': [{'claim': claim, 'grade': None} for claim in task['required_claims']],
                     'expected_decision': task['expected_decision'],
                     'dimensions': dict.fromkeys(DIMENSIONS),
                     'citation_supported': [None for _ in (result.get('final') or {}).get('citations', [])],
                     'assertions': [], 'reviewer': None, 'reviewer_kind': 'human', 'notes': ''})
    if output.exists():
        raise ValueError('refusing to overwrite grading')
    write(output, {'rubric': 'agent-human-v1', 'rows': rows})


def summarize(rows):
    graded = [r for r in rows if r['success'] is not None]
    metrics = {}
    for metric, numerator in (('required_facts', 'correct'), ('citation_support', 'supported'),
                              ('citation_integrity', 'valid'), ('unsupported_claims', 'unsupported')):
        measured = [r[metric] for r in rows if r.get(metric) is not None]
        total = sum(m['total'] for m in measured)
        count = sum(m[numerator] for m in measured)
        metrics[metric] = {numerator: count, 'total': total, 'rate': count / total if total else None,
                           'measured_runs': len(measured)}
    return {'runs': len(rows), 'graded': len(graded), 'metrics': metrics,
            'failure_breakdown': {kind: sum(failure_kind(r.get('status'), r['success']) == kind for r in rows)
                                  for kind in ('task', 'budget', 'operational', 'not_executed')},
            'usage_breakdown': {key: sum(r['usage_breakdown'][key] for r in rows)
                if all(r.get('usage_breakdown', {}).get(key) is not None for r in rows) else None
                for key in ('input_tokens', 'output_tokens', 'cached_input_tokens')},
            'model_calls': sum(r['model_calls'] for r in rows) if all('model_calls' in r for r in rows) else None,
            'request_payload_bytes': {key: sum(r['request_payload_bytes'][key] for r in rows)
                if all(r.get('request_payload_bytes', {}).get(key) is not None for r in rows) else None
                for key in ('static_system_bytes', 'history_bytes', 'message_bytes')},
            'successful': sum(r['success'] for r in graded),
            'success_rate': sum(r['success'] for r in graded) / len(graded) if graded and len(graded) == len(rows) else None,
            'cost': sum(r['cost'] for r in rows) if all(r['cost'] is not None for r in rows) else None,
            'usage_complete': all(r.get('usage_complete', True) and r['tokens'] is not None for r in rows),
            'known_tokens': sum(r.get('known_tokens', r['tokens']) or 0 for r in rows),
            'tokens': sum(r['tokens'] for r in rows)
                if all(r.get('usage_complete', True) and r['tokens'] is not None for r in rows) else None,
            'disclosed_bytes': sum(r['disclosed_bytes'] for r in rows)}


def report(directory, grading_path, output, citation_audit=None):
    grades = read(grading_path)['rows']
    if len({r['id'] for r in grades}) != len(grades):
        raise ValueError('duplicate grading ids')
    grades = {r['id']: r for r in grades}
    tasks = {t['id']: t for t in read(directory / 'prepared/grading.json')['tasks']}
    schedule = read(directory / 'schedule.json')
    audit_rows = None
    if citation_audit:
        audit = read(citation_audit)
        if audit['policy'] != 'contained-bytes-v1':
            raise ValueError('unknown citation audit policy')
        audit_rows = {r['id']: r for r in audit['rows']}
        if len(audit_rows) != len(audit['rows']) or set(audit_rows) != {r['id'] for r in schedule}:
            raise ValueError('citation audit must cover exactly the frozen schedule')
    if set(grades) - {r['id'] for r in schedule}:
        raise ValueError('grading references unknown runs')
    rows = []
    for scheduled in schedule:
        path = directory / 'runs' / scheduled['id'] / 'result.json'
        if not path.exists():
            rows.append(scheduled | {'status': 'missing_result', 'success': None, 'cost': None,
                                     'usage_complete': False, 'known_tokens': 0, 'tokens': None, 'disclosed_bytes': 0, 'elapsed_seconds': 0})
            continue
        result = read(path)
        audited_checks = None
        if audit_rows is not None:
            audited = audit_rows[scheduled['id']]
            audited_checks = [citation_supported(c, result['disclosed_evidence'])
                              for c in (result.get('final') or {}).get('citations', [])]
            if audited['result_sha256'] != sha(path) or audited['checks'] != audited_checks or audited['original_checks'] != result.get('citation_checks', []):
                raise ValueError('citation audit does not match result or disclosed bytes')
        row = {k: result[k] for k in ('id', 'task', 'arm', 'repeat', 'status', 'cost', 'tokens',
                                    'disclosed_bytes', 'elapsed_seconds')}
        row['usage_complete'] = result.get('usage_complete', True)
        row['budget_reason'] = result.get('budget_reason')
        row['known_tokens'] = result['tokens']
        row['tokens'] = result['tokens'] if row['usage_complete'] else None
        row['recorded_citation_policy'] = result.get('citation_policy', 'exact-disclosed-range-v1')
        row['citation_mode'] = result.get('citation_mode', 'raw-v1')
        row['usage_breakdown'] = result.get('usage_breakdown', {}) if result.get('usage_complete', True) else {}
        row['model_calls'] = len(result['model_trace'])
        row['request_payload_bytes'] = {key: sum(t[key] for t in result['model_trace'])
            if all(key in t for t in result['model_trace']) else None
            for key in ('static_system_bytes', 'history_bytes', 'message_bytes')}
        row.update(success=None, required_facts=None, citation_support=None, unsupported_claims=None)
        grade = grades.get(row['id'])
        if grade:
            if grade.get('reviewer_kind', 'human') not in ('human', 'assistant'):
                raise ValueError('reviewer_kind must be human or assistant')
            row['reviewer_kind'] = grade.get('reviewer_kind', 'human')
            if grade['result_sha256'] != sha(path):
                raise ValueError(f'result changed after grading: {row["id"]}')
            if [c['claim'] for c in grade['required_claims']] != tasks[row['task']]['required_claims']:
                raise ValueError('required claims changed')
            claims = [c['grade'] for c in grade['required_claims']]
            dimensions = grade['dimensions']
            assertions = grade['assertions']
            citation_verdicts = grade['citation_supported']
            if len(citation_verdicts) != len((result.get('final') or {}).get('citations', [])) or any(v is not None and type(v) is not bool for v in citation_verdicts):
                raise ValueError('one boolean support verdict per citation is required')
            if any(c not in (None, 'correct', 'omitted', 'wrong') for c in claims):
                raise ValueError('invalid claim grade')
            if set(dimensions) != set(DIMENSIONS) or any(v not in (None, 'pass', 'fail', 'not_applicable') for v in dimensions.values()):
                raise ValueError('invalid scoring dimensions')
            if dimensions['task_complete'] == 'not_applicable':
                raise ValueError('task completion always applies')
            for assertion in assertions:
                if not isinstance(assertion.get('text'), str) or not assertion['text'].strip() or assertion.get('supported') not in (True, False) or type(assertion['supported']) is not bool:
                    raise ValueError('assertions require text and a boolean supported verdict')
            complete = all(c is not None for c in claims) and all(v is not None for v in dimensions.values()) and all(v is not None for v in citation_verdicts) and bool(grade.get('reviewer'))
            nonempty = bool(result.get('final') and result['final'].get('answer', '').strip())
            if complete and nonempty and not assertions:
                raise ValueError('nonempty answers need per-assertion grading')
            if complete:
                original_checks = result.get('citation_checks', [])
                checks = audited_checks if audited_checks is not None else original_checks
                row['original_citation_integrity'] = {'valid': sum(original_checks), 'total': len(original_checks)}
                row['required_facts'] = {'correct': claims.count('correct'), 'total': len(claims)}
                row['citation_support'] = {'supported': sum(citation_verdicts), 'total': len(citation_verdicts)}
                row['citation_integrity'] = {'valid': sum(checks), 'total': len(checks)}
                row['unsupported_claims'] = {'unsupported': sum(not a['supported'] for a in assertions), 'total': len(assertions)}
                needs_citation = bool(tasks[row['task']]['expected_refs'])
                cited_refs = {c.get('ref') for c in (result.get('final') or {}).get('citations', []) if isinstance(c, dict)}
                refs_present = set(tasks[row['task']]['expected_refs']) <= cited_refs
                row['success'] = (result['status'] == 'answered' and nonempty and
                                  all(c == 'correct' for c in claims) and
                                  dimensions['task_complete'] == 'pass' and
                                  all(v != 'fail' for v in dimensions.values()) and
                                  all(a['supported'] for a in assertions) and all(checks) and all(citation_verdicts) and
                                  (not needs_citation or (bool(checks) and refs_present)))
        # Operational failures remain in the denominator, even before human grading.
        if row['status'] not in ('answered', 'not_run_cost_limit', 'not_run_usage_limit'):
            row['success'] = False
        row['failure_kind'] = failure_kind(row['status'], row['success'])
        rows.append(row)
    arms = sorted({r['arm'] for r in rows})
    pairs = []
    for left, right in itertools.combinations(arms, 2):
        a = {(r['task'], r['repeat']): r for r in rows if r['arm'] == left}
        b = {(r['task'], r['repeat']): r for r in rows if r['arm'] == right}
        common = sorted(a.keys() & b.keys())
        scored = [key for key in common if a[key]['success'] is not None and b[key]['success'] is not None]
        pairs.append({'left': left, 'right': right, 'eligible_pairs': len(common), 'scored_pairs': len(scored),
                      'right_minus_left_success_rate': statistics.mean(int(b[k]['success']) - int(a[k]['success']) for k in scored) if scored else None,
                      'right_minus_left_mean_cost': statistics.mean(b[k]['cost'] - a[k]['cost'] for k in scored) if scored and all(a[k]['cost'] is not None and b[k]['cost'] is not None for k in scored) else None,
                      'right_minus_left_mean_tokens': statistics.mean(b[k]['tokens'] - a[k]['tokens'] for k in scored)
                          if scored and all(a[k]['tokens'] is not None and b[k]['tokens'] is not None for k in scored) else None,
                      'right_minus_left_mean_seconds': statistics.mean(b[k]['elapsed_seconds'] - a[k]['elapsed_seconds'] for k in scored) if scored else None,
                      'right_minus_left_mean_disclosed_bytes': statistics.mean(b[k]['disclosed_bytes'] - a[k]['disclosed_bytes'] for k in scored) if scored else None,
                      'pairs': [{'task': k[0], 'repeat': k[1], 'left': a[k]['id'], 'right': b[k]['id']} for k in common]})
    common_tasks = set.intersection(*({r['task'] for r in rows if r['arm'] == arm} for arm in arms)) if arms else set()
    recorded_policies = {r.get('recorded_citation_policy', 'unknown') for r in rows}
    result = {'protocol': read(directory / 'manifest.json')['protocol'],
              'evaluation_kind': read(directory / 'config.json').get('evaluation_kind', 'formal'),
              'scorer_sha256': sha(Path(__file__)),
              'citation_policy': 'contained-bytes-v1' if citation_audit else (next(iter(recorded_policies)) if len(recorded_policies) == 1 else 'mixed'),
              'citation_audit_sha256': sha(citation_audit) if citation_audit else None,
              'human_review_complete': all(r.get('reviewer_kind') == 'human' and r['success'] is not None for r in rows),
              'complete': all(r['success'] is not None for r in rows),
              'limitations': 'Small authored task set; repeats are not independent new tasks. No general accuracy or significance claim. Disclosure counts full tool output bytes.',
              'ledger': read(directory / 'ledger.json'), 'grading_sha256': sha(grading_path),
              'common_tasks': sorted(common_tasks),
              'common_task_summary': {arm: summarize([r for r in rows if r['arm'] == arm and r['task'] in common_tasks]) for arm in arms},
              'all_task_summary': {arm: summarize([r for r in rows if r['arm'] == arm]) for arm in arms},
              'paired_comparisons': pairs, 'runs': rows,
              'failure_cases': [r['id'] for r in rows if r['success'] is False]}
    write(output, result)
    print(f'Report: {output}; complete={result["complete"]}')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='command', required=True)
    p = sub.add_parser('worksheet')
    p.add_argument('plan', type=Path)
    p.add_argument('output', type=Path)
    p = sub.add_parser('report')
    p.add_argument('plan', type=Path)
    p.add_argument('grading', type=Path)
    p.add_argument('output', type=Path)
    p.add_argument('--citation-audit', type=Path)
    args = parser.parse_args()
    try:
        if args.command == 'worksheet':
            worksheet(args.plan, args.output)
        else:
            report(args.plan, args.grading, args.output, args.citation_audit)
    except (ValueError, KeyError, OSError) as error:
        parser.exit(1, f'{error}\n')


if __name__ == '__main__':
    main()
