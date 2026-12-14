"""Independent synthetic topic comparison; no model decisions or generated answers."""
import hashlib
import json
from pathlib import Path
import sys

from evaluate_lexical import evaluate, require, ROOT

binary = Path(sys.argv[1]).resolve()
dataset_path = ROOT / 'fixtures/evaluation/topic.json'
dataset = json.loads(dataset_path.read_text(encoding='utf-8'))
report = evaluate(binary, dataset, [
    ('lexical', ['--lexical', '--lexical-index', '--evidence']),
    ('topic', ['--strategy', 'auto']),
])
report['protocol'] = 'topic-retrieval-v1'
report['dataset_sha256'] = hashlib.sha256(dataset_path.read_bytes()).hexdigest()
report['model_run'] = False
report['limits'] = {'max_scan': 1000, 'results': 5, 'content_bytes': 16384}
tasks = {task['id']: task for task in dataset['tasks']}
for row, call in zip(report['rows'], report['calls'][3:]):
    response = call['response']
    texts = []
    for item in response['data']['items']:
        texts.append(item['snippet']['text'])
        for fragment in item['evidence']['fragments']:
            raw = dataset['documents'][fragment['path']].encode('utf-8')
            require(raw[fragment['byte_start']:fragment['byte_end']] == fragment['text'].encode('utf-8'), 'fragment bytes mismatch')
            require(hashlib.sha256(raw).hexdigest() == fragment['content_sha256'], 'fragment hash mismatch')
            require(fragment['generation'] == item['generation'], 'fragment generation mismatch')
            texts.append(fragment['text'])
    facts = tasks[row['task']].get('required_text', [])
    row['required_fact_coverage'] = sum(any(fact in text for text in texts) for fact in facts) / len(facts) if facts else None
    row['disclosed_bytes'] = len((json.dumps(response, ensure_ascii=False, separators=(',', ':')) + '\n').encode('utf-8'))
    row['cli_calls'] = 1
    row['false_empty'] = bool(tasks[row['task']]['evidence']) and not row['paths']
    row['citation_integrity'] = True
report['failures'] = []
for lexical, topic in zip(report['rows'][::2], report['rows'][1::2]):
    require(lexical['task'] == topic['task'], 'comparison mismatch')
    if lexical['recall_at_5'] is not None:
        require(topic['recall_at_5'] >= lexical['recall_at_5'], 'topic recall regression: ' + topic['task'])
    else:
        require(topic['negative_empty'] == lexical['negative_empty'], 'topic negative regression')
    if lexical['required_fact_coverage'] is not None:
        require(topic['required_fact_coverage'] >= lexical['required_fact_coverage'], 'topic fact regression')
    if topic['false_empty'] or topic['recall_at_5'] not in (None, 1):
        report['failures'].append(topic['task'])
for strategy, summary in report['summary'].items():
    rows = [r for r in report['rows'] if r['strategy'] == strategy]
    facts = [r['required_fact_coverage'] for r in rows if r['required_fact_coverage'] is not None]
    summary.update(mean_disclosed_bytes=sum(r['disclosed_bytes'] for r in rows) / len(rows),
                   mean_elapsed_ms=sum(r['elapsed_ms'] for r in rows) / len(rows),
                   cli_calls=len(rows), false_empty_queries=sum(r['false_empty'] for r in rows),
                   required_fact_coverage=sum(facts) / len(facts), citation_integrity=True)
report['limitations'] = ['Synthetic fixed queries, not Agent-selected retrieval or answer quality.',
                        'False-empty queries are retrieval observations, not model no-answer conclusions.',
                        'Latency is descriptive on this machine; no fixed speedup or cross-query score threshold.']
require(report['summary']['topic']['mean_disclosed_bytes'] <= report['summary']['lexical']['mean_disclosed_bytes'] + 4096,
        'topic policy disclosure overhead exceeds 4096 bytes per query')
output = Path(sys.argv[2])
output.parent.mkdir(parents=True, exist_ok=True)
output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
print(json.dumps(report['summary']))
