# -*- coding: utf-8 -*-
from __future__ import annotations

import hashlib
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
import traceback
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from tools.omnivoice_render import DEFAULT_MODEL, resolve_omnivoice_model
from ai_truck_radio_app.config import (
    BASE_DIR,
    LM_TTS_BACKENDS,
    OMNI_BACKENDS,
    executable_exists,
    log,
    rel_path,
    require_http_url,
    run_subprocess,
)
from ai_truck_radio_app.text_processing import (
    host_aliases,
    parse_dialogue_segments,
    strip_spoken_host_names,
    trim_to_complete_sentence,
)
from ai_truck_radio_app.ref_voice import validate_reference_transcript


def host_name_or_empty(host_name: Optional[str]) -> str:
    return "" if host_name is None else str(host_name)


def _audio_file_ready(path: Path, *, minimum_size: int = 1024) -> bool:
    """Return whether a subprocess produced a usable audio file.

    Several TTS backends report success through their process exit code before
    the output file is flushed.  Treating an empty/partial file as a valid WAV
    makes the failure surface later in FFmpeg and obscures the backend error.
    A conservative size check is backend-neutral and still allows short test
    phrases to pass.
    """
    try:
        return path.is_file() and path.stat().st_size >= minimum_size
    except OSError:
        return False


HOST_VOICE_KEYS = (
    "piper_voice", "piper_model", "piper_extra_args", "sapi_voice_contains", "sapi_rate", "sapi_volume",
    "omnivoice_ref_audio", "omnivoice_ref_text", "omnivoice_instruct", "omnivoice_mode", "omnivoice_device",
    "omnivoice_steps", "omnivoice_speed", "omnivoice_tail_silence_ms",
)


