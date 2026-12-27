# SPDX-License-Identifier: AGPL-3.0-only
"""Read-only independent reconstruction of recorded cuts from preserved payloads.

This verifies application of the selected cuts, not whether the policy was
legitimate. The historical evidence, separate source projection audit, and
actual rendered-body audit remain independent gates.
"""
from bs4 import BeautifulSoup, Comment, NavigableString, Tag
from hashlib import sha256
from pathlib import Path
from .projection import payload_body
from .source_audit import SKIP

def sha(text):
    """Fingerprint exact UTF-8 text, including its original whitespace."""
    return sha256(text.encode('utf-8')).hexdigest()

def leaf_view(raw):
    """Enumerate independently parsed documentary HTML leaves in source order."""
    soup=BeautifulSoup(raw,'html.parser');result=[]
    for n in (soup.body or soup).descendants:
        if isinstance(n,Comment) or n.find_parent(list(SKIP)):continue
        if isinstance(n,NavigableString) or getattr(n,'name',None) in {'br','hr','img','svg','video','audio','iframe','object','input'}:result.append(n)
    return result

def substantive(leaves):
    """Retain meaningful text, resource attributes and inherited link destinations for comparison."""
    result=[]
    for n in leaves:
        if isinstance(n,NavigableString):
            if not str(n).strip():continue
            value=('text',str(n))
        elif n.name in ('br','hr'):
            # Empty scaffolding breaks can be discarded by DOM projection;
            # text, image and active-resource identity are tested separately.
            continue
        else:value=(n.name,tuple(sorted((k,str(v)) for k,v in n.attrs.items())))
        anchor=n.find_parent('a',href=True)
        result.append((value,anchor['href'] if anchor else None))
    return result

def verify_record_cuts(archive,row):
    """Reconstruct each applied cut independently from original payloads and compare the retained views."""
    applied=[d for d in row.get('quotation_decisions',[]) if d['applied']]
    if not applied:return {'pass':True,'applied':0,'views_checked':0,'failed_checks':[]}
    errors=[];checked=0
    for d in applied:
        if d.get('manual_override')=='omit':
            if not d.get('manual_authorization'):errors.append('manual_authorization_unrecorded')
        elif d.get('outcome')!='EQUIVALENT' or not d.get('verified') or any(v['result'] in ('MODIFIED','UNCERTAIN') for v in d.get('layers',{}).values()):errors.append('unsupported_automatic_cut')
    rec=row['records'][0];folder=archive / row['_mime_dir']
    for kind in ('plain','html'):
        retained_path=row.get('_retained_'+kind+'_path')
        locs=[(d,d.get('locations',{}).get(kind)) for d in applied]
        if not retained_path:
            if any(l for _,l in locs):errors.append(kind+'_retained_missing')
            continue
        if not all(l for _,l in locs):errors.append(kind+'_cut_location_missing');continue
        paths={l['mime_part'] for _,l in locs}
        if len(paths)!=1:errors.append(kind+'_mime_identity');continue
        part=next((p for p in rec['mime_parts'] if p['mime_path']==next(iter(paths)) and p.get('saved_as')),None)
        if part is None:errors.append(kind+'_original_payload_missing');continue
        raw,warning=payload_body(folder,part)
        if kind=='plain' and part['content_type']=='text/html':
            from archiver.html import html_visible
            raw=html_visible(raw)
        if warning or any(sha(raw)!=l['decoded_sha256_utf8'] for _,l in locs):errors.append(kind+'_decoded_identity');continue
        original=raw if kind=='plain' else leaf_view(raw)
        ordered=sorted(locs,key=lambda pair:pair[1]['start']);cursor=0;keep=[];valid=True
        for d,l in ordered:
            a,b=l['start'],l['end_exclusive']
            if not cursor<=a<=l['body_start']<=b<=len(original) or a==b:
                errors.append(kind+'_invalid_or_overlapping_range');valid=False;break
            if kind=='plain' and sha(raw[a:b])!=d.get('removed_content_sha256_utf8'):
                errors.append('removed_plain_digest');valid=False;break
            if kind=='html' and sha(d.get('removed_html_reserialized',''))!=d.get('removed_html_sha256_utf8'):
                errors.append('removed_html_digest');valid=False;break
            if kind=='html' and substantive(original[a:b])!=substantive(leaf_view(d.get('removed_html_reserialized',''))):
                errors.append('removed_html_source_range_mismatch');valid=False;break
            keep.append(original[cursor:a]);cursor=b
        if not valid:continue
        keep.append(original[cursor:]);saved=(archive/retained_path).read_bytes().decode('utf8')
        if kind=='plain':same=''.join(keep)==saved
        else:same=substantive([n for chunk in keep for n in chunk])==substantive(leaf_view(saved))
        if not same:errors.append(kind+'_retained_does_not_match_uncut_source')
        checked+=1
    return {'pass':not errors,'applied':len(applied),'views_checked':checked,'failed_checks':sorted(set(errors))}
