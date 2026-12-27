# SPDX-License-Identifier: AGPL-3.0-only
"""Basic PDF tagging gate, deliberately distinct from PDF/UA validation."""
from collections import Counter
from pypdf import PdfReader
from pypdf.generic import ArrayObject, DictionaryObject, IndirectObject, BooleanObject


def audit_tags(path):
    """Inspect native tag roles, document metadata and page parent-tree associations."""
    reader=PdfReader(path, strict=True)
    root=reader.trailer['/Root']
    marked=root.get('/MarkInfo',{}).get('/Marked',False)
    marked=marked.value if isinstance(marked,BooleanObject) else marked is True
    tree=root.get('/StructTreeRoot')
    tree=tree.get_object() if tree else {}
    roles=Counter(); alt_texts=[]; seen=set(); nodes=0
    pending=[tree.get('/K')] if tree else []
    while pending:
        item=pending.pop()
        if isinstance(item,IndirectObject):
            key=(item.idnum,item.generation)
            if key in seen: continue
            seen.add(key);item=item.get_object()
        if isinstance(item,ArrayObject):
            pending.extend(item)
        elif isinstance(item,DictionaryObject):
            nodes+=1
            if nodes>250000: raise ValueError('Structure tree exceeds inspection limit')
            if item.get('/S'): roles[str(item['/S'])]+=1
            if item.get('/S')=='/Figure' and item.get('/Alt') is not None: alt_texts.append(str(item['/Alt']))
            if '/K' in item: pending.append(item.raw_get('/K'))
    parent=tree.get('/ParentTree') if tree else None
    parent_keys=set(); pending=[parent] if parent else []; visited=set()
    while pending:
        item=pending.pop()
        if isinstance(item,IndirectObject):
            key=(item.idnum,item.generation)
            if key in visited: continue
            visited.add(key);item=item.get_object()
        if isinstance(item,DictionaryObject):
            numbers=item.get('/Nums',[])
            if len(numbers)%2: raise ValueError('Invalid parent number tree')
            parent_keys.update(int(numbers[i]) for i in range(0,len(numbers),2))
            pending.extend(item.get('/Kids',[]))
        if len(visited)>250000: raise ValueError('Parent tree exceeds inspection limit')
    pages=[p.get('/StructParents') for p in reader.pages]
    checks={'tag_marked':bool(marked),'tag_structure_tree':bool(tree and roles),
            'tag_page_parent_keys':bool(pages) and all(k is not None and int(k) in parent_keys for k in pages) and len(set(pages))==len(pages),
            'tag_document_language':bool(root.get('/Lang')),
            'tag_document_title':bool(reader.metadata and reader.metadata.title),
            'tag_semantic_heading':any(k in roles for k in ('/H','/H1','/H2'))}
    return {'checks':checks,'role_counts':dict(roles),'figure_alt_texts':alt_texts,'note':'Basic tag-tree and page-parent checks only; not reading-order validation or PDF/UA/PDF/A certification.'}


def semantic_roles(documents, role_counts):
    """Require structural PDF roles for projected lists and tables when present."""
    from .pdf_audit import walk
    nodes=[n for doc in documents for body in doc['bodies'] for n in walk(body['nodes'])]
    checks={}
    if any(n['kind']=='list' and n.get('items') for n in nodes):
        checks['tag_list_roles']=all(role_counts.get(r,0)>0 for r in ('/L','/LI'))
    if any(n['kind']=='table' for n in nodes):
        checks['tag_table_roles']=all(role_counts.get(r,0)>0 for r in ('/Table','/TR','/TD'))
    if any(n['kind']=='table' and any(c['y']==0 for c in n['cells']) and all(c['header'] and c['h']==1 for c in n['cells'] if c['y']==0) and sum(c['w'] for c in n['cells'] if c['y']==0)==n['columns'] for n in nodes):
        checks['tag_simple_table_header']=role_counts.get('/TH',0)>0
    return checks


def image_semantics(documents, tags):
    """Require source-supplied descriptions in actual figure tags.

    This is a count-aware sanity gate, not a proof of exact MCID associations,
    reading order, or the quality of source-authored descriptions.
    """
    import unicodedata
    from .image_layout import image_occurrences
    def label(v):
        """Normalize source image descriptions for count-aware figure-tag matching."""
        return unicodedata.normalize('NFC',v).replace('\u200b','').strip()
    occurrences=list(image_occurrences(documents))
    if not occurrences:return {}
    expected=Counter(label(n['source_alt']) for n,_ in occurrences if n.get('source_alt') and label(n['source_alt']))
    actual=Counter(label(v) for v in tags.get('figure_alt_texts',[]) if label(v))
    return {'tag_image_descriptions':{'pass':all(actual[k]>=v for k,v in expected.items()),'expected_descriptions':sum(expected.values()),'actual_descriptions':sum(actual.values())},
            'tag_image_roles':{'pass':tags['role_counts'].get('/Figure',0)>=sum(expected.values()),'expected_described_figures':sum(expected.values()),'figure_tags':tags['role_counts'].get('/Figure',0)}}
