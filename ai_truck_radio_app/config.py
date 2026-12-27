# -*- coding: utf-8 -*-
from __future__ import annotations

import json
import math
import os
import shutil
import subprocess
import tempfile
import threading
import time
import urllib.parse
from copy import deepcopy
from pathlib import Path
from typing import Any, Dict, List, Optional


APP_NAME = "AI Truck Radio"
APP_VERSION = "0.8.1-dev"
BASE_DIR = Path(__file__).resolve().parents[1]
CONFIG_PATH = BASE_DIR / "config.json"
MUSIC_EXTS = {".mp3", ".flac", ".wav", ".ogg", ".oga", ".m4a", ".aac", ".opus", ".wma"}
OMNI_BACKENDS = {"omnivoice", "omnivoice_tts", "omni", "omni_voice"}
LM_TTS_BACKENDS = {"lmstudio_tts", "lmstudio-tts", "lmstudio_audio"}
_JSON_WRITE_LOCK = threading.RLock()

RUS_WEEKDAYS = ["понедельник", "вторник", "среда", "четверг", "пятница", "суббота", "воскресенье"]
RUS_MONTHS = [
    "января", "февраля", "марта", "апреля", "мая", "июня",
    "июля", "августа", "сентября", "октября", "ноября", "декабря",
]


def require_http_url(url: str) -> str:
    parsed = urllib.parse.urlparse(str(url or "").strip())
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError(f"Разрешены только http/https URL: {url!r}")
    return parsed.geturl()


