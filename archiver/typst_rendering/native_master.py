# SPDX-License-Identifier: AGPL-3.0-only
"""Native master inspection, without rewriting the delivered tagged PDF."""
from pathlib import Path
from tempfile import TemporaryDirectory
import pymupdf
from .pdf_audit import compact, ordered_match, layout_violations, check_document, passed


def ranges_from_outline(path: Path, records: list[dict]) -> list[dict]:
    """Derive record page ranges from the actual native PDF outline; reject unexpected titles or order."""
    with pymupdf.open(path) as pdf:
        toc=[t for t in pdf.get_toc() if t[0]==1]
        titles=['Chronological Correspondence',*['Email '+r['sequence']+' | '+r['subject'] for r in records]]
        if len(toc)!=len(titles) or any(compact(t[1])!=compact(title) for t,title in zip(toc,titles)):
            raise ValueError('Native master outline does not match ordered record subjects')
        starts=[t[2] for t in toc]
        if starts[0]!=1 or any(a>=b for a,b in zip(starts,starts[1:])) or starts[-1]>len(pdf):
            raise ValueError('Native master record start pages are not distinct and ordered')
        return [{**r,'start':start,'end':end-1} for r,start,end in zip(records,starts[1:],starts[2:]+[len(pdf)+1])]


def check_native_master(path: Path, ranges: list[dict], documents: list[dict], assets: Path) -> dict:
    """Audit the index, physical page ranges and each rendered body without changing the delivered PDF."""
    actual=ranges_from_outline(path,ranges)
    if not ranges: raise ValueError('Native master requires records')
    with pymupdf.open(path) as pdf, TemporaryDirectory() as tmp:
        idx_count=ranges[0]['start']-1
        index_text=''.join(pdf[i].get_text() for i in range(idx_count))
        links=[(i,l) for i in range(idx_count) for l in pdf[i].get_links() if l.get('kind')==pymupdf.LINK_GOTO]
        # Check each sequence label and its destination together, not just a bag of target pages.
        index_links=all(any(l.get('page')==r['start']-1 and compact(pdf[i].get_textbox(l['from']))==compact(r['sequence']) for i,l in links) for r in ranges)
        checks={'native_ranges':actual==ranges,'index_rows':ordered_match(compact(index_text),[v for r in ranges for v in (r['sequence'],r['date'],r['sender'],r['subject'],str(r['start']) if r['start']==r['end'] else f"{r['start']}–{r['end']}")]),
                'index_link_destinations':index_links,'continuous_page_numbers':all(compact(f'Page {i} of {len(pdf)}') in compact(p.get_text()) for i,p in enumerate(pdf,1)),
                'no_blank_body_pages':all(bool(p.get_textbox(pymupdf.Rect(0,76,p.rect.width,p.rect.height-70)).strip()) for p in pdf),
                'text_bounds':not layout_violations(pdf),'letter_page_size':all(abs(p.rect.width-612)<.1 and abs(p.rect.height-792)<.1 for p in pdf)}
        body_results={}
        provenance_pages=[]
        for r,doc in zip(ranges,documents,strict=True):
            a,b=r['start']-1,r['end']-1
            # Inspect a temporary page-range copy solely for text/geometry. Never publish it.
            with pymupdf.open() as part:
                part.insert_pdf(pdf,from_page=a,to_page=b)
                temp=Path(tmp)/'part.pdf';part.save(temp)
            result=check_document(temp,doc,assets)
            result['checks'].pop('local_page_numbers') # volume numbering checked above
            start_text=pdf[a].get_textbox(pymupdf.Rect(0,76,pdf[a].rect.width,270))
            result['checks']['record_starts_on_new_page']=compact(start_text).startswith(compact('CONDENSED CORRESPONDENCE RECORD'+'Email '+doc['sequence']+' | '+doc['subject']))
            body_results[r['sequence']]=result['checks']
            provenance_pages.extend(a + local for local in result['provenance_only_continuation_pages'])
            temp.unlink()
        checks['record_documentary_checks']=all(passed({'checks':r}) for r in body_results.values())
        return {'pages':len(pdf),'checks':checks,'ranges':ranges,'record_checks':body_results,'provenance_only_continuation_pages':provenance_pages}
