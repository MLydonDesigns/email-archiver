"""Historical settings must be available to installed command-line users."""
import sys

import pytest

import email_archiver
from archiver import config


def test_cli_historical_settings_override_loaded_configuration(monkeypatch, tmp_path):
    seen = {}

    def build(path, **options):
        config.validate()
        seen.update(path=path, policy=config.HISTORICAL_EQUIVALENCE_POLICY,
                    timezone=config.HISTORICAL_TIMEZONE, **options)

    monkeypatch.setattr(email_archiver, 'build_archive', build)
    monkeypatch.setattr(sys, 'argv', ['email-archiver', str(tmp_path), '--historical-policy',
                                     'outlook-v1', '--historical-timezone', 'America/New_York'])
    assert email_archiver.main() == 0
    assert seen['policy'] == 'outlook-v1'
    assert seen['timezone'] == 'America/New_York'
    assert seen['path'] == tmp_path
    assert seen['authorize_config_rebuild'] is None


def test_cli_rejects_invalid_timezone_before_build(monkeypatch, tmp_path, capsys):
    from archiver.workflow import build_archive
    monkeypatch.setattr(email_archiver, 'build_archive', build_archive)
    monkeypatch.setattr(sys, 'argv', ['email-archiver', str(tmp_path), '--historical-policy',
                                     'outlook-v1', '--historical-timezone', 'Not/AZone'])
    assert email_archiver.main() == 2
    assert 'Invalid HISTORICAL_TIMEZONE' in capsys.readouterr().err
    assert not (tmp_path / 'outputs').exists()


def test_verify_rejects_build_interpretation_options(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, 'argv', ['email-archiver', '--verify', str(tmp_path),
                                     '--historical-policy', 'outlook-v1'])
    with pytest.raises(SystemExit) as exc:
        email_archiver.main()
    assert exc.value.code == 2


def test_cli_can_clear_loaded_timezone(monkeypatch, tmp_path):
    monkeypatch.setattr(config, 'HISTORICAL_EQUIVALENCE_POLICY', 'outlook-v1')
    monkeypatch.setattr(config, 'HISTORICAL_TIMEZONE', 'America/New_York')
    def build(path, **options):
        config.validate()
        assert config.HISTORICAL_TIMEZONE is None
        assert config.HISTORICAL_EQUIVALENCE_POLICY == 'legacy'
    monkeypatch.setattr(email_archiver, 'build_archive', build)
    monkeypatch.setattr(sys, 'argv', ['email-archiver', str(tmp_path), '--historical-policy',
                                     'legacy', '--no-historical-timezone'])
    assert email_archiver.main() == 0
