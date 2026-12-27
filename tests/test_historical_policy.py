# SPDX-License-Identifier: AGPL-3.0-only
"""Characterize the opt-in historical evidence rules and authorization boundary."""
from datetime import datetime
from types import SimpleNamespace
import json

from bs4 import BeautifulSoup
import pytest

from archiver import config
from archiver.historical_policy import authorized_offset, historical_recipients, benign_direction, benign_office_comments
from archiver.workflow import build_archive
from .helpers import retained_view, chain, manifest


@pytest.mark.parametrize('wall,utc,offset,expected', [
    ('2026-10-09T16:30', '2026-10-09T20:30:00+00:00', -240, True),
    ('2026-11-06T13:53', '2026-11-06T18:52:34+00:00', -300, True),
    ('2026-10-09T16:30', '2026-10-09T20:30:00+00:00', -300, False),
    ('2026-11-01T01:30', '2026-11-01T05:30:00+00:00', -240, False),
    ('2026-03-08T02:30', '2026-03-08T07:30:00+00:00', -300, False),
])
def test_authorized_timezone_is_narrow(wall, utc, offset, expected):
    attr = SimpleNamespace(sent=datetime.fromisoformat(wall), timezone_explicit=False)
    assert authorized_offset(attr, {'date_utc': utc}, [offset], 'America/New_York') is expected
    assert not authorized_offset(attr, {'date_utc': utc}, [offset], None)
    attr.timezone_explicit = True
    assert not authorized_offset(attr, {'date_utc': utc}, [offset], 'America/New_York')


from importlib.util import find_spec
pytestmark = pytest.mark.usefixtures("mechanical_rendering")


def test_outlook_recipients_preserve_addresses_and_names():
    assert historical_recipients('Example, Alice <alice@example.test>; Example, Bob <bob@example.test>') == [
        ('Example, Alice', 'alice@example.test'), ('Example, Bob', 'bob@example.test')]
    assert historical_recipients('alice@example.test<mailto:alice@example.test>') == [('', 'alice@example.test')]
    assert historical_recipients('alice@example.test<mailto:bob@example.test>') is None
    assert historical_recipients('"Unclosed <alice@example.test>') is None
    assert historical_recipients('Alice <changed@example.test>') != historical_recipients('Alice <alice@example.test>')


@pytest.mark.parametrize('markup,expected', [
    ('<p dir="auto">Text</p>', True), ('<p dir="ltr">Text</p>', True),
    ('<p dir="ltr">שלום</p>', False), ('<p dir="ltr">A\u202eB</p>', False),
    ('<p dir="ltr" style="direction:rtl">Text</p>', False),
    ('<p dir="ltr"><bdo dir="ltr">Text</bdo></p>', False),
])
def test_direction_exception_remains_conservative(markup, expected):
    assert benign_direction(BeautifulSoup(markup, 'html.parser').p) is expected


def test_office_comment_exception_does_not_hide_conditional_content():
    comment = '<!--[if gte mso 9]><xml><o:shapedefaults v:ext="edit" spidmax="1026"/></xml><![endif]-->'
    assert benign_office_comments(BeautifulSoup(f'<head>{comment}</head>', 'html.parser'))
    assert not benign_office_comments(BeautifulSoup(f'<body>{comment}</body>', 'html.parser'))
    assert not benign_office_comments(BeautifulSoup(f'<head>{comment}<!--[if mso]>Content<![endif]--></head>', 'html.parser'))


def test_policy_and_timezone_validation(monkeypatch):
    monkeypatch.setattr(config, 'HISTORICAL_EQUIVALENCE_POLICY', 'legacy')
    monkeypatch.setattr(config, 'HISTORICAL_TIMEZONE', 'America/New_York')
    with pytest.raises(ValueError, match='requires outlook-v1'):
        config.validate()
    monkeypatch.setattr(config, 'HISTORICAL_EQUIVALENCE_POLICY', 'outlook-v1')
    monkeypatch.setattr(config, 'HISTORICAL_TIMEZONE', 'Not/AZone')
    with pytest.raises(ValueError, match='Invalid HISTORICAL_TIMEZONE'):
        config.validate()


def test_policy_change_requires_existing_rebuild_authority(tmp_path, monkeypatch):
    monkeypatch.setattr(config, 'HISTORICAL_EQUIVALENCE_POLICY', 'legacy')
    monkeypatch.setattr(config, 'HISTORICAL_TIMEZONE', None)
    chain(tmp_path)
    options = {}
    archive = build_archive(tmp_path, **options)
    original = (archive / 'manifest.json').read_bytes()
    monkeypatch.setattr(config, 'HISTORICAL_EQUIVALENCE_POLICY', 'outlook-v1')
    monkeypatch.setattr(config, 'HISTORICAL_TIMEZONE', 'America/New_York')
    with pytest.raises(ValueError, match='HISTORICAL_'):
        build_archive(tmp_path, **options)
    assert (archive / 'manifest.json').read_bytes() == original
    archive = build_archive(tmp_path, authorize_config_rebuild=True, **options)
    rebuilt = manifest(archive)
    assert rebuilt['settings']['historical_timezone'] == 'America/New_York'
    assert rebuilt['settings']['historical_equivalence_policy'] == 'outlook-v1'
    assert {r['sha256']:r['sequence'] for r in rebuilt['messages']} == {
        r['sha256']:r['sequence'] for r in json.loads(original)['messages']}
    assert (tmp_path / 'outputs-0001' / 'manifest.json').read_bytes() == original


def test_naive_history_requires_explicit_reviewed_timezone(tmp_path, monkeypatch):
    from .helpers import message
    from archiver.storage import verify_archive

    message(tmp_path / 'one.eml')
    message(tmp_path / 'two.eml', day=2, identifier='second', reply='first',
            body='Reply.\n\nOn Wed, Jan 1, 2025 at 7:00 AM Alice Example <alice@example.test> wrote:\n> Original statement.')
    monkeypatch.setattr(config, 'HISTORICAL_EQUIVALENCE_POLICY', 'outlook-v1')
    monkeypatch.setattr(config, 'HISTORICAL_TIMEZONE', None)
    root = build_archive(tmp_path)
    first = manifest(root)
    assert first['omission_count'] == 0
    assert first['uncertain_count'] == 1

    monkeypatch.setattr(config, 'HISTORICAL_TIMEZONE', 'America/New_York')
    with pytest.raises(ValueError, match='HISTORICAL_TIMEZONE'):
        build_archive(tmp_path)
    build_archive(tmp_path, authorize_config_rebuild=True)
    qualified = manifest(root)
    assert qualified['omission_count'] == 1
    assert qualified['uncertain_count'] == 0
    assert qualified['settings']['historical_timezone'] == 'America/New_York'
    monkeypatch.setattr(config, 'HISTORICAL_EQUIVALENCE_POLICY', 'legacy')
    monkeypatch.setattr(config, 'HISTORICAL_TIMEZONE', None)
    assert verify_archive(root)
