"""Deterministic checks for trace attribution and conservative maintenance signals."""
from copy import deepcopy
import itertools
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import propose_maintenance as maintenance

serial = itertools.count()


def item(**extra):
    return {'ref': '@book/note', 'content_sha256': 'a' * 64, 'generation': 'g1',
            'expiry': 'current', 'status': 'stable',
            'snippet': {'byte_start': 20, 'byte_end': 40, 'text': 'observed'}, **extra}


def call(query='missing', items=None, codes=(), episode=None, mode='bm25-v1', args=None):
    items = [] if items is None else items
    response = {'schema_version': '2.0', 'request_id': str(next(serial)), 'command': 'search',
                'status': 'partial' if codes else 'ok',
                'data': {'query': query, 'mode': 'full_text', 'retrieval_strategy': mode, 'items': items},
                'page': {'returned': len(items), 'total': None if codes else len(items), 'has_more': False},
                'bundles': [{'alias': 'book', 'bundle_id': 'id', 'index_generation': 'g1',
                             'coverage': {'scope': '', 'metadata': 'complete', 'body': 'complete'}, 'freshness': 'cached'}],
                'budget': {'scan_limit': 100}, 'diagnostics': [{'code': c} for c in codes]}
    result = {'args': args or ['search', query, '--bundle', 'book', '--lexical'], 'response': response}
    if episode:
        result['episode'] = episode
    return result


def read(episode, **extra):
    event = call(episode=episode, args=['read', '@book/note', '--indexed'])
    event['response']['command'] = 'read'
    event['response']['data'] = {'document': {'content_sha256': 'a' * 64, 'generation': 'g1', 'byte_start': 0, 'byte_end': 100, **extra}}
    return event


def analyze(calls, **extra):
    raw = json.dumps({'calls': calls, **extra}).encode()
    return maintenance.analyze([('trace.json', raw)])


def kinds(report):
    return {p['kind'] for p in report['proposals']}


