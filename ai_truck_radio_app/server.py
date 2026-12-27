# -*- coding: utf-8 -*-
from __future__ import annotations

import json
import ipaddress
import math
from contextlib import nullcontext
import mimetypes
import urllib.parse
from http.server import BaseHTTPRequestHandler
from email.parser import BytesParser
from email import policy
from typing import Any, Callable, Dict, Optional
from pathlib import Path

from ai_truck_radio_app.config import (
    BASE_DIR,
    CONFIG_PATH,
    APP_NAME,
    APP_VERSION,
    DEFAULT_CONFIG,
    log,
)
from ai_truck_radio_app.entertainment_history import clear_history
from ai_truck_radio_app.panel import render_panel
from ai_truck_radio_app.ref_voice import inspect_reference_pair, reference_upload
from ai_truck_radio_app.settings_profiles import SettingsProfileStore
from ai_truck_radio_app.settings_schema import settings_schema, validate_setting_updates


MAX_FORM_BYTES = 1 * 1024 * 1024
MAX_UPLOAD_BYTES = 82 * 1024 * 1024
SETTINGS_PROFILES_PATH = BASE_DIR / "settings_profiles.json"


class RequestTooLarge(ValueError):
    pass


def _content_length(handler: BaseHTTPRequestHandler, limit: int) -> int:
    raw = handler.headers.get("Content-Length", "0") or "0"
    try:
        length = int(raw)
    except ValueError as exc:
        raise ValueError("Некорректный Content-Length.") from exc
    if length < 0:
        raise ValueError("Некорректный Content-Length.")
    if length > limit:
        raise RequestTooLarge(f"Размер запроса превышает лимит {limit // (1024 * 1024)} МБ.")
    return length


def _is_loopback_host(value: str) -> bool:
    value = value.strip().lower().strip("[]")
    if value == "localhost":
        return True
    try:
        return ipaddress.ip_address(value).is_loopback
    except ValueError:
        return False


def _finite_number(raw: Any, key: str, *, minimum: float = -1_000_000.0, maximum: float = 1_000_000.0) -> float:
    try:
        value = float(str(raw).replace(",", "."))
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{key} должен быть числом.") from exc
    if not math.isfinite(value) or not minimum <= value <= maximum:
        raise ValueError(f"{key} должен быть конечным числом в диапазоне {minimum:g}–{maximum:g}.")
    return value


def _safe_history_setting(value: str) -> str:
    raw = str(value or "").strip()
    candidate = Path(raw)
    if not raw or candidate.is_absolute():
        raise ValueError("Журнал рубрик должен быть относительным путём внутри cache/.")
    resolved = (BASE_DIR / candidate).resolve()
    cache_root = (BASE_DIR / "cache").resolve()
    try:
        resolved.relative_to(cache_root)
    except ValueError as exc:
        raise ValueError("Журнал рубрик можно хранить только внутри cache/.") from exc
    return resolved.relative_to(BASE_DIR.resolve()).as_posix()


def _json_safe_value(value: Any, key: str, depth: int = 0) -> Any:
    if depth > 8:
        raise ValueError(f"{key} слишком глубоко вложен.")
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError(f"{key} содержит неконечное число.")
        return value
    if isinstance(value, dict):
        if len(value) > 200:
            raise ValueError(f"{key} содержит слишком много полей.")
        return {str(k): _json_safe_value(v, f"{key}.{k}", depth + 1) for k, v in value.items()}
    if isinstance(value, list):
        if len(value) > 200:
            raise ValueError(f"{key} содержит слишком много элементов.")
        return [_json_safe_value(v, key, depth + 1) for v in value]
    if value is None or isinstance(value, (str, int, bool)):
        return value
    raise ValueError(f"{key} содержит неподдерживаемое значение.")


def bool_from_form(value: Optional[str]) -> bool:
    return str(value or "").lower() in {"1", "true", "on", "yes", "да"}


