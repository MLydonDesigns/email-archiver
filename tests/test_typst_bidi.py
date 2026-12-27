# SPDX-License-Identifier: AGPL-3.0-only
"""Frozen native PDF controls and geometry / direction regressions."""
import copy
import json
import os
from pathlib import Path
import tempfile
import unittest
import pymupdf
from archiver.typst_rendering.bidi_audit import groups, has_rtl, reconstruct_split_rtl, line_text
from archiver.typst_rendering.pdf_audit import check_document, compact, document_text, ordered_match, passed, walk
from archiver.typst_rendering.tag_audit import audit_tags

HERE=Path(__file__).resolve().parent
CONTROLS=HERE/'controls'/'bidi'
NAMES=('reading-013','complete-013-001')


def control(name):
    return CONTROLS/(name+'.pdf'), json.loads((CONTROLS/(name+'.render.json')).read_text(encoding='utf8'))


def split_control():
    path,_=control(NAMES[0])
    with pymupdf.open(path) as pdf:
        page=pdf[0]
        lines=[l for b in page.get_text('dict')['blocks'] for l in b.get('lines',[])]
        matched=[g for g in groups(lines) if len(g)>1 and has_rtl(''.join(map(line_text,g)))]
        assert len(matched)==1
        return matched[0],page.get_texttrace()


