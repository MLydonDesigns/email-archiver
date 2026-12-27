# SPDX-License-Identifier: AGPL-3.0-only
"""Heuristic output inspection. Failures require review, not a claim of lost data."""
from __future__ import annotations
from collections import Counter
from dataclasses import dataclass
import re
import unicodedata
import hashlib
from pathlib import Path
from PIL import Image
import pymupdf
from .image_audit import image_geometry
from .bidi_audit import groups as baseline_groups, has_rtl, reconstruct_split_rtl


def compact(value):
    # Layout spaces and known ligatures only; punctuation, case and digits remain.
    value = unicodedata.normalize('NFC', value).replace('\u200b', '')  # discretionary wrap marker
    for a,b in {'ﬁ':'fi','ﬂ':'fl','ﬀ':'ff','ﬃ':'ffi','ﬄ':'ffl'}.items():
        value = value.replace(a,b)
    return re.sub(r'\s+', '', value)


def walk(nodes):
    for n in nodes:
        yield n
        if 'children' in n:
            yield from walk(n['children'])
        for item in n.get('items',[]):
            yield from walk(item['children'])
        for cell in n.get('cells',[]):
            yield from walk(cell['children'])


def expected_text(nodes):
    for n in nodes:
        kind = n['kind']
        if kind in {'text','plain','pre'}:
            yield n['value']
        elif kind=='image':
            # New source-aware images keep alt in the semantic tree, not in
            # visual body text. Legacy controls retain their visible labels.
            if n.get('presentation',{}).get('visible_caption',True): yield n['alt']
        elif kind=='review':
            yield '[Review: '+n['value']+']'
        elif kind=='list':
            for item in n['items']:
                yield item['label']
                yield from expected_text(item['children'])
        elif kind=='table':
            for cell in n['cells']:
                yield from expected_text(cell['children'])
        elif 'children' in n:
            yield from expected_text(n['children'])


def ordered_match(haystack, chunks):
    position=0
    for i,chunk in enumerate(chunks):
        value=compact(chunk)
        if not value:
            continue
        found=haystack.find(value,position)
        if found<0:
            # Do not print email text in the console/report.
            return {'pass':False,'first_unmatched_chunk':i,'chunk_length':len(value)}
        position=found+len(value)
    return {'pass':True}


def rtl_trace_text(page, line):
    """Recover simple horizontal RTL runs from actual PDF bidi levels.

    Use only spans belonging to this line, in PDF paint order. Reverse an odd
    run (including inter-word whitespace), never globally reorder words. Complex
    embedding/vertical cases are not inferred. Return None when inconclusive.
    """
    if tuple(line.get('dir', (1, 0))) != (1.0, 0.0):
        return None
    box = pymupdf.Rect(line['bbox'])
    spans = []
    for span in page.get_texttrace():
        rect = pymupdf.Rect(span['bbox'])
        if not span['chars'] or rect.is_empty:
            continue
        # The trace's glyph origins/bounds need not exactly match extraction.
        if (rect & box).get_area() < rect.get_area() * .8:
            continue
        value = ''.join(chr(c[0]) for c in span['chars'])
        level = span.get('bidi_lvl', 0)
        if level not in (0, 1):
            return None
        spans.append((level, value))
    if not any(level for level, _ in spans):
        return None
    raw = ''.join(value for _, value in spans)
    original = ''.join(span['text'] for span in line['spans'])
    # The trace must account for all characters (including punctuation).
    if Counter(compact(raw)) != Counter(compact(original)):
        return None
    result, run = [], []
    for i, (level, value) in enumerate(spans):
        between = value.isspace() and run and i+1 < len(spans) and spans[i+1][0] == 1
        if level == 1 or between:
            run.append(value)
        else:
            if run:
                result.append(''.join(run)[::-1]); run.clear()
            result.append(value)
    if run:
        result.append(''.join(run)[::-1])
    return ''.join(result)


@dataclass
class CellGroup:
    page: int
    bounds: pymupdf.Rect
    cells: list


