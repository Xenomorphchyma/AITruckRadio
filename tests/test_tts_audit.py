from __future__ import annotations

import io
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

import ai_truck_radio_app.tts as tts_module
from ai_truck_radio_app.tts import TTS
from tools import omnivoice_render, omnivoice_worker


def make_tts(tmp_path: Path, **overrides) -> TTS:
    return TTS({
        "cache_dir": str(tmp_path / "cache"),
        "tts_backend": "omnivoice",
        "omnivoice_python": sys.executable,
        "omnivoice_hf_hub_cache": str(tmp_path / "hub"),
        "omnivoice_mode": "design",
        "omnivoice_worker_job_timeout_sec": 3,
        "omnivoice_worker_start_timeout_sec": 3,
        "tts_debug_log": False,
        **overrides,
    })


def local_snapshot(hub: Path, revision: str) -> Path:
    repo = hub / "models--k2-fsa--OmniVoice"
    (repo / "refs").mkdir(parents=True, exist_ok=True)
    (repo / "refs/main").write_text(revision, encoding="ascii")
    snapshot = repo / "snapshots" / revision
    (snapshot / "audio_tokenizer").mkdir(parents=True)
    for name in (
        "config.json", "model.safetensors", "tokenizer.json", "tokenizer_config.json",
        "audio_tokenizer/config.json", "audio_tokenizer/model.safetensors", "audio_tokenizer/preprocessor_config.json",
    ):
        (snapshot / name).write_bytes(b"sample")
    return snapshot


def test_local_model_follows_complete_main_and_preserves_custom_paths(tmp_path: Path) -> None:
    tts = make_tts(tmp_path)
    hub = tmp_path / "hub"
    model = omnivoice_render.DEFAULT_MODEL
    resolve = omnivoice_render.resolve_omnivoice_model
    assert resolve(model, hub) == model
    first = local_snapshot(hub, "a" * 40)
    assert resolve(model, hub) == str(first)
    signature = tts._cache_signature("omnivoice", "Ирина", tts.cfg)
    second = local_snapshot(hub, "b" * 40)
    assert resolve(model, hub) == str(second)
    assert resolve(str(first), hub) == str(first)
    assert resolve("vendor/custom", hub) == "vendor/custom"
    assert signature != tts._cache_signature("omnivoice", "Ирина", tts.cfg)
    (second / "audio_tokenizer/model.safetensors").write_bytes(b"")
    assert resolve(model, hub) == model
    (hub / "models--k2-fsa--OmniVoice/refs/main").write_text("../invalid", encoding="ascii")
    assert resolve(model, hub) == model


def test_pinned_bootstrap_never_moves_shared_main(tmp_path, monkeypatch):
    revision = "c5fdb5ccb189668d56333f77ba2629f4cd7535f4"  # pragma: allowlist secret (public Hugging Face revision)
    repo = tmp_path / "models--k2-fsa--OmniVoice"
    snapshot = repo / "snapshots" / revision
    download = Mock(return_value=str(snapshot))
    monkeypatch.setitem(sys.modules, "huggingface_hub", SimpleNamespace(snapshot_download=download))
    ensure = omnivoice_render.ensure_omnivoice_model
    model = omnivoice_render.DEFAULT_MODEL
    assert ensure(model, tmp_path) == str(snapshot)
    download.assert_called_once_with(model, revision=revision, cache_dir=tmp_path)
    main = repo / "refs" / "main"
    assert main.read_text() == revision
    main.write_text("b" * 40)
    assert ensure(model, tmp_path) == str(snapshot)
    assert main.read_text() == "b" * 40
    other = local_snapshot(tmp_path, "a" * 40)
    download.reset_mock()
    assert ensure(model, tmp_path) == str(other)
    assert ensure(str(snapshot), tmp_path) == str(snapshot)
    download.assert_not_called()


def test_cache_tracks_reference_sidecar_and_dictionary_only_when_used(tmp_path: Path) -> None:
    audio = tmp_path / "speaker.wav"
    sidecar = audio.with_suffix(".txt")
    dictionary = tmp_path / "words.tsv"
    for path in (audio, sidecar, dictionary):
        path.write_bytes(b"one")
    tts = make_tts(tmp_path, omnivoice_mode="clone", omnivoice_ref_audio=str(audio), omnivoice_pronunciation_file=str(dictionary))

    def signature():
        return tts._cache_signature("omnivoice", "Ирина", tts._voice_cfg_for_host("Ирина"))

    initial = signature()
    tts.cfg.update(station_name="Другое радио", lm_temperature=0.1, piper_voice="other", tts_debug_log=True)
    assert signature() == initial
    for path in (audio, sidecar, dictionary):
        previous = signature()
        path.write_bytes(b"two")
        assert signature() != previous
    tts.cfg.update(omnivoice_ref_text="Текст из настроек", omnivoice_normalize_ru=False)
    inline = signature()
    dictionary.write_bytes(b"three")
    sidecar.write_bytes(b"three")
    assert signature() == inline
    tts.cfg.update(omnivoice_mode="design")
    design = signature()
    audio.write_bytes(b"three")
    assert signature() == design
    tts.cfg["omnivoice_tail_silence_ms"] = 0
    assert signature() != design


