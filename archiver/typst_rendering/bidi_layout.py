# SPDX-License-Identifier: AGPL-3.0-only
"""Conservative mixed-script presentation refinement; no extraction waiver.

Retain source direction, characters, formatting and links. Isolate short RTL
phrases in mixed LTR paragraphs and keep native shaping across text runs.
Explicit bidi-control input and complex/long spans are left to native layout.
"""
from copy import deepcopy
from collections import Counter
import re
import unicodedata as ud

CONTROLS=set('\u061c\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069')


def rtl(c): return ud.bidirectional(c) in ('R','AL')
def ltr(c): return ud.bidirectional(c)=='L'
def mark(c): return ud.category(c).startswith('M')


def visible_value(nodes):
    return ''.join(n.get('value','') if n['kind']=='text' else visible_value(n.get('children',[])) for n in nodes)


def rtl_phrases(value):
    """Yield maximal short RTL-letter runs, including interior spaces/marks.

    Neutral terminal punctuation stays in its original surrounding context.
    No algorithmic reversal of characters or words is performed here.
    """
    i=0
    while i<len(value):
        if not rtl(value[i]):i+=1;continue
        start=i;i+=1
        while i<len(value):
            if rtl(value[i]) or mark(value[i]):i+=1;continue
            if value[i]==' ':
                j=i
                while j<len(value) and value[j]==' ':j+=1
                if j<len(value) and rtl(value[j]):i=j;continue
            break
        yield start,i


def refine_bidi(doc):
    result=deepcopy(doc);stats=Counter()
    def native(n):
        # Long identifiers still use the established measured wrapping path.
        if all(len(w)<=40 for w in n['value'].split()) and len(n['value'])<=500:
            return {**n,'native_bidi':True}
        return n
    def visit(seq,context=None,protected=False):
        out=[]
        for original in seq:
            n=deepcopy(original);k=n['kind'];ctx=context
            if k=='paragraph':
                value=visible_value(n['children']);direction=n.get('direction') or 'ltr'
                if any(rtl(c) for c in value) and not any(c in CONTROLS for c in value):
                    ctx=(direction,any(ltr(c) for c in value))
                else:ctx=None
            if k=='bidi_isolate':
                # The V8 numerical/address islands are retained; render their
                # entire strings together instead of token-by-token shaping.
                if ctx:
                    n['children']=[native(c) if c['kind']=='text' else c for c in n['children']]
                out.append(n);continue
            if 'children' in n:
                child_ctx=ctx
                style=n.get('style',{})
                if child_ctx and style.get('direction') in ('ltr','rtl'):
                    child_ctx=(style['direction'],child_ctx[1])
                n['children']=visit(n['children'],child_ctx,protected or k in ('link','inline_group') or bool(set(style)&{'script','underline','strike','background'}))
            for field in ('items','cells'):
                for child in n.get(field,[]):child['children']=visit(child['children'],None,True)
            if k=='text' and ctx:
                n=native(n)
                if ctx==('ltr',True) and not protected:
                    start=0
                    for a,b in rtl_phrases(n['value']):
                        if b-a>48:continue
                        if start<a:out.append(native({**n,'value':n['value'][start:a]}))
                        out.append({'kind':'bidi_isolate','direction':'rtl','children':[native({**n,'value':n['value'][a:b]})]})
                        stats['short_rtl_phrase_islands']+=1;start=b
                    if start:
                        if start<len(n['value']):out.append(native({**n,'value':n['value'][start:]}))
                        continue
            out.append(n)
        return out
    for body in result['bodies']:body['nodes']=visit(body['nodes'])
    return result,dict(stats)


def diagnostics(path,model):
    """Private diagnostic: retain actual extracted strings and glyph positions.

    This is evidence for visual/logical review, never a pass criterion.
    """
    import pymupdf
    from .pdf_audit import expected_text,rtl_trace_text,compact
    from .bidi_audit import groups, line_text, has_rtl, reconstruct_split_rtl
    expected=[''.join(expected_text(b['nodes'])) for b in model['bodies']]
    pages=[]
    with pymupdf.open(path) as pdf:
        for p in pdf:
            if not any(rtl(c) for c in p.get_text()):continue
            lines=[]
            for b in p.get_text('dict')['blocks']:
                for l in b.get('lines',[]):
                    value=''.join(s['text'] for s in l['spans'])
                    if any(rtl(c) for c in value):lines.append({'bbox':l['bbox'],'text':value,'reconstructed':rtl_trace_text(p,l)})
            actual_traces=p.get_texttrace()
            extracted_lines=[l for b in p.get_text('dict')['blocks'] for l in b.get('lines',[])]
            baselines=[]
            for group in groups(extracted_lines):
                if len(group)>1 and has_rtl(''.join(map(line_text,group))):
                    rebuilt=reconstruct_split_rtl(group,actual_traces,compact)
                    baselines.append({'fragments':[{'bbox':l['bbox'],'text':line_text(l)} for l in group],'reconstructed':rebuilt,'ambiguous':rebuilt is None})
            traces=[{'bidi_level':s.get('bidi_lvl'),'bbox':s['bbox'],'glyphs':[{'unicode':chr(c[0]),'origin':c[2],'bbox':c[3]} for c in s['chars']]} for s in actual_traces]
            pages.append({'page':p.number+1,'lines':lines,'split_baselines':baselines,'traces':traces})
    return {'expected_bodies':expected,'pages':pages,'note':'Private diagnostic only; no unordered character matching or waiver.'}
