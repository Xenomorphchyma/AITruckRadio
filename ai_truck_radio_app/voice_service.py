"""Share a single OmniVoice startup between the panel and the broadcast."""

from __future__ import annotations

import threading
from typing import Any

from ai_truck_radio_app.config import OMNI_BACKENDS, log
from ai_truck_radio_app.tts import TTS


class VoiceService:
    def __init__(self, tts: TTS):
        self.tts = tts
        self.lock = threading.RLock()
        self.thread: threading.Thread | None = None
        self.state = "not_initialized"
        self.error = ""

    def status(self) -> dict[str, Any]:
        status = self.tts.runtime_status()
        if status["tts_backend"] not in OMNI_BACKENDS or not self.tts.cfg.get("omnivoice_persistent_worker", True):
            return status
        with self.lock:
            if self.state == "stopping":
                return {**status, "tts_ready": False, "tts_status": "stopping"}
            if status["tts_ready"] or status["tts_status"] != "not_initialized":
                return status
            if self.state == "ready":
                return {**status, "tts_status": "unavailable"}
            return {**status, "tts_status": self.state, **({"tts_error": self.error} if self.error else {})}

    def _load(self) -> None:
        with self.lock:
            if self.state != "starting":
                return
        error = ""
        try:
            if not self.tts.start_omnivoice_worker(self.tts.cfg.get("hosts")):
                error = "Проверьте окружение OmniVoice, путь к Python и журнал приложения."
        except Exception as exc:
            error = str(exc)
            log(f"OmniVoice: {exc}")
        with self.lock:
            if self.state == "starting":
                self.state = "error" if error else "ready"
                self.error = error
                return
        # Stop can arrive before the loader has even constructed the worker.
        self.tts.stop_omnivoice_worker()

    def start(self) -> tuple[bool, str]:
        cfg = self.tts.cfg
        if str(cfg.get("tts_backend", "")).strip().lower() not in OMNI_BACKENDS:
            return False, "Сначала выберите OmniVoice и сохраните настройки."
        if not cfg.get("omnivoice_persistent_worker", True):
            return False, "Включите «Держать OmniVoice в фоне» и сохраните настройки."
        with self.lock:
            if self.state == "stopping":
                return False, "OmniVoice останавливается."
            if self.thread and self.thread.is_alive():
                return False, "OmniVoice уже запускается."
            if self.tts.runtime_status()["tts_ready"]:
                return False, "OmniVoice уже запущен."
            self.state, self.error = "starting", ""
            self.thread = threading.Thread(target=self._load, name="omnivoice-load", daemon=True)
            self.thread.start()
        return True, "OmniVoice загружается в фоне."

    def prewarm(self, cancel: threading.Event | None = None) -> None:
        if not self.tts.cfg.get("omnivoice_prewarm_on_radio_start", True):
            return
        # Stop either wins this lock before dispatch or observes the loader.
        # Never hold it while waiting for a potentially slow model load.
        with self.lock:
            if cancel is not None and cancel.is_set():
                return
            self.start()
            thread = self.thread
        while thread and thread.is_alive():
            if cancel is not None and cancel.is_set():
                return
            thread.join(timeout=0.1)

    def stop(self) -> tuple[bool, str]:
        with self.lock:
            loading = self.state == "starting"
            self.state, self.error = "stopping", ""
        try:
            stopped = self.tts.stop_omnivoice_worker() or loading
        finally:
            with self.lock:
                self.state = "stopped"
        return stopped, "OmniVoice остановлен." if stopped else "OmniVoice уже был остановлен."