def test_dialogue_rejects_missing_part_and_caches_only_complete_audio(tmp_path: Path, monkeypatch) -> None:
    tts = make_tts(tmp_path)
    hosts = [{"name": "Максим"}, {"name": "Ирина"}]
    text = "Максим: Первая реплика.\nИрина: Вторая реплика.\nМаксим: Третья реплика."
    audio = tmp_path / "output.wav"
    audio.write_bytes(b"x" * 2048)
    render = Mock(side_effect=[audio, None, audio, audio])
    monkeypatch.setattr(tts, "_omnivoice_to_wav", render)

    def encode(_args, out):
        out.write_bytes(b"x" * 2048)
        return True

    monkeypatch.setattr(tts, "_encode_mp3", encode)
    assert tts.get_or_create_dialogue_mp3(text, hosts) is None
    assert not list(tts.cache_dir.glob("dialogue_*.mp3"))
    complete = tts.get_or_create_dialogue_mp3(text, hosts)
    assert complete and complete.is_file()
    hosts.append({"name": "Гость", "omnivoice_instruct": "male"})
    tts.cfg["news_enabled"] = True
    for _ in range(4):
        assert tts.get_or_create_dialogue_mp3(text, hosts) == complete
    assert render.call_count == 4


def test_cached_fallback_dialogue_does_not_mask_recovered_primary_voice(tmp_path: Path, monkeypatch) -> None:
    tts = make_tts(tmp_path, tts_fallback_chain=["piper"])
    text = "Максим: Первый голос.\nИрина: Второй голос."
    hosts = [{"name": "Максим"}, {"name": "Ирина"}]
    audio = tmp_path / "synthetic.wav"
    audio.write_bytes(b"x" * 2048)
    primary = Mock(side_effect=[audio, None, audio])
    fallback = Mock(return_value=audio)
    monkeypatch.setattr(tts, "_omnivoice_to_wav", primary)
    monkeypatch.setattr(tts, "_piper_to_wav", fallback)
    monkeypatch.setattr(tts, "_encode_mp3", lambda _args, out: out.write_bytes(audio.read_bytes()))
    mixed = tts.get_or_create_dialogue_mp3(text, hosts)
    recovered = tts.get_or_create_dialogue_mp3(text, hosts)
    assert mixed and recovered and mixed != recovered
    assert tts.get_or_create_dialogue_mp3(text, hosts) == recovered
    assert primary.call_count == 3 and fallback.call_count == 1


@pytest.mark.parametrize("failure", ["missing", "partial", "timeout"])
def test_failed_concat_cannot_leave_cached_dialogue(tmp_path: Path, monkeypatch, failure: str) -> None:
    tts = make_tts(tmp_path)
    source = tmp_path / "a'b.mp3"
    source.write_bytes(b"x" * 2048)
    target = tts.cache_dir / "dialogue_test.mp3"
    monkeypatch.setattr(tts_module, "executable_exists", lambda _: failure != "missing")

    def fail(cmd, timeout):
        assert r"a'\''b.mp3" in Path(cmd[cmd.index("-i") + 1]).read_text(encoding="utf-8")
        Path(cmd[-1]).write_bytes(b"partial" * 1024)
        if failure == "timeout":
            raise subprocess.TimeoutExpired(cmd, timeout)
        return subprocess.CompletedProcess(cmd, 1, "", "broken")

    monkeypatch.setattr(tts_module, "run_subprocess", fail)
    assert tts._concat_mp3_files([source, source], target) is None
    assert not target.exists()
    assert not list(tts.tmp_dir.iterdir())


def test_empty_piper_python_is_not_a_runnable_directory(tmp_path: Path) -> None:
    model = tmp_path / "voice.onnx"
    model.write_bytes(b"data")
    tts = make_tts(tmp_path, tts_backend="piper", piper_model=str(model), piper_python="", piper_exe="")
    assert tts.runtime_status()["tts_status"] == "missing_executable"


class FakeProcess:
    def __init__(self, *, ready=True):
        self.returncode = None
        self.stdin = io.StringIO()
        self.stdout = io.StringIO('{"ok":true,"stage":"ready"}\n' if ready else "")
        self.stderr = io.StringIO()

    def poll(self):
        return self.returncode

    def terminate(self):
        self.returncode = 0

    def wait(self, timeout):
        return self.returncode


