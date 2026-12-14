"""Produce review-only maintenance proposals from explicitly supplied CLI traces.

Reads calls/response reports or disclosed Agent result.trace events. Never reads
grading rows, opens a knowledge bundle, runs a CLI, or calls a model/network.
"""
import argparse
from collections import Counter, defaultdict
import hashlib
import json
from pathlib import Path

MAX_FILE_BYTES = 16 * 1024 * 1024
MAX_TOTAL_BYTES = 64 * 1024 * 1024
MAX_EVENTS = 10000
MAX_PROPOSALS = 100
MAX_EVIDENCE = 8
INCOMPLETE = {'SCAN_LIMIT', 'CANDIDATE_LIMIT', 'RESULT_LIMIT', 'BUDGET_TOO_SMALL',
              'CANCELLED', 'TIMEOUT', 'DEADLINE_EXCEEDED', 'INDEX_LIMIT', 'REFERENCE_LIMIT',
              'SECTION_LIMIT', 'EXCERPT_LIMIT', 'EVIDENCE_INCOMPLETE', 'RELATION_LIMIT'}
INDEX_REVIEW = {'INDEX_MISSING', 'INDEX_CHANGED', 'REVISION_CHANGED', 'INDEX_CORRUPT',
                'INDEX_LEXICAL_CORRUPT', 'INDEX_CANDIDATES_CORRUPT', 'INDEX_CANDIDATES_MISSING'}
BROKEN = {'NON_CONCEPT_TARGET', 'INVALID_SUPERSESSION_TARGET', 'BROKEN_LINK',
          'LINK_TARGET_MISSING', 'LINK_PATH_ESCAPE', 'INVALID_LINK_PATH'}
ACTIONS = {
    'coverage_review': 'Review scan, scope and output limits; do not infer a knowledge gap from incomplete coverage.',
    'index_review': 'Check the reported index failure or revision change; review an explicit sync before changing knowledge.',
    'query_vocabulary_review': 'Review the failed and successful wording against the cited document; consider a glossary or description change only if equivalent.',
    'retrieval_strategy_review': 'Review the retrieval strategy before proposing a content change.',
    'repeated_empty_review': 'Inspect vocabulary, filters, directory summaries and source freshness; repeated zero matches are not proof that knowledge is absent.',
    'excerpt_review': 'Review repeatedly read ranges for missing conditions or directory summaries; a follow-up read alone does not prove an excerpt defect.',
    'stale_knowledge_review': 'Review declared expiry or deprecated content with its sources; preserve existing trust and lifecycle state until reviewed.',
    'broken_reference_review': 'Review the referenced path and source revision; do not invent or automatically replace a target.',
}


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode()).hexdigest()


def short(value):
    return value[:512] if isinstance(value, str) else value


def normalize_ref(value):
    return value.removesuffix('.md') if isinstance(value, str) else None


def events(document):
    if not isinstance(document, dict):
        raise ValueError('input must be a calls report or one Agent result object')
    if isinstance(document.get('trace'), list):
        for i, event in enumerate(document['trace']):
            if not isinstance(event, dict):
                raise ValueError('invalid trace event')
            if event.get('disclosed') is not True:
                continue
            response = json.loads(event['stdout'])
            yield f'/trace/{i}', 'agent-session', event, response
    elif isinstance(document.get('calls'), list):
        for i, event in enumerate(document['calls']):
            if not isinstance(event, dict) or not isinstance(event.get('response'), dict):
                raise ValueError('calls require response objects')
            if event.get('disclosed') is False:
                continue
            episode = event.get('episode')
            if episode is not None and (not isinstance(episode, str) or not episode):
                raise ValueError('episode must be a nonempty string')
            yield f'/calls/{i}', episode, event, event['response']
    else:
        raise ValueError('no supported calls or trace; grading files are not inputs')


def arguments(event):
    args = event.get('args', event.get('arguments', []))
    if not isinstance(args, list) or not all(isinstance(a, str) for a in args):
        raise ValueError('arguments must be a string array')
    return args


