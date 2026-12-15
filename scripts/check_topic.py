"""Real CLI topic contracts and isolated evaluation permissions; no model calls."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

from jsonschema import Draft202012Validator
from agent_evaluation import command, TOPIC_ARMS, search_mode_instruction
from agent_runtime import tool_capabilities
from codex_agent_adapter import response_schema

ROOT = Path(__file__).resolve().parents[1]
binary = Path(sys.argv[1]).resolve()
validator = Draft202012Validator(json.loads((ROOT / 'schemas/response.schema.json').read_text(encoding='utf-8')))


def rejected(fn):
    try:
        fn()
    except ValueError:
        return
    raise AssertionError('unauthorized action accepted')


with tempfile.TemporaryDirectory(prefix='okf-topic-') as temporary:
    work = Path(temporary)
    bundle = work / 'book'
    bundle.mkdir()
    (bundle / 'one.md').write_text('---\ntype: Runbook\ntitle: refreshToken\n---\n令牌过期后调用 refreshToken。\n', encoding='utf-8')
    (bundle / 'two.md').write_text('---\ntype: Service\n---\nrefreshToken has a limit of 30 calls.\n', encoding='utf-8')
    env = dict(os.environ, OKF_HOME=str(work / 'home'))

    def run(args, codes=(0, 7)):
        prefix = [] if '--format' in args else ['--format', 'json']
        output = subprocess.run([str(binary), *prefix, *args], cwd=work, env=env, capture_output=True, timeout=60)
        assert output.returncode in codes, (args, output.stdout, output.stderr)
        assert not output.stderr
        response = json.loads(output.stdout)
        validator.validate(response)
        return response, output.returncode

    run(['bundle', 'add', 'book', '--path', str(bundle)])
    run(['bundle', 'add', 'other', '--path', str(bundle)])
    packet = {'as_of': '2030-01-01T00:00:00Z', 'limits': {'max_scan_per_call': 1000},
              'environments': {'test': {'bundles': ['book', 'other']}}}
    task = {'corpus': 'test'}
    call = {'operation': 'search', 'query': 'refreshToken', 'bundles': ['book']}
    trace = []
    for arm in TOPIC_ARMS:
        selected = call | ({'search_mode': 'lexical'} if arm == 'topic-agent-select' else {})
        rejected(lambda: command(selected, arm, packet, task, 16384, trace))
        rejected(lambda: command({'operation': 'sync', 'bundle': 'book'}, arm, packet, task, 16384, trace))
    discovery, code = run(['context'])
    trace.append({'tool': {'operation': 'discover'}, 'disclosed': True, 'exit_code': code, 'stdout': json.dumps(discovery)})
    args = command(call, 'topic-auto', packet, task, 16384, trace)
    missing, code = run(args)
    assert missing['data']['recovery']['conditions'] == ['INDEX_MISSING']
    assert not missing['data']['recovery']['empty_scope']
    trace.append({'tool': call, 'disclosed': True, 'exit_code': code, 'stdout': json.dumps(missing)})
    for arm in TOPIC_ARMS:
        assert '--max-scan' in command({'operation': 'sync', 'bundle': 'book'}, arm, packet, task, 16384, trace)
        rejected(lambda: command({'operation': 'sync', 'bundle': 'other'}, arm, packet, task, 16384, trace))
        caps = tool_capabilities(arm, trace)
        assert caps['recovery']['sync_bundles'] == ['book']
        Draft202012Validator.check_schema(response_schema({'tool_capabilities': caps}))
    synced, code = run(['sync', 'book'])
    trace.append({'tool': {'operation': 'sync', 'bundle': 'book'}, 'disclosed': True, 'exit_code': code, 'stdout': json.dumps(synced)})
    for arm in TOPIC_ARMS:
        selected = call | ({'search_mode': 'lexical'} if arm == 'topic-agent-select' else {})
        args = command(selected, arm, packet, task, 16384, trace)
        response, _ = run(args)
        assert len(response['data']['items']) == 2
        assert ('--strategy' in args) == (arm == 'topic-auto')
        if arm != 'topic-agent-select':
            rejected(lambda: command(call | {'search_mode': 'metadata'}, arm, packet, task, 16384, trace))
    # Metadata/strict selection is a new permission, never added to old arms.
    for mode in ('metadata', 'strict', 'lexical'):
        args = command(call | {'search_mode': mode}, 'topic-agent-select', packet, task, 16384, trace)
        if mode == 'metadata':
            assert args[args.index('--strategy') + 1] == 'metadata'
        else:
            assert '--strategy' not in args
        response, _ = run(args)
        assert response['data'].get('retrieval_strategy') != 'topic-v1'
        rejected(lambda: command(call | {'search_mode': mode}, 'lexical-guided', packet, task, 16384, trace))
    caps = tool_capabilities('topic-agent-select', trace)
    assert 'Every search must set search_mode' in search_mode_instruction(caps)
    assert 'otherwise omit' not in search_mode_instruction(caps)
    assert 'otherwise omit' in search_mode_instruction(tool_capabilities('lexical-guided', trace))
    schema = Draft202012Validator(response_schema({'tool_capabilities': caps}))
    schema.validate({'action': {'tool': {'operation': 'search', 'query': 'refreshToken', 'bundles': ['book'],
                                      'search_mode': 'lexical', 'cursor': None, 'filters': None}}})
    schema.validate({'action': {'tool': {'operation': 'read', 'reference': '@book/one', 'generation': 'g', 'cursor': None}}})
    base = ['search', 'refreshToken', '--bundle', 'book', '--strategy', 'auto', '--max-scan', '1000']
    partial, _ = run(base + ['--bundle', 'other', '--limit', '1'])
    assert partial['data']['recovery']['has_more_results']
    assert not partial['data']['recovery']['coverage_complete']
    first, _ = run(base + ['--limit', '1'])
    cursor = first['page']['next_cursor']
    assert first['data']['recovery']['coverage_complete']
    assert all(n['max_scan'] == 1000 for n in first['next'] if n['operation'] == 'search')
    run(base + ['--cursor', cursor])
    tiny, _ = run(base + ['--budget-bytes', '1'])
    assert tiny['data']['recovery']['evidence_limited']
    assert not tiny['data']['recovery']['empty_scope']
    assert any(n['operation'] == 'read' for n in tiny['next'])
    (bundle / 'one.md').write_text('---\ntype: Runbook\ntitle: refreshToken\n---\nChanged refreshToken.\n', encoding='utf-8')
    run(['sync', 'book'])
    changed, _ = run(base + ['--cursor', cursor], codes=(6,))
    assert changed['data']['recovery']['conditions'] == ['REVISION_CHANGED']
    assert changed['next'][0]['restart'] and 'cursor' not in changed['next'][0]
    assert changed['next'][0]['max_scan'] == 1000
    stale = {'tool': call | {'cursor': cursor}, 'disclosed': True, 'exit_code': 6, 'stdout': json.dumps(changed)}
    prior = {'tool': call, 'disclosed': True, 'exit_code': 0, 'stdout': json.dumps(first)}
    revised_trace = trace + [prior, stale]
    caps = tool_capabilities('topic-auto', revised_trace)
    assert caps['recovery']['reason'] == 'revision_changed'
    assert caps['recovery']['consecutive_empty_searches'] == 0
    assert '--strategy' in command(call, 'topic-auto', packet, task, 16384, revised_trace)
    # Pin the independent protocol and ensure blind task preparation works.
    subprocess.run([sys.executable, str(ROOT / 'scripts/prepare_agent_evaluation.py'), str(binary),
                    str(work / 'prepared'), '--protocol', str(ROOT / 'fixtures/evaluation/agent-tasks-topic.json')],
                   check=True, capture_output=True, timeout=120)
    prepared = json.loads((work / 'prepared/tasks.json').read_text(encoding='utf-8'))
    assert prepared['arms'] == ['topic-agent-select', 'topic-lexical', 'topic-auto']
    assert all('required_claims' not in task for task in prepared['tasks'])
print('Topic CLI, Schema, cursor, budgets, host permissions and blind preparation passed; no model calls.')
