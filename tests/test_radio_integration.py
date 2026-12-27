from __future__ import annotations

import io
import json
import sys
import wave
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

import ai_truck_radio
from ai_truck_radio_app import ref_voice, server
from ai_truck_radio_app.config import DEFAULT_CONFIG, save_json
from ai_truck_radio_app.engine import RadioEngine
from tools import set_voice_mode


def sample() -> bytes:
    data = io.BytesIO()
    with wave.open(data, "wb") as audio:
        audio.setparams((1, 2, 16000, 0, "NONE", ""))
        audio.writeframes(b"\x01\x00" * 16000)
    return data.getvalue()


@pytest.fixture
def upload(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(ref_voice, "BASE_DIR", tmp_path)
    folder = ref_voice.references_dir()
    (folder / "host_test_ref.wav").write_bytes(b"original")
    (folder / "host_test_ref.txt").write_text("old")
    cfg = {"hosts": [{"name": "test", "omnivoice_ref_audio": "references/host_test_ref.wav"}]}
    engine = SimpleNamespace(cfg=cfg, update_config=Mock(side_effect=cfg.update))
    handler_type = server.make_handler(engine, cfg)
    handler = handler_type.__new__(handler_type)
    handler.send_json = Mock()

    def send(**fields):
        form = {"target_type": "host", "asr_backend": "faster-whisper", "auto_transcribe": "true", **fields}
        files = {"audio": {"filename": "test.wav", "content": sample()}}
        monkeypatch.setattr(server, "parse_multipart", lambda _: (form, files))
        handler._do_post("/api/reference_voice/upload")
        args, kwargs = handler.send_json.call_args
        return kwargs.get("status", 200), args[0]

    yield engine, send
    assert (folder / "host_test_ref.wav").read_bytes() == b"original"
    assert (folder / "host_test_ref.txt").read_text() == "old"
    assert not list(folder.glob(".upload-*"))


@pytest.mark.parametrize("failure", ["asr", "invalid_text", "concurrent_edit", "save"])
def test_upload_failure_keeps_previous_reference_pair(upload, monkeypatch, failure):
    engine, send = upload

    def transcribe(*args, **kwargs):
        if failure == "concurrent_edit":
            engine.cfg["hosts"][0]["name"] = "updated"
        if failure == "asr":
            return "", False, "Ошибка ASR"
        return "!" if failure == "invalid_text" else "Хорошего пути всем!", True, ""

    monkeypatch.setattr(ref_voice, "transcribe_reference_audio", transcribe)
    if failure == "save":
        engine.update_config.side_effect = OSError("disk full")
    status, response = send()
    assert status == 400 and not response["ok"]
    assert engine.cfg["hosts"][0]["omnivoice_ref_audio"] == "references/host_test_ref.wav"
    assert len(list(ref_voice.references_dir().iterdir())) == 2
    assert engine.update_config.call_count == int(failure == "save")


def test_runtime_error_after_config_commit_keeps_the_published_files(tmp_path, upload):
    engine, send = upload

    def save_then_fail(changes):
        engine.cfg.update(changes)
        raise RuntimeError("runtime init failed")

    engine.update_config.side_effect = save_then_fail
    status, result = send(asr_backend="manual", manual_text="Отличной всем дороги!")
    assert status == 500 and "сохранён" in result["error"]
    audio = tmp_path / engine.cfg["hosts"][0]["omnivoice_ref_audio"]
    assert audio.read_bytes() == sample()
    assert audio.with_suffix(".txt").read_text(encoding="utf-8") == "Отличной всем дороги!"


@pytest.mark.parametrize("target", ["host", "guest"])
def test_upload_publishes_complete_unique_pair(tmp_path, upload, target):
    engine, send = upload
    text = "Сегодня отличный день для поездки."
    files = set()
    for _ in range(2):
        status, result = send(target_type=target, asr_backend="manual", manual_text=text)
        assert status == 200 and result["ok"] and not result["asr_ok"]
        audio, transcript = result["ref_audio"], result["ref_text_file"]
        assert Path(audio).with_suffix(".txt").as_posix() == transcript
        assert (tmp_path / audio).read_bytes() == sample()
        assert (tmp_path / transcript).read_text(encoding="utf-8") == text
        files.update([audio, transcript])
        if target == "host":
            assert engine.cfg["hosts"][0]["omnivoice_ref_audio"] == audio
            assert engine.cfg["hosts"][0]["omnivoice_ref_text"] == text
        else:
            assert engine.cfg["guest_ref_audio"] == audio
            assert engine.cfg["guest_ref_text"] == transcript
    assert len(files) == 4 and all((tmp_path / file).is_file() for file in files)


def test_station_cache_and_panel_edits_stay_in_alternative_config(tmp_path, monkeypatch):
    live, path = tmp_path / "live.json", tmp_path / "test/config.json"
    cache = tmp_path / "data"
    live.write_text("{}")
    monkeypatch.setattr(ai_truck_radio, "CONFIG_PATH", live)
    with pytest.raises(ValueError, match="--config"):
        ai_truck_radio.load_station_config(live, cache)
    save_json(path, {"music_dir": str(tmp_path / "music"), "tts_backend": "none", "lm_enabled": False})
    cfg = ai_truck_radio.load_station_config(path, cache)
    for key, default in DEFAULT_CONFIG.items():
        if isinstance(default, str) and default.startswith("cache/"):
            assert Path(cfg[key]).is_relative_to(cache)
    history = cfg["entertainment_history_file"]
    engine = RadioEngine(cfg, config_path=path)
    try:
        engine.update_config(server.parse_settings_form({"entertainment_history_file": history, "port": "8768"}, cfg))
        with pytest.raises(ValueError):
            server.parse_settings_form({"entertainment_history_file": str(tmp_path / "other.json")}, cfg)
        stored = json.loads(path.read_bytes())
        assert stored["port"] == 8768 and stored["entertainment_history_file"] == history
        assert live.read_text() == "{}"
    finally:
        engine.stop()


def test_reuse_only_changes_voice_environment_and_backend(tmp_path, monkeypatch):
    monkeypatch.setattr(set_voice_mode, "ROOT", tmp_path)
    python = tmp_path / DEFAULT_CONFIG["omnivoice_python"]
    python.parent.mkdir(parents=True)
    python.touch()
    path = tmp_path / "radio.json"
    cfg = {"hosts": [{"name": "Один"}], "lm_model": "custom", "omnivoice_model": "custom",
           "omnivoice_device": "cpu", "omnivoice_mode": "design", "omnivoice_steps": 8}
    save_json(path, {**cfg, "tts_backend": "none", "omnivoice_python": "old"})
    set_voice_mode.select_voice(path, "omnivoice", reuse=True)
    stored = json.loads(path.read_bytes())
    assert stored["tts_backend"] == "omnivoice" and stored["omnivoice_python"] == DEFAULT_CONFIG["omnivoice_python"]
    assert all(stored[key] == value for key, value in cfg.items())
    set_voice_mode.select_voice(path, "piper")
    assert json.loads(path.read_bytes()) == {**stored, "tts_backend": "piper"}


@pytest.mark.parametrize("option,expects_line", [("--print-stream-url", False), ("--print-ets2-line", True)])
def test_cli_stream_descriptor(tmp_path, monkeypatch, capsys, option, expects_line):
    path = tmp_path / "radio.json"
    save_json(path, {"port": 9012})
    monkeypatch.setattr(sys, "argv", ["radio", "--config", str(path), option])
    assert ai_truck_radio.main() == 0
    output = capsys.readouterr().out
    assert "http://127.0.0.1:9012/stream.mp3" in output
    assert ("stream_data[" in output) is expects_line
