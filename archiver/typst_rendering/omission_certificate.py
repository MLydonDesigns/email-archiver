# SPDX-License-Identifier: AGPL-3.0-only
"""Bind each applied decision to the independently audited master PDF."""
from collections import Counter
from hashlib import sha256
from pathlib import Path
from .lineage import json_digest
from .pdf_audit import passed


def result_pass(entry):
    """Require a nonempty audit result with all mandatory checks passing."""
    return bool(entry and 'checks' in entry and passed(entry))


def check_pass(entry,key):
    """Interpret a single boolean or structured audit finding conservatively."""
    value=entry.get('checks',{}).get(key,False)
    return value.get('pass',False) if isinstance(value,dict) else value is True


def pdf_identity(path):
    """Hash the actual delivered PDF in bounded chunks."""
    if not path.is_file():return None
    h=sha256()
    with path.open('rb') as f:
        for data in iter(lambda:f.read(1024*1024),b''):h.update(data)
    return h.hexdigest()


def certify_master(plan, docs, master, lineage, cuts, master_path):
    """Bind each recorded cut to independently checked ranges of the sole PDF.

    Complete original EMLs, rather than secondary PDFs, are the preserved
    evidence. This certifies cut application, not historical eligibility.
    """
    rows = {r['sequence']: r for r in plan['records']}
    models = {item['document']['sequence']: item['document'] for item in docs}
    links = {r['sequence']: r for r in lineage['documents']}
    cut_by_seq = {r['sequence']: r for r in cuts['records']}
    decisions = {r['sequence']: r['decisions'] for r in lineage['decisions']}
    ranges = {r['sequence']: [r['start'], r['end']] for r in master['ranges']}
    if (len(rows) != len(plan['records']) or any(set(m) != set(rows) for m in
            (models, links, cut_by_seq, decisions, ranges, master['record_checks']))):
        raise ValueError('Incomplete master omission lineage')
    identity = pdf_identity(master_path)
    master_ok = bool(identity and result_pass(master) and check_pass(master, 'tag_marked')
                     and check_pass(master, 'tag_structure_tree'))
    records = []
    seen = set()
    for sequence, items in decisions.items():
        expected = [d['segment_id'] for d in items if d['applied']]
        model, link, cut = models[sequence], links[sequence], cut_by_seq[sequence]
        for d in items:
            if not d['applied']:
                continue
            sid = d['segment_id']
            target = d.get('matched_sequence')
            carrier = d.get('reference_record') or target
            involved = {sequence, target, carrier}
            source, reference = rows[sequence], rows.get(target)
            checks = {
                'unique_decision': sid not in seen,
                'source_target_identity': bool(reference and d['source_sequence'] == sequence
                    and d['source_sha256'] == source['sha256']
                    and d.get('matched_source_sha256') == reference['sha256']),
                'reference_carrier_identity': bool(carrier in rows and (carrier == target
                    or d.get('reference_sha256') == rows[carrier]['sha256'])),
                'source_cut_reconstruction': bool(cut['pass'] and cut['applied'] == len(expected)
                    and cut['views_checked'] > 0),
                'decision_model_lineage': bool([x['segment_id'] for x in model['omissions']] == expected
                    and link['applied_omission_ids'] == expected
                    and link['projected_body_fingerprint'] == json_digest(model['bodies'])
                    and link['decision_fingerprint'] == json_digest(items)),
                'native_master': master_ok and all(seq in ranges and
                    result_pass({'checks': master['record_checks'][seq]}) and
                    check_pass({'checks': master['record_checks'][seq]}, 'exact_rendered_body')
                    for seq in involved),
            }
            seen.add(sid)
            records.append({'segment_id': sid, 'sequence': sequence, 'matched_sequence': target,
                'reference_record': carrier, 'decision_sha256': json_digest(d),
                'source_sha256': source['sha256'], 'matched_sha256': d.get('matched_source_sha256'),
                'retained_body_fingerprints': link['retained_body_fingerprints'],
                'projected_body_fingerprint': link['projected_body_fingerprint'],
                'master_pdf_sha256': identity, 'page_ranges': {str(seq): ranges.get(seq) for seq in involved},
                'manual_override': d.get('manual_override'), 'checks': checks,
                'application_verified': all(checks.values())})
    verified = sum(r['application_verified'] for r in records)
    total = plan['applied_omissions']
    return {'records': records, 'summary': {'applied_decisions': len(records),
        'recorded_count_matches': total == len(records), 'application_verified': verified,
        'application_review_required': len(records)-verified,
        'manual_decisions': sum(r['manual_override'] == 'omit' for r in records),
        'failed_check_counts': dict(Counter(k for r in records for k,v in r['checks'].items() if not v)),
        'pass': bool(master_ok and total == len(records) == verified),
        'note': 'Master-only cut application verification; historical eligibility and formal accessibility remain separate.'}}
