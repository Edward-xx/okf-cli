"""Offline regression checks for the subscription adapter (never invokes Codex)."""
import json
import hashlib
import unittest
import tempfile
import zipfile
import jsonschema
from pathlib import Path

from agent_evaluation import validate_config
from codex_agent_adapter import parse_events, response_schema
from agent_runtime import (resolve_final, handles, finalization_budget, snapshot_binary,
                           verify_binary, BinaryChanged, retrieval_progress, skill_context, tool_capabilities)
from score_agent_evaluation import summarize, report
from verify_codex_evaluation import verify
from agent_citation_audit import citation_supported


class CodexAdapterChecks(unittest.TestCase):
    def test_strategy_schemas_hide_forbidden_tools_and_gate_recovery(self):
        def tools(arm, trace=()):
            schema = response_schema({'tool_capabilities': tool_capabilities(arm, trace)})
            return schema['properties']['action']['anyOf'][0]['properties']['tool']['anyOf']
        for arm, expected in [('browse-read', {'discover', 'read', 'browse'}),
                              ('metadata-read', {'discover', 'read', 'search'}),
                              ('metadata-explore', {'discover', 'read', 'search', 'browse'}),
                              ('indexed-context', {'discover', 'read', 'search'}),
                              ('candidate-context', {'discover', 'read', 'search'}),
                              ('indexed-recovery', {'discover', 'read', 'search'})]:
            schemas = tools(arm)
            self.assertEqual({s['properties']['operation']['enum'][0] for s in schemas}, expected)
            self.assertNotIn('search_mode', json.dumps(schemas))
            read = next(s for s in schemas if s['properties']['operation']['enum'] == ['read'])
            self.assertEqual('generation' in read['properties'], arm in ('indexed-context', 'candidate-context', 'indexed-recovery'))
        call = {'operation': 'search', 'query': 'needle', 'bundles': ['book'], 'filters': {'type': 'Note'}}
        event = {'tool': call, 'disclosed': True, 'exit_code': 7,
                 'stdout': json.dumps({'diagnostics': [{'code': 'SCAN_LIMIT'}]})}
        schemas = tools('indexed-recovery', [event])
        recovery = schemas[-1]['properties']
        self.assertEqual(recovery['query']['enum'], ['needle'])
        self.assertNotIn('enum', recovery['bundles'])
        self.assertEqual(recovery['bundles']['items']['enum'], ['book'])
        self.assertEqual(recovery['filters']['properties']['type']['enum'], ['Note'])
        schema = response_schema({'tool_capabilities': tool_capabilities('indexed-recovery', [event])})
        jsonschema.validate({'action': {'tool': call | {'search_mode': 'candidate'}}}, schema)
        for patch in ({'query': 'other'}, {'bundles': ['other']}, {'filters': {'type': 'Runbook'}}):
            with self.assertRaises(jsonschema.ValidationError):
                jsonschema.validate({'action': {'tool': call | {'search_mode': 'candidate'} | patch}}, schema)
        self.assertNotIn('search_mode', json.dumps(tools('indexed-context', [event])))
        for trace in ([event | {'disclosed': False}], [event, event | {'exit_code': 0}],
                      [event | {'stdout': '{"diagnostics":[{"code":"INDEX_MISSING"}]}'}]):
            self.assertNotIn('search_mode', json.dumps(tools('indexed-recovery', trace)))
        self.assertIn('search_mode', json.dumps(response_schema({})))  # legacy requests remain supported

    def test_stopping_advice_preserves_scope_and_strategy_semantics(self):
        def search(query, diagnostics=()):
            return {'tool': {'operation': 'search', 'query': query, 'bundles': ['book']},
                    'disclosed': True, 'exit_code': 7 if diagnostics else 0,
                    'stdout': json.dumps({'data': {'items': []}, 'diagnostics': [{'code': d} for d in diagnostics]})}
        trace = [search('refund'), search('return')]
        advice = retrieval_progress(trace, 'candidate-context')['advice']
        self.assertIn('Full-text', advice)
        self.assertIn('does not prove absence', advice)
        self.assertNotIn('Metadata matching', advice)
        self.assertIn('Metadata matching', retrieval_progress(trace, 'metadata-read')['advice'])
        self.assertNotIn('Search query "*"', retrieval_progress([search('*'), search('refund')], 'metadata-read')['advice'])
        limited = [search('needle', ['SCAN_LIMIT'])]
        self.assertIn('cannot switch', retrieval_progress(limited, 'indexed-context')['advice'])
        self.assertIn('candidate_searches', retrieval_progress(limited, 'indexed-recovery')['advice'])
        self.assertIsNone(retrieval_progress([search('needle', ['INDEX_MISSING'])], 'indexed-recovery')['advice'])

    def test_compact_skill_keeps_entry_and_does_not_mutate_snapshot(self):
        skill = {'SKILL.md': 'entry rules', 'references/cli-workflows.md': 'reference'}
        self.assertEqual(skill_context(skill, 'entry'), {'SKILL.md': 'entry rules'})
        self.assertEqual(skill_context(skill, 'full'), skill)
        self.assertEqual(len(skill), 2)
        with self.assertRaises(ValueError):
            skill_context(skill, 'unknown')
    def test_binary_snapshot_survives_source_rebuild_and_rejects_tampering(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / 'okf'
            source.write_bytes(b'original executable')
            snapshot, digest = snapshot_binary(source, root / 'binary')
            source.write_bytes(b'rebuilt executable')
            verify_binary(snapshot, digest)
            snapshot.write_bytes(b'tampered executable')
            with self.assertRaises(BinaryChanged):
                verify_binary(snapshot, digest)
            snapshot.unlink()
            with self.assertRaises(BinaryChanged):
                verify_binary(snapshot, digest)

    def test_retrieval_progress_counts_only_disclosed_new_candidates(self):
        def event(op, refs=(), disclosed=True, document=None):
            return {'tool': {'operation': op, 'reference': '@book/a'}, 'disclosed': disclosed,
                    'exit_code': 0, 'stdout': json.dumps({'data': {
                        'items': [{'ref': ref} for ref in refs], 'document': document}})}
        trace = [event('search'), event('search')]
        self.assertIsNotNone(retrieval_progress(trace)['advice'])
        self.assertIsNotNone(retrieval_progress([event('search')], 'metadata-explore')['advice'])
        trace.append(event('search', ['@book/a'], disclosed=False))
        self.assertEqual(retrieval_progress(trace)['known_candidate_count'], 0)
        trace.append(event('search', ['@book/a']))
        self.assertIsNone(retrieval_progress(trace)['advice'])
        trace.extend([event('search', ['@book/a']), event('search', ['@book/a'])])
        self.assertIsNotNone(retrieval_progress(trace)['advice'])
        trace.append(event('read', document={'text': 'new evidence'}))
        self.assertIsNone(retrieval_progress(trace)['advice'])
        self.assertEqual(retrieval_progress(trace)['read_reference_count'], 1)
        inventory = [event('search'), event('browse', ['@book/new'])]
        self.assertIsNone(retrieval_progress(inventory, 'metadata-explore')['advice'])

    def test_host_citations_preserve_utf8_and_independent_sources(self):
        evidence = {'ref': '@book/a', 'content_sha256': 'hash', 'generation': 'generation',
                    'byte_start': 7, 'byte_end': 18, 'text': '前word后!'}
        sources = [evidence, evidence | {'ref': '@other/a', 'generation': 'other-generation'}]
        final = {'answer': 'word [e0001] [e0002]', 'citations': [
            {'evidence_id': 'e0001', 'quote': 'word'}, {'evidence_id': 'e0002', 'quote': None}]}
        resolved = resolve_final(final, sources)
        self.assertEqual(resolved['answer'], 'word [1] [2]')
        self.assertEqual(resolved['citations'][0]['byte_start'], 10)
        self.assertEqual(resolved['citations'][0]['byte_end'], 14)
        self.assertEqual(resolved['citations'][1], sources[1])
        self.assertEqual(handles(sources, 1)[0]['evidence_id'], 'e0002')
        self.assertTrue(all(citation_supported(c, sources) for c in resolved['citations']))

    def test_host_citations_reject_fabrication_and_ambiguous_quotes(self):
        source = {'ref': '@book/a', 'content_sha256': 'hash', 'generation': None,
                  'byte_start': 0, 'byte_end': 7, 'text': 'one one'}
        for selection in ({'evidence_id': 'e0002'}, {'evidence_id': 'e0001', 'quote': 'invented'},
                          {'evidence_id': 'e0001', 'quote': 'one'}, {'evidence_id': 'e0001', 'byte_end': 6},
                          {'evidence_id': 'e0001', 'quote': ''}):
            with self.assertRaises(ValueError):
                resolve_final({'answer': 'x', 'citations': [selection]}, [source])
        for answer in ('x [e0002]', 'index ' + 'a' * 63):
            with self.assertRaises(ValueError):
                resolve_final({'answer': answer, 'citations': []}, [source])

    def test_final_only_schema_has_no_tool_action_or_raw_citation_fields(self):
        schema = response_schema({'citation_mode': 'evidence-id-v1', 'final_only': True})
        actions = schema['properties']['action']['anyOf']
        self.assertEqual(len(actions), 1)
        self.assertNotIn('tool', json.dumps(schema))
        self.assertNotIn('byte_start', json.dumps(schema))
        self.assertIn('evidence_id', json.dumps(schema))
        self.assertIn('byte_start', json.dumps(response_schema({})))

    def test_budget_preserves_final_reserve(self):
        config = {'request_output_token_limit': 1000}
        limits = {'cli_calls': 12, 'disclosed_bytes': 65536}
        result = {'disclosed_bytes': 100, 'last_request_usage': {
            'input_tokens': 18000, 'message_bytes': 10000, 'elapsed_seconds': 10}}
        budget = finalization_budget(config, limits, result, [], 60, 37000, 5)
        self.assertTrue(budget['final_only'])
        self.assertIn('token_reserve', budget['reasons'])
        self.assertFalse(finalization_budget(config, limits, result, [], 60, 100000, 5)['final_only'])
        self.assertIn('time_reserve', finalization_budget(config, limits, result, [], 20, 100000, 5)['reasons'])
        self.assertIn('cli_calls', finalization_budget(config, limits, result, [], 60, 100000, 12)['reasons'])

    def test_exact_contained_utf8_citation(self):
        source = {'ref': '@book/a', 'content_sha256': 'hash', 'generation': None,
                  'byte_start': 10, 'byte_end': 19, 'text': '前word后'}
        source['byte_end'] = 10 + len(source['text'].encode('utf-8'))
        citation = source | {'byte_start': 13, 'byte_end': 17, 'text': 'word'}
        self.assertTrue(citation_supported(citation, [source]))
        self.assertTrue(citation_supported(source, [source]))
        for patch in ({'byte_start': 12}, {'text': 'Word'}, {'generation': 'other'},
                      {'ref': '@other/a'}, {'byte_end': 20}, {'byte_start': True}):
            self.assertFalse(citation_supported(citation | patch, [source]))

    def test_archive_rejects_unlisted_payload(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / 'invalid.zip'
            with zipfile.ZipFile(path, 'w') as archive:
                archive.writestr('SHA256SUMS.json', '{}')
                archive.writestr('unlisted.txt', 'not checksummed')
            with self.assertRaises(ValueError):
                verify(path)

    def test_archive_accepts_markdown_filename_read_references(self):
        raw = '---\ntype: Note\n---\n认证证据\n'.encode('utf-8')
        digest = hashlib.sha256(raw).hexdigest()
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / 'read.zip'
            for generation in (None, 'snapshot-generation'):
                for reference in ('@book/auth', '@book/auth.md'):
                    with self.subTest(generation=generation, reference=reference):
                        evidence = {'ref': '@book/auth', 'content_sha256': digest,
                                    'generation': generation, 'byte_start': 0,
                                    'byte_end': len(raw), 'text': raw.decode('utf-8')}
                        document = {k: v for k, v in evidence.items() if k != 'ref'}
                        result = {'task': 'read', 'disclosed_evidence': [evidence], 'model_trace': [],
                                  'trace': [{'disclosed': True, 'tool': {'operation': 'read', 'reference': reference},
                                             'stdout': json.dumps({'data': {'document': document}})}]}
                        files = {'prepared/tasks.json': json.dumps({'tasks': [{'id': 'read', 'corpus': 'single'}]}).encode(),
                                 'corpora/single/book/auth.md': raw,
                                 'runs/read/result.json': json.dumps(result).encode()}
                        checksums = {name: hashlib.sha256(content).hexdigest() for name, content in files.items()}
                        with zipfile.ZipFile(path, 'w') as archive:
                            for name, content in files.items():
                                archive.writestr(name, content)
                            archive.writestr('SHA256SUMS.json', json.dumps(checksums))
                        self.assertEqual(verify(path)['evidence_ranges_verified'], 1)

    def test_parse_chinese_and_cached_usage(self):
        action = {'final': {'answer': '引用原文', 'citations': []}}
        events = [{'type': 'thread.started', 'thread_id': 'fresh'},
                  {'type': 'item.completed', 'item': {'type': 'agent_message',
                   'text': json.dumps({'action': action})}},
                  {'type': 'turn.completed', 'usage': {'input_tokens': 100, 'cached_input_tokens': 80, 'output_tokens': 20}}]
        result, usage, _ = parse_events('\n'.join(json.dumps(e) for e in events))
        self.assertEqual(result, action)
        self.assertEqual(usage['input_tokens'], 100)
        self.assertEqual(usage['cached_input_tokens'], 80)

    def test_multiline_answer_and_null_tool_fields(self):
        for action in ({'final': {'answer': 'first\nsecond', 'citations': []}},
                       {'tool': {'operation': 'search', 'query': 'x', 'bundles': ['book'], 'filters': None}}):
            events = [{'type': 'item.completed', 'item': {'type': 'agent_message', 'text': json.dumps({'action': action})}},
                      {'type': 'turn.completed', 'usage': {'input_tokens': 1, 'output_tokens': 2}}]
            decoded, _, _ = parse_events('\n'.join(json.dumps(e) for e in events))
            if 'final' in action:
                self.assertEqual(decoded['final']['answer'], 'first\nsecond')
            else:
                self.assertNotIn('filters', decoded['tool'])

    def test_native_tools_fail_closed(self):
        for kind in ('command_execution', 'mcp_tool_call', 'web_search', 'file_change'):
            with self.assertRaises(ValueError):
                parse_events(json.dumps({'type': 'item.started', 'item': {'type': kind}}))

    def test_missing_usage_is_not_zero_usage(self):
        with self.assertRaises(ValueError):
            parse_events(json.dumps({'type': 'thread.started'}))

    def test_unknown_cost_remains_unknown(self):
        summary = summarize([{'success': None, 'cost': None, 'tokens': 20, 'disclosed_bytes': 4}])
        self.assertIsNone(summary['cost'])
        self.assertIsNone(summary['success_rate'])

    def test_unknown_tokens_preserve_known_subtotal(self):
        known = {'success': False, 'cost': None, 'tokens': 120, 'disclosed_bytes': 4}
        summary = summarize([known, known | {'usage_complete': False}])
        self.assertFalse(summary['usage_complete'])
        self.assertEqual(summary['known_tokens'], 240)
        self.assertIsNone(summary['tokens'])
        report_row = known | {'usage_complete': False, 'tokens': None, 'known_tokens': 120}
        self.assertEqual(summarize([report_row])['known_tokens'], 120)
        self.assertEqual(summarize([known])['tokens'], 120)

    def test_missing_result_is_not_zero_cost_or_tokens(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / 'prepared').mkdir()
            for name, value in {
                'prepared/grading.json': {'tasks': []},
                'schedule.json': [{'id': 'run-0001', 'task': 'missing', 'arm': 'indexed-context', 'repeat': 1}],
                'manifest.json': {'protocol': 'test'}, 'config.json': {}, 'ledger.json': {},
                'grades.json': {'rows': []},
            }.items():
                (root / name).write_text(json.dumps(value), encoding='utf-8')
            report(root, root / 'grades.json', root / 'report.json')
            result = json.loads((root / 'report.json').read_text(encoding='utf-8'))
            summary = result['all_task_summary']['indexed-context']
            self.assertIsNone(summary['cost'])
            self.assertIsNone(summary['tokens'])
            self.assertEqual(summary['known_tokens'], 0)
            self.assertFalse(summary['usage_complete'])
            self.assertFalse(result['complete'])

    def test_subscription_limits_are_explicit(self):
        config = {'provider': 'codex', 'model': 'test', 'model_revision': 'unavailable',
                  'price_date': 'unavailable', 'currency': 'unavailable',
                  'billing_mode': 'subscription', 'token_limit_mode': 'observed',
                  'max_model_calls': 10, 'total_token_limit': 10000, 'run_token_limit': 1000,
                  'request_output_token_limit': 100, 'repeats': 1, 'evaluation_kind': 'smoke',
                  'sampling': {'reasoning_effort': 'low'}, 'adapter': ['test-adapter']}
        validate_config(config)
        for patch in ({'token_limit_mode': 'hard'}, {'total_cost_limit': 0},
                      {'evaluation_kind': 'formal'}, {'max_model_calls': 0}):
            with self.assertRaises(ValueError):
                validate_config(config | patch)


if __name__ == '__main__':
    unittest.main()
