"""Offline ecosystem compatibility audit; no producer tools or cloud credentials."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

from jsonschema import Draft202012Validator
from check_upstream import audit

ROOT = Path(__file__).resolve().parents[1]
binary = Path(sys.argv[1]).resolve()
manifest = json.loads((ROOT / 'fixtures/upstream/manifest.json').read_text(encoding='utf-8'))
validator = Draft202012Validator(json.loads((ROOT / 'schemas/response.schema.json').read_text(encoding='utf-8')))
integrity = audit(False)
assert integrity['status'] == 'local_verified', integrity
report = {'binary_sha256': hashlib.sha256(binary.read_bytes()).hexdigest(),
          'network_used': False, 'producer_tools_executed': False, 'sources': [], 'calls': []}
with tempfile.TemporaryDirectory(prefix='okf-ecosystem-') as temporary:
    work = Path(temporary)
    env = dict(os.environ, OKF_HOME=str(work / 'home'))

    def run(*args, codes=(0, 7)):
        result = subprocess.run([str(binary), '--format', 'json', *args], cwd=work, env=env, capture_output=True, timeout=60)
        assert result.returncode in codes and not result.stderr, (args, result.stdout, result.stderr)
        value = json.loads(result.stdout)
        validator.validate(value)
        report['calls'].append({'args': args, 'exit_code': result.returncode, 'response': value})
        return value

    for source in (s for s in manifest if s['name'] in ('compiler', 'kcmd')):
        name = source['name']
        original = ROOT / 'fixtures/upstream' / name
        assert source['license'] == 'Apache-2.0'
        assert all(any(f['source_path'] == p for f in source['files']) for p in source['licenses'] + source['references'])
        bundle = work / name
        shutil.copytree(original / 'bundle', bundle)
        run('bundle', 'add', name, '--path', str(bundle), codes=(0,))
        run('validate', name, '--max-scan', '10000', codes=(0,))
        generation = run('sync', name, '--max-scan', '10000', codes=(0,))['data']['generation']
        run('index', 'verify', name, codes=(0,))
        files = [f for f in source['files'] if '/bundle/' in f['path']]
        bundle.rename(work / (name + '-offline'))
        for f in files:
            path = f['path'].split('/bundle/', 1)[1]
            value = run('read', f'@{name}/{path}', '--indexed', '--generation', generation, '--budget-bytes', '65536', codes=(0,))
            raw = value['data']['document']['text'].encode()
            assert hashlib.sha256(raw).hexdigest() == f['sha256']
        query = 'BigQuery' if name == 'compiler' else 'users'
        result = run('search', query, '--bundle', name, '--lexical', '--lexical-index')
        assert result['data']['items']
        if name == 'compiler':
            assert all(not i['ref'].startswith('@compiler/raw/') for i in result['data']['items'])
            legacy = '@compiler/wiki/concepts/Legacy Unpartitioned Daily Batch Table'
            graph = run('neighbors', legacy, '--direction', 'outgoing', '--limit', '100', '--budget-bytes', '65536')
            assert any(e['evidence']['reference']['kind'] == 'superseded_by' for e in graph['data']['items'])
            assert all(e['evidence']['reference']['kind'] in ('markdown_link', 'source', 'path_field', 'superseded_by') for e in graph['data']['items'])
            graph = run('neighbors', '@compiler/wiki/concepts/BigQuery Partitioning and Clustering', '--direction', 'outgoing', '--limit', '100', '--budget-bytes', '65536')
            assert graph['data']['items']
            assert not any(e['evidence']['reference'].get('field', '').startswith('/x-kc-') for e in graph['data']['items'])
        report['sources'].append({'name': name, 'commit': source['commit'], 'license': source['license'], 'markdown_files': len(files), 'fixture_kind': source['fixture_kind']})

    # Authored boundary fixture, intentionally separate from unmodified examples.
    workspace = work / 'synthetic'
    shutil.copytree(ROOT / 'fixtures/ecosystem/kcmd-workspace', workspace)
    bundle = workspace / 'bundle'
    before = {p.relative_to(workspace).as_posix(): p.read_bytes() for p in workspace.rglob('*') if p.is_file()}
    run('bundle', 'add', 'boundary', '--path', str(bundle), codes=(0,))
    run('validate', 'boundary', codes=(0,))
    generation = run('sync', 'boundary', codes=(0,))['data']['generation']
    raw = run('read', '@boundary/entry', '--indexed', codes=(0,))['data']['document']['text']
    assert raw.encode() == before['bundle/entry.md']
    assert 'x-kcmd:' in raw and 'x-kc-contradicts:' in raw and '[[extension]]' in raw
    graph = run('neighbors', '@boundary/entry', '--direction', 'outgoing', codes=(0,))
    assert [e['to'] for e in graph['data']['items']] == ['@boundary/standard.md']
    response = run('context', '--query', 'boundarymarker', '--bundle', 'boundary', '--lexical', '--relations', codes=(0,))
    assert [i['ref'] for i in response['data']['related_items']] == ['@boundary/standard']
    assert not run('search', 'sidecaronlymarker', '--bundle', 'boundary', '--full-text', codes=(0,))['data']['items']
    run('read', '@boundary/_links.yaml', '--indexed', codes=(2, 3))
    assert before == {p.relative_to(workspace).as_posix(): p.read_bytes() for p in workspace.rglob('*') if p.is_file()}
    (bundle / '_links.yaml').write_text('intentionally invalid: [\n', encoding='utf-8')
    (workspace / 'catalog.yaml').write_text('intentionally invalid: [\n', encoding='utf-8')
    assert run('sync', 'boundary', codes=(0,))['data']['generation'] == generation
    assert run('neighbors', '@boundary/entry', '--direction', 'outgoing', codes=(0,))['data']['items'] == graph['data']['items']
    report['boundary_results'] = {'standard_edges_consumed': True, 'extensions_preserved_in_original': True,
                                  'producer_edges_interpreted': False, 'sidecars_indexed': False,
                                  'sidecars_in_generation': False, 'cloud_roundtrip_tested': False}
output = ROOT / 'target/verification/ecosystem.json'
output.parent.mkdir(parents=True, exist_ok=True)
output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
print(f"Ecosystem audit passed: {len(report['calls'])} calls; {sum(s['markdown_files'] for s in report['sources'])} pinned Markdown files")
