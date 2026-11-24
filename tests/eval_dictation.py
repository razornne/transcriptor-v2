"""Eval диктовки (Windows-приложение): какой конфиг Soniox real-time пишет точнее.

Набор — синтетические монологи-диктовки (edge-tts): задачи, сообщения, промпты, заметки
на ru/uk/en, с английскими брендами посреди русской/украинской речи, именами и списками.
Каждый клип в двух вариантах: clean и laptop (встроенный микрофон: эхо комнаты, шум,
срез низов). Аудио делается в 48 кГц — как отдаёт микрофон, чтобы сравнить и ресемплинг.

Конфиги (см. CONFIGS) повторяют то, что приложение шлёт в первом сообщении WebSocket
(desktop/src-tauri/src/stt.rs): модель, language_hints(+strict), context, частота.
Метрики: WER и точность терминов (бренд/имя записан ровно как в эталоне).

Запуск:
  venv/Scripts/python tests/eval_dictation.py --make          # один раз: TTS-набор
  venv/Scripts/python tests/eval_dictation.py                 # все конфиги
  venv/Scripts/python tests/eval_dictation.py --configs v5_prod,v6_prod --show
Ключ Soniox — SONIOX_API в .env. Выход: eval_set/dictation/results.json
"""
import argparse
import asyncio
import json
import subprocess
import sys
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from score_stt import _norm, align, soniox_key  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "eval_set" / "dictation"
IN_RATE = 48_000



# (имя, язык, текст для озвучки = эталон, термины для метрики)
CLIPS = [
    ("ru_tasks", "ru",
     "Задачи на эту неделю. Первое: проанализировать продукты конкурентов, Wispr Flow, Granola и Otter. "
     "Второе: переделать онбординг в Skriptly, чтобы новые пользователи сразу видели ценность. "
     "Третье: сделать новый лендинг на Next.js и задеплоить его на Vercel. "
     "И ещё нужно написать Максиму про интеграцию с Notion и Slack.",
     ["Wispr Flow", "Granola", "Otter", "Skriptly", "Next.js", "Vercel", "Максиму", "Notion", "Slack"]),
    ("ru_message", "ru",
     "Привет, Дима! Посмотрел твой пулл-реквест на GitHub, в целом всё хорошо, но есть пара моментов. "
     "Во-первых, запросы к Supabase лучше вынести в отдельный модуль. "
     "Во-вторых, давай добавим тесты на вебхук от Stripe. "
     "Созвонимся завтра утром в Google Meet и обсудим детали.",
     ["Дима", "GitHub", "Supabase", "Stripe", "Google Meet"]),
    ("ru_prompt", "ru",
     "Напиши функцию на TypeScript, которая принимает массив транзакций и группирует их по категориям. "
     "Используй React Query для загрузки данных и Zod для валидации. "
     "Оформи ответ как готовый компонент, без лишних объяснений.",
     ["TypeScript", "React Query", "Zod"]),
    ("ru_thoughts", "ru",
     "Мне кажется, надо пересмотреть философию продукта. Транскрипция и диктовка уже есть у Wispr Flow и у Granola, "
     "так что нужно что-то своё. Меня очень вдохновил пост Андрея Забродского про агентов в Claude Code, "
     "возможно, стоит двигаться в эту сторону.",
     ["Wispr Flow", "Granola", "Андрея", "Забродского", "Claude Code"]),
    ("uk_note", "uk",
     "Нотатки після зустрічі з Олександром Коваленком. Домовились запустити пілот у трьох магазинах у Львові "
     "до кінця грудня. Відповідальна Ірина, звіт у Google Sheets щоп'ятниці. "
     "Наступний крок: підготувати презентацію у Figma.",
     ["Олександром", "Коваленком", "Львові", "Ірина", "Google Sheets", "Figma"]),
    ("en_update", "en",
     "Quick update for the team. We shipped the new dictation flow in Skriptly, and latency is down a lot. "
     "Next, I want to compare Soniox with Deepgram and AssemblyAI on our Ukrainian test set, "
     "and then move the billing page to Stripe Checkout.",
     ["Skriptly", "Soniox", "Deepgram", "AssemblyAI", "Stripe Checkout"]),
]

# Общие для всех юзеров подсказки (как в soniox.DICTATION_BASE_TERMS) — часть терминов клипов
# сюда НЕ входит специально: проверяем и то, что вне списка, не ломается.
BASE_TERMS = ["Skriptly", "Claude", "Claude Code", "ChatGPT", "Wispr Flow", "Granola", "Notion", "Slack",
              "Figma", "GitHub", "Vercel", "Supabase", "Stripe", "Next.js", "TypeScript"]
GENERAL = [{"key": "task", "value": "Voice dictation: notes, messages, emails and prompts typed into apps"}]


