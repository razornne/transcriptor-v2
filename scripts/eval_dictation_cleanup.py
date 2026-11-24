"""Eval чистки диктовки (POST /api/dictation/cleanup): промпт × модель на сырых текстах STT.

Промпт и вызов импортируются из app.py — мерим ровно то, что уйдёт в прод.
  OpenAI-модели (ключ OPENAI_API_KEY в .env) — локально:
    venv/Scripts/python scripts/eval_dictation_cleanup.py --models gpt-4.1-mini,gpt-5.4-mini
  Gemini (ключ только в Modal-секрете) — через Modal:
    modal run scripts/eval_dictation_cleanup.py --models gemini-2.5-flash --out eval_set/dictation/cleanup.json
    modal run scripts/eval_dictation_cleanup.py --list-models

Кейсы: tests/dictation_cleanup_cases.json — [{name, raw, app?, expect?}]. expect — заметки для
ручной проверки (что должно получиться), не автоматическая метрика.
"""
import json
import os
import sys
import time
from pathlib import Path

import modal

ROOT = Path(__file__).resolve().parent.parent
app = modal.App("skriptly-eval-dictation-cleanup")
image = (modal.Image.debian_slim(python_version="3.11")  # как web_image в modal_app.py
         .pip_install("flask", "flask-cors", "python-dotenv", "requests", "pyjwt[crypto]", "stripe>=12", "boto3",
                      "modal")
         .add_local_python_source("app", "soniox", "speaker_names", "vocab_learn"))


def cleanup_all(cases: list[dict], models: list[str]) -> list[dict]:
    os.environ["USE_MODAL"] = "true"  # как flask_app в modal_app.py (иначе app.py тянет локальный Whisper)
    import app as flask_app
    import soniox

    out = []
    for model in models:
        for c in cases:
            t0 = time.time()
            try:
                text = flask_app._dictation_cleanup(c["raw"], (c.get("terms") or []) + soniox.DICTATION_BASE_TERMS,
                                                    c.get("app") or "", model=model, timeout=20)
                if not flask_app._cleanup_is_sane(c["raw"], text):
                    text = "<insane — would paste raw> " + text
            except Exception as e:  # noqa: BLE001
                text = f"<error {e}>"
            out.append({"model": model, "name": c["name"], "ms": int((time.time() - t0) * 1000),
                        "raw": c["raw"], "out": text, "expect": c.get("expect", "")})
            print(f"[{model}] {c['name']} {out[-1]['ms']} ms\n{text}\n", flush=True)
    return out


@app.function(image=image, secrets=[modal.Secret.from_name("transcriptor-secrets"),
                                    modal.Secret.from_name("openai-secrets")], timeout=900)
def run(cases: list[dict], models: list[str], list_models: bool = False) -> dict:
    import requests

    if list_models:
        r = requests.get("https://generativelanguage.googleapis.com/v1beta/models",
                         params={"key": os.environ["GEMINI_API_KEY"].strip(), "pageSize": 200}, timeout=30)
        return {"models": [m["name"] for m in r.json().get("models", [])
                           if "generateContent" in m.get("supportedGenerationMethods", [])]}
    return {"results": cleanup_all(cases, models)}


def load_cases(path: str, only: str) -> list[dict]:
    data = json.loads((ROOT / path).read_text(encoding="utf-8"))
    return [c for c in data if not only or c["name"] in only.split(",")]


def report(results: list[dict], out: str) -> None:
    if out:
        Path(out).write_text(json.dumps({"results": results}, ensure_ascii=False, indent=1), encoding="utf-8")
    lat: dict = {}
    for r in results:
        lat.setdefault(r["model"], []).append(r["ms"])
    for m, xs in lat.items():
        xs.sort()
        errs = sum(1 for r in results if r["model"] == m and r["out"].startswith("<"))
        print(f"{m}: median {xs[len(xs) // 2]} ms, max {xs[-1]} ms, errors/insane {errs}")


@app.local_entrypoint()
def main(models: str = "gemini-2.5-flash", out: str = "", list_models: bool = False,
         cases: str = "tests/dictation_cleanup_cases.json", only: str = ""):
    res = run.remote(load_cases(cases, only), models.split(","), list_models)
    if list_models:
        print("\n".join(res["models"]))
        return
    report(res["results"], out)


if __name__ == "__main__":
    import argparse

    sys.path.insert(0, str(ROOT))
    ap = argparse.ArgumentParser()
    ap.add_argument("--models", default="gpt-4.1-mini")
    ap.add_argument("--out", default="")
    ap.add_argument("--cases", default="tests/dictation_cleanup_cases.json")
    ap.add_argument("--only", default="")
    a = ap.parse_args()
    report(cleanup_all(load_cases(a.cases, a.only), a.models.split(",")), a.out)