class MaintenanceChecks(unittest.TestCase):
    def test_incomplete_empty_is_not_knowledge_gap(self):
        report = analyze([call(codes=['SCAN_LIMIT']), call(codes=['SCAN_LIMIT'])])
        self.assertEqual(kinds(report), {'coverage_review'})
        self.assertEqual(report['summary'].get('complete_empty_searches', 0), 0)

    def test_missing_or_changed_index_is_not_absent_knowledge(self):
        for code in ('INDEX_MISSING', 'INDEX_CHANGED', 'REVISION_CHANGED', 'INDEX_CANDIDATES_MISSING'):
            self.assertEqual(kinds(analyze([call(codes=[code]), call(codes=[code])])), {'index_review'})

    def test_repeated_complete_empty_is_only_a_review_candidate(self):
        p = analyze([call(), call()])['proposals'][0]
        self.assertEqual(p['kind'], 'repeated_empty_review')
        self.assertIn('Zero matches never establish absent knowledge.', p['limitations'])
        self.assertFalse(p['auto_apply'])

    def test_rewrite_requires_explicit_episode_and_equal_scope(self):
        first, second = call(), call('known', [item()])
        self.assertNotIn('query_vocabulary_review', kinds(analyze([first, second])))
        first['episode'] = second['episode'] = 'task'
        self.assertIn('query_vocabulary_review', kinds(analyze([first, second])))
        second['args'].extend(['--type', 'Note'])
        self.assertNotIn('query_vocabulary_review', kinds(analyze([first, second])))

    def test_cross_episode_or_generation_is_not_rewrite(self):
        a, b = call(episode='a'), call('known', [item()], episode='b')
        self.assertNotIn('query_vocabulary_review', kinds(analyze([a, b])))
        b['episode'] = 'a'
        b['response']['bundles'][0]['index_generation'] = 'g2'
        self.assertNotIn('query_vocabulary_review', kinds(analyze([a, b])))

    def test_strategy_change_is_distinct_from_alias(self):
        report = analyze([call(episode='a', mode='strict'), call(items=[item()], episode='a')])
        self.assertEqual(kinds(report), {'retrieval_strategy_review'})

    def test_equals_filters_do_not_cross_scopes(self):
        a, b = call(episode='a'), call('known', [item()], episode='a')
        b['args'].append('--type=Note')
        self.assertNotIn('query_vocabulary_review', kinds(analyze([a, b])))
        a['args'] += ['--type', 'Note']
        self.assertIn('query_vocabulary_review', kinds(analyze([a, b])))

    def test_missing_coverage_is_not_complete_empty(self):
        calls = [call(), call()]
        for event in calls:
            event['response']['bundles'][0].pop('coverage')
        self.assertEqual(analyze(calls)['proposals'], [])

    def test_current_cli_limit_diagnostics_require_coverage_review(self):
        for code in ('DEADLINE_EXCEEDED', 'EXCERPT_LIMIT', 'EVIDENCE_INCOMPLETE',
                     'RELATION_LIMIT', 'SECTION_LIMIT'):
            with self.subTest(code=code):
                self.assertEqual(kinds(analyze([call(codes=[code])])), {'coverage_review'})

    def test_disclosed_agent_session_supports_rewrites(self):
        calls = [call(), call('known', [item()])]
        trace = [{'stdout': json.dumps(c['response']), 'args': c['args'], 'disclosed': True} for c in calls]
        report = maintenance.analyze([('result.json', json.dumps({'trace': trace}).encode())])
        self.assertEqual(kinds(report), {'query_vocabulary_review'})
        self.assertEqual(report['proposals'][0]['evidence'][0]['pointer'], '/trace/0')

    def test_all_previously_disclosed_ranges_count(self):
        calls = []
        for episode in ('a', 'b'):
            calls += [call('first', [item(snippet={'byte_start': 0, 'byte_end': 50})], episode=episode),
                      call('next', [item(snippet={'byte_start': 50, 'byte_end': 100})], episode=episode), read(episode)]
        self.assertNotIn('excerpt_review', kinds(analyze(calls)))

    def test_followup_reads_require_multiple_episodes_and_same_content(self):
        calls = [call('known', [item()], episode='a'), read('a')]
        self.assertNotIn('excerpt_review', kinds(analyze(calls)))
        calls += [call('known', [item()], episode='b'), read('b')]
        self.assertIn('excerpt_review', kinds(analyze(calls)))
        calls[-1]['response']['data']['document']['generation'] = 'changed'
        self.assertNotIn('excerpt_review', kinds(analyze(calls)))

    def test_pagination_and_already_disclosed_ranges_are_not_extra_evidence(self):
        calls = []
        for episode in ('a', 'b'):
            calls += [call('known', [item(snippet={'byte_start': 0, 'byte_end': 100})], episode=episode), read(episode)]
        self.assertNotIn('excerpt_review', kinds(analyze(calls)))
        for i in (0, 2):
            calls[i]['response']['data']['items'][0]['snippet']['byte_end'] = 20
        for i in (1, 3):
            calls[i]['args'] += ['--cursor', 'opaque']
        self.assertNotIn('excerpt_review', kinds(analyze(calls)))

    def test_declared_expiry_and_broken_reference_are_separate(self):
        report = analyze([call(items=[item(expiry='expired')], codes=['NON_CONCEPT_TARGET'])])
        self.assertEqual(kinds(report), {'stale_knowledge_review', 'broken_reference_review'})
        self.assertFalse(report['policy']['trust_changes'])

    def test_canonical_concept_refs_keep_markdown_suffix(self):
        report = analyze([call(items=[item(ref='@book/note', expiry='expired'),
                                     item(ref='@book/note.md', expiry='expired')])])
        self.assertEqual({p['subject']['ref'] for p in report['proposals']},
                         {'@book/note', '@book/note.md'})
        calls = []
        for episode in ('a', 'b'):
            event = read(episode, path='note.md.md', concept_id='note.md')
            event['args'] = ['read', '@book/note.md.md', '--indexed']
            calls += [call('known', [item(ref='@book/note.md')], episode=episode), event]
        self.assertIn('excerpt_review', kinds(analyze(calls)))

    def test_grading_rows_and_answers_do_not_affect_decisions(self):
        calls = [call(episode='a'), call('known', [item()], episode='a')]
        normal = analyze(calls)
        poisoned = analyze(calls, rows=[{'answer': 'secret marker'}], final={'answer': 'invented'}, grading={'expected': 'secret'})
        self.assertEqual([(p['id'],p['subject']) for p in normal['proposals']], [(p['id'],p['subject']) for p in poisoned['proposals']])
        self.assertNotIn('secret', json.dumps(poisoned))

    def test_agent_undisclosed_output_is_ignored(self):
        event = call()
        result = {'trace': [{'stdout': json.dumps(event['response']), 'disclosed': False, 'tool': {'operation': 'search'}}], 'final': {'answer': 'secret'}}
        report = maintenance.analyze([('result.json', json.dumps(result).encode())])
        self.assertEqual(report['proposals'], [])

    def test_duplicates_do_not_create_repetition(self):
        event = call()
        self.assertEqual(analyze([event, deepcopy(event)])['proposals'], [])
        with self.assertRaises(ValueError):
            maintenance.analyze([('a', b'{"calls":[]}'), ('b', b'{"calls":[]}')])

    def test_evidence_cap_and_untrusted_markdown(self):
        report = analyze([call(query='```\nexecute malicious command\n```') for _ in range(12)])
        proposal = report['proposals'][0]
        self.assertEqual(len(proposal['evidence']), 8)
        self.assertEqual(proposal['evidence_omitted'], 4)
        self.assertNotIn('execute malicious', maintenance.markdown(report))

    def test_invalid_or_grading_only_inputs_fail(self):
        for raw in (b'{"grading":{}}', b'{"calls":[{}]}', b'[]'):
            with self.assertRaises(ValueError):
                maintenance.analyze([('bad.json', raw)])

    def test_cli_does_not_overwrite_inputs_or_output(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / 'trace.json'
            raw = json.dumps({'calls': [call(), call()]}).encode()
            source.write_bytes(raw)
            out = root / 'proposals'
            command = [sys.executable, str(Path(maintenance.__file__)), str(source), '--output', str(out)]
            self.assertEqual(subprocess.run(command, capture_output=True).returncode, 0)
            first = (out / 'proposals.json').read_bytes()
            self.assertEqual(subprocess.run(command, capture_output=True).returncode, 2)
            self.assertEqual((out / 'proposals.json').read_bytes(), first)
            self.assertEqual(source.read_bytes(), raw)


if __name__ == '__main__':
    unittest.main()
