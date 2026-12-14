"""Independent real-CLI topic checks: offline fallback, cursors, filters and bytes."""
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import time
from contextlib import closing

from jsonschema import Draft202012Validator

ROOT = Path(__file__).resolve().parents[1]
binary = Path(sys.argv[1]).resolve()
output = Path(sys.argv[2])
validator = Draft202012Validator(json.loads((ROOT / 'schemas/response.schema.json').read_text(encoding='utf-8')))
calls = []
with tempfile.TemporaryDirectory(prefix='okf-topic-adversarial-') as temporary:
    work = Path(temporary)
    source = work / 'source'
    source.mkdir()
    documents = {
        'runbooks/recovery.md': '---\ntype: Runbook\ntitle: refreshToken\ntags: [authentication]\n---\n# 恢复\n令牌过期后运行 refreshToken。禁止删除账户。🙂\n',
        'services/settings.md': '---\ntype: Service\ntitle: Session settings\ntags: [session]\nstale_after: 2050-01-01T00:00:00Z\n---\n令牌有效期 30 分钟。refreshToken 恢复登录。\n',
        'legacy.md': '---\ntype: Runbook\nstatus: deprecated\nstale_after: 2020-01-01T00:00:00Z\n---\nrefreshToken legacy instructions.\n',
        'plain.md': 'refreshToken untyped content must remain outside concept search.\n',
    }
    documents.update({f'notes/{i:02}.md': f'---\ntype: Note\ntitle: Item {i}\n---\nrefreshToken shared operation with rule {i}.\n' for i in range(13)})
    for name, raw in documents.items():
        path = source / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw.encode('utf-8'))
    env = dict(os.environ, OKF_HOME=str(work / 'home'))

    def run(args, codes=(0, 7)):
        start = time.perf_counter()
        process = subprocess.run([str(binary), '--format', 'json', *args], cwd=work, env=env, capture_output=True, timeout=60)
        response = json.loads(process.stdout)
        calls.append({'args': args, 'exit_code': process.returncode, 'response': response,
                      'elapsed_ms': (time.perf_counter() - start) * 1000,
                      'disclosed_bytes': len(process.stdout) + len(process.stderr)})
        assert process.returncode in codes, calls[-1]
        assert not process.stderr
        validator.validate(response)
        for item in response['data'].get('items', []):
            if 'snippet' not in item:
                continue
            raw = documents[item['snippet']['path']].encode('utf-8')
            assert hashlib.sha256(raw).hexdigest() == item['content_sha256']
            assert raw[item['snippet']['byte_start']:item['snippet']['byte_end']] == item['snippet']['text'].encode('utf-8')
            for fragment in item.get('evidence', {}).get('fragments', []):
                original = documents[fragment['path']].encode('utf-8')
                assert hashlib.sha256(original).hexdigest() == fragment['content_sha256']
                assert original[fragment['byte_start']:fragment['byte_end']] == fragment['text'].encode('utf-8')
                assert fragment['generation'] == item['generation']
        return response

    run(['bundle', 'add', 'book', '--path', str(source)])
    run(['bundle', 'add', 'other', '--path', str(source)])
    base = ['search', 'refreshToken', '--strategy', 'auto', '--bundle', 'book', '--as-of', '2030-01-01T00:00:00Z', '--max-scan', '1000']
    missing = run(base)
    assert missing['data']['recovery']['conditions'] == ['INDEX_MISSING']
    assert not any(action.get('restart') for action in missing['next'])
    with closing(sqlite3.connect(work / 'home/content.sqlite')) as connection:
        assert connection.execute('SELECT count(*) FROM snapshots').fetchone()[0] == 0
    run(['sync', 'book'])
    run(['sync', 'other'])
    source.rename(work / 'offline')
    all_items = run(base + ['--limit', '100', '--budget-bytes', '65536'])['data']['items']
    assert len(all_items) == 16
    first = run(base + ['--limit', '1'])
    assert first['data']['topic']['steps'][0]['backend'] == 'persisted-v1'
    cursor = first['page']['next_cursor']
    # Losing the acceleration data must not change ranking, eligibility or snapshot.
    with closing(sqlite3.connect(work / 'home/content.sqlite')) as connection:
        connection.execute("UPDATE lexical_snapshots SET state='invalid'")
        connection.commit()
    fallback = run(base + ['--limit', '100', '--budget-bytes', '65536'])
    assert fallback['data']['topic']['steps'][0]['backend'] == 'scan'
    assert fallback['data']['items'] == all_items
    paged = first['data']['items'][:]
    sizes = [2, 1, 4, 3]
    index = 0
    while cursor:
        page = run(base + ['--cursor', cursor, '--limit', str(sizes[index % len(sizes)]), '--budget-bytes', '32768'])
        paged.extend(page['data']['items'])
        cursor = page['page']['next_cursor']
        index += 1
        assert index < 20
    assert paged == all_items
    assert len({item['ref'] for item in paged}) == len(paged)
    for flags in (['--type', 'Service'], ['--tag', 'authentication'], ['--status', 'deprecated'], ['--expiry', 'current'], ['--dir', 'runbooks']):
        response = run(base + flags)
        assert len(response['data']['items']) == 1, flags
    unknown = run(base + ['--dir', 'undiscovered'])
    assert unknown['data']['recovery']['empty_scope'] and unknown['page']['total'] == 0
    partial = run(base + ['--bundle', 'other', '--limit', '1', '--budget-bytes', '3000'])
    assert partial['data']['recovery']['coverage_complete']
    assert partial['data']['recovery']['has_more_results']
    ordered = run(base + ['--bundle', 'other', '--limit', '100', '--budget-bytes', '65536'])
    reversed_bundles = ['other' if arg == 'book' else arg for arg in base] + ['--bundle', 'book', '--bundle', 'book', '--limit', '100', '--budget-bytes', '65536']
    assert run(reversed_bundles)['data']['items'] == ordered['data']['items']
    stale_cursor = first['page']['next_cursor']
    for flags in (['--tag', 'authentication'], ['--bundle', 'other']):
        response = run(base + ['--cursor', stale_cursor] + flags, codes=(2,))
        assert response['data']['error']['code'] == 'INVALID_CURSOR'
    changed_scan = ['999' if arg == '1000' else arg for arg in base]
    assert run(changed_scan + ['--cursor', stale_cursor], codes=(2,))['data']['error']['code'] == 'INVALID_CURSOR'
    for query in ('', '!!!', ' '.join(f'word{i}' for i in range(65))):
        run(['search', query, '--strategy', 'auto', '--bundle', 'book'], codes=(2,))
    case_variant = run(['search', 'REFRESHTOKEN', '--strategy', 'auto', '--bundle', 'book'])
    assert case_variant['page']['total'] == 0
    boundary = 'All-uppercase identifiers lose CamelCase boundaries; exact-name boosting only applies to lexically recalled candidates.'

report = {'status': 'passed', 'binary_sha256': hashlib.sha256(binary.read_bytes()).hexdigest(),
          'cli_calls': len(calls), 'document_count': len(documents), 'known_boundaries': [boundary], 'calls': calls}
output.parent.mkdir(parents=True, exist_ok=True)
output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
print(f'Adversarial topic checks passed: {len(calls)} real CLI calls; offline fallback, cursor partition, filters, original bytes and independent sources.')
