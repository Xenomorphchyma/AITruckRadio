"""Runtime regression checks with no live audio, model downloads or network."""
from __future__ import annotations

import copy
import json
import sys
import threading
from pathlib import Path
from unittest.mock import Mock

import pytest

from ai_truck_radio_app import engine as runtime
from ai_truck_radio_app.config import DEFAULT_CONFIG, load_config
from ai_truck_radio_app.engine import RadioEngine
from ai_truck_radio_app.entertainment_history import mark_used, used_keys
from ai_truck_radio_app.news_history import used_content
from ai_truck_radio_app.tracks import PlannedItem, PreparedDJ, Track, track_key


@pytest.fixture
def radio(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> RadioEngine:
    music = tmp_path / "music"
    music.mkdir()
    cfg = copy.deepcopy(DEFAULT_CONFIG)
    cfg.update(
        music_dir=str(music), cache_dir=str(tmp_path / "cache"),
        show_plan_output_file=str(tmp_path / "cache" / "show_plans" / "last.json"),
        news_agent_history_file=str(tmp_path / "news.json"),
        entertainment_history_file=str(tmp_path / "rubrics.json"),
        show_plan_restore_on_start=False, track_profiles_enabled=False,
        news_enabled=False, news_agent_enabled=False, weather_enabled=False, entertainment_enabled=False,
        intro_before_first_track=False, show_plan_enabled=False, show_plan_rebuild_on_start=False,
        show_plan_duration_minutes=1, show_plan_include_intro=False,
        lm_enabled=False, tts_backend="none", shuffle=False, jingle_enabled=False,
        transition_silence_sec=0, live_expected_speech_time_enabled=False,
    )
    monkeypatch.setattr(runtime, "ffprobe_duration", lambda *_: 120)
    engine = RadioEngine(cfg, config_path=tmp_path / "config.json")
    engine.tracks = [Track(music / f"{name}.mp3", name, "") for name in ("a", "b", "c")]
    for track in engine.tracks:
        track.path.write_bytes(b"music")
    engine.track_queue = list(engine.tracks)
    return engine


def speech(radio: RadioEngine) -> PlannedItem:
    path = radio.tts.cache_dir / "host_test.mp3"
    path.write_bytes(b"speech")
    news = radio.news_agent.schedule(
        {"draft_id": "1", "title": "Новость", "summary": "Сводка", "status": "verified"}, mode="planned"
    )
    key = mark_used(radio.cfg, "riddle", {"question": "Что это?"}, mode="planned")
    return PlannedItem("speech", path, "Ведущие", "Текст", 10, [key], [news])


@pytest.mark.parametrize("asynchronous", [True, False])
def test_own_startup_can_clean_only_generated_files(radio: RadioEngine, asynchronous: bool) -> None:
    old = radio.tts.cache_dir / "host_old.mp3"
    old.write_bytes(b"old")
    temporary = radio.tts.tmp_dir / "concat_test.txt"
    temporary.write_bytes(b"old")
    mine = radio.tts.cache_dir / "my_voice.mp3"
    mine.write_bytes(b"user")
    radio._broadcast_loop = Mock()
    if asynchronous:
        assert radio.start_async(clean_generated=True)
        radio.startup_thread.join(3)
    else:
        radio.start(clean_generated=True)
    radio.broadcast_thread.join(3)
    assert not old.exists() and not temporary.exists()
    assert mine.read_bytes() == b"user"
    assert radio.status_snapshot()["generated_cleanup"] == {"status": "completed", "reason": "", "files": 2, "dirs": 0}


def test_manual_cleanup_and_live_start_preserve_ready_plan(radio: RadioEngine) -> None:
    radio.show_plan = [speech(radio)]
    radio._save_current_show_plan()
    assert radio.cleanup_generated_radio_files()["skipped"]
    radio._broadcast_loop = Mock()
    radio.start(clean_generated=True)
    radio.broadcast_thread.join(3)
    assert radio.generated_cleanup["status"] == "skipped"
    assert radio.show_plan_store.load().items[0].path == radio.get_show_plan_item_audio(1)
    radio.clear_show_plan()
    assert radio.cleanup_generated_radio_files()["files"] == 1


def test_stop_during_startup_cleanup_prevents_prewarm(radio: RadioEngine, monkeypatch) -> None:
    entered, release = threading.Event(), threading.Event()

    def slow_cleanup(_directory):
        entered.set()
        assert release.wait(5)
        return {"files": 0, "dirs": 0}

    monkeypatch.setattr(runtime, "clean_speech_cache", slow_cleanup)
    radio.voice_service.prewarm = Mock()
    radio._broadcast_loop = Mock()
    assert radio.start_async(clean_generated=True)
    assert entered.wait(3)
    stop = threading.Thread(target=radio.stop)
    stop.start()
    try:
        assert radio.startup_cancel_event.wait(2)
    finally:
        release.set()
        stop.join(3)
        radio.startup_thread.join(3)
    assert not stop.is_alive() and not radio.is_starting()
    radio.voice_service.prewarm.assert_not_called()
    radio._broadcast_loop.assert_not_called()
    assert radio.current_kind == "stopped"


def test_stop_while_waiting_for_panel_worker_releases_startup_and_late_worker(radio: RadioEngine) -> None:
    entered, finish = threading.Event(), threading.Event()
    warming = threading.Event()
    radio.cfg.update(tts_backend="omnivoice", omnivoice_python=sys.executable, omnivoice_persistent_worker=True)
    radio._broadcast_loop = Mock()

    def load(_hosts):
        entered.set()
        assert finish.wait(5)
        return True

    radio.tts.start_omnivoice_worker = Mock(side_effect=load)
    radio.tts.stop_omnivoice_worker = Mock(return_value=False)
    prewarm = radio.voice_service.prewarm

    def await_warmup(cancel):
        warming.set()
        prewarm(cancel)

    radio.voice_service.prewarm = await_warmup
    assert radio.start_omnivoice_service_async()[0]
    assert entered.wait(3)
    try:
        assert radio.start_async(clean_generated=False)
        assert warming.wait(3)
        radio.stop()
        radio.startup_thread.join(2)
        assert not radio.is_starting()
        radio._broadcast_loop.assert_not_called()
    finally:
        finish.set()
        radio.voice_service.thread.join(3)
    radio.tts.start_omnivoice_worker.assert_called_once()
    assert radio.tts.stop_omnivoice_worker.call_count == 2
    assert radio._tts_runtime_status()["tts_status"] == "stopped"


def test_failed_alternate_config_write_preserves_both_settings_and_plan(radio: RadioEngine, monkeypatch) -> None:
    radio.config_path = radio.config_path.with_name("operator.json")
    radio._persist_config_updates({"show_plan_enabled": False})
    original = radio.config_path.read_bytes()
    first = radio.tracks[0]
    radio.show_plan = [PlannedItem("music", first.path, first.title)]
    radio._save_current_show_plan()
    draft = speech(radio)
    radio._build_preplanned_show = Mock(return_value=[draft])

    def denied(path, data):
        assert path == radio.config_path and data["show_plan_enabled"]
        raise PermissionError("read-only config")

    monkeypatch.setattr(runtime, "save_json", denied)
    radio._run_plan_job(radio._plan_generation, continuation=False)
    assert "read-only config" in radio.show_plan_status
    assert radio.config_path.read_bytes() == original
    assert not radio.cfg["show_plan_enabled"] and not radio.tts.cfg["show_plan_enabled"]
    assert radio.show_plan_store.load().items[0].path == radio.show_plan[0].path == first.path
    assert not draft.path.exists() and not used_keys(radio.cfg) and not used_content(radio.cfg)


def test_fresh_engine_resumes_stopped_speech_and_keeps_later_draft(radio: RadioEngine, tmp_path: Path) -> None:
    radio._persist_config_updates({
        "show_plan_enabled": True, "show_plan_restore_on_start": True, "show_plan_continuous_extend": False,
        "speech_bed_dir": str(tmp_path / "beds"), "jingle_dir": str(tmp_path / "jingles"),
        "station_id_dir": str(tmp_path / "ids"),
    })
    first = radio.tracks[0]
    item = speech(radio)
    radio.show_plan = [PlannedItem("music", first.path, first.title), item]
    radio.mutate_show_plan_item(2, "insert_after")
    radio._stream_path_plain_to_broadcast = Mock(return_value=True)

    def interrupt(*args):
        radio.stop_event.set()
        return False

    radio._stream_path_to_broadcast = interrupt
    radio._air_preplanned_show()
    restored = RadioEngine(load_config(radio.config_path), config_path=radio.config_path)
    assert restored.show_plan_index == 1 and restored.show_plan_active_index == -1
    assert restored.show_plan[1].history_keys == item.history_keys
    assert restored.show_plan[1].news_items[0]["draft_id"] == "1"
    assert restored.get_show_plan_item_audio(2) == item.path and restored.get_show_plan_item_audio(3) is None
    restored.voice_service.prewarm = Mock()
    restored._broadcast_loop = restored._air_preplanned_show
    restored._stream_path_plain_to_broadcast = Mock()
    restored._stream_path_to_broadcast = Mock(return_value=True)
    restored._broadcast_silence = lambda _: restored.stop_event.set()
    restored.start(clean_generated=True)
    restored.broadcast_thread.join(3)
    assert not restored.broadcast_thread.is_alive()
    restored.voice_service.prewarm.assert_not_called()
    restored._stream_path_plain_to_broadcast.assert_not_called()
    restored._stream_path_to_broadcast.assert_called_once_with(item.path, "speech")
    assert restored.show_plan_index == restored.show_plan_store.load().next_index == 2
    assert restored.get_show_plan_item_audio(3) is None


def test_continuation_never_overwrites_current_plan_or_uses_live_queue(radio: RadioEngine) -> None:
    first, second, reserved = radio.tracks
    radio.show_plan = [PlannedItem("music", first.path, first.title)]
    radio._save_current_show_plan()
    radio.reserved_next_track = reserved
    radio._start_prepare_next_show_plan()
    radio.plan_prepare_thread.join(3)
    assert radio.show_plan_store.load().items[0].path == first.path
    assert radio.next_show_plan[0].path == second.path
    assert radio.track_queue == radio.tracks
    assert radio.pop_next_track() == reserved
    with radio.plan_lock:
        assert radio._activate_continuation()
    assert radio.show_plan_store.load().items[0].path == second.path


def test_cancel_before_publication_rolls_back_draft_and_preserves_previous_plan(radio: RadioEngine) -> None:
    first = radio.tracks[0]
    radio.show_plan = [PlannedItem("music", first.path, first.title)]
    radio._save_current_show_plan()
    draft = speech(radio)
    ready, finish = threading.Event(), threading.Event()

    def build(_generation):
        ready.set()
        assert finish.wait(3)
        return [draft]

    radio._build_preplanned_show = build
    assert radio.start_show_plan_generation()
    assert ready.wait(3)
    assert radio.cancel_show_plan_generation()
    finish.set()
    radio.plan_prepare_thread.join(3)
    assert not draft.path.exists()
    assert not used_keys(radio.cfg) and not used_content(radio.cfg)
    assert radio.show_plan_store.load().items[0].path == radio.show_plan[0].path == first.path


@pytest.mark.parametrize("action", ["delete", "edit", "replace"])
def test_plan_reservations_survive_duplicates_until_last_copy_is_gone(radio: RadioEngine, action: str) -> None:
    radio.show_plan = [speech(radio)]
    radio.mutate_show_plan_item(1, "duplicate")
    radio.mutate_show_plan_item(1, "delete")
    assert used_keys(radio.cfg) and used_content(radio.cfg)
    if action == "delete":
        radio.mutate_show_plan_item(1, "delete")
    elif action == "edit":
        radio.update_show_plan_item_text(1, "Новый текст", rerender=False)
    else:
        assert radio.start_show_plan_generation()
        radio.plan_prepare_thread.join(3)
        assert radio.show_plan[0].kind == "music"
    assert not used_keys(radio.cfg) and not used_content(radio.cfg)


def test_missing_speech_does_not_consume_news_or_report_success(radio: RadioEngine) -> None:
    item = speech(radio)
    segment = PreparedDJ(item.path, item.text, "", "", 0, item.history_keys, item.news_items)
    radio._stream_path_to_broadcast = Mock(return_value=False)
    assert not radio._play_startup_intro(segment, None)
    assert not used_content(radio.cfg) and not used_keys(radio.cfg)
    assert not radio.speech_blocks_played and not radio.last_host_text


def test_invalid_saved_plan_metadata_cannot_break_startup(radio: RadioEngine) -> None:
    store = radio.show_plan_store
    store.output_path.write_text(json.dumps({"items": [{}], "created_ts": "invalid"}))
    assert "invalid" in store.load().reason


def test_unrelated_file_is_not_replaced_or_deleted_when_plan_path_is_wrong(radio: RadioEngine) -> None:
    path = radio.show_plan_store.output_path
    unrelated = b'{"items": ["personal file"]}'
    path.write_bytes(unrelated)
    radio._save_current_show_plan()
    radio.clear_show_plan()
    assert path.read_bytes() == unrelated
    assert radio.last_error


def test_stop_preserves_interrupted_block_and_reservations_for_resume(radio: RadioEngine) -> None:
    radio.cfg.update(show_plan_enabled=True, show_plan_continuous_extend=False)
    radio.show_plan = [speech(radio)]
    radio._save_current_show_plan()

    def interrupt(*_args):
        # An editor can save the plan while the first item is still on air.
        radio._save_current_show_plan()
        assert radio.show_plan_store.load().next_index == 0
        radio.stop_event.set()
        return False

    radio._stream_path_to_broadcast = interrupt
    radio._air_preplanned_show()
    assert radio.show_plan_store.load().next_index == radio.show_plan_index == 0
    assert used_content(radio.cfg) and used_keys(radio.cfg)
    assert radio.speech_blocks_played == 0


def test_late_intro_discard_releases_worker_result(radio: RadioEngine) -> None:
    item = speech(radio)
    intro = PreparedDJ(item.path, item.text, "", track_key(radio.tracks[0]), 0, item.history_keys, item.news_items)
    ready, finish = threading.Event(), threading.Event()

    def build(*args, **kwargs):
        ready.set()
        assert finish.wait(3)
        return intro

    radio.cfg["startup_late_intro_policy"] = "discard"
    radio.create_dj_segment = build
    radio._prepare_startup_intro_nonblocking()
    assert ready.wait(3)
    radio._expire_startup_intro()
    finish.set()
    radio.prepare_thread.join(3)
    assert radio.prepared_dj is None
    assert not used_content(radio.cfg) and not used_keys(radio.cfg)


@pytest.mark.parametrize("enabled", [True, False])
def test_one_live_trigger_respects_start_flag(radio: RadioEngine, enabled: bool) -> None:
    radio.cfg.update(live_prepare_at_track_start_when_due=enabled, speech_takeover_enabled=False)
    radio.next_dj_after = 1
    radio.start_prepare_dj_for_after_track = Mock()
    timer = Mock()
    radio._start_live_prepare_timer_for_track = Mock(return_value=timer)
    radio._stream_path_plain_to_broadcast = Mock(side_effect=lambda *args, **kwargs: radio.stop_event.set())
    radio._broadcast_loop_impl()
    assert radio.start_prepare_dj_for_after_track.call_count == int(enabled)
    timer.cancel.assert_called_once()


def test_skip_in_filler_consumes_only_one_item(radio: RadioEngine) -> None:
    radio.cfg["show_plan_enabled"] = True
    radio.plan_prepare_thread = Mock()
    attempts = []

    def stream(track, planned_dj_after):
        attempts.append(radio.skip_event.is_set())
        if len(attempts) == 1:
            radio.skip_event.set()
            return False
        radio.stop_event.set()
        return True

    radio._stream_track_to_broadcast = stream
    radio._air_filler_music_until_next_plan()
    assert attempts == [False, False]
    assert radio.tracks_played == 1


def test_disabled_hosts_never_reenter_selection_or_tts(radio: RadioEngine) -> None:
    radio.cfg.update(tts_backend="omnivoice", hosts=[
        {"name": "А", "enabled": False},
        {"name": "Б", "regular_enabled": False, "intro_enabled": False},
    ])
    radio.tts.get_or_create_dialogue_mp3 = Mock()
    for intro in (True, False):
        assert radio._select_hosts_for_insert(intro) == ([], False)
        assert radio.create_dj_segment(None, None, intro_allowed=intro) is None
    radio.tts.get_or_create_dialogue_mp3.assert_not_called()


def test_zero_weight_and_zero_probabilities_are_honoured(radio: RadioEngine, monkeypatch: pytest.MonkeyPatch) -> None:
    radio.cfg.update(
        hosts=[{"name": "А", "air_weight": 0}, {"name": "Б"}, {"name": "В"}],
        host_regular_count_min=1, host_regular_count_max=3, host_regular_multi_chance=0,
        startup_intro_time_lead_sec=0, time_context_chance=0, listener_greetings_chance=0,
        weather_enabled=True, weather_context_chance=0, omnivoice_nonverbal_tags_chance=0,
        tts_backend="omnivoice", station_id_enabled=True, station_id_chance=0,
    )
    monkeypatch.setattr(runtime.random, "random", lambda: 0.0)
    radio.weather.get_weather_text = Mock(side_effect=AssertionError("weather disabled by chance"))
    radio._pick_station_id_file = Mock(side_effect=AssertionError("station ID disabled by chance"))
    for _ in range(20):
        hosts, duo = radio._select_hosts_for_insert(False)
        assert not duo and len(hosts) == 1 and hosts[0]["name"] != "А"
    context = radio.build_context(intro_allowed_override=True)
    assert context["time_offset_sec"] == 0
    assert not context["time_text"] and not context["allow_omnivoice_nonverbal_tags"]
    assert not context["greeting_text"] and not context["weather_text"]
    assert not radio._maybe_air_station_id()
