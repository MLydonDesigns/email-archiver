# SPDX-License-Identifier: AGPL-3.0-only
"""Tests use synthetic data, never the user's private sender aliases."""
import pytest
from archiver import config


@pytest.fixture(autouse=True)
def synthetic_configuration(monkeypatch):
    monkeypatch.setattr(config, 'SHOW_PROGRESS', False)
    monkeypatch.setattr(config, 'SENDER_ALIASES', {})
    monkeypatch.setattr(config, 'TYPST_FONT_DIR', None)
    monkeypatch.setattr(config, 'HISTORICAL_EQUIVALENCE_POLICY', 'legacy')
    monkeypatch.setattr(config, 'HISTORICAL_TIMEZONE', None)
    monkeypatch.setattr(config, 'AUTHORIZE_CONFIG_REBUILD', False)
    monkeypatch.setattr(config, 'SIGNATURE_IMAGE_MODE', 'list')
    monkeypatch.setattr(config, 'ACRONYMS', {'RFI', 'HR', 'FAQ', 'PDF', 'MOU', 'MOA'})
    for name in ('SIGNATURE_IMAGE_ALT_TEXTS', 'SIGNATURE_IMAGE_SHA256',
                 'PRESERVE_MESSAGE_IDS', 'PRESERVE_SOURCE_SHA256',
                 'PRESERVE_SEGMENTS', 'MANUAL_OMIT_SEGMENTS'):
        monkeypatch.setattr(config, name, set())
    monkeypatch.setattr(config, 'MANUAL_OMIT_AUTHORIZATIONS', {})


@pytest.fixture
def mechanical_rendering(monkeypatch, request):
    """Exercise real preservation and transactions without claiming PDF conformance."""
    if request.node.get_closest_marker('native'):
        return
    from archiver.typst_rendering import pipeline, publication, native_master
    from .mechanical import MechanicalCompiler, _simulated_master, _simulated_master_audit
    monkeypatch.setattr(publication, 'TypstCompiler', lambda **kw: MechanicalCompiler(kw['font_dirs'][0]))
    monkeypatch.setattr(pipeline, '_compile_master', _simulated_master)
    monkeypatch.setattr(native_master, 'check_native_master', _simulated_master_audit)
    monkeypatch.setattr(pipeline, '_tag_checks', lambda *a: None)