def scope_of(response, args):
    filters = []
    for flag in ('--dir', '--type', '--tag', '--status', '--trust', '--expiry', '--as-of', '--max-scan', '--candidate-budget'):
        values = [args[i + 1] for i, arg in enumerate(args[:-1]) if arg == flag]
        values += [arg[len(flag) + 1:] for arg in args if arg.startswith(flag + '=')]
        filters.append((flag, sorted(values)))
    bundles = sorted((b.get('alias'), b.get('bundle_id'), b.get('index_generation'),
                      b.get('upstream_revision'), b.get('coverage', {}).get('scope'))
                     for b in response.get('bundles', []))
    return digest([bundles, filters, response.get('data', {}).get('directory'),
                   response.get('budget', {}).get('scan_limit')])


def complete_search(response):
    data, page = response.get('data', {}), response.get('page', {})
    bundles = response.get('bundles', [])
    return (response.get('status') == 'ok' and isinstance(data.get('items'), list)
            and isinstance(page.get('total'), int) and not isinstance(page.get('total'), bool)
            and page['total'] >= 0 and page.get('has_more') is False and bool(bundles)
            and all(b.get('coverage', {}).get('metadata') == 'complete'
                    and (data.get('mode') != 'full_text' or b.get('coverage', {}).get('body') == 'complete')
                    for b in bundles)
            and not data.get('coverage_gaps', {}).get('unavailable_bundles'))


def identity(item, ref=None):
    # Search cards already contain canonical concept IDs. A trailing .md can
    # be part of that ID (for example the file note.md.md).
    reference = item.get('ref')
    if ref:
        reference = normalize_ref(ref)
        if isinstance(ref, str) and '/' in ref:
            concept_id = item.get('concept_id')
            path = item.get('path')
            if isinstance(concept_id, str):
                reference = ref.split('/', 1)[0] + '/' + concept_id
            elif isinstance(path, str):
                reference = ref.split('/', 1)[0] + '/' + path.removesuffix('.md')
    content_hash = item.get('content_sha256')
    if not reference or not isinstance(content_hash, str) or len(content_hash) != 64:
        return None
    return (reference, content_hash, item.get('generation'))


def spans(item):
    pieces = [item.get('snippet', {})] + item.get('evidence', {}).get('fragments', [])
    return [(p['byte_start'], p['byte_end']) for p in pieces
            if isinstance(p.get('byte_start'), int) and isinstance(p.get('byte_end'), int)]


def covered(start, end, ranges):
    at = start
    for left, right in sorted(ranges):
        if left > at:
            break
        if right > at:
            at = right
        if at >= end:
            return True
    return False


