# SPDX-License-Identifier: AGPL-3.0-only
"""Optional differential test against an unmodified original script.

Set ARCHIVER_BASELINE to the original email_archiver.py path before pytest.
The baseline is intentionally not included in the public repository.
"""
import importlib.util
import json
import os
import shutil
import sys
from pathlib import Path

import pytest
from pypdf import PdfReader

import email_archiver as archive
from archiver import workflow
from .helpers import chain, message


@pytest.fixture
def original(monkeypatch):
    path = os.environ.get('ARCHIVER_BASELINE')
    if not path:
        pytest.skip('Set ARCHIVER_BASELINE to run differential checks')
    spec = importlib.util.spec_from_file_location('original_archiver_reference', path)
    if spec is None or spec.loader is None:
        pytest.fail(f'Cannot load baseline: {path}')
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, module)
    spec.loader.exec_module(module)
    module.SHOW_PROGRESS = False
    # The intentional privacy change is excluded from the semantic comparison.
    module.SENDER_ALIASES = dict(archive.SENDER_ALIASES)
    module.SIGNATURE_IMAGE_MODE = archive.SIGNATURE_IMAGE_MODE
    module.ACRONYMS = set(archive.ACRONYMS)
    monkeypatch.setattr(archive, 'SHOW_PROGRESS', False)
    return module


def pdf_semantics(path):
    reader = PdfReader(path)
    return ([page.extract_text() for page in reader.pages], reader.outline and [item.title for item in reader.outline if hasattr(item, 'title')], archive.pdf_view(path))


def inventory(root):
    verification = Path(archive.SUPPORT_DIR) / 'Verification'
    return {p.relative_to(root).as_posix(): p for p in root.rglob('*') if p.is_file()
            and p.name != 'manifest.json' and p.relative_to(root) not in {verification / 'converter.py', verification / 'effective_config.json', verification / 'runtime_environment.json', verification / 'LICENSE', verification / 'requirements.txt'}
            and not p.relative_to(root).is_relative_to(verification / 'archiver')}


@pytest.mark.parametrize('mode,compile_pdfs', [('both', False), ('both', True),
                                               ('individual', False), ('full', False)])
def test_differential_outputs(tmp_path, monkeypatch, original, mode, compile_pdfs):
    if compile_pdfs and not shutil.which('xelatex'):
        pytest.skip('XeLaTeX unavailable')
    baseline_input, revised_input = tmp_path / 'baseline', tmp_path / 'revised'
    baseline_input.mkdir()
    revised_input.mkdir()
    chain(baseline_input)
    message(baseline_input / 'three.eml', day=3, identifier='third', attachment=True)
    for path in baseline_input.glob('*.eml'):
        shutil.copyfile(path, revised_input / path.name)
    stamp = '2025-02-03T04:05:06Z'
    original.utc_now = lambda: stamp
    monkeypatch.setattr(workflow, 'utc_now', lambda: stamp)
    old = original.build_archive(baseline_input, mode=mode, compile_pdfs=compile_pdfs)
    new = archive.build_archive(revised_input, mode=mode, compile_pdfs=compile_pdfs)
    old_manifest = json.loads((old / 'manifest.json').read_text())
    new_manifest = json.loads((new / 'manifest.json').read_text())
    # Check all stable manifest fields, including every message, decision,
    # provenance field, warning, path and page reference. Only the file
    # inventory is checked separately to account for the new snapshot.
    old_manifest.pop('files')
    new_manifest.pop('files')
    for old_row, new_row in zip(old_manifest['messages'], new_manifest['messages']):
        if 'render_audit' in new_row:
            new_audit = new_row['render_audit']
            assert new_audit.pop('blocking_issues') == []
            assert new_audit.pop('text_comparison') == ('match' if compile_pdfs else 'not_checked')
            # The corrected normalization counts meaningful punctuation and
            # spacing as well; the earlier count included only alphanumerics.
            assert new_audit.pop('glyphs_checked') >= old_row['render_audit'].pop('glyphs_checked')
    assert old_manifest == new_manifest
    left, right = inventory(old), inventory(new)
    assert left.keys() == right.keys()
    for relative, path in left.items():
        if path.suffix == '.pdf':
            assert pdf_semantics(path) == pdf_semantics(right[relative]), relative
        elif path.suffix != '.log':
            assert path.read_bytes() == right[relative].read_bytes(), relative
    assert archive.verify_archive(old)
    assert archive.verify_archive(new)
    # Old current-layout archives remain verifiable. Rebuilding with unknown
    # effective settings now requires explicit authorization.
    old_bytes = (old / 'manifest.json').read_bytes()
    with pytest.raises(ValueError, match='REBUILD_UNCHANGED=True'):
        archive.build_archive(baseline_input, mode=mode, compile_pdfs=compile_pdfs)
    assert (old / 'manifest.json').read_bytes() == old_bytes
