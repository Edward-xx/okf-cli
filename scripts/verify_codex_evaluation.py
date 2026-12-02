"""Verify saved Codex evaluation archives offline, without extracting or calling models."""
import argparse
import hashlib
import json
from pathlib import Path
import zipfile
from agent_citation_audit import citation_supported
from agent_runtime import resolve_final


def verify(path):
    with zipfile.ZipFile(path) as archive:
        def read(name):
            return json.loads(archive.read(name))
        checksums = read('SHA256SUMS.json')
        names = archive.namelist()
        if len(names) != len(set(names)) or set(names) != set(checksums) | {'SHA256SUMS.json'}:
            raise ValueError('archive contains duplicate or unlisted entries')
        for name, expected in checksums.items():
            if hashlib.sha256(archive.read(name)).hexdigest() != expected:
                raise ValueError(f'checksum mismatch: {name}')
        tasks = {task['id']: task for task in read('prepared/tasks.json')['tasks']}
        ranges = citations = 0
        threads = []
        for name in archive.namelist():
            if not name.startswith('runs/') or not name.endswith('/result.json'):
                continue
            result = read(name)
            corpus = tasks[result['task']]['corpus']
            disclosed = []
            generations = {}

            def walk(node, ref=None, digest=None, generation=None):
                if isinstance(node, list):
                    for item in node:
                        walk(item, ref, digest, generation)
                elif isinstance(node, dict):
                    ref = node.get('ref', ref)
                    digest = node.get('content_sha256', digest)
                    generation = node.get('generation', generation)
                    if ref and generation is None:
                        generation = generations.get(ref[1:].split('/')[0])
                    if ref and digest and all(k in node for k in ('byte_start', 'byte_end', 'text')):
                        bundle, relative = ref[1:].split('/', 1)
                        raw = archive.read(f'corpora/{corpus}/{bundle}/{relative}.md')
                        if hashlib.sha256(raw).hexdigest() != digest or raw[node['byte_start']:node['byte_end']] != node['text'].encode('utf-8'):
                            raise ValueError(f'original evidence mismatch: {name} {ref}')
                        disclosed.append(dict(ref=ref, content_sha256=digest, generation=generation,
                                              **{k: node[k] for k in ('byte_start', 'byte_end', 'text')}))
                    for value in node.values():
                        if isinstance(value, (dict, list)):
                            walk(value, ref, digest, generation)

            for event in result['trace']:
                if event.get('disclosed'):
                    response = json.loads(event['stdout'])
                    generations = response.get('data', {}).get('generations', {})
                    reference = event['tool'].get('reference')
                    walk(response.get('data', {}), ref=reference.removesuffix('.md') if reference else None)
            if result['disclosed_evidence'] != disclosed:
                raise ValueError(f'disclosed evidence does not match trace: {name}')
            if result.get('citation_mode') == 'evidence-id-v1' and result.get('final') is not None:
                submitted = result['submitted_final']
                if resolve_final(submitted, disclosed) != result['final']:
                    raise ValueError(f'host citation resolution mismatch: {name}')
                raw_final = json.loads(result['model_trace'][-1]['stdout'])['action']['final']
                if raw_final != submitted:
                    raise ValueError(f'submitted evidence IDs do not match model output: {name}')
            ranges += len(disclosed)
            final_citations = (result.get('final') or {}).get('citations', [])
            checks = result.get('citation_checks', [])
            if len(final_citations) != len(checks):
                raise ValueError(f'citation check count mismatch: {name}')
            for citation, expected in zip(final_citations, checks):
                supported = citation_supported(citation, disclosed) if result.get('citation_policy') == 'contained-bytes-v1' else citation in disclosed
                if supported != expected:
                    raise ValueError(f'citation verdict mismatch: {name}')
                citations += int(expected)
            for trace in result['model_trace']:
                if trace['exit_code'] == 0:
                    model = json.loads(trace['stdout'])
                    for event in model['provenance']['codex_events']:
                        if event['type'] == 'thread.started':
                            threads.append(event['thread_id'])
                        if event['type'].startswith('item.') and event['item']['type'] not in ('agent_message', 'reasoning'):
                            raise ValueError(f'native tool or error event: {name}')
        audited_valid = None
        if 'citation-audit.json' in names:
            audit = read('citation-audit.json')
            schedule = read('schedule.json')
            rows = {row['id']: row for row in audit['rows']}
            if audit['policy'] != 'contained-bytes-v1' or len(rows) != len(audit['rows']) or set(rows) != {row['id'] for row in schedule}:
                raise ValueError('citation audit schedule or policy mismatch')
            audited_valid = 0
            for run_id, row in rows.items():
                result_name = f'runs/{run_id}/result.json'
                result = read(result_name)
                actual = [citation_supported(c, result['disclosed_evidence'])
                          for c in (result.get('final') or {}).get('citations', [])]
                if row['result_sha256'] != checksums[result_name] or row['checks'] != actual or row['original_checks'] != result.get('citation_checks', []):
                    raise ValueError('citation sidecar disagrees with archived evidence')
                audited_valid += sum(actual)
        if len(threads) != len(set(threads)):
            raise ValueError('Codex thread was reused')
        return {'archive': path.name, 'sha256': hashlib.sha256(path.read_bytes()).hexdigest(),
                'files_verified': len(checksums), 'evidence_ranges_verified': ranges,
                'valid_final_citations': citations, 'audited_valid_final_citations': audited_valid, 'completed_adapter_threads': len(threads),
                'threads_unique': True, 'native_tool_events': 0}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('archives', nargs='+', type=Path)
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    result = [verify(path) for path in args.archives]
    text = json.dumps(result, indent=2) + '\n'
    if args.output:
        args.output.write_text(text, encoding='utf-8')
    print(text)


if __name__ == '__main__':
    main()
