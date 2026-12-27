# SPDX-License-Identifier: AGPL-3.0-only
"""Check actual baseline spacing without changing the message body style."""
from importlib.util import find_spec
import shutil

import pymupdf
import pytest

from archiver.typst_rendering.compiler import TypstCompiler
from archiver.typst_rendering.fonts import load_font_lock
from archiver.typst_rendering.pipeline import TEMPLATES


@pytest.mark.skipif(find_spec('typst') is None, reason='native Typst binding required')
def test_native_metadata_line_spacing(tmp_path):
    shutil.copyfile(TEMPLATES / 'style.typ', tmp_path / 'style.typ')
    (tmp_path / 'spacing.typ').write_text(r'''#import "style.typ": archive-style, fields
#show: archive-style.with("SPACING")
#fields((("Field A", "MetadataAlpha"), ("Field B", "MetadataBeta"),
  ("Field C", "MetadataGamma")), compact: true)
#par[BodyAlpha \ BodyBeta]
''', encoding='utf-8')
    compiler = TypstCompiler(font_dirs=(load_font_lock().directory,))
    compiler.compile(tmp_path, 'spacing.typ', 'spacing.pdf')
    with pymupdf.open(tmp_path / 'spacing.pdf') as pdf:
        assert len(pdf) == 1
        positions = {span['text'].strip(): span['origin'][1]
                     for block in pdf[0].get_text('dict')['blocks']
                     for line in block.get('lines', ()) for span in line['spans']}
    for first, second in (('MetadataAlpha', 'MetadataBeta'), ('MetadataBeta', 'MetadataGamma')):
        assert positions[second] - positions[first] == pytest.approx(14.25, abs=1.0)
    # The qualified 11 pt body used a 13.5 pt baseline interval.
    assert positions['BodyBeta'] - positions['BodyAlpha'] == pytest.approx(13.5, abs=0.5)
