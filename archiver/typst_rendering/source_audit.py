# SPDX-License-Identifier: AGPL-3.0-only
"""Independent DOM-order and list-association controls, before PDF projection.

This intentionally tests a limited set of source features. Unresolved malformed
structures remain review findings; no source-audit result authorizes omission.
"""
from bs4 import BeautifulSoup, Comment, Doctype, Declaration, ProcessingInstruction, NavigableString, Tag
from collections import Counter
import re,unicodedata
SKIP={'script','style','head','iframe','object','embed','template','noscript','meta','link','title'}

def normalized(s):
    # Ignore HTML layout whitespace, not meaningful punctuation/case/numbers.
    """Normalize HTML layout whitespace without erasing punctuation, case or numbers."""
    return re.sub(r'\s+','',unicodedata.normalize('NFC',str(s)).replace('\u200b',''))

def dom_text(t,stop_lists=False):
    """Traverse source DOM text in order, excluding explicitly non-body elements."""
    if isinstance(t,(Comment,Doctype,Declaration,ProcessingInstruction)):return ''
    if isinstance(t,NavigableString):return str(t)
    if not isinstance(t,Tag) or t.name in SKIP or (stop_lists and t.name in ('ul','ol')):return ''
    return ''.join(dom_text(c,stop_lists) for c in t.children)

def model_text(seq,stop_lists=False):
    """Traverse projected text while ignoring added resource and review placeholders."""
    result=[]
    for n in seq:
        k=n['kind']
        if k in ('text','plain','pre'):result.append(n['value'])
        elif k=='list' and not stop_lists:
            for i in n['items']:result.append(model_text(i['children'],stop_lists))
        elif k=='table':
            for c in n['cells']:result.append(model_text(c['children'],stop_lists))
        elif k not in ('image','review') and 'children' in n:result.append(model_text(n['children'],stop_lists))
    return ''.join(result)

def dom_lists(root):
    """Independent event sequence: each source LI has its enclosing list depth
    and preceding parent item's text. Direct nested UL/OL after an LI inherits
    that immediately preceding LI, a recognizable Outlook export convention.
    """
    events=[];ambiguous=0
    def visit(t,depth=0,parent=''):
        """Walk the nested tree while retaining list depth and enclosing item identity."""
        nonlocal ambiguous
        if not isinstance(t,Tag) or t.name in SKIP:return
        if t.name in ('ul','ol'):
            prev=None
            for c in t.children:
                if isinstance(c,Comment) or isinstance(c,NavigableString) and not c.strip():continue
                if isinstance(c,Tag) and c.name=='li':
                    label=normalized(dom_text(c,True));events.append((depth,parent,label))
                    prev=label
                    for child in c.children:visit(child,depth+1,label)
                elif isinstance(c,Tag) and c.name in ('ul','ol'):
                    # Explicit nested depth survives even when an irregular
                    # continuation has no unambiguous LI parent.
                    visit(c,depth+1,prev if prev is not None else '')
                else:
                    ambiguous+=1;visit(c,depth,parent);prev=None
        else:
            for c in t.children:visit(c,depth,parent)
    visit(root);return events,ambiguous

def model_lists(seq):
    """Recover projected list depth and parent associations for independent comparison."""
    events=[]
    def visit(nodes,depth=0,parent=''):
        """Walk the nested tree while retaining list depth and enclosing item identity."""
        for n in nodes:
            if n['kind']=='list':
                d=depth+n.get('indent_extra',0)
                for i in n['items']:
                    label=normalized(model_text(i['children'],True));events.append((d,parent,label));visit(i['children'],d+1,label)
            else:
                if 'children' in n:visit(n['children'],depth,parent)
                for c in n.get('cells',[]):visit(c['children'],depth,parent)
    visit(seq);return events

def source_checks(raw,nodes):
    """Compare independent DOM text order, links and list associations against the projection."""
    root=BeautifulSoup(raw,'html.parser')
    expected=normalized(dom_text(root));actual=normalized(model_text(nodes))
    # Image and unsupported-link placeholders introduce text legitimately. Require
    # source text leaf chunks to occur in order; for ordinary supported HTML
    # without those additions, exact normalized equality is required.
    source_leaves=[]
    for x in root.descendants:
        if isinstance(x,NavigableString) and not isinstance(x,(Comment,Doctype,Declaration,ProcessingInstruction)) and not x.find_parent(list(SKIP)):
            s=normalized(x)
            if s:source_leaves.append(s)
    position=0;ordered=True
    for s in source_leaves:
        found=actual.find(s,position)
        if found<0:ordered=False;break
        position=found+len(s)
    # Text-control notation and explicit placeholder additions can legitimately
    # diverge; report exact equality independently, not as an equivalence claim.
    from .pdf_audit import walk
    addition=any(n['kind']=='text' and ('[Destination:' in n['value'] or '[Image:' in n['value'] or '[U+' in n['value']) for n in walk(nodes))
    addition=addition or bool(root.find('a',href=True) and any(not a.get_text(strip=True) and not a.find('img') for a in root.find_all('a',href=True)))
    if not addition:ordered=ordered and expected==actual
    from urllib.parse import urlsplit
    def allowed(value):
        """Recognize safe active link destinations independently of the projection implementation."""
        value=str(value).strip()
        if not value or any(ord(c)<33 or ord(c)==127 for c in value):return None
        try:
            u=urlsplit(value)
        except ValueError:return None
        return value if (u.scheme.lower() in ('https','http') and u.netloc or u.scheme.lower() in ('mailto','tel') and u.path) else None
    expected_links=Counter(allowed(a['href']) for a in root.find_all('a',href=True) if not a.find_parent(list(SKIP)) and allowed(a['href']))
    actual_links=Counter(n['url'] for n in walk(nodes) if n['kind']=='link')
    a,ambiguous=dom_lists(root);b=model_lists(nodes)
    # Lists containing explicit resource placeholders are inconclusive on text
    # association until a full resource-aware source oracle is available.
    return {'source_text_order':{'pass':ordered,'source_chunks':len(source_leaves),'exact_normalized':expected==actual},
            'source_links':{'pass':expected_links==actual_links,'source_links':sum(expected_links.values()),'projected_links':sum(actual_links.values())},
            'source_list_associations':{'pass':a==b and not ambiguous,'source_items':len(a),'projected_items':len(b),'ambiguous_children':ambiguous}}
