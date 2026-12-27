# SPDX-License-Identifier: AGPL-3.0-only
"""Audit actual PDF image instances, sizes and source-linked image annotations."""
from collections import Counter, defaultdict
import hashlib
from pathlib import Path
from PIL import Image
import pymupdf
from .image_layout import image_occurrences


def image_key(path):
    with Image.open(path) as im:
        return im.width,im.height,hashlib.md5(im.convert('RGB').tobytes()).hexdigest()


def image_geometry(pdf, doc, assets):
    """Match each source occurrence to an actual image, not just a set of URIs.

    The block image can shrink for a narrow enclosing table or quotation;
    it may never enlarge or distort. Inline images must retain intended size.
    Repeated identical bitmaps are matched independently. A linked image must
    have an intersecting annotation for the correct URI, not merely a link
    with the same URI elsewhere on the page.
    """
    expected=defaultdict(list); actual=defaultdict(list)
    for n,url in image_occurrences([doc]):
        key=image_key(Path(assets)/Path(n['path']).name)
        expected[key].append((n.get('presentation'),url))
    for page in pdf:
        links=page.get_links()
        for i in page.get_image_info(hashes=True):
            rect=pymupdf.Rect(i['bbox'])
            uris={l['uri'] for l in links if l.get('uri') and rect.get_area()>0 and (rect & pymupdf.Rect(l['from'])).get_area()>=.5*rect.get_area()}
            actual[(i['width'],i['height'],i['digest'].hex())].append((rect,uris,page.number))
    def geometry_ok(p,r):
        if not p: return True  # legacy control models have no geometry contract
        w,h=p['width_pt'],p['height_pt'];tol=1.0
        if min(r.width,r.height,w,h)<=0: return False
        if r.width>w+tol or r.height>h+tol: return False
        if abs(r.width/r.height-w/h)/(w/h)>.04: return False
        if p['mode']=='inline' and (abs(r.width-w)>tol or abs(r.height-h)>tol): return False
        return True
    # Bipartite matching within identical-image groups: prevent reuse of one
    # annotation/image to satisfy two source occurrences. No factorial search.
    def matched(es,vs,check):
        if len(es)!=len(vs): return False
        if len(es)>2000: return False
        choices=[[j for j,v in enumerate(vs) if check(e,v)] for e in es]
        # Iterative augmenting path, bounded by number of occurrences.
        assignment={}
        for i in sorted(range(len(es)),key=lambda k:len(choices[k])):
            queue=[i]; seen={i}; parent={}; target=None
            for left in queue:
                for right in choices[left]:
                    if right in parent: continue
                    parent[right]=left
                    if right not in assignment: target=right;break
                    nxt=assignment[right]
                    if nxt not in seen: seen.add(nxt);queue.append(nxt)
                if target is not None: break
            if target is None:return False
            # Recover reverse path by following prior right for each matched left.
            reverse={left:right for right,left in assignment.items()}
            right=target
            while True:
                left=parent[right];assignment[right]=left
                if left==i:break
                right=reverse[left]
        return True
    groups=expected.keys()==actual.keys()
    geom=groups and all(matched(es,actual[k],lambda e,v:geometry_ok(e[0],v[0])) for k,es in expected.items())
    link=groups and all(matched(es,actual[k],lambda e,v:geometry_ok(e[0],v[0]) and (not v[1] if e[1] is None else e[1] in v[1])) for k,es in expected.items())
    def label_ok(e,v):
        p,url=e;rect,uris,page_no=v
        if not p or not p.get('short_link_label') or not url:return True
        for label in pdf[page_no].search_for(p['short_link_label']):
            overlap=min(rect.y1,label.y1)-max(rect.y0,label.y0)
            if overlap < min(rect.height,label.height)*.3 or not -1<=label.x0-rect.x1<=12:continue
            # The neighboring filename must itself carry the same destination.
            intervals=[]
            for link in pdf[page_no].get_links():
                if link.get('uri')!=url:continue
                area=label & pymupdf.Rect(link['from'])
                if not area.is_empty and area.height>0:intervals.append((area.x0,area.x1))
            end=label.x0;covered=0.
            for a,b in sorted(intervals):
                covered+=max(0.,b-max(a,end));end=max(end,b)
            if covered>=label.width*.8:return True
        return False
    adjacency=groups and all(matched(es,actual[k],lambda e,v:geometry_ok(e[0],v[0]) and (not v[1] if e[1] is None else e[1] in v[1]) and label_ok(e,v)) for k,es in expected.items())
    labels=sum(bool(p and p.get('short_link_label') and url) for es in expected.values() for p,url in es)
    count=sum(len(v) for v in expected.values());linked=sum(url is not None for es in expected.values() for _,url in es)
    return {'image_source_geometry':{'pass':geom,'expected_occurrences':count,'inline_occurrences':sum(bool(p and p['mode']=='inline') for es in expected.values() for p,_ in es)},
            'image_link_geometry':{'pass':link,'expected_linked_occurrences':linked},
            **({'short_image_link_label_adjacent':{'pass':adjacency,'expected_short_labels':labels}} if labels else {})}


def synthetic_inline_check(path):
    """Independent fixture check: short link must sit beside its own icon.

    This is a deliberate visual acceptance rule for a short linked label that
    fits on a line. Arbitrary long source lines can legitimately reflow.
    """
    with pymupdf.open(path) as pdf:
        found=False
        for page in pdf:
            for label in page.search_for('Incident_log.xlsx'):
                for i in page.get_image_info():
                    rect=pymupdf.Rect(i['bbox'])
                    overlap=min(rect.y1,label.y1)-max(rect.y0,label.y0)
                    if abs(rect.width-12)<1 and abs(rect.height-12)<1 and overlap>4 and -1 <= label.x0-rect.x1<=8:
                        found=True
        text=''.join(p.get_text() for p in pdf)
        return {'synthetic_icon_and_filename_inline':found,
                'synthetic_no_automatic_alt_caption':'Spreadsheet icon fixture' not in text and '[U+200B]Spreadsheet icon fixture' not in text}