def test_model_switch_restarts_without_signalling_user_cancellation(tmp_path: Path, monkeypatch) -> None:
    tts = make_tts(tmp_path)
    first = FakeProcess()
    second = FakeProcess()
    popen = Mock(side_effect=[first, second])
    monkeypatch.setattr(subprocess, "Popen", popen)
    assert tts.start_omnivoice_worker()
    worker = tts.omnivoice_worker
    assert worker and worker.is_ready()
    previous_queue = worker.stdout_q
    tts.cfg["omnivoice_model"] = "vendor/second"
    assert tts.start_omnivoice_worker()
    assert tts.start_omnivoice_worker()
    assert popen.call_count == 2
    assert first.poll() == 0
    assert worker.stdout_q is not previous_queue
    assert worker.is_ready()
    tts.close()
    assert second.poll() == 0
    assert not worker.is_ready()
    assert not worker._start(tts.cfg)


@pytest.mark.parametrize("during_load", [True, False])
def test_cancel_worker_during_load_or_render_never_spawns_one_shot(tmp_path: Path, monkeypatch, during_load: bool) -> None:
    tts = make_tts(tmp_path, omnivoice_tail_silence_ms=0, tts_fallback_chain=["piper", "sapi"])
    proc = FakeProcess(ready=not during_load)
    monkeypatch.setattr(subprocess, "Popen", Mock(return_value=proc))
    fallback = Mock()
    monkeypatch.setattr(tts_module, "run_subprocess", fallback)
    monkeypatch.setattr(tts, "_piper_to_wav", fallback)
    monkeypatch.setattr(tts, "_sapi_to_wav", fallback)
    waiting = threading.Event()
    worker = tts._get_omnivoice_worker()
    original_wait = worker._wait_for_reply

    def wait(process, stage, *args):
        if stage == ("ready" if during_load else "render"):
            waiting.set()
        return original_wait(process, stage, *args)

    monkeypatch.setattr(worker, "_wait_for_reply", wait)
    results = []
    text = "Максим: Первая реплика.\nИрина: Вторая реплика."
    hosts = [{"name": "Максим"}, {"name": "Ирина"}]
    thread = threading.Thread(target=lambda: results.append(tts.get_or_create_dialogue_mp3(text, hosts)))
    thread.start()
    assert waiting.wait(timeout=2)
    assert tts.runtime_status()["tts_status"] == ("starting" if during_load else "ready")
    if not during_load:
        assert json.loads(proc.stdin.getvalue())["tail_silence_ms"] == 0
    assert tts.stop_omnivoice_worker()
    thread.join(timeout=1)
    assert not thread.is_alive()
    assert results == [None]
    assert proc.poll() == 0
    fallback.assert_not_called()


def test_external_worker_cli_keeps_explicit_model_job_id_and_zero_silence(tmp_path: Path, monkeypatch, capsys) -> None:
    model = tmp_path / "external"
    output = tmp_path / "out.wav"
    voice = tmp_path / "input.wav"
    voice.write_bytes(b"reference")
    job = {
        "job_id": "line-01", "text": "Тест.", "mode": "clone", "out": str(output),
        "ref_audio": str(voice), "ref_text": "Голос.", "normalize_ru": False, "tail_silence_ms": 0,
    }
    loader = Mock(return_value=SimpleNamespace(generate=lambda **kwargs: [b"sample"]))
    torch = SimpleNamespace(cuda=SimpleNamespace(is_available=lambda: False), float32="fp32")
    writer = SimpleNamespace(write=lambda path, data, rate: Path(path).write_bytes(data))
    monkeypatch.setitem(sys.modules, "torch", torch)
    monkeypatch.setitem(sys.modules, "soundfile", writer)
    monkeypatch.setitem(sys.modules, "omnivoice", SimpleNamespace(OmniVoice=SimpleNamespace(from_pretrained=loader)))
    monkeypatch.setattr(os, "environ", os.environ.copy())
    monkeypatch.setattr(sys, "argv", ["omnivoice_worker.py", "--model", str(model), "--device", "auto"])
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(job) + "\n"))
    monkeypatch.setattr(omnivoice_render, "apply_ffmpeg_path", lambda _: None)
    tail = Mock(side_effect=lambda audio, rate, ms: audio)
    monkeypatch.setattr(omnivoice_render, "append_tail_silence", tail)
    assert omnivoice_worker.main() == 0
    loader.assert_called_once_with(str(model), device_map="cpu", dtype="fp32")
    tail.assert_called_once_with(b"sample", 24000, 0)
    ready, rendered = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert ready["stage"] == "ready" and ready["ok"]
    assert rendered["stage"] == "render" and rendered["ok"] and rendered["job_id"] == "line-01"