def table_groups(pdf):
    """Locate contiguous rectangles from the trusted template's cell fills.

    Deliberately conservative: nested tables, split rows and complex fragments can be
    inconclusive. Do not treat an arbitrary matching bag of words as evidence.
    """
    groups = []
    for page in pdf:
        cells = []
        for drawing in page.get_drawings():
            fill = drawing.get('fill')
            rect = drawing['rect']
            if (fill and len(fill) == 3 and (all(abs(c-1) < .01 for c in fill)
                    or all(abs(c-242/255) < .01 for c in fill))
                    and len(drawing['items']) == 1 and drawing['items'][0][0] == 're'
                    and rect.width >= 8 and rect.height >= 10):
                cells.append(rect)
        # Adjacent filled cells share a positive length of edge, not just corners.
        def adjacent(a, b):
            return ((min(a.y1,b.y1)-max(a.y0,b.y0) > 1 and
                     min(abs(a.x1-b.x0),abs(b.x1-a.x0)) < .3) or
                    (min(a.x1,b.x1)-max(a.x0,b.x0) > 1 and
                     min(abs(a.y1-b.y0),abs(b.y1-a.y0)) < .3))
        if len(cells)>2000:
            continue  # table remains unverified, not accepted
        while cells:
            connected = [cells.pop(0)]
            for rect in connected:
                neighbors = [c for c in cells if adjacent(c, rect)]
                for c in neighbors:
                    cells.remove(c); connected.append(c)
            bounds = pymupdf.Rect(connected[0])
            for rect in connected[1:]: bounds |= rect
            groups.append(CellGroup(page.number,bounds,connected))
    return sorted(groups,key=lambda g:(g.page,g.bounds.y0,g.bounds.x0))


def cell_grid(group):
    def axis(coords):
        edges=[]
        for value in sorted(coords):
            if not edges or value-edges[-1] > .3: edges.append(value)
        return edges
    xs=axis(v for r in group.cells for v in (r.x0,r.x1))
    ys=axis(v for r in group.cells for v in (r.y0,r.y1))
    def idx(edges,value): return min(range(len(edges)),key=lambda i:abs(edges[i]-value))
    cells={}
    for r in group.cells:
        x,y=idx(xs,r.x0),idx(ys,r.y0)
        key=(x,y,idx(xs,r.x1)-x,idx(ys,r.y1)-y)
        if key in cells: return None
        cells[key]=r
    return xs,ys,cells


def contained(inner, outer):
    return (outer.x0 + .3 <= inner.x0 and outer.y0 + .3 <= inner.y0
            and inner.x1 <= outer.x1 - .3 and inner.y1 <= outer.y1 - .3)


def simple_header(table):
    first=[c for c in table['cells'] if c['y']==0]
    return bool(first and all(c.get('header',False) and c['h']==1 for c in first) and sum(c['w'] for c in first)==table['columns'])


def cell_content(page, rect, cell, nested_groups, depth):
    """Verify nested tables inside this exact cell, not anywhere in the PDF."""
    if depth>12:return False
    nested=[];expected=list(expected_for_audit(cell['children'],nested))
    roots=[g for g in nested_groups if contained(g.bounds,rect) and not any(
        h is not g and contained(h.bounds,rect) and contained(g.bounds,h.bounds) for h in nested_groups)]
    if len(roots)!=len(nested):return False
    regions=[]
    for i,(g,table) in enumerate(zip(roots,nested),1):
        result=match_table_fragment(page,g,table,0,nested_groups=nested_groups,depth=depth+1)
        if result is None or result[0]!=max(c['y']+c['h'] for c in table['cells']):return False
        regions.append((i,g))
    if not nested:return compact(page.get_text(clip=rect))==compact(''.join(expected))
    # Match direct text and verified nested table markers in PDF content order.
    emitted=set();parts=[]
    for block in page.get_text('dict',clip=rect)['blocks']:
        for line in block.get('lines',[]):
            b=pymupdf.Rect(line['bbox'])
            idx=next((i for i,g in regions if b.get_area()>0 and (b & g.bounds).get_area()>=b.get_area()*.8),None)
            if idx is not None:
                if idx not in emitted:parts.append(f'⟦TABLE:{idx}⟧');emitted.add(idx)
            else:parts.append(''.join(x['text'] for x in line['spans']))
    return len(emitted)==len(nested) and compact(''.join(parts))==compact(''.join(expected))


