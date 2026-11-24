"""Чистка диктовки (app.py): защита от отсебятины модели, выбор провайдера, запасная модель.
Без сети: вызовы LLM подменяются. Запуск: venv/Scripts/python tests/test_dictation_cleanup.py"""
import os
import sys
from pathlib import Path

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


def test_falls_back_to_second_provider_and_passes_context():
    calls = []

    def fake(prompt, model, timeout=5.0, system=None, max_tokens=4096):
        calls.append((model, prompt))
        if model == "primary":
            raise RuntimeError("gemini 402: prepayment credits are depleted")
        return "Задачи: Wispr Flow."

    orig = (app._llm_quick, app.DICTATION_CLEANUP_MODEL, app.DICTATION_CLEANUP_FALLBACK)
    app._llm_quick, app.DICTATION_CLEANUP_MODEL, app.DICTATION_CLEANUP_FALLBACK = fake, "primary", "backup"
    try:
        out = app._dictation_cleanup("задачи виспрофлоу", ["Wispr Flow", "wispr flow", "Granola"], "Slack")
    finally:
        app._llm_quick, app.DICTATION_CLEANUP_MODEL, app.DICTATION_CLEANUP_FALLBACK = orig
    assert out == "Задачи: Wispr Flow."
    assert [m for m, _ in calls] == ["primary", "backup"]
    prompt = calls[1][1]
    assert "Wispr Flow, Granola" in prompt  # дубли терминов без учёта регистра убраны
    assert "pasted into: Slack" in prompt and "задачи виспрофлоу" in prompt


def test_provider_routing():
    seen = {}
    orig = (app._openai_quick, app._gemini_quick)
    app._openai_quick = lambda *a, **k: seen.setdefault("openai", True) and "x"
    app._gemini_quick = lambda *a, **k: seen.setdefault("gemini", True) and "x"
    try:
        app._llm_quick("p", "gpt-5.4-mini")
        app._llm_quick("p", "gemini-2.5-flash")
    finally:
        app._openai_quick, app._gemini_quick = orig
    assert seen == {"openai": True, "gemini": True}
    assert app._gemini_thinking_off("gemini-2.5-flash") == {"thinkingBudget": 0}
    assert app._gemini_thinking_off("gemini-3.8-flash") == {"thinkingLevel": "minimal"}


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