class BidirectionalPDFTests(unittest.TestCase):
    def test_frozen_native_pdfs_pass_strict_order_and_exact_body(self):
        for name in NAMES:
            with self.subTest(name=name):
                path,model=control(name)
                r=check_document(path,model)
                self.assertTrue(passed(r),r['checks'])
                self.assertTrue(all(audit_tags(path)['checks'].values()))
                self.assertEqual(r['checks']['bidi_baseline_reconstruction']['split_baselines_reconstructed'],1)
                self.assertTrue(r['checks']['exact_rendered_body']['pass'])
                self.assertTrue(r['checks']['ordered_content']['pass'])

    def test_master_style_page_copy_uses_same_reconstruction(self):
        path,model=control(NAMES[0])
        with tempfile.TemporaryDirectory() as temp:
            destination=Path(temp)/'range.pdf'
            with pymupdf.open(path) as original, pymupdf.open() as part:
                part.insert_pdf(original);part.save(destination)
            self.assertTrue(passed(check_document(destination,model)))

    def test_geometry_reconstruction_independent_of_expected_text(self):
        lines,traces=split_control()
        value=reconstruct_split_rtl(lines,traces,compact)
        target='المبلغ $1.50، التاريخ 2025-01-14، البريد reader@example.test.'
        self.assertEqual(compact(value),compact(target))
        for wrong in [target.replace('$1.50','$150'),target.replace('2025-01-14','2025-14-01'),target.replace('reader@','other@'),target.replace('،','',1),target.replace('التاريخ','البريد',1)]:
            self.assertFalse(ordered_match(compact(value),[wrong])['pass'])

    def test_changed_trace_amount_cannot_pass_by_character_inventory(self):
        # Keep the exact same set of characters and physical intervals while
        # swapping two digits in the actual trace and extraction. A bag-of-
        # characters audit would miss this deliberately corrupted expression.
        lines,traces=split_control()
        ll,tt=copy.deepcopy((lines,traces))
        target='$1.50'; changed='$5.10'
        for l in ll:
            for span in l['spans']:
                if target in span['text']:span['text']=span['text'].replace(target,changed)
        for span in tt:
            if ''.join(chr(c[0]) for c in span['chars'])==target:
                span['chars']=[(ord(new),*old[1:]) for new,old in zip(changed,span['chars'])]
        rebuilt=reconstruct_split_rtl(ll,tt,compact)
        self.assertIsNotNone(rebuilt)
        from collections import Counter
        original=reconstruct_split_rtl(lines,traces,compact)
        self.assertEqual(Counter(compact(rebuilt)),Counter(compact(original)))
        self.assertNotEqual(compact(rebuilt),compact(original))
        self.assertFalse(ordered_match(compact(rebuilt),[original])['pass'])

    def test_ambiguous_geometry_and_embedding_rejected(self):
        lines,traces=split_control()
        self.assertIsNone(reconstruct_split_rtl(list(reversed(lines)),traces,compact))
        for mode in ('higher_level','missing_trace','duplicate_trace','different_baseline','rotated','overlap'):
            with self.subTest(mode=mode):
                ll,tt=copy.deepcopy((lines,traces))
                idx=next(i for i,t in enumerate(tt) if abs(t['chars'][0][2][1]-ll[0]['spans'][0]['origin'][1])<.1 and t['bidi_lvl']==1)
                if mode=='higher_level':tt[idx]['bidi_lvl']=2
                elif mode=='missing_trace':tt.pop(idx)
                elif mode=='duplicate_trace':tt.append(copy.deepcopy(tt[idx]))
                elif mode=='different_baseline':ll[1]['spans'][0]['origin']=(0,999)
                elif mode=='rotated':ll[1]['dir']=(0,1)
                elif mode=='overlap':ll[1]['bbox']=(ll[1]['bbox'][0],ll[1]['bbox'][1],ll[0]['bbox'][2],ll[1]['bbox'][3])
                self.assertIsNone(reconstruct_split_rtl(ll,tt,compact))

    def test_actual_pdf_rejects_changed_source_order_values_and_punctuation(self):
        path,model=control(NAMES[0])
        pairs=[('$2.75 ≠ $275','$275 ≠ $2.75'),('שלום עולם','עולם שלום'),('2025-01-14','2025-14-01'),('reader@example.test','other@example.test'),('،',';')]
        # The rendered model can split values into multiple nodes. Apply only
        # changes found in a single node and verify each negative is effective.
        for old,new in pairs:
            with self.subTest(old=old):
                bad=copy.deepcopy(model);changed=False
                for b in bad['bodies']:
                    for node in walk(b['nodes']):
                        if node['kind']=='text' and old in node['value']:
                            node['value']=node['value'].replace(old,new,1);changed=True;break
                    if changed:break
                self.assertTrue(changed,old)
                checks=check_document(path,bad)['checks']
                self.assertFalse(checks['exact_rendered_body']['pass'])
                self.assertFalse(checks['ordered_content']['pass'])

    def test_direction_notices_removed_only_for_supported_blocks(self):
        from archiver.typst_rendering.projection import HtmlProjection
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);assets=root/'assets';assets.mkdir()
            for html,warning in [('<p dir="rtl">مرحبا</p>',False),('<p dir="ltr">Text שלום</p>',False),('<div dir="rtl">مرحبا</div>',False),('<p dir="auto">Text</p>',True),('<p dir="rtl" hidden>Text</p>',True),('<p dir="rtl" style="display:none">Text</p>',True),('<p dir="rtl" style="direction:ltr">Text</p>',True),('<p dir="ltr" style="unicode-bidi:bidi-override">Text</p>',True),('<bdo dir="rtl">Text</bdo>',True)]:
                with self.subTest(html=html):
                    p=HtmlProjection(root,assets).project(html)
                    notices=[n for n in walk(p.nodes) if n['kind']=='review']
                    self.assertEqual(bool(notices),warning)
                    if not warning:
                        direction='rtl' if 'rtl' in html else 'ltr'
                        self.assertTrue(any(n.get('direction')==direction for n in walk(p.nodes)))
                        self.assertTrue(all(c['pass'] for c in p.source_checks.values()))

    @unittest.skipUnless(__import__('importlib').util.find_spec('typst'),'native Typst unavailable')
    def test_native_recompile_mixed_direction(self):
        """Run native template on the same synthetic body without stale notices."""
        import shutil
        from archiver.typst_rendering.compiler import TypstCompiler
        from archiver.typst_rendering.pipeline import TEMPLATES
        path,model=control(NAMES[0])
        # Remove only the two obsolete notices in the synthetic frozen model.
        def remove(nodes):
            result=[]
            for n in nodes:
                if n['kind']=='review' and n['value']=='Unsupported HTML visibility or direction attribute':continue
                n=copy.deepcopy(n)
                if 'children' in n:n['children']=remove(n['children'])
                result.append(n)
            return result
        for b in model['bodies']:b['nodes']=remove(b['nodes'])
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            for f in TEMPLATES.glob('*.typ'):shutil.copy2(f,root/f.name)
            (root/'document.json').write_text(json.dumps(model,ensure_ascii=False),encoding='utf8')
            for name in ('document.typ', 'record.typ'):
                shutil.copy2(Path(__file__).parent / 'controls/bidi' / name, root / name)
            from archiver.typst_rendering.fonts import load_font_lock
            TypstCompiler(timeout=120, font_dirs=(load_font_lock().directory,)).compile(root, 'document.typ', 'result.pdf')
            r=check_document(root/'result.pdf',model)
            self.assertTrue(passed(r),r['checks'])
            self.assertTrue(all(audit_tags(root/'result.pdf')['checks'].values()))
            with pymupdf.open(root/'result.pdf') as pdf:
                self.assertNotIn('Unsupported HTML visibility or direction attribute',document_text(pdf))
