"""Recheck citations as exact UTF-8 subranges of disclosed evidence; preserve raw verdicts."""
import argparse
import hashlib
import json
from pathlib import Path


def citation_supported(citation, disclosed):
    keys = {'ref', 'content_sha256', 'generation', 'byte_start', 'byte_end', 'text'}
    if not isinstance(citation, dict) or set(citation) != keys:
        return False
    start, end = citation['byte_start'], citation['byte_end']
    if type(start) is not int or type(end) is not int or not 0 <= start < end or not isinstance(citation['text'], str):
        return False
    try:
        quoted = citation['text'].encode('utf-8')
    except UnicodeError:
        return False
    for evidence in disclosed:
        if any(citation[k] != evidence.get(k) for k in ('ref', 'content_sha256', 'generation')):
            continue
        if evidence['byte_start'] <= start < end <= evidence['byte_end']:
            raw = evidence['text'].encode('utf-8')
            offset = evidence['byte_start']
            if raw[start - offset:end - offset] == quoted:
                return True
    return False


def audit(directory, output):
    def read(path):
        return json.loads(path.read_text(encoding='utf-8'))
    rows = []
    for row in read(directory / 'schedule.json'):
        path = directory / 'runs' / row['id'] / 'result.json'
        result = read(path)
        citations = (result.get('final') or {}).get('citations', [])
        rows.append({'id': row['id'], 'result_sha256': hashlib.sha256(path.read_bytes()).hexdigest(),
                     'original_checks': result.get('citation_checks', []),
                     'checks': [citation_supported(c, result['disclosed_evidence']) for c in citations]})
    payload = {'policy': 'contained-bytes-v1',
               'reason': 'Whole-file disclosure also discloses exact contained byte ranges. Original answers and host verdicts are not rewritten.',
               'verifier_sha256': hashlib.sha256(Path(__file__).read_bytes()).hexdigest(), 'rows': rows}
    with output.open('x', encoding='utf-8') as stream:
        json.dump(payload, stream, ensure_ascii=False, indent=2)
        stream.write('\n')
    corrected = sum(old != new for row in rows for old, new in zip(row['original_checks'], row['checks']))
    print(f'Audited {len(rows)} runs; {corrected} citation verdicts differ; raw results preserved')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('plan', type=Path)
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    audit(args.plan, args.output)