def _file_hash(path: Path) -> str | None:
    """Fingerprints only small user inputs such as a voice sample or dictionary."""
    try:
        if not path.is_file():
            return None
        digest = hashlib.sha256()
        with path.open("rb") as stream:
            for chunk in iter(lambda: stream.read(128 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest()
    except OSError:
        return None


def _omni_python(cfg: Dict[str, Any]) -> Path:
    return BASE_DIR / (str(cfg.get("omnivoice_python", r".venv_omnivoice\Scripts\python.exe")).strip() or sys.executable)


def _omni_hub(cfg: Dict[str, Any]) -> Path:
    return BASE_DIR / str(cfg.get("omnivoice_hf_hub_cache") or ".hf_cache/hub").strip()


def _omni_model(cfg: Dict[str, Any]) -> str:
    return resolve_omnivoice_model(str(cfg.get("omnivoice_model") or DEFAULT_MODEL), _omni_hub(cfg))


def _omni_environment(cfg: Dict[str, Any]) -> Dict[str, str]:
    env = os.environ.copy()
    env.setdefault("PYTHONUTF8", "1")
    env["HF_HOME"] = str(BASE_DIR / str(cfg.get("omnivoice_hf_home") or ".hf_cache"))
    env["HF_HUB_CACHE"] = str(_omni_hub(cfg))
    env["HF_XET_CACHE"] = str(BASE_DIR / str(cfg.get("omnivoice_hf_xet_cache") or ".hf_cache/xet"))
    env["TORCH_HOME"] = str(BASE_DIR / str(cfg.get("omnivoice_torch_home") or ".torch_cache"))
    env.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")
    env.setdefault("HF_XET_HIGH_PERFORMANCE", "1")
    if cfg.get("ffmpeg_path"):
        env.setdefault("AI_TRUCK_RADIO_FFMPEG", str(cfg["ffmpeg_path"]))
    return env


class OmniVoiceWorkerClient:
    def __init__(self, owner: "TTS"):
        self.owner = owner
        self.proc: Optional[subprocess.Popen] = None
        self.stdout_q: "queue.Queue[str]" = queue.Queue()
        self.stderr_q: "queue.Queue[str]" = queue.Queue()
        self.lock = threading.RLock()
        self.started_key = ""
        self.stop_requested = threading.Event()
        self._progress_log_time = 0.0

    @staticmethod
    def _pump(stream, q: "queue.Queue[str]") -> None:
        try:
            for line in iter(stream.readline, ""):
                line = line.rstrip("\r\n")
                if line:
                    q.put(line)
        except (OSError, ValueError):
            pass  # The subprocess pipe may close during shutdown.

    def is_ready(self) -> bool:
        """Cheap status for the panel. A running Python process can still be loading."""
        proc = self.proc
        return bool(self.started_key) and not self.stop_requested.is_set() and proc is not None and proc.poll() is None

    def stop(self) -> None:
        # A user cancellation retires this client, including any queued work.
        # Internal restarts only retire the process, never set/clear this flag.
        self.stop_requested.set()
        with self.lock:
            self._terminate_process()

    def _terminate_process(self) -> None:
        proc = self.proc
        self.started_key = ""
        self.proc = None
        if proc is None or proc.poll() is not None:
            return
        try:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)
        except (OSError, subprocess.TimeoutExpired) as exc:
            log(f"OmniVoice worker: ошибка при остановке: {exc}")

    def _start_key(self, voice_cfg: Dict[str, Any]) -> str:
        return json.dumps({
            "python": str(_omni_python(voice_cfg)),
            "model": _omni_model(voice_cfg),
            "hub": str(_omni_hub(voice_cfg)),
            "device": str(voice_cfg.get("omnivoice_device", "auto")),
        }, ensure_ascii=False, sort_keys=True)

    def _start(self, voice_cfg: Dict[str, Any]) -> bool:
        if self.stop_requested.is_set():
            return False
        key = self._start_key(voice_cfg)
        if self.is_ready() and self.started_key == key:
            return True
        self._terminate_process()
        py_path = _omni_python(voice_cfg)
        if not py_path.is_file():
            log("Не найден Python окружения OmniVoice.")
            return False
        helper = BASE_DIR / "tools" / "omnivoice_worker.py"
        if not helper.is_file():
            log(f"Не найден скрипт OmniVoice: {helper}")
            return False
        if self.stop_requested.is_set():
            return False
        # Late output from an old pump must never complete the new handshake.
        self.stdout_q = queue.Queue()
        self.stderr_q = queue.Queue()
        model = _omni_model(voice_cfg)
        cmd = [
            str(py_path), str(helper),
            "--model", model,
            "--device", str(voice_cfg.get("omnivoice_device", "auto")),
        ]
        try:
            self.proc = subprocess.Popen(
                cmd,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                cwd=str(BASE_DIR),
                env=_omni_environment(voice_cfg),
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except OSError as exc:
            log(f"OmniVoice worker: не смог запуститься: {exc}")
            return False
        proc = self.proc
        if proc.stdout is None or proc.stderr is None or proc.stdin is None:
            log("OmniVoice worker: не удалось открыть каналы связи")
            self._terminate_process()
            return False
        threading.Thread(target=self._pump, args=(proc.stdout, self.stdout_q), daemon=True).start()
        threading.Thread(target=self._pump, args=(proc.stderr, self.stderr_q), daemon=True).start()
        log("OmniVoice worker: загружаю модель один раз и оставляю в фоне...")
        data = self._wait_for_reply(proc, "ready", float(voice_cfg.get("omnivoice_worker_start_timeout_sec", 420)))
        if data is None or self.stop_requested.is_set() or proc.poll() is not None:
            self._terminate_process()
            return False
        # An initial Hub download may have just populated refs/main.
        self.started_key = self._start_key(voice_cfg) if model == DEFAULT_MODEL else key
        log(f"OmniVoice worker готов: device={data.get('device')} dtype={data.get('dtype')} cuda={data.get('cuda_available')} gpu={data.get('gpu') or 'none'}")
        return True

    def _wait_for_reply(self, proc: subprocess.Popen, stage: str, timeout: float, job_id: str = "") -> Optional[Dict[str, Any]]:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.stop_requested.is_set():
                return None
            if proc.poll() is not None:
                log(f"OmniVoice worker завершился на этапе {stage}, код {proc.returncode}")
                self._flush_stderr()
                return None
            self._flush_stderr()
            try:
                line = self.stdout_q.get(timeout=0.2)
            except queue.Empty:
                continue
            try:
                data = json.loads(line)
            except ValueError:
                log("OmniVoice worker stdout: " + line[-700:])
                continue
            if not isinstance(data, dict) or (job_id and data.get("job_id") != job_id):
                continue
            if not data.get("ok"):
                log(f"OmniVoice worker: ошибка на этапе {stage}: {line[-1600:]}")
                return None
            if data.get("stage") == stage:
                return data
        log(f"OmniVoice worker: таймаут на этапе {stage}")
        return None

    def _flush_stderr(self) -> None:
        # stderr contains progress bars/warnings; show only useful compact lines.
        now = time.monotonic()
        shown = 0
        while True:
            try:
                line = self.stderr_q.get_nowait()
            except queue.Empty:
                break
            low = line.lower()
            if not line.strip():
                continue
            if "loading weights" in low or "fetching" in low or "download" in low:
                if now - self._progress_log_time < 5:
                    continue
                self._progress_log_time = now
            if shown < 4:
                log("OmniVoice worker: " + line[-700:])
                shown += 1

    def render(self, text: str, wav_path: Path, voice_cfg: Dict[str, Any]) -> bool:
        # stdout is a single ordered protocol stream.  Holding this lock for the
        # full request prevents two TTS callers from consuming one another's
        # result, while job_id protects against stale output after a timeout.
        with self.lock:
            if not self._start(voice_cfg) or self.stop_requested.is_set():
                return False
            proc = self.proc
            if proc is None or proc.stdin is None:
                log("OmniVoice worker: процесс или stdin недоступны")
                self._terminate_process()
                return False
            wav_path.unlink(missing_ok=True)
            job_id = uuid.uuid4().hex
            job = {
                "job_id": job_id,
                "text": text,
                "out": str(wav_path),
                "mode": str(voice_cfg.get("omnivoice_mode", "clone")),
                "ref_audio": str(voice_cfg.get("omnivoice_ref_audio", "")),
                "ref_text": str(voice_cfg.get("omnivoice_ref_text", "")),
                "instruct": str(voice_cfg.get("omnivoice_instruct", "")),
                "steps": int(voice_cfg.get("omnivoice_steps", 16)),
                "speed": float(voice_cfg.get("omnivoice_speed", 1.0)),
                "tail_silence_ms": int(voice_cfg.get("omnivoice_tail_silence_ms", 260)),
                "pronunciation_file": str(voice_cfg.get("omnivoice_pronunciation_file", "prompts/pronunciation_ru.tsv")),
                "normalize_ru": bool(voice_cfg.get("omnivoice_normalize_ru", True)),
            }
            try:
                proc.stdin.write(json.dumps(job, ensure_ascii=False) + "\n")
                proc.stdin.flush()
            except Exception as e:
                log(f"OmniVoice worker: не смог отправить задачу: {e}")
                self._terminate_process()
                return False
            data = self._wait_for_reply(proc, "render", float(voice_cfg.get("omnivoice_worker_job_timeout_sec", 420)), job_id)
            if data is None or self.stop_requested.is_set() or not _audio_file_ready(wav_path):
                self._terminate_process()
                return False
            if data.get("normalized_text") and self.owner.cfg.get("tts_debug_log", True):
                log("OmniVoice normalized: " + str(data.get("normalized_text"))[:220])
            return True


class TTS:
    def __init__(self, cfg: Dict[str, Any]):
        self.cfg = cfg
        self.cache_dir = rel_path(cfg, "cache_dir") / "spoken"
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.tmp_dir = rel_path(cfg, "cache_dir") / "tmp"
        self.tmp_dir.mkdir(parents=True, exist_ok=True)
        self._worker_lock = threading.Lock()
        self._stop_generation = 0
        self.omnivoice_worker: Optional[OmniVoiceWorkerClient] = None
        self.cache_lock = threading.RLock()
        self.protected_cache_paths: set[Path] = set()
        self.cache_paths_provider: Optional[Callable[[], List[Path]]] = None
        self._cache_cleanup_depth = 0

    def set_protected_cache_paths(self, paths: List[Path]) -> None:
        """Keep files referenced by an active/queued plan during cache cleanup."""
        with self.cache_lock:
            protected: set[Path] = set()
            for path in paths:
                try:
                    protected.add(Path(path).resolve())
                except OSError:
                    continue
            self.protected_cache_paths = protected

    def close(self) -> None:
        self.stop_omnivoice_worker()

    def text_hash(self, text: str) -> str:
        return hashlib.sha256(text.encode("utf-8")).hexdigest()[:24]

    def runtime_status(self) -> Dict[str, Any]:
        """Report cheap, local prerequisites for an on-demand backend.

        This intentionally does not import a model or start a subprocess. It
        is used by the panel to avoid advertising a backend as ready when a
        model, helper, or executable is missing.
        """
        backend = str(self.cfg.get("tts_backend") or "").strip().lower()
        if backend in {"", "none", "off", "disabled"}:
            return {"tts_backend": backend or "none", "tts_ready": False, "tts_status": "disabled"}
        if backend == "sapi":
            powershell = shutil.which("powershell") or shutil.which("powershell.exe")
            ready = os.name == "nt" and bool(powershell)
            return {
                "tts_backend": backend,
                "tts_ready": ready,
                "tts_status": "on_demand" if ready else "missing_executable",
                **({} if ready else {"tts_error": "Не найден powershell.exe для Windows SAPI."}),
            }
        if backend == "piper":
            model = Path(str(self.cfg.get("piper_model", "voices/ru_RU-ruslan-medium.onnx")))
            if not model.is_absolute():
                model = BASE_DIR / model
            python = str(self.cfg.get("piper_python", ".venv\\Scripts\\python.exe")).strip()
            python_ok = bool(python) and (BASE_DIR / python).is_file()
            exe = str(self.cfg.get("piper_exe", "piper")).strip()
            exe_ok = executable_exists(exe) and not Path(exe).is_dir()
            ready = model.is_file() and (python_ok or exe_ok)
            if ready:
                status, error = "on_demand", ""
            elif not model.is_file():
                status, error = "missing_model", f"Не найдена модель Piper: {model}"
            else:
                status, error = "missing_executable", "Не найден Python Piper или piper.exe."
            return {
                "tts_backend": backend,
                "tts_ready": ready,
                "tts_status": status,
                **({} if ready else {"tts_error": error}),
            }
        if backend in OMNI_BACKENDS:
            if not _omni_python(self.cfg).is_file():
                return {"tts_backend": backend, "tts_ready": False, "tts_status": "missing_executable",
                        "tts_error": "Не найден Python окружения OmniVoice."}
            persistent = self.cfg.get("omnivoice_persistent_worker", True)
            helper = "omnivoice_worker.py" if persistent else "omnivoice_render.py"
            if not (BASE_DIR / "tools" / helper).is_file():
                return {"tts_backend": backend, "tts_ready": False, "tts_status": "missing_helper",
                        "tts_error": f"Не найден tools/{helper}."}
            if persistent:
                worker = self.omnivoice_worker
                ready = worker is not None and worker.is_ready()
                status = "not_initialized"
                if worker is not None:
                    proc = worker.proc
                    if worker.stop_requested.is_set():
                        status = "stopping"
                    elif proc is not None and proc.poll() is None:
                        status = "ready" if ready else "starting"
                    elif proc is not None:
                        status = "unavailable"
                return {"tts_backend": backend, "tts_ready": ready, "tts_status": status}
        elif backend not in LM_TTS_BACKENDS:
            return {"tts_backend": backend, "tts_ready": False, "tts_status": "unsupported",
                    "tts_error": f"Неизвестный движок озвучки: {backend}"}
        return {"tts_backend": backend, "tts_ready": True, "tts_status": "on_demand"}

    def _cache_signature(self, backend: str, host_name: Optional[str], voice_cfg: Dict[str, Any]) -> str:
        """Only settings used by this synthesizer can invalidate its speech."""
        cfg = voice_cfg
        voice: Dict[str, Any] = {}
        if backend in OMNI_BACKENDS:
            voice = {
                "model": _omni_model(cfg),  # resolved path includes the local revision
                "device": cfg.get("omnivoice_device", "auto"),
                "mode": cfg.get("omnivoice_mode", "clone"),
                "steps": cfg.get("omnivoice_steps", 16),
                "speed": cfg.get("omnivoice_speed", 1.0),
                "tail_ms": cfg.get("omnivoice_tail_silence_ms", 260),
                "instruct": cfg.get("omnivoice_instruct", ""),
                "normalize": cfg.get("omnivoice_normalize_ru", True),
            }
            if voice["normalize"]:
                dictionary = str(cfg.get("omnivoice_pronunciation_file") or "prompts/pronunciation_ru.tsv")
                voice["dictionary"] = _file_hash(BASE_DIR / dictionary)
            if voice["mode"] != "design":
                audio = str(cfg.get("omnivoice_ref_audio") or "").strip()
                if audio:
                    path = BASE_DIR / audio
                    voice["audio"] = _file_hash(path)
                    inline_text = str(cfg.get("omnivoice_ref_text") or "").strip()
                    voice["transcript"] = inline_text or (_file_hash(path.with_suffix(".txt")) if path.name else None)
                    voice["language"] = cfg.get("reference_asr_language", "ru")
        elif backend == "piper":
            voice = {key: cfg.get(key) for key in ("piper_voice", "piper_model", "piper_data_dir", "piper_extra_args")}
        elif backend == "sapi":
            voice = {key: cfg.get(key) for key in ("sapi_voice_contains", "sapi_rate", "sapi_volume")}
        elif backend in LM_TTS_BACKENDS:
            voice = {
                "base": cfg.get("lmstudio_tts_base_url") or cfg.get("lm_base_url"),
                "model": cfg.get("lmstudio_tts_model") or cfg.get("lm_model"),
                "voice": cfg.get("lmstudio_tts_voice"),
                "speed": cfg.get("lmstudio_tts_speed"),
                "format": cfg.get("lmstudio_tts_response_format"),
            }
        return json.dumps({
            "backend": backend,
            "host": host_name_or_empty(host_name),
            "voice": voice,
            "bitrate_kbps": self.cfg.get("bitrate_kbps", 128),
            "ffmpeg_path": self.cfg.get("ffmpeg_path", "ffmpeg"),
        }, ensure_ascii=False, sort_keys=True, default=str, separators=(",", ":"))

    def _voice_cfg_for_host(self, host_name: Optional[str], host_override: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        cfg = dict(self.cfg)

        def apply_host_voice(host: Dict[str, Any]) -> None:
            if host.get("omnivoice_ref_audio"):
                # An empty transcript means use this voice's sidecar, not another speaker's text.
                cfg["omnivoice_ref_text"] = host.get("omnivoice_ref_text") or ""
            for key in HOST_VOICE_KEYS:
                if key in host and host[key] not in [None, ""]:
                    cfg[key] = host[key]

        if host_name:
            for host in self.cfg.get("hosts") or []:
                if isinstance(host, dict) and str(host.get("name", "")).lower() == str(host_name).lower():
                    apply_host_voice(host)
                    break
        if isinstance(host_override, dict):
            apply_host_voice(host_override)
        return cfg

    def _get_omnivoice_worker(self) -> OmniVoiceWorkerClient:
        with self._worker_lock:
            if self.omnivoice_worker is None:
                self.omnivoice_worker = OmniVoiceWorkerClient(self)
            return self.omnivoice_worker

    def start_omnivoice_worker(self, hosts: Optional[List[Dict[str, Any]]] = None) -> bool:
        """Explicitly load the persistent OmniVoice service from the panel."""
        backend = str(self.cfg.get("tts_backend", "")).lower().strip()
        if backend not in OMNI_BACKENDS:
            return False
        if not bool(self.cfg.get("omnivoice_persistent_worker", True)):
            return False
        host_name = None
        for host in hosts or self.cfg.get("hosts") or []:
            if isinstance(host, dict) and host.get("enabled", True) is not False and str(host.get("name", "")).strip():
                host_name = str(host.get("name")).strip()
                break
        voice_cfg = self._voice_cfg_for_host(host_name)
        worker = self._get_omnivoice_worker()
        with worker.lock:
            return worker._start(voice_cfg)

    def stop_omnivoice_worker(self) -> bool:
        """Retire exactly the worker that was active when stop was requested."""
        with self._worker_lock:
            worker = self.omnivoice_worker
            if worker is None:
                return False
            self._stop_generation += 1
            worker.stop_requested.set()
        worker.stop()
        with self._worker_lock:
            if self.omnivoice_worker is worker:
                self.omnivoice_worker = None
        return True

    def get_or_create_dialogue_mp3(self, text: str, hosts: List[Dict[str, Any]]) -> Optional[Path]:
        # A small cache must not evict the first speaker while the second one
        # is being rendered. Serialize synthesis and clean only after concat.
        generation = self._stop_generation
        with self.cache_lock:
            if generation != self._stop_generation:
                return None
            self._cache_cleanup_depth += 1
            result: Optional[Path] = None
            try:
                result = self._get_or_create_dialogue_mp3(text, hosts)
                return result
            finally:
                self._cache_cleanup_depth -= 1
                self.cleanup_cache(keep=[result] if result else [])

    def _get_or_create_dialogue_mp3(self, text: str, hosts: List[Dict[str, Any]]) -> Optional[Path]:
        generation = self._stop_generation
        if not self.cfg.get("tts_dialogue_split_hosts", True):
            return self.get_or_create_mp3(strip_spoken_host_names(text, [str(h.get("name", "")) for h in hosts if isinstance(h, dict)]))
        segments = parse_dialogue_segments(text, hosts)
        if self.cfg.get("tts_debug_log", True):
            pretty = "; ".join(f"{host or 'без имени'}={len(spoken)}симв" for host, spoken in segments)
            log(f"TTS: разобрал реплики: {pretty or 'нет реплик'}")
        if self.cfg.get("tts_parse_validation_enabled", True):
            aliases = host_aliases(hosts)
            src_plain = re.sub(r"\s+", " ", strip_spoken_host_names(text, aliases)).strip()
            spoken_plain = re.sub(r"\s+", " ", " ".join(spoken for _host, spoken in segments)).strip()
            src_len = len(src_plain)
            out_len = len(spoken_plain)
            ratio = (out_len / src_len) if src_len else 1.0
            if self.cfg.get("tts_debug_log", True):
                log(f"TTS: контроль текста — исходник {src_len} симв, в озвучку {out_len} симв, ratio={ratio:.2f}")
            min_ratio = float(self.cfg.get("tts_parse_validation_min_ratio", 0.86))
            if src_len > 40 and ratio < min_ratio:
                if len(segments) <= 1:
                    log("TTS: парсер мог потерять часть одиночной реплики; использую полный текст выбранного ведущего")
                    fallback_host = segments[0][0] if segments else None
                    segments = [(fallback_host, trim_to_complete_sentence(src_plain or text))]
                else:
                    log("TTS: контроль длины диалога не пройден, но разделение по голосам сохранено, чтобы реплики не ушли первому ведущему")
        host_cfg_by_name = {
            str(hst.get("name", "")).strip().lower(): hst
            for hst in hosts
            if isinstance(hst, dict) and str(hst.get("name", "")).strip()
        }
        if len(segments) <= 1:
            host, spoken = segments[0] if segments else (None, text)
            host_cfg = host_cfg_by_name.get(str(host or "").strip().lower())
            return self.get_or_create_mp3(spoken, host, host_cfg)
        backend = str(self.cfg.get("tts_backend", "sapi")).lower().strip()
        if backend in {"none", "off", "disabled", ""}:
            return None
        lines = [
            (host, trim_to_complete_sentence(spoken), host_cfg_by_name.get(str(host or "").strip().lower()))
            for host, spoken in segments
        ]
        expected = [
            self._part_path(spoken, backend, host, self._voice_cfg_for_host(host, override))
            for host, spoken, override in lines
        ]
        out_mp3 = self._dialogue_path(expected)
        if _audio_file_ready(out_mp3):
            return out_mp3

        parts: List[Path] = []
        for idx, (host, spoken, override) in enumerate(lines, start=1):
            if generation != self._stop_generation:
                return None
            if self.cfg.get("tts_debug_log", True):
                log(f"TTS: озвучиваю реплику {idx}/{len(lines)} голосом {host or 'по умолчанию'}: {' '.join(spoken.split())[:180]}")
            part = self.get_or_create_mp3(spoken, host, override)
            if part is None or not _audio_file_ready(part):
                log(f"TTS: реплика {idx} не была озвучена, пропускаю неполный диалог")
                return None
            parts.append(part)
        # A fallback voice has a different key. Never serve it as the primary
        # backend after that backend recovers.
        out_mp3 = self._dialogue_path(parts)
        return out_mp3 if _audio_file_ready(out_mp3) else self._concat_mp3_files(parts, out_mp3)

    def _part_path(self, text: str, backend: str, host: Optional[str], voice_cfg: Dict[str, Any]) -> Path:
        digest = self.text_hash(text + "|" + self._cache_signature(backend, host, voice_cfg))
        return self.cache_dir / f"host_{digest}.mp3"

    def _dialogue_path(self, parts: List[Path]) -> Path:
        digest = self.text_hash("|".join(part.name for part in parts))
        return self.cache_dir / f"dialogue_{digest}.mp3"

    def _concat_mp3_files(self, files: List[Path], out_mp3: Path) -> Optional[Path]:
        if not files or any(not _audio_file_ready(path) for path in files):
            return None
        list_file = self.tmp_dir / f"concat_{uuid.uuid4().hex}.txt"
        lines = []
        for path in files:
            safe = path.resolve().as_posix().replace("'", r"'\''")
            lines.append(f"file '{safe}'")
        try:
            list_file.write_text("\n".join(lines), encoding="utf-8")
            args = ["-f", "concat", "-safe", "0", "-i", str(list_file)]
            return out_mp3 if self._encode_mp3(args, out_mp3) else None
        finally:
            list_file.unlink(missing_ok=True)

    def get_or_create_mp3(self, text: str, host_name: Optional[str] = None, host_cfg: Optional[Dict[str, Any]] = None) -> Optional[Path]:
        generation = self._stop_generation
        primary_backend = str(self.cfg.get("tts_backend", "sapi")).lower().strip()
        if primary_backend in {"none", "off", "disabled", ""}:
            return None
        backends = [primary_backend]
        if self.cfg.get("tts_fallback_enabled", True):
            for b in self.cfg.get("tts_fallback_chain", []) or []:
                b = str(b).lower().strip()
                if b and b not in backends and b != "none":
                    backends.append(b)

        last_error = ""
        for backend in backends:
            if generation != self._stop_generation:
                return None
            voice_cfg = self._voice_cfg_for_host(host_name, host_cfg)
            out_mp3 = self._part_path(text, backend, host_name, voice_cfg)
            h = out_mp3.stem.removeprefix("host_")
            if _audio_file_ready(out_mp3):
                if self.cfg.get("tts_debug_log", True):
                    log(f"TTS {backend}: беру кэш {out_mp3.name} ({out_mp3.stat().st_size} байт)")
                return out_mp3
            try:
                if self.cfg.get("tts_debug_log", True):
                    log(f"TTS {backend}: старт синтеза для {host_name_or_empty(host_name) or 'голоса по умолчанию'}")
                if backend in LM_TTS_BACKENDS:
                    if self._lmstudio_tts_to_mp3(text, out_mp3, voice_cfg):
                        if self.cfg.get("tts_debug_log", True):
                            log(f"TTS {backend}: готово {out_mp3.name} ({out_mp3.stat().st_size} байт)")
                        return out_mp3
                    last_error = f"{backend}: mp3 не создан"
                    log(f"TTS {backend}: mp3 не создан")
                    continue
                if backend in OMNI_BACKENDS:
                    wav_path = self._omnivoice_to_wav(text, h, voice_cfg)
                    # User cancellation must not kick off a fallback or load
                    # another worker for the next speaker of this dialogue.
                    if generation != self._stop_generation:
                        return None
                elif backend == "piper":
                    wav_path = self._piper_to_wav(text, h, voice_cfg)
                elif backend == "sapi":
                    wav_path = self._sapi_to_wav(text, h, voice_cfg)
                else:
                    last_error = f"неизвестный TTS backend: {backend}"
                    log(last_error)
                    continue
                if not wav_path or not _audio_file_ready(wav_path):
                    last_error = f"{backend}: wav не создан"
                    log(f"TTS {backend}: wav не создан")
                    continue
                if not self._wav_to_mp3(wav_path, out_mp3):
                    last_error = f"{backend}: mp3 не создан"
                    log(f"TTS {backend}: mp3 не создан")
                    continue
                if self.cfg.get("tts_debug_log", True):
                    log(f"TTS {backend}: готово {out_mp3.name} ({out_mp3.stat().st_size} байт)")
                return out_mp3
            except Exception as e:
                last_error = f"{backend}: {e}"
                log(f"TTS {backend} ошибка: {e}")
                log(traceback.format_exc())
            finally:
                self.cleanup_cache(keep=[out_mp3])
        if last_error:
            log(f"TTS: все backend'ы не смогли озвучить реплику. Последнее: {last_error}")
        return None

    def _sapi_to_wav(self, text: str, h: str, voice_cfg: Dict[str, Any]) -> Optional[Path]:
        if os.name != "nt":
            log("Windows SAPI доступен только на Windows. Поставь tts_backend=piper или запускай на Windows.")
            return None
        wav_path = self.tmp_dir / f"host_{h}.wav"
        text_file = self.tmp_dir / f"host_{h}.txt"
        ps1_file = self.tmp_dir / f"sapi_{h}.ps1"
        wav_path.unlink(missing_ok=True)
        text_file.write_text(text, encoding="utf-8")
        voice_filter = str(voice_cfg.get("sapi_voice_contains", "")).replace("'", "''")
        rate = int(voice_cfg.get("sapi_rate", 0))
        volume = int(voice_cfg.get("sapi_volume", 100))
        script = f"""
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Speech
$TextPath = '{str(text_file).replace("'", "''")}'
$WavPath = '{str(wav_path).replace("'", "''")}'
$VoiceFilter = '{voice_filter}'
$Text = Get-Content -LiteralPath $TextPath -Raw -Encoding UTF8
$synth = New-Object System.Speech.Synthesis.SpeechSynthesizer
if ($VoiceFilter -ne '') {{
  $voices = $synth.GetInstalledVoices() | Where-Object {{ $_.VoiceInfo.Name -like "*$VoiceFilter*" -or $_.VoiceInfo.Culture.Name -like "*$VoiceFilter*" }}
  if ($voices.Count -gt 0) {{ $synth.SelectVoice($voices[0].VoiceInfo.Name) }}
}}
$synth.Rate = {rate}
$synth.Volume = {volume}
$synth.SetOutputToWaveFile($WavPath)
$synth.Speak($Text)
$synth.Dispose()
"""
        ps1_file.write_text(script, encoding="utf-8-sig")
        ps_cmd = shutil.which("powershell") or shutil.which("powershell.exe")
        if not ps_cmd:
            log("Не найден powershell.exe для Windows SAPI.")
            return None
        res = run_subprocess([ps_cmd, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(ps1_file)], timeout=60)
        if res.returncode != 0:
            log("PowerShell/SAPI не смог создать озвучку:")
            log(res.stderr.strip() or res.stdout.strip())
            return None
        if not _audio_file_ready(wav_path):
            log("PowerShell/SAPI завершился без пригодного WAV-файла")
            return None
        return wav_path

    def _piper_to_wav(self, text: str, h: str, voice_cfg: Dict[str, Any]) -> Optional[Path]:
        wav_path = self.tmp_dir / f"host_{h}.wav"
        # A previous failed render may have left a WAV at this deterministic
        # path. Only an output produced by this attempt is eligible for use.
        wav_path.unlink(missing_ok=True)
        extra = voice_cfg.get("piper_extra_args") or []
        extra_args = [str(x) for x in extra] if isinstance(extra, list) else []

        piper_voice = str(voice_cfg.get("piper_voice", "")).strip()
        piper_python = str(voice_cfg.get("piper_python", ".venv\\Scripts\\python.exe")).strip()
        if piper_python:
            py_path = Path(piper_python)
            if not py_path.is_absolute():
                py_path = BASE_DIR / py_path
            piper_python = str(py_path)

        data_dir = Path(str(voice_cfg.get("piper_data_dir", "voices")))
        if not data_dir.is_absolute():
            data_dir = BASE_DIR / data_dir

        if piper_voice and piper_python and Path(piper_python).is_file():
            cmd = [
                piper_python,
                "-m", "piper",
                "-m", piper_voice,
                "--data-dir", str(data_dir),
                "-f", str(wav_path),
            ]
            cmd.extend(extra_args)
            cmd.extend(["--", text])
            res = run_subprocess(cmd, timeout=90)
            if res.returncode == 0 and _audio_file_ready(wav_path):
                return wav_path
            log("Piper через python -m piper не смог создать озвучку:")
            log((res.stderr or res.stdout).strip())

        piper_exe = str(voice_cfg.get("piper_exe", "piper"))
        model_path = Path(str(voice_cfg.get("piper_model", "voices/ru_RU-ruslan-medium.onnx")))
        if not model_path.is_absolute():
            model_path = BASE_DIR / model_path
        if not executable_exists(piper_exe) or Path(piper_exe).is_dir():
            log("Не найден Piper. Запусти install_piper_windows.bat или укажи piper_python/piper_exe в config.json.")
            return None
        if not model_path.is_file():
            log(f"Не найдена модель Piper: {model_path}")
            return None
        cmd = [piper_exe, "--model", str(model_path), "--output_file", str(wav_path)]
        cmd.extend(extra_args)
        wav_path.unlink(missing_ok=True)
        # subprocess.run kills and reaps the child on timeout. A bare
        # Popen.communicate timeout left Piper running after fallback began.
        res = subprocess.run(
            cmd,
            input=text,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=90,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if res.returncode != 0:
            log("Piper не смог создать озвучку:")
            log((res.stderr or res.stdout).strip())
            return None
        if not _audio_file_ready(wav_path):
            log("Piper завершился без пригодного WAV-файла")
            return None
        return wav_path

    def _omnivoice_to_wav(self, text: str, h: str, voice_cfg: Dict[str, Any]) -> Optional[Path]:
        wav_path = self.tmp_dir / f"host_{h}_omnivoice.wav"
        # Resolve reference text from host config or sidecar .txt.
        ref_audio = str(voice_cfg.get("omnivoice_ref_audio", "") or "").strip()
        ref_path = Path(ref_audio) if ref_audio else Path()
        if ref_audio and not ref_path.is_absolute():
            ref_path = BASE_DIR / ref_path
        ref_text = str(voice_cfg.get("omnivoice_ref_text", "") or "").strip()
        if not ref_text and ref_audio and ref_path.is_file():
            txt_sidecar = ref_path.with_suffix(".txt")
            if txt_sidecar.is_file():
                ref_text = txt_sidecar.read_text(encoding="utf-8-sig", errors="replace").strip()
                voice_cfg = dict(voice_cfg)
                voice_cfg["omnivoice_ref_text"] = ref_text
        mode = str(voice_cfg.get("omnivoice_mode", "clone") or "clone").lower().strip()
        if mode in {"clone", "auto"}:
            if not ref_audio or not ref_path.is_file():
                if mode == "clone":
                    log(f"OmniVoice: не найден reference voice: {ref_path}. Положи WAV/MP3 в references\\maxim_ref.wav / irina_ref.wav или переключи omnivoice_mode=design.")
                    return None
                voice_cfg = dict(voice_cfg)
                voice_cfg["omnivoice_mode"] = "design"
            else:
                transcript = validate_reference_transcript(
                    ref_text,
                    expected_language=str(voice_cfg.get("reference_asr_language", "ru") or "ru"),
                )
                if not transcript.ok:
                    log(f"OmniVoice: reference-текст отклонён: {transcript.error}")
                    return None
                ref_text = transcript.text
                voice_cfg = dict(voice_cfg)
                voice_cfg["omnivoice_ref_audio"] = str(ref_path)
                voice_cfg["omnivoice_ref_text"] = ref_text
        py_path = _omni_python(voice_cfg)
        if not py_path.is_file():
            log("Не найдено окружение OmniVoice. Запусти install_omnivoice_windows.bat или укажи omnivoice_python в config.json.")
            return None
        worker = None
        if voice_cfg.get("omnivoice_persistent_worker", True):
            worker = self._get_omnivoice_worker()
            if worker.render(text, wav_path, voice_cfg):
                return wav_path
            if worker.stop_requested.is_set():
                return None
            log("OmniVoice worker не создал WAV, пробую одноразовый subprocess.")
        wav_path.unlink(missing_ok=True)
        text_file = self.tmp_dir / f"host_{h}_omnivoice.txt"
        text_file.write_text(text, encoding="utf-8")
        helper = BASE_DIR / "tools" / "omnivoice_render.py"
        cmd = [
            str(py_path), str(helper),
            "--mode", str(voice_cfg.get("omnivoice_mode", "clone")),
            "--model", _omni_model(voice_cfg),
            "--text-file", str(text_file),
            "--output", str(wav_path),
            "--device", str(voice_cfg.get("omnivoice_device", "auto")),
            "--steps", str(int(voice_cfg.get("omnivoice_steps", 16))),
            "--speed", str(float(voice_cfg.get("omnivoice_speed", 1.0))),
            "--tail-silence-ms", str(int(voice_cfg.get("omnivoice_tail_silence_ms", 260))),
            "--pronunciation-file", str(BASE_DIR / str(voice_cfg.get("omnivoice_pronunciation_file") or "prompts/pronunciation_ru.tsv")),
        ]
        if str(voice_cfg.get("omnivoice_mode", "clone")).lower().strip() != "design":
            cmd.extend(["--ref-audio", str(ref_path)])
            if ref_text:
                cmd.extend(["--ref-text", ref_text])
        instruct = str(voice_cfg.get("omnivoice_instruct", "") or "").strip()
        if instruct:
            cmd.extend(["--instruct", instruct])
        if not bool(voice_cfg.get("omnivoice_normalize_ru", True)):
            cmd.append("--no-ru-normalize")
        env = _omni_environment(voice_cfg)
        timeout = int(voice_cfg.get("omnivoice_worker_job_timeout_sec", self.cfg.get("tts_subprocess_timeout_sec", 900)))
        if worker is not None and worker.stop_requested.is_set():
            return None
        res = run_subprocess(cmd, timeout=timeout, env=env)
        if res.returncode != 0 or not wav_path.exists() or wav_path.stat().st_size < 1024:
            log("OmniVoice не смог создать озвучку:")
            combined = ((res.stderr or "") + "\n" + (res.stdout or "")).strip()
            log(combined[-3000:] if combined else f"returncode={res.returncode}, stdout/stderr пустые")
            return None
        return wav_path

    def _lmstudio_tts_to_mp3(self, text: str, out_mp3: Path, voice_cfg: Dict[str, Any]) -> bool:
        """Experimental OpenAI-compatible /audio/speech backend.
        This only works if the running LM Studio build/model exposes a real audio endpoint.
        Many GGUF TTS models load in LM Studio as text models and do not return playable audio.
        """
        base = str(voice_cfg.get("lmstudio_tts_base_url") or self.cfg.get("lmstudio_tts_base_url") or self.cfg.get("lm_base_url") or "http://127.0.0.1:1234/v1").rstrip("/")
        model = str(voice_cfg.get("lmstudio_tts_model") or self.cfg.get("lmstudio_tts_model") or self.cfg.get("lm_model") or "local-model").strip() or "local-model"
        voice = str(voice_cfg.get("lmstudio_tts_voice") or self.cfg.get("lmstudio_tts_voice") or "default").strip() or "default"
        fmt = str(voice_cfg.get("lmstudio_tts_response_format") or self.cfg.get("lmstudio_tts_response_format") or "mp3").strip().lower() or "mp3"
        speed = float(voice_cfg.get("lmstudio_tts_speed", self.cfg.get("lmstudio_tts_speed", 1.0)))
        timeout = float(voice_cfg.get("lmstudio_tts_timeout_sec", self.cfg.get("lmstudio_tts_timeout_sec", 180)))
        url = base + "/audio/speech"
        payload = {
            "model": model,
            "input": text,
            "voice": voice,
            "response_format": fmt,
            "speed": speed,
        }
        try:
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            url = require_http_url(url)
            req = urllib.request.Request(url, data=raw, headers={"Content-Type": "application/json", "Accept": "audio/*"}, method="POST")
            with urllib.request.urlopen(req, timeout=timeout) as resp:  # nosec B310
                data = resp.read()
                ctype = str(resp.headers.get("Content-Type", ""))
            if len(data) < 1024:
                log(f"LM Studio TTS вернул слишком мало данных ({len(data)} байт), content-type={ctype}")
                return False
            # If LM Studio returns JSON/error text with status 200, do not save it as audio.
            head = data[:80].lstrip().lower()
            if head.startswith(b"{") or head.startswith(b"[") or b"application/json" in ctype.lower().encode("ascii", "ignore"):
                try:
                    msg = data.decode("utf-8", "replace")[:1200]
                except Exception:
                    msg = repr(data[:300])
                log("LM Studio TTS вернул JSON/текст вместо аудио: " + msg)
                return False
            tmp = self.tmp_dir / f"lm_tts_{uuid.uuid4().hex}.{'wav' if fmt == 'wav' else 'mp3'}"
            try:
                tmp.write_bytes(data)
                if tmp.suffix == ".mp3":
                    tmp.replace(out_mp3)
                    return True
                return self._wav_to_mp3(tmp, out_mp3)
            finally:
                tmp.unlink(missing_ok=True)
        except urllib.error.HTTPError as e:
            try:
                body = e.read().decode("utf-8", "replace")[:1200]
            except Exception:
                body = ""
            log(f"LM Studio TTS HTTP {e.code}: {body or e.reason}")
            log("Подсказка: если GGUF TTS модель просто загружена как обычная chat-модель, LM Studio может не иметь рабочего /v1/audio/speech для неё. Тогда этот backend не сможет создать MP3.")
            return False
        except Exception as e:
            log(f"LM Studio TTS ошибка: {e}")
            return False

    def _wav_to_mp3(self, wav_path: Path, out_mp3: Path) -> bool:
        return self._encode_mp3(["-i", str(wav_path)], out_mp3)

    def _encode_mp3(self, input_args: List[str], out_mp3: Path) -> bool:
        """Publish a cache entry only after FFmpeg has completed successfully."""
        ffmpeg = str(self.cfg.get("ffmpeg_path", "ffmpeg"))
        if not executable_exists(ffmpeg):
            log("Не найден FFmpeg. Укажи путь к ffmpeg.exe в config.json или добавь ffmpeg в PATH.")
            return False
        out_mp3.parent.mkdir(parents=True, exist_ok=True)
        staged = self.tmp_dir / f"encode_{uuid.uuid4().hex}.mp3"
        cmd = [
            ffmpeg, "-hide_banner", "-loglevel", "error", "-xerror", "-y", *input_args,
            "-vn", "-ar", "44100", "-ac", "2", "-b:a", f"{int(self.cfg.get('bitrate_kbps', 128))}k",
            str(staged),
        ]
        try:
            result = run_subprocess(cmd, timeout=120)
            if result.returncode or not _audio_file_ready(staged):
                log("FFmpeg не смог создать MP3: " + (result.stderr or result.stdout or "").strip())
                return False
            staged.replace(out_mp3)
            return True
        except (OSError, subprocess.SubprocessError) as exc:
            log(f"FFmpeg не смог создать MP3: {exc}")
            return False
        finally:
            staged.unlink(missing_ok=True)

    def cleanup_cache(self, *, keep: Optional[List[Path]] = None) -> None:
        try:
            active_paths = self.cache_paths_provider() if self.cache_paths_provider else []
        except Exception as exc:
            log(f"Очистка TTS-кэша пропущена: не удалось получить активные файлы: {exc}")
            return
        with self.cache_lock:
            if self._cache_cleanup_depth:
                return
            self._cleanup_cache_locked([*(keep or []), *active_paths])

    def _cleanup_cache_locked(self, keep: List[Path]) -> None:
        max_files = max(1, int(self.cfg.get("max_cached_spoken_files", 120)))
        files = sorted(
            list(self.cache_dir.glob("host_*.mp3")) + list(self.cache_dir.glob("dialogue_*.mp3")),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        with self.cache_lock:
            protected = set(self.protected_cache_paths)
        protected.update(path.resolve() for path in keep)
        # Persisted plans are protected as well, including plans restored after
        # an application restart when the engine has not yet rebuilt its index.
        plan_files = set((self.cache_dir.parent / "show_plans").glob("*.json"))
        configured_plan = Path(str(self.cfg.get("show_plan_output_file", "cache/show_plans/last_show_plan.json")))
        if not configured_plan.is_absolute():
            configured_plan = BASE_DIR / configured_plan
        plan_files.add(configured_plan)
        for plan_file in plan_files:
            try:
                payload = json.loads(plan_file.read_text(encoding="utf-8"))
                for item in payload.get("items", []) if isinstance(payload, dict) else []:
                    if isinstance(item, dict) and item.get("kind") == "speech":
                        candidate = Path(str(item.get("path") or ""))
                        if not candidate.is_absolute():
                            candidate = self.cache_dir.parent / candidate
                        protected.add(candidate.resolve())
            except (OSError, ValueError, TypeError):
                continue
        removable = [p for p in files if p.resolve() not in protected]
        for p in removable[max_files:]:
            try:
                p.unlink()
            except Exception:
                pass
        cutoff = time.time() - 24 * 3600
        for p in self.tmp_dir.glob("*"):
            try:
                if p.stat().st_mtime < cutoff:
                    p.unlink()
            except Exception:
                pass