def match_table_fragment(page, group, table, row_offset, *, nested_groups=(), depth=0, repeated=False):
    """Verify complete row fragments and their recursive cell associations.

    Repeated headers must match the original row. Split rows and spanning
    cells crossing pages remain inconclusive, never guessed.
    """
    grid=cell_grid(group)
    if grid is None:return None
    xs,ys,actual=grid
    if len(xs)-1!=table['columns']:return None
    shift=1 if repeated else 0
    count=len(ys)-1-shift
    if count<=0:return None
    end=row_offset+count
    expected={}
    if repeated:
        if row_offset==0 or not simple_header(table):return None
        expected.update({(c['x'],0,c['w'],c['h']):c for c in table['cells'] if c['y']==0})
    for c in table['cells']:
        if c['y']>=end or c['y']+c['h']<=row_offset:continue
        if c['y']<row_offset or c['y']+c['h']>end:return None
        expected[(c['x'],c['y']-row_offset+shift,c['w'],c['h'])]=c
    if actual.keys()!=expected.keys():return None
    for key,cell in expected.items():
        if not cell_content(page,actual[key],cell,nested_groups,depth):return None
    return count,xs


def match_table(page, group, table, nested_groups=()):
    result=match_table_fragment(page,group,table,0,nested_groups=nested_groups)
    return result is not None and result[0]==max(c['y']+c['h'] for c in table['cells'])


def match_table_groups(pdf, groups, start, table, all_groups=None, *, require_repeat=False):
    """Match consecutive page fragments with identical column boundaries."""
    total=max(c['y']+c['h'] for c in table['cells'])
    row=0;last_page=None;first_edges=None;matched=[]
    all_groups=groups if all_groups is None else all_groups
    for g in groups[start:]:
        if last_page is not None and g.page!=last_page+1:return None
        nested=[h for h in all_groups if h.page==g.page and h is not g and contained(h.bounds,g.bounds)]
        # Existing non-repeated PDFs are still valid diagnostic controls.
        result=None if require_repeat and row and simple_header(table) else match_table_fragment(pdf[g.page],g,table,row,nested_groups=nested)
        if result is None and row and simple_header(table):
            result=match_table_fragment(pdf[g.page],g,table,row,nested_groups=nested,repeated=True)
        if result is None:return None
        count,edges=result
        if first_edges is None:first_edges=edges
        elif len(first_edges)!=len(edges) or any(abs(a-b)>.5 for a,b in zip(first_edges,edges)):return None
        matched.append(g);row+=count;last_page=g.page
        if row==total:return matched
        if row>total:return None
    return None

def expected_for_audit(nodes, tables):
    for n in nodes:
        if n['kind']=='table':
            tables.append(n)
            yield f'⟦TABLE:{len(tables)}⟧'
        elif n['kind']=='list':
            for item in n['items']:
                yield item['label']; yield from expected_for_audit(item['children'],tables)
        elif 'children' in n:
            yield from expected_for_audit(n['children'],tables)
        else:
            yield from expected_text([n])


def document_text(pdf, regions=(), rtl=False, diagnostics=None):
    """Keep content order; replace verified tables, group physical RTL lines.

    Diagnostics count ambiguous fragmented baselines; callers must not accept
    an ambiguous geometry reconstruction as proof of documentary fidelity.
    """
    output=[]; emitted=set()
    for p in pdf:
        pending=[]
        traces=None
        def flush():
            nonlocal traces
            for group in baseline_groups(pending):
                raw=''.join(s['text'] for line in group for s in line['spans'])
                if rtl and has_rtl(raw):
                    if len(group)>1:
                        if traces is None:traces=p.get_texttrace()
                        rebuilt=reconstruct_split_rtl(group,traces,compact)
                        key='split_baselines_reconstructed' if rebuilt is not None else 'split_baselines_ambiguous'
                        if diagnostics is not None:diagnostics[key]=diagnostics.get(key,0)+1
                        if rebuilt is not None:raw=rebuilt
                    else:
                        raw=rtl_trace_text(p,group[0]) or raw
                output.append(raw)
            pending.clear()
        for b in p.get_text('dict',clip=pymupdf.Rect(0,60,p.rect.width,p.rect.height-45))['blocks']:
            for line in b.get('lines',[]):
                r=pymupdf.Rect(line['bbox'])
                region=next((i for i,g in regions if g.page==p.number and (g.bounds & r).get_area()>=r.get_area()*.8 and r.get_area()>0),None)
                if region is not None:
                    flush()
                    if region not in emitted:
                        output.append(f'⟦TABLE:{region}⟧'); emitted.add(region)
                    continue
                pending.append(line)
        flush()
    return ''.join(output)


