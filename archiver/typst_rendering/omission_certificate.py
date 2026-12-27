# SPDX-License-Identifier: AGPL-3.0-only
"""Bind each applied decision to audited candidate artifacts, without claiming
independent historical eligibility or overwriting the legacy PDF audit."""
from collections import Counter
from hashlib import sha256
from pathlib import Path
from .lineage import json_digest
from .pdf_audit import passed


def result_pass(entry):
    return bool(entry and 'checks' in entry and passed(entry))


def check_pass(entry,key):
    value=entry.get('checks',{}).get(key,False)
    return value.get('pass',False) if isinstance(value,dict) else value is True


def pdf_identity(path):
    if not path.is_file():return None
    h=sha256()
    with path.open('rb') as f:
        for data in iter(lambda:f.read(1024*1024),b''):h.update(data)
    return h.hexdigest()


def certify(plan, docs, report, work, lineage, cuts, *, pdf_paths=None, master_path=None):
    """Fail closed on missing artifacts, identities, or any documentary check.

    Full body checks establish application of the selected cut set, not the
    independent semantic eligibility of each cut. Legacy outcomes are kept.
    """
    rows={r['sequence']:r for r in plan['records']}
    if len(rows)!=len(plan['records']):raise ValueError('Duplicate sequence identity')
    models={item['name']:item['document'] for item in docs}
    reports=report['documents'];master=report.get('master',{})
    cut_by_seq={r['sequence']:r for r in cuts['records']}
    by_seq={r['sequence']:r['decisions'] for r in lineage['decisions']}
    if set(by_seq)!=set(rows):raise ValueError('Incomplete omission decision inventory')
    # Read each artifact once, even when many decisions refer to one message.
    ids={name:pdf_identity(pdf_paths[name] if pdf_paths is not None else work/(name+'.pdf')) for name in reports}
    master_id=pdf_identity(master_path if master_path is not None else work/'master.pdf')
    lineage_by_name={r['document']:r for r in lineage['documents']}
    records=[];seen=set()
    def document_ok(name):
        return bool(ids.get(name) and result_pass(reports.get(name)) and check_pass(reports[name],'exact_rendered_body') and check_pass(reports[name],'tag_marked') and check_pass(reports[name],'tag_structure_tree'))
    for sequence,decisions in by_seq.items():
        for d in decisions:
            if not d['applied']:continue
            sid=d['segment_id'];target=d.get('matched_sequence');reference=d.get('reference_record') or target
            name='reading-'+sequence;target_name='reading-'+str(target)
            carrier_name='reading-'+str(reference)
            source=rows[sequence];ref=rows.get(target);carrier=rows.get(reference)
            model=models.get(name,{})
            ln=lineage_by_name.get(name,{})
            identity_ok=bool(ref and d['source_sequence']==sequence and d['source_sha256']==source['sha256'] and d.get('matched_source_sha256')==ref['sha256'])
            carrier_ok=bool(carrier and (reference==target or d.get('reference_sha256')==carrier['sha256']))
            expected_ids=[x['segment_id'] for x in decisions if x['applied']]
            # Verify that hiding the visible notice has not removed the underlying decision.
            model_ok=bool(model and [x['segment_id'] for x in model['omissions']]==expected_ids and ln.get('applied_omission_ids')==expected_ids and ln.get('projected_body_fingerprint')==json_digest(model['bodies']))
            source_complete=[n for n in models if n.startswith('complete-'+sequence+'-')]
            reference_complete=[n for n in models if n.startswith('complete-'+str(reference)+'-')]
            target_complete=[n for n in models if n.startswith('complete-'+str(target)+'-')]
            unique_complete=set(source_complete+reference_complete+target_complete)
            local_cut=cut_by_seq.get(sequence,{})
            master_records=master.get('record_checks',{})
            master_structural={k:v for k,v in master.get('checks',{}).items() if k!='record_documentary_checks'}
            master_ok=bool(master_id and master_structural and passed({'checks':master_structural}) and check_pass(master,'tag_marked') and check_pass(master,'tag_structure_tree') and all(master_records.get(seq) and passed({'checks':master_records[seq]}) and check_pass({'checks':master_records[seq]},'exact_rendered_body') for seq in {sequence,target,reference}))
            checks={'unique_decision':sid not in seen,'source_target_identity':identity_ok,'reference_carrier_identity':carrier_ok,
                    'source_cut_reconstruction':bool(local_cut.get('pass') and local_cut.get('applied')==len(expected_ids) and local_cut.get('views_checked',0)>0),
                    'decision_model_lineage':model_ok,'source_reading_pdf':document_ok(name),'matched_reading_pdf':document_ok(target_name),'reference_carrier_pdf':document_ok(carrier_name),
                    'complete_records':bool(source_complete and reference_complete and target_complete and all(document_ok(n) for n in unique_complete)),
                    'native_master':master_ok}
            seen.add(sid)
            records.append({'segment_id':sid,'sequence':sequence,'matched_sequence':target,'reference_record':reference,
                'source_sha256':source['sha256'],'matched_sha256':d.get('matched_source_sha256'),
                'decision_sha256':json_digest(d),'locations':d.get('locations'),
                'removed_plain_sha256':d.get('removed_content_sha256_utf8'),'removed_html_sha256':d.get('removed_html_sha256_utf8'),
                'retained_body_fingerprints':ln.get('retained_body_fingerprints'),'projected_body_fingerprint':ln.get('projected_body_fingerprint'),
                'reading_pdf_sha256':ids.get(name),'matched_pdf_sha256':ids.get(target_name),'reference_pdf_sha256':ids.get(carrier_name),
                'complete_pdf_sha256':{n:ids.get(n) for n in sorted(unique_complete)},'master_pdf_sha256':master_id,
                'manual_override':d.get('manual_override'),'core_outcome':d.get('outcome'),
                'legacy_pdf_validated':d.get('rendered_omission_validated') is True,
                'checks':checks,'application_verified':all(checks.values())})
    total=plan['applied_omissions']
    verified=sum(r['application_verified'] for r in records)
    summary={'applied_decisions':len(records),'recorded_count_matches':total==len(records),
        'application_verified':verified,'application_review_required':len(records)-verified,
        'legacy_pdf_validated':sum(r['legacy_pdf_validated'] for r in records),
        'legacy_pdf_not_validated':sum(not r['legacy_pdf_validated'] for r in records),
        'legacy_unvalidated_with_candidate_application_verified':sum(r['application_verified'] and not r['legacy_pdf_validated'] for r in records),
        'manual_decisions':sum(r['manual_override']=='omit' for r in records),
        'failed_check_counts':dict(Counter(k for r in records for k,v in r['checks'].items() if not v)),
        'pass':total==len(records)==verified,
        'note':'Candidate cut application only. Recorded core eligibility and legacy PDF outcomes are not superseded; formal eligibility/accessibility review remains separate.'}
    return {'summary':summary,'records':records}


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
                'legacy_pdf_validated': d.get('rendered_omission_validated') is True,
                'manual_override': d.get('manual_override'), 'checks': checks,
                'application_verified': all(checks.values())})
    verified = sum(r['application_verified'] for r in records)
    total = plan['applied_omissions']
    return {'records': records, 'summary': {'applied_decisions': len(records),
        'recorded_count_matches': total == len(records), 'application_verified': verified,
        'application_review_required': len(records)-verified,
        'legacy_pdf_validated': sum(r['legacy_pdf_validated'] for r in records),
        'legacy_pdf_not_validated': sum(not r['legacy_pdf_validated'] for r in records),
        'manual_decisions': sum(r['manual_override'] == 'omit' for r in records),
        'failed_check_counts': dict(Counter(k for r in records for k,v in r['checks'].items() if not v)),
        'pass': bool(master_ok and total == len(records) == verified),
        'note': 'Master-only cut application verification; historical eligibility and formal accessibility remain separate.'}}
