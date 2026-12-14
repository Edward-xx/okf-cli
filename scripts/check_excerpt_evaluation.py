"""Check the evidence scorer rejects fabricated ranges and undisclosed gaps."""
import copy
import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from agent_evaluation import evidence as extract_evidence
from agent_citation_audit import citation_supported
from evaluate_excerpts import ROOT, audit_range, covered_facts, validate_dataset


class ExcerptEvaluationTests(unittest.TestCase):
    def test_agent_collector_preserves_separate_supplemental_ranges(self):
        raw = b'primary\nhidden gap\nsource\n'
        digest = hashlib.sha256(raw).hexdigest()
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / 'sources/book/note.md'
            target.parent.mkdir(parents=True)
            target.write_bytes(raw)
            primary = {'byte_start': 0, 'byte_end': 7, 'text': 'primary'}
            extra = {'byte_start': 19, 'byte_end': 25, 'text': 'source',
                     'content_sha256': digest, 'generation': 'snapshot'}
            response = {'data': {'items': [{'ref': '@book/note', 'content_sha256': digest,
                        'generation': 'snapshot', 'snippet': primary, 'evidence': {'fragments': [extra]}}]}}
            # Derive fixture offsets from the original, independently of the collector.
            extra['byte_start'] = raw.index(b'source')
            extra['byte_end'] = extra['byte_start'] + len(b'source')
            grading = {'source_hashes': {'test': {'@book/note': digest}}}
            disclosed = extract_evidence(response, 'test', grading, {'cwd': directory})
            self.assertEqual(len(disclosed), 2)
            self.assertTrue(all(citation_supported(piece, disclosed) for piece in disclosed))
            forged = dict(disclosed[0], byte_end=extra['byte_end'], text=raw[:extra['byte_end']].decode())
            self.assertFalse(citation_supported(forged, disclosed))
            extra['content_sha256'] = '0' * 64
            with self.assertRaises(ValueError):
                extract_evidence(response, 'test', grading, {'cwd': directory})

    def test_utf8_range_hash_and_generation(self):
        raw = '前İ认证后'.encode('utf-8')
        piece = {'byte_start': 3, 'byte_end': 11, 'text': 'İ认证'}
        digest = hashlib.sha256(raw).hexdigest()
        audit_range(piece, raw, digest, 'snapshot-a', 'snapshot-a')
        for altered, content_hash, generation in (
            ({**piece, 'byte_start': 2}, digest, 'snapshot-a'),
            ({**piece, 'text': '伪造'}, digest, 'snapshot-a'),
            (piece, 'wrong-hash', 'snapshot-a'),
            (piece, digest, 'snapshot-b'),
        ):
            with self.subTest(altered=altered, generation=generation):
                with self.assertRaises(ValueError):
                    audit_range(altered, raw, content_hash, generation, 'snapshot-a')

    def test_adjacent_pages_can_cover_one_fact(self):
        facts = [{'id': 'fact', 'path': 'a.md', 'byte_start': 3, 'byte_end': 11}]
        self.assertEqual(covered_facts(facts, [('a.md', 0, 7), ('a.md', 7, 15)]), ['fact'])
        self.assertEqual(covered_facts(facts, [('a.md', 0, 8), ('a.md', 6, 15)]), ['fact'])

    def test_gaps_and_other_documents_do_not_cover_fact(self):
        facts = [{'id': 'fact', 'path': 'a.md', 'byte_start': 3, 'byte_end': 11}]
        self.assertEqual(covered_facts(facts, [('a.md', 0, 7), ('a.md', 8, 15)]), [])
        self.assertEqual(covered_facts(facts, [('a.md', 0, 7), ('b.md', 7, 15)]), [])

    def test_fixture_has_valid_explicit_byte_annotations(self):
        data = json.loads((ROOT / 'fixtures/evaluation/excerpts.json').read_text(encoding='utf-8'))
        validate_dataset(data)
        for mutation in ('offset', 'duplicate', 'unknown_baseline', 'unsafe_path'):
            broken = copy.deepcopy(data)
            if mutation == 'offset':
                broken['tasks'][0]['facts'][0]['byte_start'] += 1
            elif mutation == 'duplicate':
                broken['tasks'].append(copy.deepcopy(broken['tasks'][0]))
            elif mutation == 'unknown_baseline':
                broken['tasks'][0]['baseline_covered']['search'].append('unknown')
            else:
                broken['documents']['../escape.md'] = 'invalid'
            with self.subTest(mutation=mutation):
                with self.assertRaises(ValueError):
                    validate_dataset(broken)


if __name__ == '__main__':
    unittest.main()
