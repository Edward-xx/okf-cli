"""Audit one-hop relation context against original files and the response schema."""
import hashlib
from copy import deepcopy
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

from jsonschema import Draft202012Validator

root = Path(__file__).resolve().parents[1]
binary = Path(sys.argv[1]).resolve()
validator = Draft202012Validator(json.loads((root / 'schemas/response.schema.json').read_text(encoding='utf-8')))
calls = []
with tempfile.TemporaryDirectory(prefix='okf-relations-') as temporary:
    work = Path(temporary)
    env = dict(os.environ, OKF_HOME=str(work / 'home'))
    sources = {}

    def run(*args):
        result = subprocess.run([str(binary), '--format', 'json', *args], cwd=work, env=env, capture_output=True, timeout=60)
        assert result.returncode in (0, 7) and not result.stderr, (args, result.stdout, result.stderr)
        value = json.loads(result.stdout)
        validator.validate(value)
        calls.append({'args': args, 'response': value})
        return value

    for name in ('first', 'second'):
        bundle = work / name
        (bundle / 'services').mkdir(parents=True)
        documents = {
            'index.md': '---\nokf_version: "0.3"\n---\n# Bundle',
            'services/root.md': '---\ntype: Note\nstatus: deprecated\nsuperseded_by: ../new.md\nsources: [{resource: ../basis.md}]\nx-kc-relations: [{target: ../ignored.md}]\n---\nneedle [definition](../definition.md) [self](root.md)\n',
            'definition.md': f'---\ntype: Note\n---\nDefinition in {name}. [second hop](further.md)',
            'basis.md': '---\ntype: Note\n---\nBasis original text.',
            'new.md': '---\ntype: Note\n---\nReplacement original text.',
            'further.md': '---\ntype: Note\n---\nUndisclosed second hop.',
            'ignored.md': '---\ntype: Note\n---\nUninterpreted extension target.',
        }
        for path, text in documents.items():
            raw = text.encode()
            (bundle / path).write_bytes(raw)
            sources[(name, path)] = raw
        run('bundle', 'add', name, '--path', str(bundle))
        run('sync', name)
        bundle.rename(work / (name + '-offline'))

    for mode in ('--content', '--lexical'):
        for bundles in (['--bundle', 'first'], ['--bundle', 'first', '--bundle', 'second']):
            for budget in ('1000', '4096', '16384'):
                argv = ['context', '--query', 'needle', mode, *bundles, '--dir', 'services', '--as-of', '2030-01-01T00:00:00Z', '--budget-bytes', budget]
                plain = run(*argv)
                expanded = run(*argv, '--relations')
                assert expanded['data']['items'] == plain['data']['items']
                assert expanded['page']['total'] == plain['page']['total']
                assert expanded['data']['relation_expansion']['inventory_documents_loaded'] <= 3000
                related = expanded['data']['related_items']
                assert len({item['ref'] for item in related}) == len(related)
                total = sum(len(json.dumps(item, ensure_ascii=False, separators=(',', ':')).encode()) for item in expanded['data']['items'] + related)
                assert total == expanded['budget']['content_bytes_used'] <= int(budget)
                for item in related:
                    name, path = item['ref'][1:].split('/', 1)
                    assert path not in ('further', 'ignored', 'services/root')
                    assert item['root'] == f'@{name}/services/root'
                    assert 'score' not in item
                    source = next(i for i in expanded['data']['items'] if i['ref'] == item['root'])
                    assert source['status'] == 'deprecated'
                    assert item['generation'] == source['generation'] == item['relation']['generation']
                    evidence = item['relation']['evidence']
                    raw = sources[(name, evidence['path'])]
                    assert hashlib.sha256(raw).hexdigest() == evidence['content_sha256']
                    if 'location' in evidence['reference']:
                        location = evidence['reference']['location']
                        assert 0 <= location['byte_start'] < location['byte_end'] <= len(raw)
                        assert b'definition.md' in raw[location['byte_start']:location['byte_end']]
                    else:
                        assert evidence['reference']['field'] in ('/sources/0/resource', '/superseded_by')
                    snippet = item['snippet']
                    raw = sources[(name, snippet['path'])]
                    assert raw[snippet['byte_start']:snippet['byte_end']] == snippet['text'].encode()
                    assert hashlib.sha256(raw).hexdigest() == item['content_sha256']
    kinds = {item['relation']['evidence']['reference']['kind'] for call in calls for item in call['response']['data'].get('related_items', [])}
    assert {'markdown_link', 'source', 'superseded_by'} <= kinds, kinds
    sample = next(call['response'] for call in calls if call['response']['data'].get('related_items'))
    for change in ('score', 'generation', 'budget', 'strategy'):
        bad = deepcopy(sample)
        if change == 'score':
            bad['data']['related_items'][0]['score'] = 1
        elif change == 'generation':
            del bad['data']['related_items'][0]['generation']
        elif change == 'budget':
            bad['data']['relation_expansion']['content_bytes_used'] = 4097
        else:
            del bad['data']['relation_expansion']
        assert not validator.is_valid(bad), change
output = root / 'target/verification/relations.json'
output.parent.mkdir(parents=True, exist_ok=True)
output.write_text(json.dumps({'calls': calls}, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
print(f'Relation context: {len(calls)} CLI responses validated with exact source audits')