def parse_settings_form(form: Dict[str, str], current: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Coerce only submitted fields using the same schema as the settings panel."""
    schema = settings_schema(DEFAULT_CONFIG)
    updates: Dict[str, Any] = {}
    for key, raw in form.items():
        if key not in DEFAULT_CONFIG:
            continue
        spec = schema[key]
        kind = spec["type"]
        if kind == "boolean":
            updates[key] = bool_from_form(raw)
        elif kind in {"integer", "number"}:
            number = _finite_number(
                raw, key, minimum=spec.get("min", -1_000_000), maximum=spec.get("max", 1_000_000)
            )
            if kind == "integer" and not number.is_integer():
                raise ValueError(f"{key} должен быть целым числом.")
            updates[key] = int(number) if kind == "integer" else number
        elif kind == "string":
            if len(raw) > 16_000:
                raise ValueError(f"{key} слишком длинный.")
            updates[key] = raw.strip()

    if "reference_asr_level" in updates:
        level = updates["reference_asr_level"].lower()
        if level not in {"fast", "balanced", "maximum"}:
            raise ValueError("reference_asr_level должен быть fast, balanced или maximum.")
        updates["reference_asr_level"] = level
    if "entertainment_history_file" in updates:
        history = updates["entertainment_history_file"]
        if current and history == current.get("entertainment_history_file"):
            # A --cache-dir launch supplies an absolute path. Never accept a new one from HTTP.
            del updates["entertainment_history_file"]
        else:
            updates["entertainment_history_file"] = _safe_history_setting(history)
    if "hosts_json" in form:
        try:
            hosts_data = json.loads(form.get("hosts_json") or "[]")
        except json.JSONDecodeError as exc:
            raise ValueError("hosts_json должен содержать корректный JSON-массив ведущих.") from exc
        if not isinstance(hosts_data, list):
            raise ValueError("hosts_json должен содержать JSON-массив ведущих.")
        clean_hosts = []
        for h in hosts_data:
            if not isinstance(h, dict):
                raise ValueError("Каждый профиль ведущего должен быть JSON-объектом.")
            nm = str(h.get("name", "")).strip()
            if not nm:
                raise ValueError("У каждого ведущего должно быть непустое имя.")
            aliases_raw = h.get("aliases")
            if isinstance(aliases_raw, str):
                aliases = [x.strip() for x in aliases_raw.split(",") if x.strip()]
            elif isinstance(aliases_raw, list):
                aliases = [str(x).strip() for x in aliases_raw if str(x).strip()]
            else:
                aliases = []
            # Host profiles contain backend-specific fields
            # that evolve independently. Preserve every
            # JSON-safe supplied field instead of silently
            # erasing voices/personas unknown to this server.
            clean = _json_safe_value(dict(h), "hosts")
            clean["name"] = nm
            clean["aliases"] = aliases
            for flag in ("enabled", "intro_enabled", "regular_enabled"):
                if flag in clean:
                    value = clean[flag]
                    clean[flag] = bool_from_form(value) if isinstance(value, str) else bool(value)
            try:
                weight = float(clean.get("air_weight", 1.0))
            except (TypeError, ValueError) as exc:
                raise ValueError("air_weight ведущего должен быть числом.") from exc
            if not math.isfinite(weight) or not 0 <= weight <= 100.0:
                raise ValueError("air_weight ведущего должен быть в диапазоне 0–100.")
            clean["air_weight"] = weight
            clean_hosts.append(clean)
        if clean_hosts:
            updates["hosts"] = clean_hosts
    return validate_setting_updates(updates, DEFAULT_CONFIG)


def make_stream_url(cfg: Dict[str, Any]) -> str:
    return f"http://{cfg['host']}:{int(cfg['port'])}/stream.mp3"


def make_ets2_line(cfg: Dict[str, Any]) -> str:
    """Backward-compatible stream descriptor used by old integrations."""
    url = f"http://{cfg['host']}:{int(cfg['port'])}/stream.mp3"
    station = str(cfg.get("station_name", "AI Truck Radio"))
    genre = str(cfg.get("station_genre", "AI"))
    lang = str(cfg.get("station_language", "RU"))
    bitrate = int(cfg.get("bitrate_kbps", 128))
    return f'stream_data[999]: "{url}|{station}|{genre}|{lang}|{bitrate}|1"'


def parse_post(handler: BaseHTTPRequestHandler) -> Dict[str, str]:
    length = _content_length(handler, MAX_FORM_BYTES)
    raw = handler.rfile.read(length).decode("utf-8", errors="replace") if length > 0 else ""
    parsed = urllib.parse.parse_qs(raw, keep_blank_values=True)
    return {k: v[-1] if v else "" for k, v in parsed.items()}


def parse_multipart(handler: BaseHTTPRequestHandler) -> tuple[Dict[str, str], Dict[str, Dict[str, Any]]]:
    content_type = handler.headers.get("Content-Type", "")
    length = _content_length(handler, MAX_UPLOAD_BYTES)
    raw = handler.rfile.read(length) if length > 0 else b""
    message = BytesParser(policy=policy.default).parsebytes(
        ("Content-Type: " + content_type + "\r\nMIME-Version: 1.0\r\n\r\n").encode("utf-8") + raw
    )
    if message.get_content_type() != "multipart/form-data" or not message.is_multipart() or message.defects:
        raise ValueError("Некорректный multipart-запрос или boundary.")
    fields: Dict[str, str] = {}
    files: Dict[str, Dict[str, Any]] = {}
    for part in message.iter_parts():
        if part.defects or part.is_multipart():
            raise ValueError("Некорректная часть multipart-запроса.")
        if part.get_content_disposition() != "form-data":
            continue
        name = part.get_param("name", header="content-disposition")
        if not isinstance(name, str) or not name:
            continue
        body = part.get_payload(decode=True)
        if not isinstance(body, bytes):
            raise ValueError("Некорректные данные multipart-запроса.")
        filename = part.get_filename()
        if filename is not None:
            files[name] = {"filename": filename, "content": body, "content_type": part.get_content_type()}
        else:
            fields[name] = body.decode("utf-8", errors="replace")
    return fields, files


def make_handler(engine: Any, cfg: Dict[str, Any], start_hotkey_callback: Optional[Callable[[Any], None]] = None):
    config_path = getattr(engine, "config_path", CONFIG_PATH)
    profiles_path = SETTINGS_PROFILES_PATH if config_path == CONFIG_PATH else config_path.with_suffix(".profiles.json")
    profile_store = SettingsProfileStore(profiles_path, DEFAULT_CONFIG)

    class Handler(BaseHTTPRequestHandler):
        server_version = f"{APP_NAME}/{APP_VERSION}"

        def log_message(self, format: str, *args: Any) -> None:
            return

        def _local_request_allowed(self) -> bool:
            """Reject cross-site writes and Host-header rebinding against the local UI."""
            def reject(message: str) -> bool:
                # Consume a small declared body before replying. On Windows this
                # avoids a TCP reset that can hide the useful 403 from clients.
                try:
                    length = _content_length(self, MAX_FORM_BYTES)
                    if length:
                        self.rfile.read(length)
                except Exception:
                    pass
                self.send_json({"ok": False, "error": message}, status=403)
                return False
            if not _is_loopback_host(str(self.client_address[0])):
                return reject("Локальная панель принимает управляющие запросы только с loopback.")
            host_header = str(self.headers.get("Host", "")).strip()
            if host_header:
                host = host_header.rsplit(":", 1)[0] if not host_header.startswith("[") else host_header.split("]", 1)[0] + "]"
                if not _is_loopback_host(host):
                    return reject("Host должен быть localhost или loopback-адресом.")
            origin = str(self.headers.get("Origin", "")).strip()
            if origin:
                parsed = urllib.parse.urlparse(origin)
                if parsed.scheme != "http" or not parsed.hostname or not _is_loopback_host(parsed.hostname):
                    return reject("Cross-origin запрос к локальной панели отклонён.")
            return True

        def do_GET(self) -> None:
            path = self.path.split("?", 1)[0]
            # Only the stream can be exposed to ordinary external audio players.
            # HTML embeds the same private configuration as the management API.
            if path != "/stream.mp3" and not self._local_request_allowed():
                return
            if path in ["/", "/index.html"]:
                self.send_html()
            elif path == "/stream.mp3":
                self.stream_live()
            elif path in ["/status.json", "/api/status"]:
                self.send_json(engine.status_snapshot())
            elif path == "/api/show_plan/item/audio":
                query = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
                try:
                    index = int(str((query.get("index") or [""])[-1]))
                except (TypeError, ValueError):
                    self.send_json({"ok": False, "error": "index должен быть целым номером элемента."}, status=400)
                    return
                audio_path = engine.get_show_plan_item_audio(index)
                if audio_path is None:
                    self.send_json({"ok": False, "error": "Озвучка для этого речевого элемента недоступна или устарела."}, status=404)
                    return
                self.send_audio_file(audio_path)
            elif path == "/api/config/defaults":
                self.send_json({"ok": True, "defaults": DEFAULT_CONFIG})
            elif path == "/api/config/schema":
                self.send_json({"ok": True, "schema": settings_schema(DEFAULT_CONFIG)})
            elif path == "/api/settings_profiles":
                self.send_json({"ok": True, "profiles": profile_store.list_profiles()})
            elif path == "/api/reference_voice/quality":
                reports = []
                references = BASE_DIR / "references"
                for audio_path in sorted(references.glob("*.wav")):
                    report = inspect_reference_pair(engine.cfg, audio_path, audio_path.with_suffix(".txt"))
                    reports.append({
                        "name": audio_path.stem,
                        "audio_path": report.audio_path,
                        "text_path": report.text_path,
                        "ok": report.ok,
                        "audio_ok": report.audio_ok,
                        "duration_sec": report.duration_sec,
                        "sample_rate": report.sample_rate,
                        "channels": report.channels,
                        "transcript_ok": report.transcript.ok,
                        "word_count": report.transcript.word_count,
                        "warnings": list(report.warnings),
                        "error": report.error,
                    })
                self.send_json({"ok": True, "reports": reports})
            elif path == "/api/models":
                probe = engine.lm.probe_models() if hasattr(engine.lm, "probe_models") else {
                    "reachable": True,
                    "models": engine.lm.list_models(),
                    "catalog_models": engine.lm.list_models(),
                    "error": "",
                }
                loaded_models = list(probe.get("models") or [])
                models = list(probe.get("catalog_models") or loaded_models)
                configured = {
                    "lm_model": str(engine.cfg.get("lm_model") or "local-model"),
                    "track_analyzer_model": str(engine.cfg.get("track_analyzer_model") or "local-model"),
                    "entertainment_model": str(engine.cfg.get("entertainment_model") or "local-model"),
                    "news_agent_model": str(engine.cfg.get("news_agent_model") or "local-model"),
                }
                self.send_json({
                    "models": models,
                    "loaded_models": loaded_models,
                    "reachable": bool(probe.get("reachable")),
                    "error": str(probe.get("error") or ""),
                    "used": engine.lm.pick_model() if loaded_models else str(engine.cfg.get("lm_model") or "local-model"),
                    "configured": configured,
                    "available": {
                        key: bool(value == "local-model" and loaded_models or value in loaded_models)
                        for key, value in configured.items()
                    },
                })
            else:
                self.send_json({"ok": False, "error": "Маршрут не найден."}, status=404)

        def do_POST(self) -> None:
            if not self._local_request_allowed():
                return
            path = self.path.split("?", 1)[0]
            try:
                self._do_post(path)
            except RequestTooLarge as e:
                self.send_json({"ok": False, "error": str(e)}, status=413)
            except ValueError as e:
                self.send_json({"ok": False, "error": str(e)}, status=400)
            except Exception as e:
                log(f"HTTP API error {path}: {e}")
                self.send_json({"ok": False, "error": "Внутренняя ошибка API."}, status=500)

        def _do_post(self, path: str) -> None:
            if path == "/api/skip":
                engine.request_skip("web")
                self.send_json({"ok": True})
            elif path == "/api/radio/start":
                form = parse_post(self)
                clean = bool_from_form(form.get("clean")) if "clean" in form else bool(engine.cfg.get("clean_generated_on_start", True))
                started = engine.start_async(clean_generated=clean)
                start_hotkey_callback(engine) if start_hotkey_callback else None
                self.send_json({"ok": started, "started": started, "starting": engine.is_starting(), "running": engine.is_running(), "cleanup_requested": clean}, status=202 if started else 409)
            elif path == "/api/radio/stop":
                engine.stop()
                self.send_json({"ok": True, "running": engine.is_running()})
            elif path == "/api/omnivoice/start":
                started, message = engine.start_omnivoice_service_async()
                self.send_json({"ok": True, "started": started, "message": message, **engine._tts_runtime_status()})
            elif path == "/api/omnivoice/stop":
                stopped, message = engine.stop_omnivoice_service()
                self.send_json({"ok": True, "stopped": stopped, "message": message, **engine._tts_runtime_status()})
            elif path == "/api/radio/restart":
                form = parse_post(self)
                clean = bool_from_form(form.get("clean")) if "clean" in form else bool(engine.cfg.get("clean_generated_on_restart", True))
                engine.stop()
                if engine.broadcast_thread and engine.broadcast_thread.is_alive():
                    engine.broadcast_thread.join(timeout=5.0)
                started = engine.start_async(clean_generated=clean)
                start_hotkey_callback(engine) if start_hotkey_callback else None
                self.send_json({"ok": started, "started": started, "starting": engine.is_starting(), "running": engine.is_running(), "cleanup_requested": clean}, status=202 if started else 409)
            elif path == "/api/clear_generated":
                if engine.is_running() or engine.is_starting():
                    self.send_json({"ok": False, "error": "Сначала останови радио или дождись завершения запуска."}, status=409)
                else:
                    stats = engine.cleanup_generated_radio_files()
                    if stats.get("skipped"):
                        self.send_json({"ok": False, "error": stats.get("reason") or "Очистка недоступна.", **stats}, status=409)
                    elif stats.get("errors"):
                        self.send_json({"ok": False, "error": "Часть файлов удалить не удалось.", **stats}, status=500)
                    else:
                        self.send_json({"ok": True, **stats})
            elif path == "/api/entertainment/history/clear":
                count = clear_history(engine.cfg)
                engine.entertainment_pack = {}
                engine.entertainment_pack_date = ""
                self.send_json({"ok": True, "removed": count})
            elif path == "/api/reference_voice/upload":
                try:
                    form, files = parse_multipart(self)
                    upload = files.get("audio")
                    if not upload:
                        self.send_json({"ok": False, "error": "Файл audio не передан."}, status=400)
                        return
                    target_type = str(form.get("target_type") or "host").strip().lower()
                    if target_type not in {"host", "guest"}:
                        self.send_json({"ok": False, "error": "target_type должен быть host или guest."}, status=400)
                        return
                    hosts = [dict(h) if isinstance(h, dict) else h for h in engine.cfg.get("hosts") or []]
                    host_index = None
                    target_name = str(form.get("name") or "").strip()
                    if target_type == "host":
                        try:
                            host_index = int(form.get("host_index", "0"))
                        except ValueError as exc:
                            raise ValueError("Некорректный номер ведущего.") from exc
                        if host_index < 0 or host_index >= len(hosts) or not isinstance(hosts[host_index], dict):
                            self.send_json({"ok": False, "error": "Выбранный ведущий не найден."}, status=404)
                            return
                        target_name = target_name or str(hosts[host_index].get("name") or f"host_{host_index + 1}").strip()

                    manual_text = str(form.get("manual_text") or "").strip()
                    asr_backend = str(form.get("asr_backend") or engine.cfg.get("reference_asr_backend") or "faster-whisper").strip().lower()
                    asr_level = str(form.get("asr_level") or "balanced").strip().lower()
                    if asr_backend not in {"faster-whisper", "whisper", "gigaam", "manual"}:
                        self.send_json({"ok": False, "error": "Неизвестный движок распознавания reference-аудио."}, status=400)
                        return
                    if asr_level not in {"fast", "balanced", "maximum"}:
                        self.send_json({"ok": False, "error": "Неизвестный уровень распознавания reference-аудио."}, status=400)
                        return
                    if asr_backend == "manual" and not manual_text:
                        self.send_json({"ok": False, "error": "Для режима «Только мой текст» заполните точную расшифровку."}, status=400)
                        return
                    if target_type == "guest":
                        target_name = str(engine.cfg.get("guest_name") or "guest")
                    previous_guest = tuple(engine.cfg.get(k) for k in ("guest_name", "guest_ref_audio", "guest_ref_text"))
                    runtime_error = ""
                    with reference_upload(
                        engine.cfg, target_type, target_name, str(upload.get("filename") or ""),
                        bytes(upload.get("content") or b""), manual_text,
                        backend=asr_backend, level=asr_level,
                        transcribe=bool_from_form(form.get("auto_transcribe")) and asr_backend != "manual",
                    ) as voice:
                        # ASR can take minutes. Do not publish over a concurrent edit.
                        with getattr(engine, "config_lock", nullcontext()):
                            if target_type == "guest":
                                if previous_guest != tuple(engine.cfg.get(k) for k in ("guest_name", "guest_ref_audio", "guest_ref_text")):
                                    raise ValueError("Настройки гостя изменились. Повторите загрузку.")
                                changes = {
                                    "guest_voice_mode": "reference",
                                    "guest_ref_audio": voice.audio,
                                    "guest_ref_text": voice.sidecar,
                                }
                            else:
                                if engine.cfg.get("hosts") != hosts:
                                    raise ValueError("Список ведущих изменился. Повторите загрузку.")
                                if host_index is None:
                                    raise ValueError("Не указан ведущий.")
                                updated = list(hosts)
                                updated[host_index] = {
                                    **hosts[host_index], "omnivoice_mode": "clone",
                                    "omnivoice_ref_audio": voice.audio, "omnivoice_ref_text": voice.text,
                                }
                                changes = {"hosts": updated}
                            try:
                                engine.update_config(changes)
                            except Exception as exc:
                                # Rebuilding runtime clients can fail after the settings are committed.
                                # Never roll back files already referenced by the saved configuration.
                                if engine.cfg.get("guest_ref_audio") != voice.audio and not any(
                                    h.get("omnivoice_ref_audio") == voice.audio
                                    for h in engine.cfg.get("hosts", []) if isinstance(h, dict)
                                ):
                                    raise
                                log(f"Reference saved, runtime update failed: {exc}")
                                runtime_error = "Голос сохранён. Перезапустите радио, чтобы применить настройки."
                    if runtime_error:
                        self.send_json({"ok": False, "error": runtime_error}, status=500)
                        return
                    model_labels = {
                        ("faster-whisper", "fast"): "Whisper small",
                        ("faster-whisper", "balanced"): "Whisper large-v3-turbo",
                        ("faster-whisper", "maximum"): "Whisper large-v3",
                        ("whisper", "fast"): "Whisper small",
                        ("whisper", "balanced"): "Whisper large-v3-turbo",
                        ("whisper", "maximum"): "Whisper large-v3",
                        ("gigaam", "fast"): "GigaAM-v3 e2e CTC",
                        ("gigaam", "balanced"): "GigaAM-v3 e2e RNNT",
                        ("gigaam", "maximum"): "GigaAM-v3 e2e RNNT + CTC",
                    }
                    asr_model = model_labels.get((asr_backend, asr_level), asr_backend) if voice.transcribed else "Ручной текст"
                    self.send_json({
                        "ok": True,
                        "target_type": target_type,
                        "host_index": host_index,
                        "ref_audio": voice.audio,
                        "ref_text_file": voice.sidecar,
                        "ref_text": voice.text,
                        "asr_ok": voice.transcribed,
                        "asr_error": "",
                        "asr_warning": voice.warning,
                        "asr_model": asr_model,
                        "asr_backend": asr_backend,
                        "asr_level": asr_level,
                    })
                except RequestTooLarge:
                    raise
                except Exception as e:
                    log(f"Reference upload failed: {e}")
                    self.send_json({"ok": False, "error": str(e)}, status=400)
            elif path == "/api/rescan":
                engine.refresh_tracks()
                self.send_json({"ok": True, "music_count": len(engine.tracks)})
            elif path == "/api/track_profiles/build":
                form = parse_post(self)
                limit = None
                try:
                    if form.get("limit"):
                        limit = int(float(str(form.get("limit", "0")).replace(",", ".")))
                except Exception:
                    limit = None
                force_existing = bool_from_form(form.get("force_existing")) if "force_existing" in form else bool(engine.cfg.get("track_profiles_force_rebuild_existing", False))
                engine.update_config({"track_profiles_force_rebuild_existing": force_existing})
                ok = engine.start_track_profiles_build(limit, force_existing=force_existing)
                self.send_json({"ok": True, "started": ok, "status": engine.track_profile_status, "force_existing": force_existing})
            elif path == "/api/track_profiles/cancel":
                cancelled = engine.cancel_track_profiles_build()
                self.send_json({"ok": True, "cancelled": cancelled, "status": engine.track_profile_status})
            elif path == "/api/show_plan/generate":
                form = parse_post(self)
                minutes = None
                try:
                    if form.get("minutes"):
                        minutes = int(float(form.get("minutes", "0")))
                except Exception:
                    minutes = None
                ok = engine.start_show_plan_generation(minutes)
                self.send_json({"ok": True, "started": ok, "status": engine.show_plan_status})
            elif path == "/api/show_plan/cancel":
                cancelled = engine.cancel_show_plan_generation()
                self.send_json({"ok": True, "cancelled": cancelled, "status": engine.show_plan_status})
            elif path == "/api/show_plan/item/text":
                form = parse_post(self)
                try:
                    index = int(str(form.get("index", "")))
                except (TypeError, ValueError):
                    raise ValueError("index должен быть целым номером элемента.")
                result = engine.update_show_plan_item_text(
                    index,
                    form.get("text", ""),
                    rerender=bool_from_form(form.get("rerender")),
                )
                self.send_json({"ok": True, **result})
            elif path == "/api/show_plan/item/action":
                form = parse_post(self)
                try:
                    index = int(str(form.get("index", "")))
                    target_index = int(str(form.get("target_index") or "0"))
                except (TypeError, ValueError):
                    raise ValueError("index и target_index должны быть целыми номерами.")
                result = engine.mutate_show_plan_item(
                    index,
                    form.get("action", ""),
                    target_index=target_index,
                )
                self.send_json({"ok": True, **result})
            elif path == "/api/show_plan/clear":
                removed = engine.clear_show_plan()
                self.send_json({"ok": True, "removed": removed})
            elif path == "/api/news/refresh":
                started = engine.start_news_refresh()
                self.send_json({"ok": True, "started": started, "status": engine.news_status}, status=202 if started else 200)
            elif path == "/api/news/item/status":
                form = parse_post(self)
                item = engine.set_news_item_status(form.get("draft_id", ""), form.get("status", ""))
                self.send_json({"ok": True, "item": item})
            elif path == "/api/show_plan/disable":
                engine.update_config({"show_plan_enabled": False})
                with engine.plan_lock:
                    engine.show_plan_status = "переключаюсь в live-режим; текущий трек/речь аккуратно завершится или будет пропущен"
                engine.skip_event.set()
                self.send_json({"ok": True, "mode": "live"})
            elif path == "/api/show_plan/enable":
                with engine.plan_lock:
                    have_plan = bool(engine.show_plan and engine.show_plan_index < len(engine.show_plan))
                    engine.show_plan_status = "плановый режим включён; готовый план будет взят после текущего элемента" if have_plan else "готового плана нет, запускаю подготовку до включения режима"
                if have_plan:
                    engine.update_config({"show_plan_enabled": True, "show_plan_rebuild_on_start": False})
                else:
                    engine.start_show_plan_generation(None)
                if have_plan:
                    engine.skip_event.set()
                self.send_json({"ok": True, "mode": "planned" if have_plan else "live", "have_plan": have_plan})
            elif path == "/api/show_plan/prepare_next":
                engine._start_prepare_next_show_plan()
                self.send_json({"ok": True, "status": engine.show_plan_status})
            elif path == "/api/config/reset_key":
                form = parse_post(self)
                key = str(form.get("key", "")).strip()
                if key not in DEFAULT_CONFIG:
                    self.send_json({"ok": False, "error": "Неизвестный параметр"}, status=400)
                    return
                engine.update_config({key: DEFAULT_CONFIG[key]})
                self.send_json({"ok": True, "key": key, "value": engine.cfg.get(key)})
            elif path == "/api/settings_profiles/create":
                form = parse_post(self)
                profile = profile_store.create(form.get("name"), engine.cfg)
                self.send_json({"ok": True, "profile": profile, "profiles": profile_store.list_profiles()})
            elif path == "/api/settings_profiles/rename":
                form = parse_post(self)
                profile = profile_store.rename(form.get("id"), form.get("name"))
                self.send_json({"ok": True, "profile": profile, "profiles": profile_store.list_profiles()})
            elif path == "/api/settings_profiles/delete":
                form = parse_post(self)
                profile = profile_store.delete(form.get("id"))
                self.send_json({"ok": True, "profile": profile, "profiles": profile_store.list_profiles()})
            elif path == "/api/settings_profiles/apply":
                form = parse_post(self)
                profile_id = str(form.get("id") or "")
                updates = profile_store.settings_for_apply(profile_id)
                engine.update_config(updates)
                profile = next(
                    (item for item in profile_store.list_profiles() if item["id"] == profile_id),
                    None,
                )
                self.send_json({"ok": True, "profile": profile, "updates": {key: engine.cfg.get(key) for key in updates}})
            elif path == "/api/save_config":
                form = parse_post(self)
                updates = parse_settings_form(form, engine.cfg)
                engine.update_config(updates)
                self.send_json({"ok": True, "updates": {key: engine.cfg.get(key) for key in updates}})
            else:
                self.send_json({"ok": False, "error": "Маршрут не найден."}, status=404)

        def stream_live(self) -> None:
            self.send_response(200)
            self.send_header("Content-Type", "audio/mpeg")
            self.send_header("Cache-Control", "no-cache, no-store, must-revalidate")
            self.send_header("Pragma", "no-cache")
            self.send_header("Connection", "close")
            self.end_headers()
            sid, q = engine.add_subscriber()
            try:
                while True:
                    chunk = q.get()
                    if chunk is None:
                        break
                    self.wfile.write(chunk)
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass
            finally:
                engine.remove_subscriber(sid)

        def send_json(self, data: Dict[str, Any], status: int = 200) -> None:
            raw = json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def send_audio_file(self, path: Path) -> None:
            """Serve only engine-approved plan audio with an explicit length/type."""
            try:
                size = path.stat().st_size
                if size <= 0:
                    raise OSError("empty audio")
            except OSError:
                self.send_json({"ok": False, "error": "Аудиофайл больше недоступен."}, status=404)
                return
            content_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(size))
            self.send_header("Cache-Control", "no-store, max-age=0")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            with path.open("rb") as audio:
                while chunk := audio.read(64 * 1024):
                    self.wfile.write(chunk)

        def send_html(self) -> None:
            snap = engine.status_snapshot()
            html_body = render_panel(engine, engine.cfg, snap, DEFAULT_CONFIG, APP_NAME, APP_VERSION)
            raw = html_body.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    return Handler