DEFAULT_CONFIG: Dict[str, Any] = {
    "omnivoice_core_profile_version": 1,
    "radio_director_profile_version": 3,
    "radio_panel_profile_version": 2,

    "host": "127.0.0.1",
    "port": 8765,
    "station_name": "Волна FM",
    "station_genre": "Music / Talk",
    "station_language": "RU",
    "bitrate_kbps": 128,

    "music_dir": "music",
    "cache_dir": "cache",
    "shuffle": True,

    "ffmpeg_path": "ffmpeg",
    "ffprobe_path": "",  # пусто = попробовать ffprobe рядом с ffmpeg или из PATH
    "ffmpeg_idle_timeout_sec": 30.0,

    "lm_enabled": True,
    "lm_base_url": "http://127.0.0.1:1234/v1",
    "lm_model": "local-model",  # local-model = первая модель из LM Studio /v1/models
    "lm_temperature": 0.78,
    "lm_max_tokens": 760,
    "lm_timeout_sec": 90,
    "lm_append_no_think": False,  # False = разрешаем Thinking в LM Studio, если он включён в модели
    "lm_reasoning_effort": "auto",  # auto | none | low | medium | high
    "lm_compact_host_prompt": True,
    "lm_host_system_max_chars": 900,
    "lm_host_prompt_max_chars": 4800,
    "lm_host_max_tokens": 760,

    "tts_backend": "omnivoice",  # omnivoice | piper | sapi | lmstudio_tts | none
    "sapi_voice_contains": "",
    "sapi_rate": 0,
    "sapi_volume": 100,

    "piper_exe": "piper",
    "piper_python": ".venv\\Scripts\\python.exe",
    "piper_voice": "ru_RU-ruslan-medium",
    "piper_data_dir": "voices",
    "piper_model": "voices/ru_RU-ruslan-medium.onnx",
    "piper_extra_args": [],

    "omnivoice_python": ".venv_omnivoice\\Scripts\\python.exe",
    "omnivoice_hf_home": ".hf_cache",
    "omnivoice_hf_hub_cache": ".hf_cache/hub",
    "omnivoice_hf_xet_cache": ".hf_cache/xet",
    "omnivoice_torch_home": ".torch_cache",
    "omnivoice_model": "k2-fsa/OmniVoice",
    "omnivoice_device": "auto",  # cuda:0 | cpu | auto
    "omnivoice_mode": "clone",  # clone | design | auto
    "omnivoice_steps": 16,
    "omnivoice_speed": 1.0,
    "omnivoice_tail_silence_ms": 260,
    "omnivoice_persistent_worker": True,
    "omnivoice_worker_start_timeout_sec": 420,
    "omnivoice_worker_job_timeout_sec": 420,
    "omnivoice_pronunciation_file": "prompts/pronunciation_ru.tsv",
    "omnivoice_normalize_ru": True,
    "omnivoice_nonverbal_tags_enabled": True,
    "omnivoice_nonverbal_tags_chance": 0.35,
    "omnivoice_ref_audio": "references/maxim_ref.wav",
    "omnivoice_ref_text": "",
    "omnivoice_instruct": "male, middle-aged, russian accent, low pitch",
    "reference_asr_enabled": True,
    "reference_asr_backend": "faster-whisper",
    "reference_asr_level": "balanced",
    "reference_asr_model": "Systran/faster-whisper-small",
    "reference_asr_device": "cpu",
    "reference_asr_compute_type": "int8",
    "reference_asr_cache_dir": ".hf_cache/asr",
    "reference_asr_language": "ru",
    "reference_asr_beam_size": 5,
    "reference_asr_review_enabled": True,
    "reference_asr_review_model": "large-v3-turbo",
    "reference_asr_review_device": "cpu",
    "reference_asr_review_compute_type": "int8",
    "reference_asr_review_consensus_similarity": 0.86,
    "reference_asr_keep_model_loaded": False,
    "reference_asr_profile_version": 3,

    "lmstudio_tts_base_url": "http://127.0.0.1:1234/v1",
    "lmstudio_tts_model": "local-model",
    "lmstudio_tts_voice": "default",
    "lmstudio_tts_response_format": "mp3",
    "lmstudio_tts_speed": 1.0,
    "lmstudio_tts_timeout_sec": 180,

    "tts_speak_host_names": False,
    "tts_dialogue_split_hosts": True,

    "dj_every_n_tracks_min": 1,
    "dj_every_n_tracks_max": 2,
    "dj_talk_profile": "mixed",  # short | medium | long | mixed
    "dj_medium_talk_chance": 0.38,
    "dj_long_talk_chance": 0.20,
    "dj_topic_mode": "auto",  # auto | music | news | weather | listener_story
    "intro_before_first_track": True,
    "async_prepare_dj": True,
    "startup_intro_wait_sec": 6,
    "startup_intro_blocking": True,
    "never_block_for_dj": True,
    "startup_late_intro_policy": "discard",  # first_break | discard
    "startup_intro_track_specific": True,
    "tts_fallback_enabled": True,
    "tts_fallback_chain": ["piper", "sapi"],
    "tts_debug_log": True,
    "tts_subprocess_timeout_sec": 900,
    "max_cached_spoken_files": 180,

    "radio_autostart": False,
    "clean_generated_on_start": True,
    "clean_generated_on_restart": True,
    "log_client_events": False,
    "subscriber_queue_chunks": 256,
    "empty_radio_silence_seconds": 10,

    "fade_enabled": True,
    "music_fade_in_sec": 0.65,
    "music_fade_out_sec": 0.55,
    "speech_fade_in_sec": 0.03,
    "speech_fade_out_sec": 0.18,
    "transition_silence_sec": 0.0,
    "speech_takeover_enabled": True,
    "speech_takeover_sec": 4.0,
    "speech_takeover_min_track_sec": 45.0,
    "speech_takeover_only_if_prepared": True,
    "speech_takeover_crossfade_enabled": True,

    "speech_bed_enabled": True,
    "speech_bed_dir": "beds",
    "speech_bed_volume": 0.07,  # -23 dB примерно; реальная радио-подложка не должна спорить с речью
    "speech_voice_volume": 1.45,
    "music_volume": 0.78,
    "speech_bed_fade_sec": 0.65,
    "speech_radio_processing_enabled": True,
    "speech_compressor_enabled": True,
    "speech_presence_eq_enabled": True,
    "speech_presence_gain_db": 3.0,
    "speech_loudnorm_enabled": True,
    "speech_loudnorm_i": -12.5,
    "speech_limiter_enabled": True,
    "speech_bed_mode": "generated",  # generated | file | off; generated = мягкая радиоподложка без резкого чужого трека
    "speech_generated_bed_filter": "anoisesrc=color=pink:sample_rate=44100:amplitude=0.018",
    "jingle_enabled": True,
    "jingle_dir": "jingles",
    "jingle_chance_after_speech": 0.55,
    "jingle_volume": 0.28,
    "auto_generate_sweep_jingle": True,

    # Короткие фирменные вставки между треками, если ведущего нет.
    "station_id_enabled": True,
    "station_id_dir": "station_ids",
    "station_id_every_tracks": 2,
    "station_id_chance": 0.45,
    "station_id_volume": 1.0,
    "station_id_fallback_tts_enabled": False,
    "station_id_fallback_texts": [
        "Волна FM. Хорошая музыка рядом.",
        "Волна FM — тёплый эфир и музыка для настроения.",
        "Оставайтесь на Волне FM."
    ],
    # Рубрики и игры между песнями: гороскопы, загадки, игра “ответь неправильно”.
    "entertainment_enabled": False,
    "entertainment_in_live": True,
    "entertainment_in_planned": True,
    "entertainment_integration_mode": "auto_mix",  # auto_mix | separate | combine
    "entertainment_chance": 0.55,
    "entertainment_min_blocks_between": 1,

    "horoscope_enabled": True,
    "horoscope_generate_before_radio": True,
    "horoscope_chunk_min": 2,
    "horoscope_chunk_max": 3,
    "horoscope_blocks_before_riddle_min": 2,
    "horoscope_blocks_before_riddle_max": 3,

    "riddles_enabled": True,
    "riddle_min_blocks_between": 3,
    "riddle_options_count": 4,

    "wrong_answer_game_enabled": True,
    "wrong_answer_game_chance": 0.18,
    "wrong_answer_game_min_blocks_between": 4,

    "entertainment_generate_with_lm": True,
    "entertainment_agent_enabled": True,
    "entertainment_model": "local-model",
    "entertainment_agent_results_per_query": 6,
    "entertainment_agent_max_pages": 6,
    "entertainment_agent_pages_per_topic": 2,
    "entertainment_agent_min_page_chars": 300,
    "entertainment_agent_page_chars": 6000,
    "entertainment_agent_total_evidence_chars": 16000,
    "entertainment_agent_page_timeout_sec": 15,
    "entertainment_agent_max_tokens": 2400,
    "entertainment_agent_temperature": 0.15,
    "entertainment_agent_factcheck_enabled": True,
    "entertainment_agent_no_think": True,
    "entertainment_agent_structured_output": True,
    "entertainment_history_file": "cache/entertainment_history.json",
    "entertainment_history_max_items": 1000,
    "entertainment_daily_cache_dir": "cache/entertainment",
    "entertainment_pack_timeout_sec": 150,
    "entertainment_pack_max_items": 12,
    "horoscope_source_mode": "web_then_lm",  # web_then_lm | lm_by_date | web_only
    "riddle_source_mode": "web_then_lm",  # web_then_lm | lm_by_date | web_only
    "rubric_web_timeout_sec": 18,
    "rubric_web_user_agent": "AITruckRadio/0.7 local radio",
    "guest_enabled": False,
    "guest_in_live": True,
    "guest_in_planned": True,
    "guest_generate_before_radio": True,
    "guest_name": "Гость",
    "guest_role": "слушатель с историей",
    "guest_voice_mode": "design",  # design | reference | auto
    "guest_voice_instruct": "male, young adult, russian accent, moderate pitch",
    "guest_ref_audio": "references/guest_ref.wav",
    "guest_ref_text": "references/guest_ref.txt",
    "guest_chance": 0.14,
    "guest_min_blocks_between": 6,
    "guest_story_count": 6,
    "live_blocking_dj_when_due": True,
    "live_prepare_at_track_start_when_due": True,
    "live_prepare_trigger_fraction": 0.50,
    "live_prepare_trace_logs": True,
    "live_force_early_prepare_when_due": True,
    "startup_intro_reserve_first_track": True,
    "host_should_use_stress_marks": True,
    "strict_duo_intro_require_both": True,
    "strict_duo_intro_retry_attempts": 3,
    "season_reality_guard_enabled": True,
    "hotkey_enabled": True,

    "station_style": "универсальное радио",
    "available_styles": ["универсальное радио", "душевное радио", "уютное радио", "киберпанк", "хоррор-эфир"],
    "night_mode_enabled": True,
    "night_start_hour": 22,
    "night_end_hour": 6,
    "time_context_enabled": True,
    "time_context_chance": 1.00,
    "weather_context_chance": 0.25,
    "host_creative_fact_mode": True,
    "host_strict_clock_guard": True,
    "startup_intro_time_lead_sec": 60,
    "live_expected_speech_time_enabled": True,
    "omnivoice_prewarm_on_radio_start": True,
    "host_clock_retry_attempts": 3,
    "greeting_only_first_insert": True,
    "recent_context_items": 5,
    "track_profiles_enabled": True,
    "track_profiles_file": "cache/track_profiles.json",
    "track_profiles_include_in_prompt": True,
    "track_profiles_force_rebuild_existing": False,
    "track_profiles_web_lookup_enabled": True,
    "track_profiles_research_mode": "web_agent",  # web_agent | legacy_apis
    "track_analyzer_model": "local-model",
    "track_profiles_agent_max_queries": 4,
    "track_profiles_agent_search_results_per_query": 8,
    "track_profiles_agent_max_pages": 4,
    "track_profiles_agent_min_page_chars": 250,
    "track_profiles_agent_page_chars": 9000,
    "track_profiles_agent_total_evidence_chars": 8000,
    "track_profiles_agent_page_timeout_sec": 15,
    "track_profiles_agent_max_tokens": 1000,
    "track_profiles_agent_temperature": 0.15,
    "track_profiles_agent_factcheck_enabled": True,
    "track_profiles_agent_append_no_think": True,
    "track_profiles_agent_structured_output": True,
    "track_profiles_progress_file": "cache/track_profiles_progress.json",
    "track_profiles_fact_mode": "web_then_lm",  # web_then_lm | safe_lm_only
    "track_profiles_wikipedia_enabled": True,
    "track_profiles_wikipedia_languages": "ru,en,uk,de",
    "track_profiles_wikidata_enabled": True,
    "track_profiles_deezer_enabled": True,
    "track_profiles_itunes_enabled": True,
    "track_profiles_enrich_missing_web_only": False,
    "track_profiles_enrich_only_if_no_sources": True,
    "track_profiles_web_delay_sec": 1.2,
    "track_profiles_wikipedia_cooldown_sec": 90,
    "track_profiles_musicbrainz_cooldown_sec": 60,

    # Плановый режим: заранее собрать живой эфир на 15/60/120 минут и только потом играть.
    "show_plan_enabled": False,
    "show_plan_duration_minutes": 15,
    "show_plan_block_until_ready": True,
    "show_plan_include_intro": True,
    "show_plan_rebuild_on_start": False,
    "show_plan_output_file": "cache/show_plans/last_show_plan.json",
    "show_plan_restore_on_start": True,
    "show_plan_restore_max_age_hours": 168,
    "show_plan_restore_max_items": 1000,
    "show_plan_min_tracks_between_speech": 1,
    "show_plan_max_tracks_between_speech": 3,
    "show_plan_long_block_chance": 0.24,
    "show_plan_continuous_extend": True,
    "show_plan_prepare_next_threshold_items": 3,
    "show_plan_prepare_next_threshold_minutes": 4,
    "show_plan_prepare_next_fraction": 0.50,
    "show_plan_live_after_exhausted": True,
    "show_plan_intro_long_opening": True,
    "show_plan_unique_greetings": True,
    "show_plan_fill_music_while_generating": True,
    "show_plan_auto_enable_after_generation": True,
    "show_plan_preview_items": 80,
    "show_plan_preview_max_chars": 120000,

    # Реалистичные эфирные якоря.
    "exact_hour_time_announce_enabled": True,
    "exact_hour_window_minutes": 3,
    "listener_greetings_enabled": True,
    "listener_greetings_file": "data/greetings.txt",
    "listener_greetings_chance": 0.22,
    "listener_greetings_every_tracks_min": 4,
    "listener_greetings_every_tracks_max": 8,

    # Диагностика: не потерял ли парсер диалогов часть текста перед TTS.
    "tts_parse_validation_enabled": True,
    "tts_parse_validation_min_ratio": 0.86,
    "max_host_text_chars": 4000,

    "two_hosts_enabled": True,  # legacy switch; new setting below is host_mode
    "host_mode": "mostly_solo",  # always_solo | always_duo | mostly_solo | smart_multi
    "host_intro_count": 2,
    "host_regular_count_min": 1,
    "host_regular_count_max": 2,
    "host_regular_multi_chance": 0.18,
    "host_solo_name": "Максим",
    "hosts": [
        {
            "name": "Максим",
            "enabled": True,
            "intro_enabled": True,
            "regular_enabled": True,
            "air_weight": 1.0,
            "aliases": ["Макс"],
            "host_voice_profile_version": 5,
            "persona": "живой активный FM-ведущий: быстрые тёплые заходы, улыбка в голосе, энергия прямого эфира, короткие острые акценты, не сонный диктор и не аудиокнига",
            "piper_voice": "ru_RU-ruslan-medium",
            "piper_model": "voices/ru_RU-ruslan-medium.onnx",
            "omnivoice_ref_audio": "references/maxim_ref.wav",
            "omnivoice_ref_text": "",
            "omnivoice_instruct": "male, middle-aged, russian accent, low pitch",
        },
        {
            "name": "Ирина",
            "enabled": True,
            "intro_enabled": True,
            "regular_enabled": True,
            "air_weight": 0.2,
            "aliases": ["Лина", "Ира"],
            "host_voice_profile_version": 5,
            "persona": "живая активная FM-соведущая: светлая энергичная подача, улыбка в голосе, быстрые реакции, дружелюбный драйв, не сонная дикторская читка",
            "piper_voice": "ru_RU-irina-medium",
            "piper_model": "voices/ru_RU-irina-medium.onnx",
            "omnivoice_ref_audio": "references/irina_ref.wav",
            "omnivoice_ref_text": "",
            "omnivoice_instruct": "female, middle-aged, russian accent, moderate pitch",
        },
    ],

    "news_enabled": True,
    "news_file": "data/news.txt",
    "news_lines_per_insert": 1,
    "news_chance": 0.35,
    "news_agent_enabled": True,
    "news_agent_generate_before_radio": True,
    "news_agent_model": "local-model",
    "news_agent_queries": "главные новости России сегодня, мировые новости сегодня, наука и технологии сегодня",
    "news_agent_official_domains": "tass.ru, ria.ru, government.ru, kremlin.ru",
    "news_agent_results_per_query": 6,
    "news_agent_max_pages": 8,
    "news_agent_min_page_chars": 200,
    "news_agent_page_chars": 7000,
    "news_agent_total_evidence_chars": 20000,
    "news_agent_page_timeout_sec": 15,
    "news_agent_timeout_sec": 150,
    "news_agent_max_tokens": 1800,
    "news_agent_temperature": 0.15,
    "news_agent_factcheck_enabled": True,
    "news_agent_structured_output": True,
    "news_agent_no_think": True,
    "news_agent_min_independent_domains": 2,
    "news_agent_max_items": 8,
    "news_agent_source_ttl_sec": 21600,
    "news_agent_cache_ttl_sec": 21600,
    "news_agent_cache_file": "cache/news_agent/latest.json",
    "news_agent_history_file": "cache/news_agent/history.json",
    "news_agent_history_max_items": 1000,
    "guest_allow_unverified_lm": False,

    "weather_enabled": False,
    "weather_city": "Moscow",
    "weather_units": "metric",  # metric | us
    "weather_provider": "open-meteo",  # open-meteo | wttr | auto
    "weather_cache_minutes": 45,
    "weather_timeout_sec": 4,
    "weather_error_cooldown_sec": 600,

    "radio_persona": (
        "Ты пишешь текст для локального душевного музыкального радио. Оно звучит как самостоятельная радиостанция для обычного дня, без привязки к играм, симуляторам и ролевым сценам. "
        "Говори по-русски, живо, тепло, в стиле настоящего радио, без мата, без канцелярита и без ощущения ChatGPT. "
        "Не цитируй тексты песен. Можно делать живые факты, ассоциации и творческие наблюдения, но реальные справочные факты о песнях и артистах лучше брать из профилей треков/новостей/метаданных. "
        "Это текст для TTS: в неоднозначных русских словах можно ставить ударение знаком акут над гласной: го́лоса, голоса́. "
        "Не злоупотребляй ударениями: ставь их только там, где слово часто читается неправильно. "
        "Формат: радиоведущий/ведущие между треками. Иногда это короткая подводка, иногда полноценный небольшой эфирный разговор. Следуй длине, которую задаёт пользовательский промпт. "
        "Делай цельный эфирный текст без внутренних ремарок, служебных инструкций, markdown и объяснений того, как ты выполняешь задачу. "
        "Это обычное музыкальное радио для любой аудитории: дома, на работе, в браузере или просто на фоне. Запрещены игровые, транспортные и любые ролевые сцены; эфир не должен притворяться другой ситуацией, кроме настоящего радио. "
        "Основа эфира — музыка, слушатели, время, город, температура, погода и живое общение ведущих. Нужен душевный радиоэфир, а не ролевая сцена. "
        "Не придумывай странные слоганы вроде \"дальше-дышай\" и не цепляйся за старую песню, если в контексте уже другой трек."
    ),

    "fallback_host_phrases": [
        "Максим: Держим эфир живым и тёплым — следующий тре́к уже рядом.\nИрина: Оставайтесь с нами, впереди ещё хорошая му́зыка.",
        "Максим: Небольшая эфирная связка — и снова возвращаемся к му́зыке.\nИрина: Следующий тре́к добавит настроения этому часу.",
        "Максим: Передаём привет всем, кто сейчас слушает нас фоном.\nИрина: Небольшая музыкальная передышка — и дальше по эфи́ру.",
        "Максим: Это пауза между песнями, чтобы эфир не превращался просто в папку с му́зыкой.\nИрина: Дальше будет ещё интереснее.",
        "Максим: Где бы ты ни слушал — дома, в браузере или просто на фоне дня — мы рядом.\nИрина: Следующий тре́к уже на подходе.",
    ],
}