def layout_violations(pdf):
    bounds=[]
    for i,p in enumerate(pdf,1):
        for block in p.get_text('dict')['blocks']:
            if block['type']!=0: continue
            for line in block['lines']:
                for span in line['spans']:
                    x0,y0,x1,y1=span['bbox']
                    if x0<69 or x1>p.rect.width-69 or y0<0 or y1>p.rect.height:
                        bounds.append({'page':i,'bbox':[round(x,1) for x in span['bbox']]})
        for image in p.get_image_info():
            x0,y0,x1,y1=image['bbox']
            if x0<69 or x1>p.rect.width-69 or y0<0 or y1>p.rect.height:
                bounds.append({'page':i,'bbox':[round(v,1) for v in image['bbox']],'kind':'image'})
    return bounds



def provenance_only_continuations(pdf, document):
    """Count continuation pages consisting solely of a provenance suffix.

    This is a layout diagnostic, not a documentary acceptance criterion.
    Exclude running headers/footers and never use it to remove content.
    """
    if document['type'] != 'reading' or document.get('show_omission_notices') or document.get('show_review_notes'):
        return []
    provenance = compact('Record Provenance' + ''.join(k + v for k, v in document['provenance']))
    pages = []
    for page in pdf:
        if page.number == 0 or page.get_image_info():
            continue
        body = compact(page.get_textbox(pymupdf.Rect(0, 76, page.rect.width, page.rect.height - 70)))
        if body and provenance.endswith(body):
            pages.append(page.number + 1)
    return pages