def analyze(inputs):
    """inputs: [(display name, exact input bytes)], only explicit files are used."""
    proposals, sources, seen_inputs, seen_events = {}, [], set(), set()
    counts = Counter()
    last, disclosed = {}, {}
    empties, followups = defaultdict(list), defaultdict(dict)
    total_bytes = 0

    def add(kind, key, evidence, subject, limitations=()):
        proposal_id = digest([kind, key])[:20]
        proposal = proposals.setdefault(proposal_id, {
            'id': proposal_id, 'kind': kind, 'status': 'review_required',
            'subject': subject, 'suggestion': ACTIONS[kind], 'evidence': [],
            'evidence_count': 0, 'evidence_omitted': 0,
            'limitations': sorted(set(limitations)), 'auto_apply': False,
        })
        existing = {digest(e) for e in proposal['evidence']}
        for item in evidence:
            evidence_hash = digest(item)
            if evidence_hash in existing:
                continue
            proposal['evidence_count'] += 1
            if len(proposal['evidence']) < MAX_EVIDENCE:
                proposal['evidence'].append(item)
                existing.add(evidence_hash)
            else:
                proposal['evidence_omitted'] += 1

    for name, raw in inputs:
        total_bytes += len(raw)
        if len(raw) > MAX_FILE_BYTES or total_bytes > MAX_TOTAL_BYTES:
            raise ValueError('trace byte limit exceeded')
        source_hash = hashlib.sha256(raw).hexdigest()
        if source_hash in seen_inputs:
            raise ValueError('duplicate input bytes cannot count as independent observations')
        seen_inputs.add(source_hash)
        sources.append({'name': name, 'sha256': source_hash, 'bytes': len(raw)})
        for pointer, episode, event, response in events(json.loads(raw)):
            counts['events_analyzed'] += 1
            if counts['events_analyzed'] > MAX_EVENTS:
                raise ValueError('trace event limit exceeded')
            if not isinstance(response, dict) or response.get('schema_version') != '2.0':
                raise ValueError('expected CLI response schema_version 2.0')
            if not isinstance(response.get('data'), dict) or not isinstance(response.get('bundles'), list) or not isinstance(response.get('page'), dict) or not isinstance(response.get('diagnostics'), list):
                raise ValueError('invalid CLI response envelope')
            response_hash = digest(response)
            if response_hash in seen_events:
                counts['duplicate_events_ignored'] += 1
                continue
            seen_events.add(response_hash)
            args = arguments(event)
            data = response.get('data', {})
            scope = scope_of(response, args)
            session = (source_hash, episode) if episode is not None else None
            codes = {d.get('code') for d in response.get('diagnostics', [])}
            if isinstance(data.get('error'), dict):
                codes.add(data['error'].get('code'))
            evidence = {'input_sha256': source_hash, 'pointer': pointer,
                        'response_sha256': response_hash, 'command': response.get('command'),
                        'query': short(data.get('query')), 'query_truncated': len(data.get('query') or '') > 512,
                        'diagnostic_codes': sorted(c for c in codes if isinstance(c, str)),
                        'scope_sha256': scope,
                        'snapshots': [{key: b.get(key) for key in ('alias', 'bundle_id', 'index_generation', 'upstream_revision')} for b in response['bundles'][:16]],
                        'snapshots_omitted': max(0, len(response['bundles']) - 16)}
            if codes & INCOMPLETE:
                add('coverage_review', scope, [evidence], {'scope_sha256': scope})
            if codes & INDEX_REVIEW:
                add('index_review', [scope, sorted(codes & INDEX_REVIEW)], [evidence], {'scope_sha256': scope}, ['Index failure or revision change does not prove source knowledge is stale.'])
            for d in response.get('diagnostics', []):
                if d.get('code') in BROKEN:
                    add('broken_reference_review', [scope, d.get('path'), d.get('field'), d['code']], [evidence],
                        {'path': short(d.get('path')), 'field': short(d.get('field')), 'diagnostic': d['code']})
            items = data.get('items', []) + data.get('related_items', [])
            evidence['matched_documents'] = [{key: i.get(key) for key in ('ref', 'content_sha256', 'generation')} for i in items[:8] if i.get('ref')]
            for item in items:
                ident = identity(item)
                if not ident:
                    continue
                subject = dict(zip(('ref', 'content_sha256', 'generation'), ident))
                if item.get('expiry') == 'expired' or item.get('status') == 'deprecated':
                    add('stale_knowledge_review', ident, [evidence], {**subject, 'expiry': item.get('expiry'), 'status': item.get('status')},
                        ['Declared knowledge lifecycle is separate from index freshness.', 'No review tier is raised automatically.'])
                ranges = spans(item) if session else []
                if ranges:
                    previous_ranges = disclosed.get((session, ident), ([], None))[0]
                    disclosed[(session, ident)] = (previous_ranges + ranges, evidence)
            if response.get('command') in ('search', 'context') and isinstance(data.get('query'), str) and isinstance(data.get('items'), list):
                query = data['query']
                mode = (data.get('mode'), data.get('retrieval_strategy', 'strict'))
                complete = complete_search(response) and not codes & (INCOMPLETE | INDEX_REVIEW)
                empty = complete and response['page']['total'] == 0 and not data['items']
                counts['complete_empty_searches' if empty else 'other_searches'] += 1
                if empty:
                    empties[(scope, mode, query)].append(evidence)
                previous = last.get((session, scope)) if session else None
                if previous and previous['empty'] and complete and data['items']:
                    refs = [i['ref'] for i in data['items'][:8] if isinstance(i.get('ref'), str)]
                    if previous['query'] != query and previous['mode'] == mode:
                        add('query_vocabulary_review', [scope, mode, previous['query'], query], [previous['evidence'], evidence],
                            {'failed_query': short(previous['query']), 'successful_query': short(query), 'candidate_refs': refs},
                            ['Temporal association is not proof of synonymy or answer correctness.', 'Review terms against original evidence before editing.'])
                    elif previous['query'] == query and previous['mode'] != mode:
                        add('retrieval_strategy_review', [scope, query, previous['mode'], mode], [previous['evidence'], evidence], {'query': short(query), 'candidate_refs': refs})
                if session:
                    last[(session, scope)] = {'query': query, 'mode': mode, 'empty': empty, 'evidence': evidence}
            if session and response.get('command') == 'read' and isinstance(data.get('document'), dict):
                document = data['document']
                reference = event.get('tool', {}).get('reference')
                if not reference and 'read' in args:
                    at = args.index('read') + 1
                    reference = args[at] if at < len(args) else None
                ident = identity(document, reference)
                prior = disclosed.get((session, ident))
                start, end = document.get('byte_start'), document.get('byte_end')
                if prior and isinstance(start, int) and isinstance(end, int) and 0 <= start < end and not any(a == '--cursor' or a.startswith('--cursor=') for a in args) and not covered(start, end, prior[0]):
                    followups[ident][session] = [prior[1], {**evidence, 'byte_start': start, 'byte_end': end}]
    for (scope, mode, query), evidence in empties.items():
        if len(evidence) >= 2:
            add('repeated_empty_review', [scope, mode, query], evidence,
                {'query': short(query), 'scope_sha256': scope, 'mode': list(mode)},
                ['Zero matches never establish absent knowledge.', 'Freshness of live source files was not established by this analyzer.', 'Scope and filters can exclude relevant knowledge.'])
    for ident, sessions in followups.items():
        if len(sessions) >= 2:
            add('excerpt_review', ident, [e for pair in sessions.values() for e in pair],
                {**dict(zip(('ref', 'content_sha256', 'generation'), ident)), 'independent_episodes': len(sessions)},
                ['Read ranges are observations, not known necessary-answer facts.'])
    ordered = sorted(proposals.values(), key=lambda p: (p['kind'], p['id']))
    return {'schema_version': 'maintenance-proposals-v1', 'inputs': sources,
            'summary': dict(counts), 'proposals': ordered[:MAX_PROPOSALS],
            'proposal_count': len(ordered), 'proposals_omitted': max(0, len(ordered) - MAX_PROPOSALS),
            'policy': {'review_only': True, 'bundle_writes': False, 'trust_changes': False,
                       'grading_used': False, 'network_used': False, 'model_calls': 0,
                       'query_order_requires_episode': True}}


