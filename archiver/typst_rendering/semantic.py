# SPDX-License-Identifier: AGPL-3.0-only
"""Conservative rendering-only normalization; source projections stay authoritative."""
from copy import deepcopy
from collections import Counter

# These nodes already carry a block boundary; splitting an enclosing paragraph
# avoids an extra paragraph/container around them. Never distribute link or
# decoration wrappers across a block: that can change their documentary meaning.
BLOCKS={'paragraph','heading','quote','list','table','pre','plain','image','rule','review'}


def is_block(n):
    """Distinguish native block nodes from inline image occurrences."""
    return n['kind'] in BLOCKS and not (n['kind']=='image' and n.get('presentation',{}).get('mode')=='inline')


def normalize_document(doc):
    """Split redundant block wrappers and duplicate formatting on a copy of the source projection."""
    stats=Counter()
    def nodes(seq):
        """Normalize child nodes recursively without distributing protected formatting across unrelated blocks."""
        result=[]
        for original in seq:
            n=deepcopy(original)
            if 'children' in n:
                n['children']=nodes(n['children'])
            for key in ('items','cells'):
                for child in n.get(key,[]):
                    child['children']=nodes(child['children'])
            if n['kind']=='format':
                # Only discard an exactly duplicate, directly nested style.
                # Relative scripts and highlights can have cumulative semantics.
                if not set(n['style']) & {'script','background','underline','strike'}:
                    while (len(n['children'])==1 and n['children'][0]['kind']=='format'
                           and n['children'][0]['style']==n['style']):
                        n['children']=n['children'][0]['children'];stats['duplicate_format_wrappers']+=1
            if n['kind']=='paragraph' and any(is_block(c) for c in n['children']):
                pending=[]
                for child in n['children']:
                    if is_block(child):
                        if pending:
                            result.append({**n,'children':pending});pending=[]
                        result.append(child)
                    else:
                        pending.append(child)
                if pending:
                    result.append({**n,'children':pending})
                stats['paragraphs_with_block_children_split']+=1
                continue
            result.append(n)
        return result
    candidate=deepcopy(doc)
    for body in candidate['bodies']:
        body['nodes']=nodes(body['nodes'])
    return candidate,dict(stats)
