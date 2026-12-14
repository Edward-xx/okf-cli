"""Regression checks for paired topic quality gates; no model calls."""
import copy
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import compare_topic_evaluation as comparison


class ComparisonChecks(unittest.TestCase):
    def setUp(self):
        self.key = ('task', 'topic-auto', 1)
        self.row = {'id': 'run-0001', 'status': 'answered', 'success': True,
            'required_facts': {'correct': 1, 'total': 1},
            'citation_integrity': {'valid': 1, 'total': 1},
            'citation_support': {'supported': 1, 'total': 1},
            'unsupported_claims': {'unsupported': 0, 'total': 1},
            'cli_calls': 2, 'disclosed_bytes': 100, 'elapsed_seconds': 1, 'tokens': 20,
            'grade': {'dimensions': {'abstention_appropriate': 'pass', 'conflicts_preserved': 'pass', 'trust_correct': 'pass'}}}
        self.report = {'complete': True, 'human_review_complete': False}

    def run_pair(self, candidate, baseline=None, configs=None):
        def read(path):
            if path.name == 'binary-snapshot.json':
                return {'sha256': 'same'}
            if path.name == 'config.json' and configs:
                return configs[path.parent.name]
            if path.name == 'manifest.json':
                return {'harness': {'agent_evaluation.py': 'same'}}
            return {}
        with patch.object(comparison, 'load', side_effect=[(self.report, {self.key: baseline or self.row}),
                (self.report, {self.key: candidate})]), patch.object(comparison, 'read', side_effect=read):
            return comparison.compare(Path('baseline'), Path('candidate'))

    def test_budget_change_is_not_a_guidance_comparison(self):
        configs = {'baseline': {'budget_policy': 'functionality-first-v1'},
                   'candidate': {'budget_policy': 'evidence-first-v1'}}
        with self.assertRaisesRegex(ValueError, 'budget_policy'):
            self.run_pair(self.row, configs=configs)

    def test_offsetting_improvement_does_not_hide_paired_regression(self):
        failed = copy.deepcopy(self.row)
        failed.update(success=False, required_facts={'correct': 0, 'total': 1})
        failed['grade']['dimensions']['task_complete'] = 'fail'
        other = ('other', 'topic-auto', 1)
        baseline = {self.key: self.row, other: failed}
        candidate = {self.key: failed, other: self.row}
        def read(path):
            if path.name == 'binary-snapshot.json':
                return {'sha256': 'same'}
            if path.name == 'manifest.json':
                return {'harness': {'agent_evaluation.py': 'same'}}
            return {}
        with patch.object(comparison, 'load', side_effect=[(self.report, baseline), (self.report, candidate)]), \
                patch.object(comparison, 'read', side_effect=read):
            result = comparison.compare(Path('baseline'), Path('candidate'))
        self.assertEqual(result['baseline_metrics']['successes'], result['candidate_metrics']['successes'])
        self.assertFalse(result['assistant_quality_gate_met'])
        self.assertIn('paired_task_regression', result['gate_issues'])
        self.assertEqual(len(result['paired_regressions']), 1)
        self.assertEqual(len(result['paired_improvements']), 1)

    def test_harness_changes_are_not_a_guidance_comparison(self):
        def read(path):
            return {'harness': {'host.py': path.parent.name}} if path.name == 'manifest.json' else {}
        with patch.object(comparison, 'load', return_value=(self.report, {self.key: self.row})), \
                patch.object(comparison, 'read', side_effect=read):
            with self.assertRaisesRegex(ValueError, 'identical harness'):
                comparison.compare(Path('baseline'), Path('candidate'))

    def test_passing_assistant_grade_is_not_human_review(self):
        result = self.run_pair(self.row)
        self.assertTrue(result['assistant_quality_gate_met'])
        self.assertFalse(result['human_review_complete'])

    def test_changed_adapter_at_same_path_is_not_a_guidance_comparison(self):
        def read(path):
            if path.name == 'manifest.json':
                return {'harness': {'host.py': 'same'}, 'adapter_files': {'adapter.py': path.parent.name}}
            return {}
        with patch.object(comparison, 'load', return_value=(self.report, {self.key: self.row})), \
                patch.object(comparison, 'read', side_effect=read):
            with self.assertRaisesRegex(ValueError, 'adapter snapshots'):
                comparison.compare(Path('baseline'), Path('candidate'))

    def test_budget_failure_keeps_denominator_and_blocks_quality_claim(self):
        candidate = self.row | {'status': 'run_budget_exhausted', 'success': False, 'failure_kind': 'budget'}
        result = self.run_pair(candidate)
        self.assertEqual(result['candidate_metrics']['runs'], 1)
        self.assertEqual(result['candidate_metrics']['failures'], {'budget': 1})
        self.assertFalse(result['assistant_quality_gate_met'])

    def test_unsupported_claim_or_conflict_failure_blocks_gate(self):
        candidate = copy.deepcopy(self.row)
        candidate['unsupported_claims']['unsupported'] = 1
        self.assertIn('unsupported_claims', self.run_pair(candidate)['gate_issues'])
        candidate = copy.deepcopy(self.row)
        candidate['grade']['dimensions']['conflicts_preserved'] = 'fail'
        self.assertIn('conflicts_preserved_failure', self.run_pair(candidate)['gate_issues'])

    def test_unmatched_cells_rejected(self):
        with patch.object(comparison, 'load', side_effect=[(self.report, {self.key: self.row}), (self.report, {})]):
            with self.assertRaisesRegex(ValueError, 'exactly the same'):
                comparison.compare(Path('baseline'), Path('candidate'))

    def test_different_budgets_rejected(self):
        with patch.object(comparison, 'load', return_value=(self.report, {self.key: self.row})), \
                patch.object(comparison, 'read', side_effect=[{'total_token_limit': 100}, {'total_token_limit': 200}]):
            with self.assertRaisesRegex(ValueError, 'total_token_limit'):
                comparison.compare(Path('baseline'), Path('candidate'))

    def test_changed_grading_is_rejected(self):
        with tempfile.TemporaryDirectory() as temporary:
            plan = Path(temporary)
            original = b'{"rows": []}'
            (plan / 'report.json').write_text(json.dumps({'grading_sha256': hashlib.sha256(original).hexdigest(), 'runs': []}), encoding='utf-8')
            (plan / 'grades.json').write_bytes(original)
            self.assertEqual(comparison.load(plan)[1], {})
            (plan / 'grades.json').write_bytes(original + b' ')
            with self.assertRaisesRegex(ValueError, 'grading changed'):
                comparison.load(plan)


if __name__ == '__main__':
    unittest.main()