def cfg(model="stt-rt-v6", hints="lang", strict=True, context=False, resample="box16"):
    return {"model": model, "hints": hints, "strict": strict, "context": context, "resample": resample}


CONFIGS = {
    # что сейчас в проде при выбранном языке
    "v5_prod": cfg("stt-rt-v5"),
    "v5_auto": cfg("stt-rt-v5", hints="none", strict=False),
    "v6_prod": cfg(),
    "v6_auto": cfg(hints="none", strict=False),
    "v6_lang_en_strict": cfg(hints="lang+en"),
    "v6_lang_soft": cfg(strict=False),
    "v6_ctx": cfg(hints="lang+en", context=True),
    "v6_ctx_fir16": cfg(hints="lang+en", context=True, resample="fir16"),
    "v6_ctx_fir24": cfg(hints="lang+en", context=True, resample="fir24"),
    "v6_ctx_48k": cfg(hints="lang+en", context=True, resample="native"),
}


# ── Набор ─────────────────────────────────────────────────────────────────

def tts(text: str, lang: str, path: Path) -> None:
    """OpenAI TTS (edge-tts в ноябре 2026 перестал отвечать). Голос читает как живой
    человек: английские бренды — по-английски, посреди русской фразы."""
    import requests
    from score_stt import ENV

    r = requests.post("https://api.openai.com/v1/audio/speech",
                      headers={"Authorization": f"Bearer {ENV['OPENAI_API_KEY']}"},
                      json={"model": "gpt-4o-mini-tts", "voice": "onyx", "input": text, "response_format": "mp3",
                            "instructions": "Speak naturally, like someone dictating notes into a laptop. "
                                            "Pronounce English product names the English way."},
                      timeout=120)
    r.raise_for_status()
    path.write_bytes(r.content)


def make_set() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    for name, lang, text, _ in CLIPS:
        mp3 = OUT / f"{name}.mp3"
        if not mp3.exists() or mp3.stat().st_size == 0:
            tts(text, lang, mp3)
        clean = OUT / f"{name}.clean.wav"
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(mp3), "-ar", str(IN_RATE), "-ac", "1",
                        "-af", "apad=pad_dur=0.6,adelay=400", str(clean)], check=True)
        # «Ноутбук»: эхо комнаты, шум вентилятора, срез низов, лёгкий клиппинг-лимитер
        laptop = OUT / f"{name}.laptop.wav"
        subprocess.run([
            "ffmpeg", "-y", "-loglevel", "error", "-i", str(clean),
            "-f", "lavfi", "-i", f"anoisesrc=color=pink:amplitude=0.02:sample_rate={IN_RATE}",
            "-filter_complex",
            "[0]aecho=0.8:0.5:35|70:0.35|0.2,highpass=f=180,volume=0.7[s];"
            "[s][1]amix=inputs=2:duration=first:normalize=0,alimiter=limit=0.9",
            "-ar", str(IN_RATE), "-ac", "1", str(laptop)], check=True)
        print("made", name)


def load_pcm(path: Path) -> np.ndarray:
    raw = subprocess.run(["ffmpeg", "-loglevel", "error", "-i", str(path), "-f", "f32le", "-ac", "1",
                          "-ar", str(IN_RATE), "-"], capture_output=True, check=True).stdout
    return np.frombuffer(raw, dtype=np.float32)


def box_downsample(x: np.ndarray, in_rate: int, out_rate: int) -> np.ndarray:
    """Ровно как Downsampler в desktop/src-tauri/src/audio.rs до 0.7.4 (среднее по окну)."""
    step = in_rate / out_rate
    if step == int(step):
        k = int(step)
        n = len(x) // k
        return x[:n * k].reshape(n, k).mean(axis=1)
    out, acc, s, c = [], 0.0, 0.0, 0
    for v in x:
        s += v; c += 1; acc += 1.0
        if acc >= step:
            acc -= step
            out.append(s / c); s, c = 0.0, 0
    return np.array(out, dtype=np.float32)


