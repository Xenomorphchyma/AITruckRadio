from pathlib import Path
from unittest.mock import Mock

import pytest

from ai_truck_radio_app.dialogue_quality import FakeLMStudioClient
from ai_truck_radio_app.entertainment_agent import EntertainmentAgent
from ai_truck_radio_app.news_agent import NewsAgent


@pytest.mark.parametrize("compact", [False, True])
def test_explicit_host_model_is_not_replaced_by_a_different_loaded_model(compact: bool) -> None:
    client = FakeLMStudioClient(
        ["Максим: Начинаем эфир.", "Готово."],
        {"lm_model": "local/saiga", "lm_compact_host_prompt": compact},
    )
    client.list_models = Mock(return_value=["another-loaded-model"])
    client.generate_host_line(None, None, {"hosts": [{"name": "Максим"}]})
    client.generate_plain_text("Тест")
    assert [request["payload"]["model"] for request in client.requests] == ["local/saiga", "local/saiga"]
    client.list_models.assert_not_called()


def test_editor_models_use_their_own_explicit_ids() -> None:
    cfg = {"lm_model": "host", "news_agent_model": "news-alias", "entertainment_model": "fun-alias"}
    client = FakeLMStudioClient(['{"items":[]}', "Готово."], cfg)
    client.list_models = Mock(return_value=["another-loaded-model"])
    NewsAgent(cfg, client)._generate("Выбери материалы", factcheck=False)
    client.generate_plain_text("Тест", model=EntertainmentAgent(cfg, client)._selected_model())
    assert [request["payload"]["model"] for request in client.requests] == ["news-alias", "fun-alias"]
    client.list_models.assert_not_called()


@pytest.mark.parametrize("loaded, expected", [(["first", "second"], "first"), ([], "local-model")])
def test_only_automatic_model_selects_the_first_loaded_id(loaded, expected) -> None:
    client = FakeLMStudioClient(["Ответ", "Ответ"], {"lm_model": "local-model"})
    client.list_models = Mock(return_value=loaded)
    client.generate_plain_text("Тест")
    client.cfg["lm_model"] = "local/saiga"
    client.generate_plain_text("Тест", model="local-model")
    assert [request["payload"]["model"] for request in client.requests] == [expected, expected]
    assert client.list_models.call_count == 2


def test_track_analyzer_respects_an_explicit_model_and_keeps_auto_mode(monkeypatch) -> None:
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "tools"))
    import build_track_profiles as profiles

    catalog = Mock(return_value={"data": [{"id": "first"}]})
    monkeypatch.setattr(profiles, "http_json", catalog)
    assert profiles.pick_model("http://offline.invalid/v1", "local/saiga") == "local/saiga"
    catalog.assert_not_called()
    assert profiles.pick_model("http://offline.invalid/v1", "local-model") == "first"
