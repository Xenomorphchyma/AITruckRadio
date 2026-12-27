from __future__ import annotations

import copy
import json
from pathlib import Path
from unittest.mock import Mock

import pytest

from ai_truck_radio_app import config, panel
from ai_truck_radio_app.config import DEFAULT_CONFIG, load_config, normalize_config
from ai_truck_radio_app.settings_profiles import SettingsProfileStore, profile_safe_keys
from ai_truck_radio_app.settings_schema import settings_schema, validate_setting_updates


def test_defaults_are_already_current_and_not_shared() -> None:
    cfg = normalize_config({})
    assert cfg == DEFAULT_CONFIG
    assert cfg["omnivoice_device"] == "auto"
    assert normalize_config({"omnivoice_device": "cuda:0"})["omnivoice_device"] == "cuda:0"
    assert validate_setting_updates(cfg) == cfg
    cfg["hosts"][0]["aliases"].append("test")
    cfg["tts_fallback_chain"].clear()
    assert "test" not in DEFAULT_CONFIG["hosts"][0]["aliases"]
    assert DEFAULT_CONFIG["tts_fallback_chain"]


def test_old_migrations_preserve_explicit_runtime_choices() -> None:
    choices = {
        "omnivoice_device": "cpu", "omnivoice_mode": "design", "omnivoice_persistent_worker": False,
        "omnivoice_python": "external/python.exe", "omnivoice_hf_home": "external/models",
        "tts_fallback_chain": ["sapi"], "lm_timeout_sec": 30, "lm_max_tokens": 400,
        "lm_append_no_think": True, "reference_asr_device": "auto", "reference_asr_keep_model_loaded": True,
        "radio_director_profile_version": 9, "custom_setting": {"user_value": 1},
    }
    original = dict(choices, omnivoice_core_profile_version=0, radio_panel_profile_version=0)
    cfg = normalize_config(original)
    assert {key: cfg[key] for key in choices} == choices
    assert original["omnivoice_core_profile_version"] == 0
    assert cfg["omnivoice_core_profile_version"] == DEFAULT_CONFIG["omnivoice_core_profile_version"]
    assert cfg["radio_panel_profile_version"] == DEFAULT_CONFIG["radio_panel_profile_version"]
    assert normalize_config(cfg) == cfg


@pytest.mark.parametrize("index", [0, 1])
def test_single_host_round_trip_keeps_name_voice_and_zero_weight(index: int) -> None:
    host = copy.deepcopy(DEFAULT_CONFIG["hosts"][index])
    host.update(air_weight=0, persona="Мой стиль", omnivoice_mode="design", other_voice_option=False)
    cfg = normalize_config({"hosts": [host]})
    assert cfg["hosts"] == [host]
    assert normalize_config(cfg)["hosts"] == [host]


@pytest.mark.parametrize("backend", ["silero", "qwen3_tts", "qwen3-tts", "f5", "f5_tts"])
def test_retired_backends_migrate_to_the_configured_fallback(backend: str) -> None:
    cfg = normalize_config({
        "tts_backend": backend, "tts_fallback_chain": ["silero", "qwen3", "sapi", "piper"],
        "silero_model": "old", "f5_tts_ref_audio": "legacy.wav", "qwen3_tts_instruct": "old",
        "hosts": [{"name": "Ирина", "qwen3_tts_instruct_variants": ["old"], "omnivoice_ref_audio": "mine.wav"}],
        "host_active_count_max": 3, "host_multi_chance": 0, "tts_dialogue_pause_ms": 180,
    })
    assert cfg["tts_backend"] == "sapi"
    assert cfg["tts_fallback_chain"] == ["sapi", "piper"]
    assert cfg["hosts"][0]["omnivoice_ref_audio"] == "mine.wav"
    assert cfg["host_regular_count_max"] == 3
    assert cfg["host_regular_multi_chance"] == 0
    assert "tts_dialogue_pause_ms" not in cfg
    for section in (cfg, cfg["hosts"][0], settings_schema()):
        assert not any(key.startswith(("silero_", "f5_tts_", "qwen3_tts_")) for key in section)
    assert normalize_config({"tts_backend": backend, "tts_fallback_enabled": False})["tts_backend"] == "none"


def test_load_config_preserves_previous_backup_and_skips_second_write(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(config, "BASE_DIR", tmp_path)
    path = tmp_path / "custom.json"
    data = b'{"omnivoice_device":"cpu","silero_model":"old"}'
    path.write_bytes(data)
    first = tmp_path / "custom.pre-migration.json"
    first.write_bytes(b"keep me")
    cfg = load_config(path)
    assert first.read_bytes() == b"keep me"
    assert (tmp_path / "custom.pre-migration-2.json").read_bytes() == data
    assert cfg["omnivoice_device"] == "cpu"
    assert "silero_model" not in cfg
    assert json.loads(path.read_text("utf-8")) == cfg

    monkeypatch.setattr(config, "CONFIG_PATH", path)
    writer = Mock()
    monkeypatch.setattr(config, "save_json", writer)
    assert load_config() == cfg
    writer.assert_not_called()


def test_config_write_failure_does_not_reset_good_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "custom.json"
    original = b'{"tts_backend":"sapi"}'
    path.write_bytes(original)
    writer = Mock(side_effect=PermissionError("read only"))
    monkeypatch.setattr(config, "save_json", writer)
    with pytest.raises(PermissionError):
        load_config(path)
    writer.assert_called_once()
    assert path.read_bytes() == original
    assert not list(tmp_path.glob("*.broken*.json"))


def test_profile_restores_numeric_token_limits_and_excludes_credentials(tmp_path: Path) -> None:
    defaults = {**DEFAULT_CONFIG, "api_token": "", "secret_max_tokens": 0, "user_max_tokens": ""}
    limits = {key: value + 10 for key, value in DEFAULT_CONFIG.items() if key.endswith("_max_tokens")}
    assert "lm_max_tokens" in limits
    assert not profile_safe_keys(defaults).intersection({"api_token", "secret_max_tokens", "user_max_tokens"})
    profiles = SettingsProfileStore(tmp_path / "profiles.json", defaults)
    profile = profiles.create("Тестовые лимиты", {**defaults, **limits})
    restored = profiles.settings_for_apply(profile["id"])
    assert {key: restored[key] for key in limits} == limits
    assert not any(key.endswith("_profile_version") for key in restored)


def test_panel_has_one_host_data_source_and_only_applicable_asr_controls(monkeypatch: pytest.MonkeyPatch) -> None:
    render = Mock(return_value="")
    monkeypatch.setattr(panel, "render_panel_v2", render)
    panel.render_panel(object(), DEFAULT_CONFIG, {}, DEFAULT_CONFIG, "Radio", "test")
    data = render.call_args.kwargs
    assert "checkbox_keys" not in data
    assert "hosts_json" not in data["settings"]["hosts"]
    voice = data["settings"]["voice"]
    assert 'name="reference_asr_level"' in voice
    assert 'name="reference_asr_model"' not in voice
    assert 'name="reference_asr_review_enabled"' not in voice
    assert "large-v3-turbo" in voice
