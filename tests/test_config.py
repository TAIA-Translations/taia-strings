"""Config precedence: flag > env var > `taia-strings.toml` > default."""

from __future__ import annotations

from argparse import Namespace

import pytest

from taia_strings.config import resolve_config
from taia_strings.errors import ConfigError


def _args(**overrides):
    base = dict(
        api_key=None,
        project=None,
        base_url=None,
        dir=None,
        source_locale=None,
        locale=None,
    )
    base.update(overrides)
    return Namespace(**base)


def test_base_url_precedence_flag_beats_env_beats_toml_beats_default(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "taia-strings.toml").write_text(
        'project_id = "toml-project"\nbase_url = "https://from-toml.example"\n',
        encoding="utf-8",
    )

    # default only
    monkeypatch.delenv("TAIA_BASE_URL", raising=False)
    cfg = resolve_config(_args(api_key="k", project="p"), {})
    assert cfg.base_url == "https://from-toml.example"  # toml beats default

    # env beats toml
    cfg = resolve_config(_args(api_key="k", project="p"), {"TAIA_BASE_URL": "https://from-env.example"})
    assert cfg.base_url == "https://from-env.example"

    # flag beats env and toml
    cfg = resolve_config(
        _args(api_key="k", project="p", base_url="https://from-flag.example"),
        {"TAIA_BASE_URL": "https://from-env.example"},
    )
    assert cfg.base_url == "https://from-flag.example"


def test_base_url_falls_back_to_hardcoded_default_with_nothing_set(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    cfg = resolve_config(_args(api_key="k", project="p"), {})
    assert cfg.base_url == "https://api.taia.io"


def test_project_id_precedence_flag_beats_env_beats_toml(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "taia-strings.toml").write_text('project_id = "toml-project"\n', encoding="utf-8")

    cfg = resolve_config(_args(api_key="k"), {})
    assert cfg.project_id == "toml-project"

    cfg = resolve_config(_args(api_key="k"), {"TAIA_PROJECT_ID": "env-project"})
    assert cfg.project_id == "env-project"

    cfg = resolve_config(
        _args(api_key="k", project="flag-project"), {"TAIA_PROJECT_ID": "env-project"}
    )
    assert cfg.project_id == "flag-project"


def test_api_key_precedence_flag_beats_env_beats_toml(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "taia-strings.toml").write_text(
        'project_id = "p"\napi_key = "toml-key"\n', encoding="utf-8"
    )

    cfg = resolve_config(_args(), {})
    assert cfg.api_key == "toml-key"

    cfg = resolve_config(_args(), {"TAIA_API_KEY": "env-key"})
    assert cfg.api_key == "env-key"

    cfg = resolve_config(_args(api_key="flag-key"), {"TAIA_API_KEY": "env-key"})
    assert cfg.api_key == "flag-key"


def test_missing_api_key_names_both_flag_and_env_var(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    with pytest.raises(ConfigError) as excinfo:
        resolve_config(_args(project="p"), {})
    message = str(excinfo.value)
    assert "--api-key" in message
    assert "TAIA_API_KEY" in message


def test_missing_project_id_error(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    with pytest.raises(ConfigError) as excinfo:
        resolve_config(_args(api_key="k"), {})
    message = str(excinfo.value)
    assert "--project" in message
    assert "TAIA_PROJECT_ID" in message


def test_toml_api_key_triggers_a_warning(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "taia-strings.toml").write_text(
        'project_id = "p"\napi_key = "toml-key"\n', encoding="utf-8"
    )
    resolve_config(_args(), {})
    captured = capsys.readouterr()
    assert "warning" in captured.err.lower()
    assert "taia-strings.toml" in captured.err


def test_toml_api_key_no_warning_when_overridden_by_flag(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "taia-strings.toml").write_text(
        'project_id = "p"\napi_key = "toml-key"\n', encoding="utf-8"
    )
    resolve_config(_args(api_key="flag-key"), {})
    captured = capsys.readouterr()
    assert "warning" not in captured.err.lower()


def test_locales_and_locale_map_come_from_toml(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "taia-strings.toml").write_text(
        'project_id = "p"\nlocales = ["sl", "de"]\n[locale_map]\n"pt-BR" = "pt"\n',
        encoding="utf-8",
    )
    cfg = resolve_config(_args(api_key="k"), {})
    assert cfg.locales == ("sl", "de")
    assert cfg.locale_map == {"pt-BR": "pt"}


def test_cli_locale_flag_overrides_toml_locales(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "taia-strings.toml").write_text(
        'project_id = "p"\nlocales = ["sl", "de"]\n', encoding="utf-8"
    )
    cfg = resolve_config(_args(api_key="k", locale=["fr"]), {})
    assert cfg.locales == ("fr",)