def check_document(path, doc, assets_dir=None):
    with pymupdf.open(path) as pdf:
        expected=[doc['subject']]; tables=[]
        for k,v in doc['headers']:
            expected.extend([k,v])
        expected.extend(doc.get('material_notices',[]))
        body_expected=['Source limitation: '+v for v in doc.get('material_notices',[])]
        if not doc['bodies']:body_expected.append('No readable body was selected. Consult preserved source and MIME inventory.')
        for i,body in enumerate(doc['bodies']):
            chunks=list(expected_for_audit(body['nodes'],tables))
            expected.extend(chunks)
            if i>0:body_expected.append('Additional Body Representation')
            if doc['type']=='complete' or i>0:body_expected.append(body['label'])
            body_expected.extend(chunks)
        for k,v in doc['resources']:
            expected.extend([k,v])
        for k,v in doc['provenance']:
            expected.extend([k,v])
        for decision in doc.get('omissions',[]) if doc.get('show_omission_notices', False) else []:
            if doc.get('compact_omission_notices'):
                expected.append(decision['category']+' | Matched sequence: '+(decision.get('matched_sequence') or 'not recorded'))
            else:
                expected.extend([decision['segment_id'],decision['category'],decision['reason']])
        if 'source_warnings' in doc and doc.get('show_review_notes',True):
            expected.extend(doc['source_warnings'])
            expected.extend(doc['render_warnings'])
        if doc['type']=='complete':
            expected.append(doc['raw_headers'])
            for part in doc['parts']:
                expected.append(part['label'])
                for k,v in part['fields']:
                    expected.extend([k,v])
                expected.extend(part['defects'])
                expected.extend(k+': '+v for k,v in part['headers'])
        all_groups=table_groups(pdf) if tables else []
        groups=[g for g in all_groups if not any(h.page==g.page and h is not g and contained(g.bounds,h.bounds) for h in all_groups)]
        regions=[]; cursor=0
        for i,table in enumerate(tables,1):
            for j in range(cursor,len(groups)):
                matched=match_table_groups(pdf,groups,j,table,all_groups,require_repeat=bool(doc.get('strict_body_audit')))
                if matched:
                    regions.extend((i,g) for g in matched); cursor=j+len(matched); break
            else: break
        verified_tables=len({i for i,g in regions})
        table_check={'pass':verified_tables==len(tables),'expected_tables':len(tables),'verified_tables':verified_tables,'verified_fragments':len(regions)}
        extracted=compact(document_text(pdf,regions))
        order=ordered_match(extracted,expected)
        bidi_details={}
        # For mixed-script documents, inspect physical baselines even when raw
        # extraction happens to match. The alternative is deterministic and
        # never assembled using expected/source strings.
        if has_rtl(extracted):
            alternate_text=compact(document_text(pdf,regions,rtl=True,diagnostics=bidi_details))
            alternate=ordered_match(alternate_text,expected)
            if bidi_details.get('split_baselines_reconstructed') or not order['pass']:
                order={**alternate,'method':'PDF physical-baseline and bidi-level reconstruction; complex scripts require review'}
                extracted=alternate_text
            if bidi_details.get('split_baselines_ambiguous'):
                order={**order,'pass':False,'reason':'ambiguous mixed-direction baseline'}
        all_nodes=[n for b in doc['bodies'] for n in walk(b['nodes'])]
        links={n['url'] for n in all_nodes if n['kind']=='link'}
        actual_links={l['uri'] for p in pdf for l in p.get_links() if l.get('uri')}
        active_actions=[l.get('kind') for p in pdf for l in p.get_links() if l.get('kind') not in (pymupdf.LINK_URI,pymupdf.LINK_GOTO)]
        actual_images=sum(len(p.get_image_info()) for p in pdf)
        expected_images=sum(n['kind']=='image' for n in all_nodes)
        image_check=None
        if assets_dir is not None and expected_images:
            expected_pixels=[]
            for n in all_nodes:
                if n['kind']!='image': continue
                asset=Path(assets_dir)/Path(n['path']).name
                with Image.open(asset) as im:
                    # RGB sample identity is a useful strong check; transparency,
                    # color profiles and JPEG decoder differences may be inconclusive.
                    expected_pixels.append((im.width,im.height,hashlib.md5(im.convert('RGB').tobytes()).hexdigest()))
            actual_pixels=[(i['width'],i['height'],i['digest'].hex()) for p in pdf for i in p.get_image_info(hashes=True)]
            image_check={'pass':Counter(expected_pixels)==Counter(actual_pixels),'method':'Decoded RGB pixel fingerprints; color-managed/transparency conversions may require review'}
        geometry=image_geometry(pdf,doc,assets_dir) if assets_dir is not None and expected_images else {}
        if bidi_details:
            geometry['bidi_baseline_reconstruction']={'pass':not bidi_details.get('split_baselines_ambiguous'),**bidi_details}
        if doc.get('strict_body_audit'):
            body_value=compact(''.join(body_expected))
            # The labels are trusted template boundaries. A body can itself
            # mention them; test all valid pairs and require a unique match.
            # Header/provenance evidence further limits the boundary candidates.
            before=compact('Message Body')
            after=compact('Attachments and Inline Resources' if doc['resources'] else ('Archival Appendix — Source and Integrity' if doc['type']=='complete' else 'Record Provenance'))
            start_positions=[m.end() for m in re.finditer(re.escape(before),extracted)]
            end_positions=[m.start() for m in re.finditer(re.escape(after),extracted)]
            # Find exact body following the actual ordered header fields; stop
            # at the following actual section, not a phrase inside the body.
            header_end=0
            for k,v in doc['headers']:
                token=compact(k)+compact(v);i=extracted.find(token,header_end)
                if i<0:header_end=None;break
                header_end=i+len(token)
            # The first heading after metadata and final section heading are
            # the actual boundaries. Do not permit extra text before/after the
            # expected body by accepting an arbitrary interior substring.
            begin=next((x for x in start_positions if header_end is not None and x>=header_end),None)
            end=next((x for x in reversed(end_positions) if begin is not None and x>=begin),None)
            exact=begin is not None and end is not None and extracted[begin:end]==body_value
            geometry['exact_rendered_body']={'pass':exact,'expected_chars':len(body_value),'actual_chars':end-begin if begin is not None and end is not None else None}
        # A hidden omission list is a presentation choice only. Inspect the
        # administrative region after the actual final provenance value, not
        # correspondence text that happens to mention this section name.
        if doc['type']=='reading' and doc.get('strict_body_audit') and doc.get('omissions') and not doc.get('show_omission_notices',False):
            provenance_at=extracted.rfind(compact('Record Provenance'))
            tail=extracted[provenance_at:] if provenance_at>=0 else ''
            geometry['no_visible_omission_listing']={'pass':provenance_at>=0 and compact('Applied Historical Omissions') not in tail and compact('VerifiedOmitted | Matched sequence:') not in tail}
        if 'cut_integrity' in doc:geometry['cut_integrity']=doc['cut_integrity']
        bounds=layout_violations(pdf)
        chars=''.join(p.get_text() for p in pdf)
        # Original source ZWS is permissible; the renderer must not create
        # additional ones. Extraction may insert physical line breaks, so this
        # is a character-preservation gate, not a cross-viewer clipboard claim.
        source_zws=sum(n.get('value','').count('\u200b') for n in all_nodes)
        source_zws+=sum(str(v).count('\u200b') for k,v in doc['headers']+doc['resources']+doc['provenance'])
        geometry['no_inserted_zero_width_spaces']={'pass':chars.count('\u200b')<=source_zws,'pdf_count':chars.count('\u200b'),'source_count':source_zws}
        source_keys={k for b in doc['bodies'] for k in b.get('source_checks',{})}
        for k in sorted(source_keys):
            checks=[b['source_checks'][k] for b in doc['bodies'] if k in b.get('source_checks',{})]
            geometry[k]={'pass':all(c['pass'] for c in checks),'body_views_checked':len(checks)}
        return {'pages':len(pdf), 'checks':{**geometry,**({'image_pixel_identity':image_check} if image_check is not None else {}),'nonempty':bool(chars.strip()),'ordered_content':order,'table_cells':table_check,'link_destinations':links==actual_links,'no_unexpected_link_actions':not active_actions,'image_occurrences':expected_images==actual_images,'text_bounds':not bounds,'letter_page_size':all(abs(p.rect.width-612)<.1 and abs(p.rect.height-792)<.1 for p in pdf),'local_page_numbers':all(compact(f'Page {i} of {len(pdf)}') in compact(p.get_text()) for i,p in enumerate(pdf,1)), 'no_replacement_glyph': '\ufffd' not in chars},'image_counts':[expected_images,actual_images],'provenance_only_continuation_pages':provenance_only_continuations(pdf, doc),'out_of_bounds':bounds[:30], 'note':'PDF extraction is heuristic; unmatched tables or bidi runs require review. No equivalence from unordered tokens.'}


