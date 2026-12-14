"""Independent before/after retrieval check of synthetic, reviewed proposal edits.

The generator only sees discovery calls. This evaluator simulates approval and
edits a temporary corpus, never a user knowledge bundle. No model is invoked.
"""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

from jsonschema import Draft202012Validator
from propose_maintenance import analyze

ROOT = Path(__file__).resolve().parents[1]
binary = Path(sys.argv[1]).resolve()
dataset_bytes = (ROOT / 'fixtures/evaluation/maintenance.json').read_bytes()
dataset = json.loads(dataset_bytes)
validator = Draft202012Validator(json.loads((ROOT / 'schemas/response.schema.json').read_text(encoding='utf-8')))
report = {'binary_sha256': hashlib.sha256(binary.read_bytes()).hexdigest(),
          'dataset_sha256': hashlib.sha256(dataset_bytes).hexdigest(),
          'synthetic': True, 'model_calls': 0, 'changes_applied_to': 'temporary_fixture_only',
          'generator_input': 'discovery_calls_only', 'calls': [], 'reviewed_edits': [], 'results': []}
with tempfile.TemporaryDirectory(prefix='okf-maintenance-eval-') as temporary:
    work = Path(temporary)
    bundle = work / 'book'
    bundle.mkdir()
    env = dict(os.environ, OKF_HOME=str(work / 'home'))
    for path, raw in dataset['documents'].items():
        (bundle / path).write_bytes(raw.encode())

    def run(args, episode=None):
        result = subprocess.run([str(binary), '--format', 'json', *args], cwd=work, env=env, capture_output=True, timeout=60)
        assert result.returncode in (0, 7) and not result.stderr, (args, result.stdout, result.stderr)
        response = json.loads(result.stdout)
        validator.validate(response)
        event = {'args': args, 'response': response, 'exit_code': result.returncode}
        if episode:
            event['episode'] = episode
        report['calls'].append(event)
        return event

    def search(query, episode=None):
        return run(['search', query, '--bundle', 'book', '--lexical', '--as-of', '2030-01-01T00:00:00Z',
                    '--max-scan', '100', '--limit', '5', '--budget-bytes', '16384'], episode)

    run(['bundle', 'add', 'book', '--path', str(bundle)])
    run(['sync', 'book'])
    discovery = []
    for episode in dataset['discovery']:
        for query in episode['queries']:
            discovery.append(search(query, episode['episode']))
    discovery.append(run(['neighbors', '@book/archive', '--direction', 'outgoing'], 'archive-review'))
    generator_bytes = json.dumps({'calls': discovery}, ensure_ascii=False).encode()
    proposals = analyze([('discovery.json', generator_bytes)])
    assert proposals['policy']['grading_used'] is False
    report['proposals'] = proposals
    # Proposal generation itself cannot modify any corpus bytes.
    assert {p.name: p.read_text(encoding='utf-8') for p in bundle.glob('*.md')} == dataset['documents']

    def measure(phase):
        rows = []
        for task in dataset['held_out']:
            response = search(task['query'])['response']
            items = response['data']['items']
            paths = [i['snippet']['path'] for i in items]
            for i in items:
                raw = (bundle / i['snippet']['path']).read_bytes()
                snippet = i['snippet']
                assert hashlib.sha256(raw).hexdigest() == i['content_sha256']
                assert raw[snippet['byte_start']:snippet['byte_end']] == snippet['text'].encode()
            rows.append({'task': task['id'], 'phase': phase, 'paths': paths,
                         'recall_at_5': int(task['expected'] in paths) if task['expected'] else None,
                         'negative_empty': not paths if task['expected'] is None else None,
                         'item_bytes': response['budget']['content_bytes_used']})
        report['results'].extend(rows)
        return rows

    before = measure('before')
    selected = [p for p in proposals['proposals'] if p['kind'] == 'query_vocabulary_review']
    assert len(selected) == 2
    for proposal in selected:
        subject = proposal['subject']
        assert len(subject['candidate_refs']) == 1
        ref = subject['candidate_refs'][0]
        path = ref.removeprefix('@book/') + '.md'
        assert path in dataset['documents']
        original = (bundle / path).read_bytes()
        # Synthetic reviewer accepts only observed failed wording as description.
        # No held-out query or expected answer is used to choose the edit.
        text = original.decode().replace('\n---\n', '\ndescription: ' + json.dumps(subject['failed_query']) + '\n---\n', 1)
        (bundle / path).write_bytes(text.encode())
        report['reviewed_edits'].append({'proposal_id': proposal['id'], 'path': path,
                                         'field': 'description', 'value': subject['failed_query'],
                                         'before_sha256': hashlib.sha256(original).hexdigest(),
                                         'after_sha256': hashlib.sha256(text.encode()).hexdigest()})
    run(['sync', 'book'])
    after = measure('after')
    for old, new in zip(before, after):
        assert old['task'] == new['task']
        if old['recall_at_5'] is not None:
            assert new['recall_at_5'] >= old['recall_at_5']
        else:
            assert old['negative_empty'] and new['negative_empty']
    def summary(rows):
        positives = [r['recall_at_5'] for r in rows if r['recall_at_5'] is not None]
        return {'recall_at_5': sum(positives) / len(positives),
                'negative_empty': sum(r['negative_empty'] is True for r in rows),
                'mean_item_bytes': sum(r['item_bytes'] for r in rows) / len(rows)}
    report['summary'] = {'before': summary(before), 'after': summary(after)}
    assert report['summary']['after']['recall_at_5'] > report['summary']['before']['recall_at_5']
out = ROOT / 'target/verification/maintenance-evaluation.json'
out.parent.mkdir(parents=True, exist_ok=True)
(out.parent / 'maintenance-discovery.json').write_bytes(generator_bytes)
out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
print(json.dumps(report['summary']))