def log(msg: str) -> None:
    ts = time.strftime("%H:%M:%S")
    print(f"[{ts}] {msg}", flush=True)


def deep_merge(defaults: Dict[str, Any], loaded: Dict[str, Any]) -> Dict[str, Any]:
    result = dict(defaults)
    for k, v in loaded.items():
        if isinstance(v, dict) and isinstance(result.get(k), dict):
            result[k] = deep_merge(result[k], v)
        else:
            result[k] = v
    return result


def save_json(path: Path, data: Any) -> None:
    """Atomically publish JSON so concurrent panel/runtime writes never tear it."""
    path = Path(path)
    encoded = json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8")
    with _JSON_WRITE_LOCK:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
        tmp_path = Path(tmp_name)
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(encoded)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp_path, path)
        except Exception:
            try:
                tmp_path.unlink(missing_ok=True)
            except Exception:
                pass
            raise


# These switches never reach the current scheduler, mixer or UI. Migrate old
# host counts below before dropping the superseded names.
_OBSOLETE_SETTINGS = frozenset({
    "show_experimental_tts_backends", "tts_dialogue_pause_ms", "dj_max_seconds_hint",
    "dj_short_talk_chance", "prepared_dj_status_in_panel", "pre_generate_on_start",
    "startup_intro_no_previous_music_rule", "continuous_radio_engine", "entertainment_status_in_panel",
    "guest_voice_warning_in_panel", "host_duo_intro_in_mostly_solo", "avoid_road_cliche_prompt",
    "hotkey_ctrl_alt_next", "host_use_track_profile_chance", "host_general_fact_chance",
    "startup_context_retry_attempts", "track_profiles_auto_build", "track_profiles_web_lookup_provider",
    "track_profiles_build_timeout_sec", "show_plan_status_in_panel", "host_favorite_names",
    "host_favorite_chance", "host_multi_chance", "host_active_count_min", "host_active_count_max",
    "host_duo_chance", "weather_compact_api",
})
_RETIRED_VOICE_PREFIXES = ("qwen3_tts_", "silero_", "f5_tts_")
_RETIRED_BACKENDS = {"silero", "qwen3", "qwen3-tts", "qwen3_tts", "f5", "f5-tts", "f5_tts"}