def compare_reference(candidate, reference):
    """Non-gating comparison: changed layout/page count is intentional."""
    def stats(path):
        with pymupdf.open(path) as pdf:
            return {'pages':len(pdf),'text':compact(''.join(p.get_text() for p in pdf)),
                    'links':{l['uri'] for p in pdf for l in p.get_links() if l.get('uri')},
                    'images':sum(len(p.get_image_info()) for p in pdf),
                    'bookmarks':len(pdf.get_toc())}
    a,b=stats(reference),stats(candidate)
    return {'reference_pages':a['pages'],'candidate_pages':b['pages'],
            'normalized_text_equal':a['text']==b['text'],
            'reference_text_length':len(a['text']),'candidate_text_length':len(b['text']),
            'reference_links_missing':len(a['links']-b['links']),
            'candidate_links_added':len(b['links']-a['links']),
            'reference_images':a['images'],'candidate_images':b['images'],
            'reference_bookmarks':a['bookmarks'],'candidate_bookmarks':b['bookmarks'],
            'note':'Diagnostic only: layout, technical metadata and extraction order may differ.'}

def check_master(path,index,docs,ranges):
    with pymupdf.open(path) as master,pymupdf.open(index) as idx:
        matches=True
        offset=0
        for source in [index,*docs]:
            with pymupdf.open(source) as pdf:
                for p in pdf:
                    if offset>=len(master) or p.get_pixmap().samples!=master[offset].get_pixmap().samples:
                        matches=False
                    offset+=1
        index_text='\n'.join(p.get_text() for p in idx)
        destinations=[x[2] for x in master.get_toc()]
        checks={'page_count':offset==len(master),'merged_pages':matches,'bookmarks':destinations==[1,*[r['start'] for r in ranges]],'index_bounds':not layout_violations(idx),'index_letter_size':all(abs(p.rect.width-612)<.1 and abs(p.rect.height-792)<.1 for p in idx),'index_rows':ordered_match(compact(index_text),[v for r in ranges for v in (r['sequence'],r['date'],r['sender'],r['subject'],str(r['start']) if r['start']==r['end'] else f"{r['start']}–{r['end']}")])}
        return {'pages':len(master),'checks':checks,'ranges':ranges}


