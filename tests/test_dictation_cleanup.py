"""Чистка диктовки (app.py): контекст, запрос к OpenAI и возврат исходного текста при сбое.
Без сети: вызовы LLM подменяются. Запуск: venv/Scripts/python tests/test_dictation_cleanup.py"""
import os
import sys
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ["USE_MODAL"] = "true"  # иначе app.py тянет локальный Whisper

import app  # noqa: E402


def test_lists_are_not_insane():
    raw = "задачи на завтра первое созвониться с Олегом второе закинуть деньги на хостинг"
    out = "Задачи на завтра:\n1. Созвониться с Олегом.\n2. Закинуть деньги на хостинг."
    assert app._cleanup_is_sane(raw, out)


def test_answer_instead_of_cleanup_is_rejected():
    raw = "как думаешь стоит ли нам переходить на супабейс"
    answer = ("Переход на Supabase стоит рассмотреть, если вам нужен Postgres, row level security и "
              "встроенная аутентификация. Но учтите стоимость миграции и обучение команды.")
    assert not app._cleanup_is_sane(raw, answer)
    assert not app._cleanup_is_sane(raw, "")


def test_wrapper_text_is_stripped():
    assert app._clean_model_output("Output:\nПривет.") == "Привет."
    assert app._clean_model_output("<<<\nПривет.\n>>>") == "Привет."


def test_openai_request_passes_dictation_context():
    response = Mock(ok=True)
    response.json.return_value = {"output": [
        {"type": "reasoning"},
        {"type": "message", "content": [{"type": "output_text", "text": "Задачи: Wispr Flow."}]},
    ]}
    with patch.dict(os.environ, {"OPENAI_API_KEY": "test"}), patch.object(
        app.openai_text.requests, "post", return_value=response,
    ) as post:
        out = app._dictation_cleanup("задачи виспрофлоу", ["Wispr Flow", "wispr flow", "Granola"], "Slack")
    assert out == "Задачи: Wispr Flow."
    post.assert_called_once()
    assert post.call_args.args[0] == "https://api.openai.com/v1/responses"
    body = post.call_args.kwargs["json"]
    assert body["model"] == app.DICTATION_CLEANUP_MODEL
    assert body["store"] is False
    assert body["instructions"] == app.DICTATION_CLEANUP_SYSTEM
    prompt = body["input"]
    assert "Wispr Flow, Granola" in prompt  # дубли терминов без учёта регистра убраны
    assert "pasted into: Slack" in prompt and "задачи виспрофлоу" in prompt


def test_openai_error_returns_original_text_without_retry():
    raw = "Задачи для следующего созвона"
    with app.app.test_request_context(json={"text": raw}), patch.object(
        app.openai_text, "quick_text", side_effect=RuntimeError("OpenAI HTTP 503"),
    ) as request_openai:
        result = app.dictation_cleanup_endpoint().get_json()
    assert result == {"text": raw, "cleaned": False}
    request_openai.assert_called_once()


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