def markdown(report):
    lines = ['# Maintenance proposals', '', 'Review only. No bundle edits, sync, or trust changes were performed.', '',
             f"Proposals: {report['proposal_count']}; omitted by report cap: {report['proposals_omitted']}.", '']
    for p in report['proposals']:
        lines += [f"## {p['kind']} ({p['id']})", '', p['suggestion'], '',
                  f"Evidence records: {p['evidence_count']}; omitted: {p['evidence_omitted']}.", '']
        # Untrusted queries/content stay in JSON, never become Markdown commands.
        lines += [f"- `{e['input_sha256']}` at `{e['pointer']}`" for e in p['evidence']]
        lines += ['', *p['limitations'], '']
    return '\n'.join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('inputs', type=Path, nargs='+')
    parser.add_argument('--output', type=Path, required=True, help='New local directory; never overwritten')
    args = parser.parse_args()
    if args.output.exists():
        parser.error('output directory must not already exist')
    inputs, size = [], 0
    for path in args.inputs:
        if not path.is_file() or path.stat().st_size > MAX_FILE_BYTES:
            parser.error('input must be a JSON file of at most 16 MiB')
        with path.open('rb') as stream:
            raw = stream.read(MAX_FILE_BYTES + 1)
        size += len(raw)
        if size > MAX_TOTAL_BYTES:
            parser.error('combined input exceeds 64 MiB')
        inputs.append((path.name, raw))
    report = analyze(inputs)
    args.output.mkdir(parents=True, exist_ok=False)
    (args.output / 'proposals.json').write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    (args.output / 'proposals.md').write_text(markdown(report), encoding='utf-8')
    print(f"Created {len(report['proposals'])} review-only proposals; no knowledge files modified")


if __name__ == '__main__':
    main()