def fir_downsample(x: np.ndarray, in_rate: int, out_rate: int) -> np.ndarray:
    from scipy.signal import resample_poly
    from math import gcd
    g = gcd(in_rate, out_rate)
    return resample_poly(x, out_rate // g, in_rate // g).astype(np.float32)


def prepare(x: np.ndarray, mode: str) -> tuple[bytes, int]:
    if mode == "box16":
        y, rate = box_downsample(x, IN_RATE, 16_000), 16_000
    elif mode == "fir16":
        y, rate = fir_downsample(x, IN_RATE, 16_000), 16_000
    elif mode == "fir24":
        y, rate = fir_downsample(x, IN_RATE, 24_000), 24_000
    else:
        y, rate = x, IN_RATE
    return (np.clip(y, -1, 1) * 32767).astype("<i2").tobytes(), rate


# ── Soniox RT ─────────────────────────────────────────────────────────────

async def stream(pcm: bytes, rate: int, start: dict, speedup: float = 3.0) -> str:
    import websockets

    key = soniox_key()
    finals: list[str] = []
    async with websockets.connect("wss://stt-rt.soniox.com/transcribe-websocket", max_size=None,
                                  ping_interval=None,
                                  additional_headers={"Authorization": f"Bearer {key}"}) as ws:
        await ws.send(json.dumps(start))

        async def sender():
            step = rate // 10 * 2  # 100 мс
            try:
                for i in range(0, len(pcm), step):
                    await ws.send(pcm[i:i + step])
                    await asyncio.sleep(0.1 / speedup)
                await ws.send(json.dumps({"type": "finalize"}))
                await ws.send("")
            except websockets.ConnectionClosed:
                pass

        task = asyncio.create_task(sender())
        try:
            async for msg in ws:
                d = json.loads(msg)
                if d.get("error_code"):
                    raise RuntimeError(f"{d['error_code']}: {d.get('error_message')}")
                for t in d.get("tokens", []):
                    txt = t.get("text", "")
                    if t.get("is_final") and txt and not (txt.startswith("<") and txt.endswith(">")):
                        finals.append(txt)
                if d.get("finished"):
                    break
        finally:
            task.cancel()
    return "".join(finals).strip()


def start_msg(c: dict, lang: str, rate: int) -> dict:
    hints = [] if c["hints"] == "none" else [lang] + (["en"] if c["hints"] == "lang+en" and lang != "en" else [])
    m = {"model": c["model"], "audio_format": "pcm_s16le", "sample_rate": rate, "num_channels": 1,
         "language_hints": hints, "language_hints_strict": bool(hints) and c["strict"],
         "enable_language_identification": True, "enable_endpoint_detection": False}
    if c["context"]:
        m["context"] = {"general": GENERAL, "terms": BASE_TERMS}
    return m


# ── Метрики ───────────────────────────────────────────────────────────────

def score(ref: str, hyp: str, terms: list[str]) -> dict:
    r = [w for w in (_norm(x) for x in ref.split()) if w]
    h = [w for w in (_norm(x) for x in hyp.split()) if w]
    ops = align(r, h)
    errs = sum(1 for op, *_ in ops if op != "match")
    hit = [t for t in terms if t in hyp]
    return {"wer": errs / max(1, len(r)), "terms_ok": len(hit), "terms": len(terms),
            "missed": [t for t in terms if t not in hit]}


async def run_all(configs: list[str], variants: list[str], show: bool) -> dict:
    sem = asyncio.Semaphore(6)
    results: dict = {}

    async def one(cname, clip, variant):
        name, lang, text, terms = clip
        c = CONFIGS[cname]
        x = load_pcm(OUT / f"{name}.{variant}.wav")
        pcm, rate = prepare(x, c["resample"])
        async with sem:
            for attempt in range(3):
                try:
                    hyp = await stream(pcm, rate, start_msg(c, lang, rate))
                    break
                except Exception as e:  # noqa: BLE001
                    if attempt == 2:
                        hyp = f"<error {e}>"
                    await asyncio.sleep(2)
        s = score(text, hyp, terms)
        results.setdefault(cname, {})[f"{name}.{variant}"] = {**s, "hyp": hyp}
        if show:
            print(f"[{cname}] {name}.{variant} wer={s['wer']:.1%} terms {s['terms_ok']}/{s['terms']}\n   {hyp}")

    await asyncio.gather(*(one(c, clip, v) for c in configs for clip in CLIPS for v in variants))
    return results


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--make", action="store_true")
    ap.add_argument("--configs", default=",".join(CONFIGS))
    ap.add_argument("--variants", default="clean,laptop")
    ap.add_argument("--show", action="store_true")
    a = ap.parse_args()
    if a.make:
        make_set()
        return
    configs = a.configs.split(",")
    variants = a.variants.split(",")
    t0 = time.time()
    res = asyncio.run(run_all(configs, variants, a.show))
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "results.json").write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"\n{'config':22} {'WER clean':>10} {'WER laptop':>11} {'terms':>8}   ({time.time() - t0:.0f}s)")
    for c in configs:
        rows = res.get(c, {})
        def avg(v):
            xs = [r["wer"] for k, r in rows.items() if k.endswith("." + v)]
            return f"{sum(xs) / len(xs):.1%}" if xs else "-"
        ok = sum(r["terms_ok"] for r in rows.values())
        tot = sum(r["terms"] for r in rows.values())
        print(f"{c:22} {avg('clean'):>10} {avg('laptop'):>11} {ok:>4}/{tot:<4}")


if __name__ == "__main__":
    main()
