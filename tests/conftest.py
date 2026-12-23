# SPDX-License-Identifier: AGPL-3.0-only
"""Tests use synthetic data, never the user's private sender aliases."""
import pytest
from archiver import config


@pytest.fixture(autouse=True)
def synthetic_configuration(monkeypatch):
    monkeypatch.setattr(config, 'SHOW_PROGRESS', False)
    monkeypatch.setattr(config, 'SENDER_ALIASES', {})
    monkeypatch.setattr(config, 'SIGNATURE_IMAGE_MODE', 'list')
    monkeypatch.setattr(config, 'ACRONYMS', {'RFI', 'HR', 'FAQ', 'PDF', 'MOU', 'MOA'})
    for name in ('SIGNATURE_IMAGE_ALT_TEXTS', 'SIGNATURE_IMAGE_SHA256',
                 'PRESERVE_MESSAGE_IDS', 'PRESERVE_SOURCE_SHA256',
                 'PRESERVE_SEGMENTS', 'MANUAL_OMIT_SEGMENTS'):
        monkeypatch.setattr(config, name, set())
    monkeypatch.setattr(config, 'MANUAL_OMIT_AUTHORIZATIONS', {})