def _normalize_hosts(source: Any) -> List[Dict[str, Any]]:
    defaults = DEFAULT_CONFIG["hosts"]
    by_name = {
        name.casefold(): host
        for host in defaults
        for name in (host["name"], *host["aliases"])
    }
    result = []
    for i, host in enumerate(source if isinstance(source, list) else []):
        if not isinstance(host, dict):
            continue
        name = str(host.get("name") or "").strip()
        if "host_voice_profile_version" not in host:
            name = {"Макс": "Максим", "Лина": "Ирина"}.get(name, name)
        base = by_name.get(name.casefold(), defaults[i] if i < len(defaults) else {})
        profile = deepcopy(base)
        profile.update({key: value for key, value in host.items() if not key.startswith(_RETIRED_VOICE_PREFIXES)})
        profile["name"] = name or base.get("name") or f"Ведущий {i + 1}"
        if not isinstance(profile.get("aliases"), list):
            profile["aliases"] = list(base.get("aliases", []))
        result.append(profile)
    # A single host is a complete cast, not a truncated two-host profile.
    return result or deepcopy(defaults)


def _normalize_backend(cfg: Dict[str, Any]) -> None:
    backend = str(cfg.get("tts_backend") or "").strip().lower()
    raw_chain = cfg["tts_fallback_chain"]
    chain = []
    for item in raw_chain if isinstance(raw_chain, list) else []:
        key = str(item or "").strip().lower()
        if key and key != "none" and key not in _RETIRED_BACKENDS and key not in chain:
            chain.append(key)
    cfg["tts_fallback_chain"] = chain
    if backend in {"", "legacy", "default", "auto"}:
        cfg["tts_backend"] = DEFAULT_CONFIG["tts_backend"]
    elif backend in _RETIRED_BACKENDS:
        # Never activate a model outside the user's selected fallback chain.
        supported = OMNI_BACKENDS | LM_TTS_BACKENDS | {"sapi", "piper"}
        fallback = next((key for key in chain if key in supported), "none")
        cfg["tts_backend"] = fallback if cfg["tts_fallback_enabled"] else "none"
        log(f"Движок {backend} снят с поддержки. Выбран {cfg['tts_backend']}.")


