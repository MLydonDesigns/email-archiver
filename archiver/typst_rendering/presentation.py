# SPDX-License-Identifier: AGPL-3.0-only
"""Rendering-only normalization. Never feeds the historical omission engine."""
from copy import deepcopy
from collections import Counter

WHITESPACE=' \t\r\n\xa0\u200b'
# Decorations, explicit direction, and fixed-width text can carry meaning even
# when there are no ordinary visible letters. Leave those containers alone.
PROTECTED_STYLES={'background','underline','strike','script','mono','direction'}

def blank_layout(n):
    """Distinguish removable whitespace scaffolding from meaningful protected layout."""
    kind=n['kind']
    if kind=='text': return not n['value'].strip(WHITESPACE)
    if kind=='break': return True
    if kind=='format' and set(n.get('style',{})) & PROTECTED_STYLES: return False
    if kind in {'paragraph','format'}: return all(blank_layout(c) for c in n.get('children',[]))
    return False

def compact_html_spacing(doc):
    """Drop empty HTML paragraph scaffolding next to actual content.

    Plain and preformatted nodes, inline breaks, meaningful styling, links,
    images, lists, and empty table cells remain untouched. The unmodified
    projected model is retained and used for substantive PDF auditing.
    """
    stats=Counter()
    def visit(seq, protected=False):
        """Normalize children recursively while preserving protected styling and containers."""
        out=[]
        has_content=any(not blank_layout(n) for n in seq)
        for item in seq:
            n=deepcopy(item)
            if not protected and has_content and n['kind']=='paragraph' and blank_layout(n):
                stats['empty_html_paragraphs_removed']+=1
                continue
            if 'children' in n:
                n['children']=visit(n['children'],protected or n['kind'] in ('link','inline_group') or bool(set(n.get('style',{})) & PROTECTED_STYLES))
            for key in ('items','cells'):
                for child in n.get(key,[]):
                    # A blank cell/list item is part of the original structure.
                    child['children']=visit(child['children'],protected)
            out.append(n)
        return out
    result=deepcopy(doc)
    for body in result['bodies']:
        # Plain/pre are atomic; don't reinterpret line breaks in them.
        body['nodes']=visit(body['nodes'])
    return result,dict(stats)


def compose_document(doc):
    """Remove only neutral HTML scaffolding, preserve protected layout.

    Native paragraphs own spacing. Consecutive empty formatting paragraphs
    and whitespace siblings do not create independent visual blocks. Explicit
    inline breaks, fixed text, and styled blanks remain intact.
    """
    import re,unicodedata
    stats=Counter()
    # Explicit LTR islands in mixed-script paragraphs: numbers and comparisons,
    # ISO dates, and email addresses. Leave surrounding prose/punctuation alone.
    islands=re.compile(r'\$\d+(?:[.,]\d+)*(?:\s*(?:≠|≤|≥|=|<|>)\s*\$?\d+(?:[.,]\d+)*)?|\b\d{4}-\d{2}-\d{2}\b|[A-Za-z0-9._+%-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}')
    def value(n):
        """Collect descendant text for identifying mixed-direction paragraphs."""
        return n.get('value','')+''.join(value(c) for c in n.get('children',[]))
    def has_rtl(seq):
        """Detect strong RTL text before applying bounded LTR isolation."""
        return any(unicodedata.bidirectional(c) in ('R','AL') for n in seq for c in value(n))
    def visit(seq,protected=False,mixed=False):
        """Normalize children recursively while preserving protected styling and containers."""
        out=[]
        for original in seq:
            n=deepcopy(original);k=n['kind']
            # Direction alone on an empty paragraph is harmless. Decorations
            # and source links remain protected.
            styles=set(n.get('style',{}))
            keep=protected or k in ('link','inline_group') or bool(styles & (PROTECTED_STYLES-{'direction'}))
            if 'children' in n:
                n['children']=visit(n['children'],keep,mixed or (k=='paragraph' and has_rtl(n['children'])))
            for key in ('items','cells'):
                for child in n.get(key,[]):child['children']=visit(child['children'],protected,mixed)
            if k=='paragraph' and not protected and all(blank_layout(c) or c['kind']=='format' and not(set(c.get('style',{}))-( {'direction','color','bold','italic'} )) and all(blank_layout(x) for x in c.get('children',[])) for c in n['children']):
                stats['neutral_empty_paragraphs']+=1;continue
            if k=='paragraph' and not protected:
                # A neutral wrapper containing only block children/whitespace
                # must not add a second native paragraph boundary.
                from .semantic import is_block
                meaningful=[c for c in n['children'] if not (c['kind']=='text' and not c['value'].strip(WHITESPACE))]
                if meaningful and all(is_block(c) for c in meaningful) and not n.get('direction'):
                    out.extend(meaningful);stats['neutral_container_flattened']+=1;continue
            if k=='text' and mixed:
                last=0
                for m in islands.finditer(n['value']):
                    if last<m.start():out.append({**n,'value':n['value'][last:m.start()]})
                    out.append({'kind':'bidi_isolate','children':[{**n,'value':m[0]}]});stats['bidi_islands']+=1;last=m.end()
                if last:
                    if last<len(n['value']):out.append({**n,'value':n['value'][last:]})
                    continue
            out.append(n)
        return out
    result=deepcopy(doc)
    for b in result['bodies']:b['nodes']=visit(b['nodes'])
    return result,dict(stats)