def passed(report):
    return all(v['pass'] if isinstance(v,dict) else v for v in report['checks'].values())


def synthetic_rich_checks(path):
    """Known source landmarks, checked independently of the projection tree."""
    with pymupdf.open(path) as pdf:
        spans=[s for p in pdf for b in p.get_text('dict')['blocks'] for line in b.get('lines',[]) for s in line['spans']]
        text=compact(''.join(p.get_text() for p in pdf))
        checks={'literal_amounts_and_punctuation':compact('Approved bold; italic; underlined; obsolete; H2O; x2.') in text and compact('Red revision: $1.50 ≠ $150.') in text,
                'red_revision':compact('Red revision: $1.50 ≠ $150.') in compact(''.join(s['text'] for s in spans if s['color']==0xff0000)),
                'bold':any('bold' in s['text'] and s['flags']&16 for s in spans),
                'italic':any('italic' in s['text'] and s['flags']&2 for s in spans),
                'table_geometry':False,'underline':False,'strike':False,'highlight':False,'scripts':False}
        for page in pdf:
            # A real table must preserve row and column relationships, not
            # merely print the cell values somewhere in the document.
            for fee in page.search_for('Fee'):
                for original in page.search_for('Original'):
                    for revised in page.search_for('Revised'):
                        for amount in page.search_for('$1.50'):
                            for new in page.search_for('$2.75'):
                                if (fee.x0<amount.x0<new.x0 and abs(fee.y0-amount.y0)<6 and abs(fee.y0-new.y0)<6 and original.y0<fee.y0 and revised.y0<fee.y0 and abs(original.x0-amount.x0)<10 and abs(revised.x0-new.x0)<10):
                                    checks['table_geometry']=True
            drawings=page.get_drawings()
            for key,phrase,low,high in [('underline','underlined',.62,1.15),('strike','obsolete',.22,.75)]:
                for box in page.search_for(phrase):
                    for d in drawings:
                        rect=d['rect']; overlap=max(0,min(box.x1,rect.x1)-max(box.x0,rect.x0))
                        if rect.height<=2 and overlap>=box.width*.3 and rect.width<=box.width*1.4 and box.y0+low*box.height<=rect.y0<=box.y0+high*box.height:
                            checks[key]=True
            for box in page.search_for('Reviewed highlight'):
                for d in drawings:
                    fill=d.get('fill')
                    if fill and len(fill)==3 and fill[0]>.9 and fill[1]>.9 and fill[2]<.2 and (box & d['rect']).get_area()>=box.get_area()*.4:
                        checks['highlight']=True
            for b in page.get_text('rawdict')['blocks']:
                for line in b.get('lines',[]):
                    chars=[c for span in line['spans'] for c in span['chars'] if not c['c'].isspace()]
                    s=''.join(c['c'] for c in chars); a=s.find('H2O'); z=s.find('x2.')
                    if a>=0 and z>=0:
                        checks['scripts'] |= chars[a+1]['origin'][1]-chars[a]['origin'][1]>.5 and chars[z+1]['origin'][1]-chars[z]['origin'][1]<-.5
        return checks


def signature_checks(path, mode):
    """Independent synthetic fixture checks, including negative assertions."""
    with pymupdf.open(path) as pdf:
        text=compact(''.join(p.get_text() for p in pdf))
        return {'signature_mode_expected_images':sum(len(p.get_image_info()) for p in pdf)==(2 if mode=='render' else 1),
                'signature_inventory_policy':('logo.png' in text)==(mode=='list'),
                'signature_label_visibility':('Syntheticsignaturelogo' in text)==(mode=='list'),
                'signature_real_attachment_visible':'image001.png' in text and 'diagram.png' in text and 'forwarded.eml' in text}