def normalize_config(cfg: Dict[str, Any]) -> Dict[str, Any]:
    """Apply migrations once, keep explicit choices and leave the input untouched."""
    loaded = deepcopy(cfg)
    for old, new in (
        ("host_active_count_min", "host_regular_count_min"),
        ("host_active_count_max", "host_regular_count_max"),
        ("host_multi_chance", "host_regular_multi_chance"),
        ("host_duo_chance", "host_regular_multi_chance"),
    ):
        if old in loaded and new not in loaded:
            loaded[new] = loaded[old]
    for key in list(loaded):
        if key in _OBSOLETE_SETTINGS or key.startswith(_RETIRED_VOICE_PREFIXES):
            del loaded[key]

    if "speech_bed_mode" not in loaded and loaded.get("speech_bed_enabled") is False:
        loaded["speech_bed_mode"] = "off"
    if loaded.get("reference_asr_review_model") == "Systran/faster-whisper-large-v3-turbo":
        loaded["reference_asr_review_model"] = "large-v3-turbo"
    for key, old in (("news_file", "news.txt"), ("listener_greetings_file", "greetings.txt")):
        if str(loaded.get(key, "")).strip().lower() == old:
            loaded[key] = DEFAULT_CONFIG[key]

    result = deep_merge(deepcopy(DEFAULT_CONFIG), loaded)
    for key in ("omnivoice_core_profile_version", "radio_director_profile_version",
                "radio_panel_profile_version", "reference_asr_profile_version"):
        try:
            result[key] = max(int(result[key]), DEFAULT_CONFIG[key])
        except (TypeError, ValueError, OverflowError):
            result[key] = DEFAULT_CONFIG[key]

    result["hosts"] = _normalize_hosts(result["hosts"])
    _normalize_backend(result)
    for key in ("speech_takeover_sec", "speech_voice_volume", "speech_bed_volume", "speech_loudnorm_i"):
        try:
            number = float(result[key])
        except (TypeError, ValueError, OverflowError):
            number = DEFAULT_CONFIG[key]
        result[key] = number if math.isfinite(number) else DEFAULT_CONFIG[key]
    for key, choices in (
        ("speech_bed_mode", {"generated", "file", "auto", "off"}),
        ("entertainment_integration_mode", {"auto_mix", "separate", "combine"}),
    ):
        mode = str(result[key]).strip().lower()
        result[key] = mode if mode in choices else DEFAULT_CONFIG[key]
    result["speech_bed_enabled"] = result["speech_bed_mode"] != "off"
    return result


def _backup_config(path: Path, kind: str, data: bytes) -> Path:
    """Never overwrite an earlier backup or publish a migration if backup fails."""
    index = 1
    while True:
        suffix = "" if index == 1 else f"-{index}"
        backup = path.with_name(f"{path.stem}.{kind}{suffix}.json")
        try:
            with backup.open("xb") as output:
                output.write(data)
            return backup
        except FileExistsError:
            index += 1


def load_config(path: Path | None = None) -> Dict[str, Any]:
    path = CONFIG_PATH if path is None else Path(path)
    if not path.exists():
        cfg = deepcopy(DEFAULT_CONFIG)
        save_json(path, cfg)
        log(f"Создан файл настроек {path}")
    else:
        # I/O failures must propagate. A read-only file is not a broken config.
        data = path.read_bytes()
        try:
            loaded = json.loads(data.decode("utf-8-sig"))
            if not isinstance(loaded, dict):
                raise ValueError("В корне конфигурации ожидается JSON-объект.")
        except ValueError as exc:
            backup = _backup_config(path, "broken", data)
            log(f"Ошибочный файл настроек сохранён в {backup}. Использую стандартные настройки. {exc}")
            cfg = deepcopy(DEFAULT_CONFIG)
            save_json(path, cfg)
        else:
            cfg = normalize_config(loaded)
            if cfg != loaded:
                backup = _backup_config(path, "pre-migration", data)
                log(f"Старая конфигурация сохранена в {backup}.")
                save_json(path, cfg)

    for key in ("speech_bed_dir", "jingle_dir", "station_id_dir"):
        try:
            rel_path(cfg, key).mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            log(f"Не удалось создать каталог {key}. {exc}")
    return cfg


def rel_path(cfg: Dict[str, Any], key: str) -> Path:
    p = Path(str(cfg[key]))
    if not p.is_absolute():
        p = BASE_DIR / p
    return p


def executable_exists(cmd: str) -> bool:
    if not cmd:
        return False
    p = Path(cmd)
    if p.is_absolute() or "\\" in cmd or "/" in cmd:
        return p.exists()
    return shutil.which(cmd) is not None


def find_ffprobe(cfg: Dict[str, Any]) -> str:
    explicit = str(cfg.get("ffprobe_path") or "").strip()
    if explicit and executable_exists(explicit):
        return explicit
    ffmpeg = str(cfg.get("ffmpeg_path", "ffmpeg"))
    p = Path(ffmpeg)
    if p.is_absolute() or "\\" in ffmpeg or "/" in ffmpeg:
        probe = p.with_name("ffprobe.exe" if os.name == "nt" else "ffprobe")
        if probe.exists():
            return str(probe)
    return shutil.which("ffprobe") or "ffprobe"


def run_subprocess(args: List[str], timeout: Optional[int] = None, env: Optional[Dict[str, str]] = None) -> subprocess.CompletedProcess:
    return subprocess.run(
        args,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=timeout,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )


