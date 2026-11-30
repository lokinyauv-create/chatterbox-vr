#!/usr/bin/env python3
"""Перекладачка — голосовий перекладач для VRChat на Claude (Linux).

Твій мікрофон → Whisper (Groq) → Claude виправляє й перекладає → чат VRChat (OSC)
                                                              → голос (edge-tts) у віртуальний мікрофон
Голоси інших (звук ПК) → Whisper → Claude → сповіщення у шоломі (WayVR).

Код написано з допомогою Claude (AI).
"""
from __future__ import annotations

import asyncio
import collections
import io
import json
import os
import queue
import re
import shutil
import signal
import socket
import struct
import subprocess
import sys
import threading
import time
import wave
from pathlib import Path

import numpy as np
import requests
import webrtcvad

APP = "Перекладачка"
CONFIG_DIR = Path.home() / ".config/perekladachka"
CONFIG_PATH = Path(os.environ.get("PEREKLADACHKA_CONFIG", CONFIG_DIR / "config.json"))
STATE_DIR = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local/state")) / "perekladachka"
LOG_PATH = STATE_DIR / "log.txt"
HISTORY_PATH = STATE_DIR / "розмова.txt"
RUN_DIR = Path(os.environ.get("PEREKLADACHKA_RUN") or Path(os.environ.get("XDG_RUNTIME_DIR", "/tmp")) / "perekladachka")
READY_FLAG = RUN_DIR / "ready"
WRONG_FLAG = RUN_DIR / "wrong"          # «Не так почула мене» (годинник / вікно) створює цей файл
WRONG_THEM_FLAG = RUN_DIR / "wrong_them"  # «Не так почула їх»
TYPED_PATH = RUN_DIR / "typed.txt"       # текст, написаний у вікні «Розмова» (точний, без розпізнавання)
NOT_SAID_FLAG = RUN_DIR / "not_said"     # «Вони нічого не казали» — остання чужа фраза була музикою/шумом
PIN_PATH = RUN_DIR / "pin"                # «Закріпити»: порожній = закріпити/відкріпити останнє, текст = перекласти й закріпити
DRAFT_CMD = RUN_DIR / "draft_cmd"         # вікно: send / cancel для чернетки
CLEAR_FLAG = RUN_DIR / "clear"            # кнопка «Стерти» — прибрати повідомлення з чату VRChat
NOISE_PATH = CONFIG_PATH.parent / "шум.json"  # фрази, які насправді були музикою/шумом (більше не показувати)
LESSONS_PATH = CONFIG_PATH.parent / "уроки.json"  # виправлення, з яких Claude вчиться (зберігаються назавжди)

RATE = 16000
FRAME_MS = 30
FRAME_BYTES = RATE * FRAME_MS // 1000 * 2

DEFAULTS = {
    "my_language": "Ukrainian",
    "my_language_code": "uk",
    "my_gender": "",               # female / male — щоб українською до тебе зверталися в правильному роді
    "target_language": "English",
    "claude_model": "sonnet",  # haiku перекладав гірше і часто не встигав
    "claude_timeout_s": 20,  # лише Claude — тож чекаю довше, а не віддаю іншому ШІ
    "claude_restart_after": 40,
    "groq_api_key": "",
    "groq_stt_model": "whisper-large-v3",
    "groq_stt_model_others": "whisper-large-v3-turbo",
    "groq_fallback_model": "openai/gpt-oss-120b",
    "groq_fallback": False,
    # вибір (вікно «Розмова»): хто чує й хто перекладає
    "stt_me": "groq",              # groq (Whisper) | elevenlabs (Scribe) | openai
    "stt_others": "groq",          # для звуку ПК — дешевий Groq (у ElevenLabs безкоштовно лише ~30 хв/міс)
    "translator": "claude",        # claude | groq | openai | gemini
    "elevenlabs_api_key": "",
    "elevenlabs_model": "scribe_v3",
    "elevenlabs_keyterms": True,   # підказка слів (+20% до ціни)
    "openai_api_key": "",
    "openai_stt_model": "gpt-4o-transcribe",
    "openai_model": "gpt-5-mini",
    "gemini_api_key": "",
    "gemini_model": "gemini-2.5-flash",   # перекладає ТІЛЬКИ Claude (її вибір 11-30); True = Groq, коли Claude не відповів
    "osc_host": "127.0.0.1",
    "osc_port": 9000,
    "chatbox_show_original": True,  # під перекладом — твій текст українською
    "chatbox_sound": True,
    "translate_others": True,
    "voice": False,
    "voice_name": "en-US-AvaMultilingualNeural",
    "voice_rate": "+8%",
    "voice_route_vrchat": True,
    "read_others_aloud": False,     # озвучувати ЇЙ (у навушники) переклад того, що кажуть інші
    "read_voice": "uk-UA-PolinaNeural",
    "read_rate": "+10%",  # сам перемикає мікрофон VRChat на «Мікрофон + переклад»
    "mic_source": "",          # "" = мікрофон за замовчуванням
    "others_source": "apps",        # apps = лише звук програм нижче (VRChat); "@DEFAULT_MONITOR@" = весь звук ПК
    "others_apps": ["VRChat.exe"],  # чий звук слухати як «інших» (не Discord, не музику, не власне озвучення)
    "vad_aggressiveness": 2,
    "min_rms_me": 250,
    "min_rms_others": 120,
    "end_silence_ms": 1000,  # коротша пауза різала фрази на шматки
    "max_phrase_s": 14,
    "notify": True,
    "window": True,
    "translate_when_muted": True,  # перекладати, коли ти в м'юті VRChat
    "own_voice": True,             # з «Голосом»: чи чути у VRChat твій справжній голос (False = лише переклад)
    "chatbox_hold_s": 10,          # скільки секунд текст висить над головою, потім сам зникає (вікно: −/+)
    "draft_delay_s": 0,            # 0 = одразу (її вибір); >0 = чернетка стільки секунд; -1 = лише кнопкою
    "max_read_wait_s": 10,         # нове повідомлення чекає, поки дочитають довге попереднє (і договорить голос), не довше
    "append_window_s": 10,         # продовжила говорити протягом стількох секунд — дописую до попереднього повідомлення          # скільки секунд тримати повідомлення над головою (VRChat сам ховає швидше)
    "osc_listen_port": 9001,       # VRChat шле сюди MuteSelf  # вікно «Розмова» в шоломі (через WayVR)
}

# у музиці/шумі Whisper «чує» ці фрази цілком — для голосів інших відкидаю, якщо це вся фраза
HALLUCINATIONS_EXACT = {"thank you", "thank you very much", "thanks", "thank you so much", "bye bye",
                        "see you next time", "see you", "дякую", "спасибо", "спасибо большое", "dziękuję",
                        "danke", "merci", "gracias", "ありがとうございました", "おやすみなさい"}


# лише звуки-заповнювачі — у чат не надсилаю (м-м-м, ааа, угу, ой…)
FILLER_RE = re.compile(r"^(?:м+|мм+|ммм+|а+|о+|е+|у+|э+|ы+|и+|хм+|гм+|мгм+|угу+|ага+|ой+|ай+|ах+|ох+|ух+|ам+|ем+|ну+|"
                       r"mm+|hm+|uh+|um+|ah+|oh+|eh+|mhm+)$")


def is_filler(text: str) -> bool:
    words = [w for w in re.split(r"[\s\-–—.,!?…]+", text.lower()) if w]
    return bool(words) and all(FILLER_RE.match(w) for w in words)


def norm(text: str) -> str:
    return re.sub(r"[^\w ]+", "", text.lower()).strip()


def load_noise() -> set[str]:
    try:
        return set(json.loads(NOISE_PATH.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return set()


def add_noise(text: str) -> None:
    noise = load_noise()
    noise.add(norm(text))
    NOISE_PATH.parent.mkdir(parents=True, exist_ok=True)
    NOISE_PATH.write_text(json.dumps(sorted(noise)[-500:], ensure_ascii=False, indent=1), encoding="utf-8")


# підказка розпізнавачу: її слова й назви (Whisper тоді рідше їх перекручує)
WHISPER_HINT = ("Розмова у VRChat, суржик і сленг. Claude, Клод, VRChat, Linux, Discord, WayVR, годинник, "
                "аватар, світ, друзі, переклад, програма, кринж, рофл, шо, чо, ну типу.")

# Whisper часто «чує» ці фрази в тиші або музиці
HALLUCINATIONS = [
    "дякую за перегляд", "субтитри", "продовження далі", "підписуйтесь", "редактор субтитрів",
    "thanks for watching", "thank you for watching", "subscribe", "subtitles by", "amara.org",
    "спасибо за просмотр", "продолжение следует", "субтитры", "ご視聴ありがとうございました",
]


# ───────────────────────── дрібниці ─────────────────────────

def log(msg: str) -> None:
    line = f"{time.strftime('%H:%M:%S')} {msg}"
    print(line, flush=True)
    try:
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        with LOG_PATH.open("a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass


def history(line: str) -> None:
    try:
        with HISTORY_PATH.open("a", encoding="utf-8") as f:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {line}\n")
    except OSError:
        pass


LIVE_PATH = RUN_DIR / "live.jsonl"
_udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)


def live(who: str, tr: str, orig: str) -> None:
    """Для вікна «Розмова» (perekladachka-vikno.py)."""
    try:
        with LIVE_PATH.open("a", encoding="utf-8") as f:
            f.write(json.dumps({"who": who, "tr": tr, "orig": orig, "t": time.time()}, ensure_ascii=False) + "\n")
    except OSError:
        pass


def live_state(**kw) -> None:
    """Стан для вікна (м'ют тощо)."""
    try:
        p = RUN_DIR / "state.json"
        d = json.loads(p.read_text()) if p.exists() else {}
        d.update(kw)
        p.write_text(json.dumps(d))
    except (OSError, ValueError):
        pass


def toast(title: str, body: str) -> None:
    """Сповіщення в шоломі через порт XSOverlay у WayVR (127.0.0.1:42069) — з довшим часом показу."""
    secs = max(10.0, min(30.0, 6 + (len(title) + len(body)) / 8))
    msg = {"messageType": 1, "title": title, "content": body, "timeout": secs, "volume": -1, "opacity": 1}
    try:
        _udp.sendto(json.dumps(msg, ensure_ascii=False).encode(), ("127.0.0.1", 42069))
    except OSError:
        notify(title, body)


def notify(title: str, body: str = "", tag: str = "perekladachka") -> None:
    try:
        subprocess.Popen(
            ["notify-send", "-a", APP, "-i", "preferences-desktop-locale",
             "-h", f"string:x-canonical-private-synchronous:{tag}", title, body],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError:
        pass


def load_config() -> dict:
    cfg = dict(DEFAULTS)
    try:
        cfg.update(json.loads(CONFIG_PATH.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        pass
    if not cfg["groq_api_key"]:
        # ключ, який вона вже вставила у VRCT
        try:
            vrct = json.loads((Path.home() / ".local/share/VRCT/config.json").read_text())
            cfg["groq_api_key"] = (vrct.get("AUTH_KEYS") or {}).get("Groq_API") or ""
        except (OSError, ValueError):
            pass
    return cfg


def save_default_config() -> None:
    if CONFIG_PATH.exists():
        return
    CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    CONFIG_PATH.write_text(json.dumps(DEFAULTS, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.chmod(CONFIG_PATH, 0o600)


def pcm_to_wav(pcm: bytes) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(pcm)
    return buf.getvalue()


def rms(frame: bytes) -> float:
    a = np.frombuffer(frame, dtype=np.int16).astype(np.float32)
    return float(np.sqrt(np.mean(a * a))) if a.size else 0.0


# ───────────────────────── OSC (чат VRChat) ─────────────────────────

def _osc_str(s: str) -> bytes:
    b = s.encode("utf-8") + b"\0"
    return b + b"\0" * (-len(b) % 4)


def osc_message(address: str, *args) -> bytes:
    tags = ","
    payload = b""
    for a in args:
        if a is True:
            tags += "T"
        elif a is False:
            tags += "F"
        elif isinstance(a, int):
            tags += "i"
            payload += struct.pack(">i", a)
        else:
            tags += "s"
            payload += _osc_str(str(a))
    return _osc_str(address) + _osc_str(tags) + payload


class Chatbox:
    """Чат над головою. Повідомлення тримається hold_s секунд (VRChat сам ховає швидше), закріплене — доки не відкріпиш."""
    LIMIT = 144
    REPEAT_S = 5

    def __init__(self, cfg: dict):
        self.addr = (cfg["osc_host"], int(cfg["osc_port"]))
        self.sound = bool(cfg["chatbox_sound"])
        self.hold_s = float(cfg["chatbox_hold_s"])
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.lock = threading.Lock()
        self.last_send = 0.0
        self.current: tuple[str, float] | None = None  # (текст, до коли тримати)
        self.pinned: str | None = None
        threading.Thread(target=self._keeper, daemon=True).start()

    def _raw(self, text: str, sound: bool) -> None:
        self.sock.sendto(osc_message("/chatbox/input", text, True, sound), self.addr)
        self.last_send = time.monotonic()

    def _keeper(self) -> None:
        """Тихо повторює поточне (або закріплене) повідомлення, щоб VRChat його не ховав."""
        while True:
            time.sleep(1)
            with self.lock:
                now = time.monotonic()
                if self.current and now >= self.current[1]:
                    # час вийшов — прибираю текст з-над голови (або повертаю закріплене)
                    self.current = None
                    self._raw(self.pinned or "", False)
                    continue
                if now - self.last_send < self.REPEAT_S:
                    continue
                if self.current:
                    self._raw(self.current[0], False)
                elif self.pinned:
                    self._raw(self.pinned, False)

    def typing(self, on: bool) -> None:
        try:
            self.sock.sendto(osc_message("/chatbox/typing", bool(on)), self.addr)
        except OSError:
            pass

    @classmethod
    def split(cls, text: str) -> list[str]:
        parts, cur = [], ""
        for word in text.split():
            if len(cur) + len(word) + 1 > cls.LIMIT:
                if cur:
                    parts.append(cur)
                cur = word[: cls.LIMIT]
            else:
                cur = f"{cur} {word}".strip()
        if cur:
            parts.append(cur)
        return parts

    @classmethod
    def pair(cls, translation: str, original: str) -> str:
        both = f"{translation}\n{original}"  # прапорець VRChat показує як розірване «U A»
        return both if len(both) <= cls.LIMIT else translation

    def send_pair(self, translation: str, original: str) -> None:
        both = f"{translation}\n{original}"
        if len(both) <= self.LIMIT:
            self.send(both, split=False)
        else:
            self.send(translation)  # довге: лише переклад (український рядок одразу затирав англійський)

    def clear(self) -> None:
        """Стерти повідомлення над головою (і відкріпити)."""
        with self.lock:
            self.current = None
            self.pinned = None
            self._raw("", False)
        self.typing(False)

    def pin(self, text: str) -> None:
        with self.lock:
            self.pinned = text[: self.LIMIT]
            self.current = None
            self._raw(self.pinned, False)

    def unpin(self) -> None:
        with self.lock:
            self.pinned = None
            if not self.current:
                self._raw("", False)

    def send(self, text: str, split: bool = True) -> None:
        with self.lock:
            parts = self.split(text) if split else [text]
            for i, part in enumerate(parts):
                wait = 1.6 - (time.monotonic() - self.last_send)  # VRChat ігнорує надто часті повідомлення
                if wait > 0:
                    time.sleep(wait)
                self._raw(part, self.sound and i == 0)
            self.current = (parts[-1], time.monotonic() + self.hold_s) if parts else None


# ───────────────────────── розпізнавання (Groq Whisper) ─────────────────────────

class Whisper:
    URL = "https://api.groq.com/openai/v1/audio/transcriptions"

    def __init__(self, cfg: dict):
        self.key = cfg["groq_api_key"]
        self.session = requests.Session()

    def transcribe(self, pcm: bytes, model: str, language: str | None, prompt: str = "",
                   strict: bool = False) -> tuple[str, str]:
        """strict — для звуку ПК (інші): музика й шум дають «мову», тож пороги суворіші."""
        data = {"model": model, "response_format": "verbose_json", "temperature": "0"}
        if language:
            data["language"] = language
        if prompt:
            data["prompt"] = prompt
        r = self.session.post(
            self.URL, headers={"Authorization": f"Bearer {self.key}"}, data=data,
            files={"file": ("speech.wav", pcm_to_wav(pcm), "audio/wav")}, timeout=20)
        r.raise_for_status()
        j = r.json()
        kept = []
        for seg in j.get("segments") or []:
            max_ns, min_lp, max_cr = (0.4, -0.75, 2.2) if strict else (0.6, -1.0, 99)
            if (seg.get("no_speech_prob", 0) > max_ns or seg.get("avg_logprob", 0) < min_lp
                    or seg.get("compression_ratio", 0) > max_cr):
                continue
            kept.append(seg.get("text", ""))
        text = " ".join(t.strip() for t in kept).strip() if j.get("segments") is not None else j.get("text", "").strip()
        low = text.lower().strip(" .!?…")
        if strict and (norm(text) in HALLUCINATIONS_EXACT or norm(text) in load_noise()):
            return "", j.get("language", "")
        if not low or any(h in low for h in HALLUCINATIONS) or not re.search(r"\w", low):
            return "", j.get("language", "")
        return text, (j.get("language") or "")


def keep_text(text: str, strict: bool) -> bool:
    low = text.lower().strip(" .!?…")
    if strict and (norm(text) in HALLUCINATIONS_EXACT or norm(text) in load_noise()):
        return False
    return bool(low) and not any(h in low for h in HALLUCINATIONS) and bool(re.search(r"\w", low))


class OpenAIWhisper:
    """OpenAI gpt-4o-transcribe (потрібен ключ OpenAI)."""
    URL = "https://api.openai.com/v1/audio/transcriptions"

    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.session = requests.Session()

    def transcribe(self, pcm: bytes, language: str | None, prompt: str = "", strict: bool = False) -> tuple[str, str]:
        data = {"model": self.cfg["openai_stt_model"], "response_format": "json"}
        if language:
            data["language"] = language
        if prompt:
            data["prompt"] = prompt
        r = self.session.post(self.URL, headers={"Authorization": f"Bearer {self.cfg['openai_api_key']}"}, data=data,
                              files={"file": ("speech.wav", pcm_to_wav(pcm), "audio/wav")}, timeout=20)
        r.raise_for_status()
        text = (r.json().get("text") or "").strip()
        return (text if keep_text(text, strict) else ""), (language or "")


def scribe_keyterms() -> list[str]:
    """Підказка ElevenLabs: вивчені слова (з «Мене не так») + її типові слова. ≤50 символів, ≤5 слів, без <>{}[]\\."""
    terms: list[str] = []
    for l in reversed(load_lessons()):
        if l.get("kind") in ("them", "noise"):
            continue
        terms += [w for w in l.get("words") or [] if isinstance(w, str)]
    terms += [w.strip(" .") for w in WHISPER_HINT.split(",")[1:]]
    out = []
    for t in terms:
        t = re.sub(r"[<>{}\[\]\\]", "", t).strip()
        if t and 3 <= len(t) <= 50 and len(t.split()) <= 5 and t not in out:
            out.append(t)
    return out[:60]


class Scribe:
    """ElevenLabs Scribe — найточніший для української (потрібен ключ ElevenLabs)."""
    URL = "https://api.elevenlabs.io/v1/speech-to-text"

    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.session = requests.Session()

    def transcribe(self, pcm: bytes, language: str | None, strict: bool = False) -> tuple[str, str]:
        model = self.cfg["elevenlabs_model"]
        for attempt in (model, "scribe_v2"):
            data = [("model_id", attempt), ("tag_audio_events", "true")]
            if language:
                data.append(("language_code", {"uk": "ukr"}.get(language, language)))
            if self.cfg["elevenlabs_keyterms"] and not strict:
                data += [("keyterms", t) for t in scribe_keyterms()]
            r = self.session.post(self.URL, headers={"xi-api-key": self.cfg["elevenlabs_api_key"]}, data=data,
                                  files={"file": ("speech.wav", pcm_to_wav(pcm), "audio/wav")}, timeout=25)
            if r.status_code == 422 and attempt != "scribe_v2":
                log(f"Scribe {attempt}: 422 {r.text[:150]} — пробую scribe_v2")
                continue
            break
        r.raise_for_status()
        j = r.json()
        lang = j.get("language_code") or ""
        words = [w for w in j.get("words") or [] if w.get("type") == "word"]
        events = [w for w in j.get("words") or [] if w.get("type") == "audio_event"]
        if strict and events and len(words) < 4:
            return "", lang          # музика/шум з кількома «словами»
        if strict and words:
            lp = [w.get("logprob") for w in words if isinstance(w.get("logprob"), (int, float))]
            if lp and sum(lp) / len(lp) < -1.0:
                return "", lang
        text = re.sub(r"\s+", " ", re.sub(r"\([^)]*\)|\[[^\]]*\]", "", j.get("text") or "")).strip()  # без (music), [зітхає]
        return (text if keep_text(text, strict) else ""), lang


class STT:
    """Розпізнавач на вибір; якщо вибраний без ключа або впав — Whisper (Groq)."""
    NAMES = {"groq": "Whisper", "elevenlabs": "ElevenLabs Scribe", "openai": "OpenAI"}
    KEYS = {"elevenlabs": "elevenlabs_api_key", "openai": "openai_api_key"}

    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.groq = Whisper(cfg)
        self.scribe = Scribe(cfg)
        self.openai = OpenAIWhisper(cfg)

    def transcribe(self, who: str, pcm: bytes, language: str | None, prompt: str = "", strict: bool = False,
                   best: bool = False) -> tuple[str, str]:
        engine = self.cfg["stt_me" if who == "ME" else "stt_others"]
        if engine in self.KEYS and self.cfg.get(self.KEYS[engine]):
            try:
                if engine == "elevenlabs":
                    return self.scribe.transcribe(pcm, language, strict)
                return self.openai.transcribe(pcm, language, prompt, strict)
            except Exception as e:  # noqa: BLE001
                log(f"{self.NAMES[engine]} збій: {e} — цю фразу розпізнає Whisper")
        model = self.cfg["groq_stt_model"] if (who == "ME" or best) else self.cfg["groq_stt_model_others"]
        return self.groq.transcribe(pcm, model, language, prompt, strict)


# ───────────────────────── переклад (Claude, запасний Groq) ─────────────────────────

SYSTEM_PROMPT = """You are a live voice interpreter for a VRChat player (the user, "ME").{gender}
Input lines come from automatic speech recognition, so they contain mistakes, missing words,
slang, Ukrainian-Russian surzhyk and gamer/internet slang. Use the conversation so far to guess what was REALLY said.

Each message starts with a tag:
  ME: <the user's speech in {my}> → reply in EXACTLY two lines:
        line 1: a natural, casual {target} translation of what they meant;
        line 2: "UA: " + the user's phrase rewritten as correct {my} — fix recognition mistakes, turn any Russian
                words or Russian spelling into {my} (всё → все, именно → саме, что → що), keep the meaning, casual tone
                and sounds like «пой»; do not add anything.
  THEM: <other player's speech>   → reply with ONLY a natural {my} translation (if it is already {my}, reply with it cleaned up).

Rules:
- Output only the translation text (for ME: the two lines): no quotes, no tag, no notes, no explanations.
- Keep the user's tone (friendly, jokes, swearing level). Keep it short like spoken chat.
- Ukrainian output must be pure literary-casual Ukrainian: NEVER Russian words or surzhyk (no «спасибо», «пока», «сейчас», «короче» → «дякую», «бувай», «зараз»).
- Fix obvious recognition errors silently. Player names stay as they are; ordinary words like world, avatar, instance are translated naturally (світ, аватар).
- If the input is noise, a filler sound, or makes no sense at all, reply with exactly: -
- Interjections and cute sounds are NOT words to translate: «пой», «пой-пой», «ня», «мяу», «хе-хе» stay as sounds
  (Poi!, Nya, Meow, Hehe); «бай-бай» = bye-bye, «хай» = hi. Never turn them into dictionary words (пой ≠ sing).
- THEM lines come from the PC audio, which also has music and videos: if a THEM line looks like song lyrics,
  a video/stream voice-over or random words unrelated to the conversation, reply with exactly: -
"""


GENDER_NOTE = {
    "female": " The user is a woman/girl: in {my} use feminine forms for her and for words addressed to her.",
    "male": " The user is a man/boy: in {my} use masculine forms for him and for words addressed to him.",
}


def system_prompt(cfg: dict) -> str:
    g = GENDER_NOTE.get(cfg.get("my_gender", ""), "").format(my=cfg["my_language"])
    return SYSTEM_PROMPT.format(my=cfg["my_language"], target=cfg["target_language"], gender=g)


def load_lessons() -> list[dict]:
    try:
        return json.loads(LESSONS_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []


def save_lesson(lesson: dict) -> None:
    lessons = load_lessons()
    lessons.append(lesson)
    LESSONS_PATH.parent.mkdir(parents=True, exist_ok=True)
    LESSONS_PATH.write_text(json.dumps(lessons[-200:], ensure_ascii=False, indent=2), encoding="utf-8")


def whisper_prompt(recent: str) -> str:
    """Підказка розпізнавачу: слова, які він раніше чув неправильно (з уроків), + твої останні фрази."""
    learned: list[str] = []
    for l in reversed(load_lessons()):
        if l.get("kind") == "them":
            continue
        for w in l.get("words") or []:
            if w not in learned:
                learned.append(w)
    vocab = ", ".join(learned)[:160]
    hint = (vocab + ". " if vocab else "") + WHISPER_HINT
    return hint[:260] + " " + recent[-200:]


def whisper_prompt_others() -> str:
    """Для голосів інших — лише вивчені слова/імена з їхніх виправлень."""
    learned: list[str] = []
    for l in reversed(load_lessons()):
        if l.get("kind") != "them":
            continue
        for w in l.get("words") or []:
            if w not in learned:
                learned.append(w)
    return ", ".join(learned)[:300]


def lessons_prompt(limit: int = 40) -> str:
    """Останні виправлення — Claude бачить їх у кожній новій сесії й не повторює помилок."""
    lessons = load_lessons()[-limit:]
    if not lessons:
        return ""
    lines = []
    for l in lessons:
        if l.get("kind") == "noise":
            lines.append(f"- «{l['heard']}» was NOT a player speaking (music/noise) — for such lines reply -")
            continue
        if l.get("kind") == "them":
            lines.append(f"- OTHER player's speech recognized as «{l['heard']}» — really said «{l['meant']}» → "
                         f"good Ukrainian: «{l['uk']}». {l.get('note', '')}")
        else:
            lines.append(f"- the user's speech recognized as «{l['heard']}» — really meant «{l['meant']}» → "
                         f"good: «{l['en']}». {l.get('note', '')}")
    return ("\nThe user marked these past translations as WRONG. Learn from them (their words, typical recognition "
            "mistakes, what they mean):\n" + "\n".join(lines) + "\n")


class Claude:
    """Один постійний процес `claude -p` (підписка) — тримає контекст розмови і відповідає швидко."""

    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.proc: subprocess.Popen | None = None
        self.turns = 0
        self.lock = threading.Lock()
        self.broken_until = 0.0
        self.lines: queue.Queue = queue.Queue()
        self.model = ""

    def _env(self) -> dict:
        # не успадковувати змінні сеансу Claude Code (інакше CLI піде не туди)
        return {k: v for k, v in os.environ.items() if not k.startswith(("CLAUDE", "ANTHROPIC"))}

    def _start(self) -> None:
        self.stop()
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        prompt = system_prompt(self.cfg) + lessons_prompt()
        self.model = self.cfg["claude_model"]
        self.proc = subprocess.Popen(
            ["claude", "-p", "--input-format", "stream-json", "--output-format", "stream-json", "--verbose",
             "--model", self.model, "--tools", "", "--setting-sources", "",
             "--strict-mcp-config", "--no-session-persistence", "--system-prompt", prompt],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            text=True, cwd=STATE_DIR, env=self._env(), bufsize=1)
        self.lines = queue.Queue()
        proc, lines = self.proc, self.lines

        def pump():
            for line in proc.stdout:
                lines.put(line)
            lines.put(None)
        threading.Thread(target=pump, daemon=True).start()
        self.turns = 0

    def stop(self) -> None:
        if self.proc and self.proc.poll() is None:
            try:
                self.proc.stdin.close()
                self.proc.wait(timeout=3)
            except Exception:
                self.proc.kill()
        self.proc = None

    def ask(self, text: str, timeout: float | None = None) -> str | None:
        if time.monotonic() < self.broken_until:
            return None
        with self.lock:
            try:
                if (self.proc is None or self.proc.poll() is not None or self.turns >= self.cfg["claude_restart_after"]
                        or self.model != self.cfg["claude_model"]):
                    self._start()
                self.proc.stdin.write(json.dumps({"type": "user", "message": {"role": "user", "content": text}}) + "\n")
                self.proc.stdin.flush()
                deadline = time.monotonic() + float(timeout or self.cfg["claude_timeout_s"])
                while True:
                    line = self.lines.get(timeout=max(0.05, deadline - time.monotonic()))
                    if line is None:
                        raise RuntimeError("claude завершився")
                    d = json.loads(line)
                    if d.get("type") == "result":
                        self.turns += 1
                        res = (d.get("result") or "").strip()
                        if d.get("is_error") or "authenticate" in res.lower() or "/login" in res:
                            log(f"Claude помилка: {res[:200]}")
                            self.broken_until = time.monotonic() + 300
                            self.stop()
                            return None
                        return res
            except queue.Empty:
                log("Claude відповідає надто довго — запасний перекладач")
                self.stop()  # контекст втрачено, але наступна відповідь буде знову вчасно
                return None
            except Exception as e:  # noqa: BLE001
                log(f"Claude збій: {e}")
                self.stop()
                self.broken_until = time.monotonic() + 30
                return None


class ChatLLM:
    """Перекладач через OpenAI-сумісний API: Groq, OpenAI або Gemini."""

    def __init__(self, cfg: dict, url: str, key_field: str, model_field: str, extra: dict | None = None):
        self.cfg = cfg
        self.url, self.key_field, self.model_field, self.extra = url, key_field, model_field, extra or {}
        self.session = requests.Session()
        self.context: collections.deque = collections.deque(maxlen=16)

    def _post(self, msgs: list, timeout: float) -> str | None:
        try:
            r = self.session.post(self.url, timeout=timeout,
                                  headers={"Authorization": f"Bearer {self.cfg[self.key_field]}"},
                                  json={"model": self.cfg[self.model_field], "messages": msgs, **self.extra})
            r.raise_for_status()
            return r.json()["choices"][0]["message"]["content"].strip()
        except Exception as e:  # noqa: BLE001
            log(f"{self.cfg[self.model_field]} збій: {e}")
            return None

    def system(self) -> dict:
        return {"role": "system", "content": system_prompt(self.cfg) + lessons_prompt()}

    def ask(self, text: str) -> str | None:
        hint = ("(Reply in the two-line format: translation, then the «UA:» line.)" if text.startswith("ME:")
                else f"(Reply with the {self.cfg['my_language']} translation only.)")
        out = self._post([self.system(), *self.context, {"role": "user", "content": f"{text}\n{hint}"}], 15)
        if out is not None:
            self.context.extend([{"role": "user", "content": text}, {"role": "assistant", "content": out}])
        return out

    def ask_raw(self, text: str, timeout: float = 20) -> str | None:
        return self._post([self.system(), *self.context, {"role": "user", "content": text}], timeout)


class Translator:
    """Перекладач на вибір (вікно «Розмова»): Claude (Sonnet/Opus/Haiku, підписка), Groq, OpenAI, Gemini."""
    NAMES = {"claude": "Claude", "groq": "Groq gpt-oss", "openai": "OpenAI", "gemini": "Gemini"}
    KEYS = {"groq": "groq_api_key", "openai": "openai_api_key", "gemini": "gemini_api_key"}

    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.claude = Claude(cfg)
        self.llms = {
            "groq": ChatLLM(cfg, "https://api.groq.com/openai/v1/chat/completions", "groq_api_key",
                            "groq_fallback_model", {"temperature": 0.3, "reasoning_effort": "low"}),
            "openai": ChatLLM(cfg, "https://api.openai.com/v1/chat/completions", "openai_api_key", "openai_model"),
            "gemini": ChatLLM(cfg, "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions",
                              "gemini_api_key", "gemini_model"),
        }
        self.groq = self.llms["groq"]
        self.lock = threading.Lock()  # фрази по черзі, щоб контекст був у правильному порядку
        self.last_clean = ""          # її фраза, переписана правильною українською (без русизмів і помилок розпізнавання)

    def engine(self) -> str:
        e = self.cfg["translator"]
        if e in self.KEYS and not self.cfg.get(self.KEYS[e]):
            return "claude"  # нема ключа — Claude
        return e if e in self.NAMES else "claude"

    def label(self) -> str:
        e = self.engine()
        return f"Claude {self.cfg['claude_model'].capitalize()}" if e == "claude" else self.NAMES[e]

    @staticmethod
    def _clean(out: str | None) -> str | None:
        if out is None:
            return None
        out = out.strip().strip('"«»').strip()
        return "" if out in ("-", "—") else out

    def translate(self, tag: str, text: str) -> tuple[str | None, str]:
        t0 = time.monotonic()
        msg = f"{tag}: {text}"
        e = self.engine()
        with self.lock:
            out = self.claude.ask(msg) if e == "claude" else self.llms[e].ask(msg)
            who = self.label()
            if out is None and self.cfg["groq_fallback"] and e != "groq":
                out, who = self.groq.ask(msg), "Groq"
            if out is not None:   # інші ШІ теж бачать розмову — щоб при перемиканні не губився контекст
                for name, llm in self.llms.items():
                    if name != e:
                        llm.context.extend([{"role": "user", "content": msg}, {"role": "assistant", "content": out}])
        self.last_clean = text
        if out and tag == "ME":
            lines = [l.strip() for l in out.splitlines() if l.strip()]
            ua = [l for l in lines if l.upper().startswith("UA:")]
            rest = [l for l in lines if not l.upper().startswith("UA:")]
            if ua:
                cleaned = ua[0][3:].strip().strip('"«»').strip()
                if cleaned and cleaned != "-":
                    self.last_clean = cleaned
            out = " ".join(rest) if rest else ("-" if ua else out)
        out = self._clean(out)
        log(f"{who} {time.monotonic() - t0:.1f}s  {msg!r} → {out!r}"
            + (f"  [UA: {self.last_clean!r}]" if tag == "ME" and self.last_clean != text else ""))
        return out, who

    def ask_raw(self, text: str, timeout: float = 20) -> str | None:
        """Для виправлень (JSON-відповідь)."""
        e = self.engine()
        with self.lock:
            return self.claude.ask(text, timeout=timeout) if e == "claude" else self.llms[e].ask_raw(text, timeout)


# ───────────────────────── голос (edge-tts → віртуальний мікрофон) ─────────────────────────

MIX_SINK = "perekladachka_mix"
MIX_SOURCE = MIX_SINK + ".monitor"  # remap-source на PipeWire віддавав тишу — VRChat пишемо прямо з монітора


def pactl(*args: str) -> str:
    return subprocess.run(["pactl", *args], capture_output=True, text=True).stdout.strip()


class Voice:
    """Створює «Мікрофон + переклад» = справжній мікрофон + голос перекладу, і перемикає на нього VRChat."""

    def __init__(self, cfg: dict, mic: str):
        self.cfg = cfg
        self.mic = mic
        self.modules: list[str] = []
        self.q: queue.Queue = queue.Queue()
        self.enabled = False
        self.routed: set[str] = set()
        self.playing = False
        self.loopback = ""
        threading.Thread(target=self._worker, daemon=True).start()

    def enable(self) -> None:
        if self.enabled:
            return
        self._unload_stale()
        self.modules.append(pactl("load-module", "module-null-sink", f"sink_name={MIX_SINK}",
                                  "sink_properties=device.description=Perekladachka_mix"))
        self.loopback = ""
        self.set_own_voice(bool(self.cfg["own_voice"]))
        self.enabled = True
        self.route_vrchat()
        log(f"Голос увімкнено (модулі {self.modules})")

    def _mic_pairs(self) -> list[tuple[str, str]]:
        """Пари портів «мікрофон → мікс». Прямі з'єднання PipeWire, а не module-loopback: loopback — це окремий
        «програвач», і трансляція Discord (захоплення звуку програм) підхоплювала через нього твій голос удруге."""
        outs = [l.strip() for l in subprocess.run(["pw-link", "-o"], capture_output=True, text=True).stdout.splitlines()
                if l.strip().startswith(f"{self.mic}:capture_")]
        pairs = []
        for o in outs:
            ch = o.rsplit("_", 1)[-1]
            targets = ["FL", "FR"] if ch not in ("FL", "FR") else [ch]
            pairs += [(o, f"{MIX_SINK}:playback_{t}") for t in targets]
        return pairs

    def set_own_voice(self, on: bool) -> None:
        """Твій справжній голос у міксі для VRChat. Вимкнено → інші чують лише голос перекладу."""
        if on and not self.loopback:
            pairs = []
            for _ in range(20):          # порти нового пристрою з'являються не одразу
                pairs = self._mic_pairs()
                if pairs and all(subprocess.run(["pw-link", "-i"], capture_output=True, text=True).stdout.count(t) for _, t in pairs):
                    break
                time.sleep(0.1)
            for a, b in pairs:
                subprocess.run(["pw-link", a, b], capture_output=True)
            self.loopback = "links" if pairs else ""
            log(f"твій голос у VRChat: чути ({len(pairs)} з'єднань)")
        elif not on and self.loopback:
            for a, b in self._mic_pairs():
                subprocess.run(["pw-link", "-d", a, b], capture_output=True)
            self.loopback = ""
            log("твій голос у VRChat: не чути, лише переклад")

    def disable(self) -> None:
        if not self.enabled:
            return
        if self.loopback:
            self.set_own_voice(False)
        self.enabled = False
        self.route_vrchat(back=True)
        for m in reversed(self.modules):
            if m.isdigit():
                pactl("unload-module", m)
        self.modules.clear()
        log("Голос вимкнено")

    @staticmethod
    def _unload_stale() -> None:
        for line in pactl("list", "short", "modules").splitlines():
            if MIX_SINK in line:
                pactl("unload-module", line.split()[0])

    def route_vrchat(self, back: bool = False) -> None:
        """Перемикає запис VRChat на «Мікрофон + переклад» (або назад на справжній мікрофон)."""
        if not self.cfg["voice_route_vrchat"]:
            return
        target = self.mic if back else MIX_SOURCE
        # текстовий вивід pactl: JSON-вивід ламається на кириличних назвах
        out = subprocess.run(["pactl", "list", "source-outputs"], capture_output=True,
                             env={**os.environ, "LC_ALL": "C"}).stdout.decode("utf-8", "replace")
        for block in out.split("Source Output #")[1:]:
            if 'application.name = "VRChat.exe"' not in block:
                continue
            idx = block.split()[0]
            r = subprocess.run(["pactl", "move-source-output", idx, target], capture_output=True, text=True)
            if r.returncode != 0:
                log(f"не вдалося перемкнути мікрофон VRChat ({idx} → {target}): {r.stderr.strip()}")
            elif back or idx not in self.routed:
                self.routed.add(idx)
                log(f"мікрофон VRChat ({idx}) → {target}")
        if back:
            self.routed.clear()

    def say(self, text: str) -> None:
        if self.enabled and text:
            self.q.put(text)

    def _worker(self) -> None:
        import edge_tts
        while True:
            text = self.q.get()
            self.playing = True
            try:
                mp3 = io.BytesIO()

                async def synth():
                    com = edge_tts.Communicate(text, self.cfg["voice_name"], rate=self.cfg["voice_rate"])
                    async for chunk in com.stream():
                        if chunk["type"] == "audio":
                            mp3.write(chunk["data"])
                asyncio.run(synth())
                if not self.enabled:
                    continue
                dec = subprocess.run(["ffmpeg", "-loglevel", "error", "-i", "pipe:0", "-f", "s16le", "-ac", "1",
                                      "-ar", "48000", "pipe:1"], input=mp3.getvalue(), capture_output=True)
                subprocess.run(["pacat", f"--device={MIX_SINK}", "--format=s16le", "--rate=48000", "--channels=1",
                                "--client-name=Перекладачка-голос"], input=dec.stdout)
            except Exception as e:  # noqa: BLE001
                log(f"Голос збій: {e}")
            finally:
                self.playing = False

    @property
    def busy(self) -> bool:
        return self.enabled and (self.playing or not self.q.empty())


class ReadAloud:
    """Читає їй переклад слів інших (українською) у навушники — коли не встигає читати."""

    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.q: queue.Queue = queue.Queue()
        self.recent: collections.deque = collections.deque(maxlen=12)  # щоб не перекладати власне озвучення
        threading.Thread(target=self._worker, daemon=True).start()

    def say(self, text: str) -> None:
        if self.cfg["read_others_aloud"] and text:
            self.recent.append(norm(text))
            self.q.put(text)

    def is_echo(self, text: str) -> bool:
        n = norm(text)
        return bool(n) and any(n in r or r in n for r in self.recent if len(r) > 6)

    def _worker(self) -> None:
        import edge_tts
        while True:
            text = self.q.get()
            if self.q.qsize() > 2:      # відстає — старе пропускаю, читаю свіже
                continue
            try:
                mp3 = io.BytesIO()

                async def synth():
                    com = edge_tts.Communicate(text, self.cfg["read_voice"], rate=self.cfg["read_rate"])
                    async for chunk in com.stream():
                        if chunk["type"] == "audio":
                            mp3.write(chunk["data"])
                asyncio.run(synth())
                if not self.cfg["read_others_aloud"]:
                    continue
                dec = subprocess.run(["ffmpeg", "-loglevel", "error", "-i", "pipe:0", "-f", "s16le", "-ac", "1",
                                      "-ar", "48000", "pipe:1"], input=mp3.getvalue(), capture_output=True)
                subprocess.run(["pacat", "--format=s16le", "--rate=48000", "--channels=1",
                                "--client-name=Перекладачка-читає"], input=dec.stdout)
            except Exception as e:  # noqa: BLE001
                log(f"Озвучення збій: {e}")


OTHERS_SINK = "perekladachka_others"


class AppCapture:
    """Слухає лише звук вибраних програм (VRChat): їхні виходи ДОДАТКОВО з'єднуються з тихим віртуальним пристроєм,
    який і слухає перекладачка. Ти чуєш VRChat як і раніше; Discord, музика й озвучення перекладачки не потрапляють."""

    def __init__(self, cfg: dict):
        self.apps = tuple(cfg["others_apps"])
        self.module = ""
        for line in pactl("list", "short", "modules").splitlines():
            if f"sink_name={OTHERS_SINK}" in line:
                pactl("unload-module", line.split()[0])
        self.module = pactl("load-module", "module-null-sink", f"sink_name={OTHERS_SINK}", "channels=2",
                            "channel_map=front-left,front-right", "sink_properties=device.description=Perekladachka_others")
        threading.Thread(target=self._linker, daemon=True).start()

    @staticmethod
    def _ports(flag: str) -> dict[str, str]:
        out = subprocess.run(["pw-link", flag, "-I"], capture_output=True, text=True).stdout
        ports = {}
        for line in out.splitlines():
            parts = line.split(None, 1)
            if len(parts) == 2 and parts[0].isdigit():
                ports.setdefault(parts[1].strip(), parts[0])   # назва → id (перший)
        return ports

    def _linker(self) -> None:
        known: set[tuple[str, str]] = set()
        while True:
            try:
                outs = subprocess.run(["pw-link", "-o", "-I"], capture_output=True, text=True).stdout
                ins = self._ports("-i")
                sink = {ch: ins.get(f"{OTHERS_SINK}:playback_{ch}") for ch in ("FL", "FR")}
                for line in outs.splitlines():
                    parts = line.split(None, 1)
                    if len(parts) != 2 or not parts[0].isdigit():
                        continue
                    pid, name = parts[0], parts[1].strip()
                    app, _, port = name.partition(":")
                    if app not in self.apps or not port.startswith("output_"):
                        continue
                    ch = port.removeprefix("output_")
                    targets = [sink.get(ch)] if ch in sink else list(sink.values())  # моно → в обидва канали
                    for t in targets:
                        if t and (pid, t) not in known:
                            r = subprocess.run(["pw-link", pid, t], capture_output=True, text=True)
                            if r.returncode == 0 or "exists" in r.stderr.lower():
                                if (pid, t) not in known and r.returncode == 0:
                                    log(f"слухаю звук {name}")
                                known.add((pid, t))
            except Exception as e:  # noqa: BLE001
                log(f"AppCapture збій: {e}")
            time.sleep(3)

    def stop(self) -> None:
        if self.module.isdigit():
            pactl("unload-module", self.module)


# ───────────────────────── слухач (мікрофон або звук ПК) ─────────────────────────

class Listener(threading.Thread):
    def __init__(self, name: str, device: str, cfg: dict, min_rms: float, on_phrase, on_speech_start=None,
                 on_speech_end=None):
        super().__init__(daemon=True, name=name)
        self.device = device
        self.cfg = cfg
        self.min_rms = min_rms
        self.on_phrase = on_phrase
        self.on_speech_start = on_speech_start
        self.on_speech_end = on_speech_end
        self.vad = webrtcvad.Vad(int(cfg["vad_aggressiveness"]))
        self.proc: subprocess.Popen | None = None
        self.running = True

    def stop(self) -> None:
        self.running = False
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()

    def run(self) -> None:
        while self.running:
            try:
                self._capture()
            except Exception as e:  # noqa: BLE001
                log(f"{self.name}: збій запису {e}")
            if self.running:
                time.sleep(2)

    def _capture(self) -> None:
        self.proc = subprocess.Popen(
            ["parec", f"--device={self.device}", "--format=s16le", f"--rate={RATE}", "--channels=1",
             "--latency-msec=60", f"--client-name=Перекладачка ({self.name})"],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        log(f"{self.name}: слухаю {self.device}")
        pre = collections.deque(maxlen=10)        # 300 мс до початку мови
        recent = collections.deque(maxlen=8)
        phrase: list[bytes] = []
        speaking = False
        silence = 0
        end_frames = int(self.cfg["end_silence_ms"]) // FRAME_MS
        max_frames = int(self.cfg["max_phrase_s"]) * 1000 // FRAME_MS
        while self.running:
            frame = self.proc.stdout.read(FRAME_BYTES)
            if not frame or len(frame) < FRAME_BYTES:
                break
            voiced = rms(frame) >= self.min_rms and self.vad.is_speech(frame, RATE)
            if not speaking:
                pre.append(frame)
                recent.append(voiced)
                if sum(recent) >= 5:
                    speaking = True
                    phrase = list(pre)
                    silence = 0
                    if self.on_speech_start:
                        self.on_speech_start()
            else:
                phrase.append(frame)
                silence = 0 if voiced else silence + 1
                if silence >= end_frames or len(phrase) >= max_frames:
                    speech_frames = len(phrase) - silence
                    if speech_frames * FRAME_MS >= 400:
                        self.on_phrase(b"".join(phrase))
                    if self.on_speech_end:
                        self.on_speech_end()
                    speaking = False
                    recent.clear()
                    pre.clear()
                    phrase = []
        if self.proc.poll() is None:
            self.proc.terminate()


# ───────────────────────── головна частина ─────────────────────────

class App:
    def __init__(self):
        save_default_config()
        self.cfg = load_config()
        if not self.cfg["groq_api_key"]:
            notify("Перекладачка: нема ключа Groq", f"Встав ключ у {CONFIG_PATH}")
            sys.exit(1)
        self.mic = self.cfg["mic_source"] or pactl("get-default-source")
        if self.mic in (MIX_SOURCE, "") or self.mic.endswith(".monitor"):
            log(f"дивний мікрофон за замовчуванням: {self.mic!r}")
        self.chat = Chatbox(self.cfg)
        self.stt = STT(self.cfg)
        self.tr = Translator(self.cfg)
        self.voice = Voice(self.cfg, self.mic)
        self.reader = ReadAloud(self.cfg)
        self.work: queue.Queue = queue.Queue()
        self.window_handle = ""
        self.app_capture: AppCapture | None = None
        # VRChat шле MuteSelf лише при зміні — пам'ятаю останній стан між перезапусками
        try:
            self.muted = bool(json.loads((RUN_DIR / "state.json").read_text()).get("muted", False))
        except (OSError, ValueError):
            self.muted = False
        self.last_me: dict | None = None
        self.last_chat: dict | None = None
        self.draft: dict | None = None
        self.draft_lock = threading.Lock()
        self.me_speaking = False
        self.me_pending = 0
        self.phrase_t0 = time.monotonic()
        self.wait_cmd: str | None = None
        self.last_them: dict | None = None
        self.correcting: dict | None = None
        self.my_prompt = collections.deque(maxlen=4)
        self.cfg_mtime = CONFIG_PATH.stat().st_mtime if CONFIG_PATH.exists() else 0
        self.listeners = [Listener("я", self.mic, self.cfg, self.cfg["min_rms_me"],
                                   self.queue_my_phrase, self.on_my_speech_start,
                                   self.on_my_speech_end)]
        if self.cfg["translate_others"]:
            src = self.cfg["others_source"]
            if src == "apps":
                self.app_capture = AppCapture(self.cfg)
                src = f"{OTHERS_SINK}.monitor"
            self.listeners.append(Listener("інші", src, self.cfg, self.cfg["min_rms_others"],
                                           lambda pcm: self.work.put(("THEM", pcm))))

    def deliver_me(self, text: str, out: str | None, said_at: float | None = None) -> None:
        self.my_prompt.append(text)
        if not out:
            self.chat.typing(False)
            return
        self.send_to_chat(text, out, said_at)
        self.voice.say(out)
        history(f"Я: {text}  →  {out}")
        self.last_me = {"orig": text, "tr": out}
        live("me", out, text)
        if self.cfg["notify"]:
            toast(out, text)

    def send_to_chat(self, text: str, out: str, said_at: float | None = None) -> None:
        """Продовження фрази (за append_window_s) дописую до попереднього повідомлення; якщо не влазить —
        даю людям дочитати попереднє і показую нове окремо."""
        prev = self.last_chat
        now = time.monotonic()
        show_orig = self.cfg["chatbox_show_original"]
        # рахую від того, коли вона ПОЧАЛА цю фразу (чернетка ще кілька секунд чекає перед надсиланням)
        if prev and (said_at or now) - prev["t"] < float(self.cfg["append_window_s"]):
            en2, uk2 = f"{prev['en']} {out}", f"{prev['uk']} {text}"
            both = f"{en2}\n{uk2}"
            if show_orig and len(both) <= Chatbox.LIMIT:
                self.chat.send(both, split=False)
                self.last_chat = {"en": en2, "uk": uk2, "t": now, "shown": now}
                return
            if len(en2) <= Chatbox.LIMIT:
                self.chat.send(en2, split=False)
                self.last_chat = {"en": en2, "uk": uk2, "t": now, "shown": now}
                return
        if prev and not self.wait_for_reading(prev, text, out):
            return  # скасувала
        if show_orig:
            self.chat.send_pair(out, text)
        else:
            self.chat.send(out)
        self.last_chat = {"en": out, "uk": text, "t": time.monotonic(), "shown": time.monotonic()}

    def wait_for_reading(self, prev: dict, text: str, out: str) -> bool:
        """Коротке попереднє — надсилаю одразу. Довге — чекаю, поки дочитають (і договорить голос перекладу),
        але не довше max_read_wait_s. У вікні видно «чекаю» з кнопками «Надіслати зараз» / «Скасувати»."""
        read_s = min(float(self.cfg["max_read_wait_s"]), max(0.0, len(prev["en"]) / 14 - 1.0))
        until = prev["shown"] + read_s
        hard_stop = time.monotonic() + float(self.cfg["max_read_wait_s"])
        self.wait_cmd = None
        shown = False
        while time.monotonic() < hard_stop:
            if self.wait_cmd == "send":
                break
            if self.wait_cmd == "cancel":
                live_state(draft=None)
                log(f"скасовано: {text!r}")
                return False
            left = until - time.monotonic()
            if left <= 0 and not self.voice.busy:
                break
            live_state(draft={"uk": text, "en": out, "paused": False, "waiting": True,
                              "send_in": round(max(left, 0.5), 1), "manual": False})
            shown = True
            time.sleep(0.25)
        if shown:
            live_state(draft=None)
        return True

    # ── чернетка: видно, що почула; надсилає через draft_delay_s або кнопкою ──
    def add_to_draft(self, text: str) -> None:
        delay = float(self.cfg["draft_delay_s"])
        with self.draft_lock:
            d = self.draft
            uk = f"{d['uk']} {text}" if d else text
        out, _ = self.tr.translate("ME", uk)
        clean = self.tr.last_clean or uk
        if not out:
            with self.draft_lock:
                if self.draft:
                    self.draft["paused"] = False
                    self.draft["send_at"] = time.monotonic() + max(delay, 0)
            self.publish_draft()
            if not self.draft:
                self.chat.typing(False)
            return
        if delay == 0:
            with self.draft_lock:
                self.draft = None
            self.publish_draft()
            self.deliver_me(clean, out)
            return
        with self.draft_lock:
            t0 = self.draft["t0"] if self.draft else self.phrase_t0
            self.draft = {"uk": uk, "clean": clean, "en": out, "paused": False, "send_at": time.monotonic() + delay, "t0": t0}
        self.publish_draft()

    def publish_draft(self) -> None:
        d = self.draft
        live_state(draft=None if not d else {"uk": d.get("clean") or d["uk"], "en": d["en"], "paused": d["paused"],
                                              "send_in": round(d["send_at"] - time.monotonic(), 1),
                                              "manual": float(self.cfg["draft_delay_s"]) < 0})

    def send_draft(self) -> None:
        with self.draft_lock:
            d, self.draft = self.draft, None
        self.publish_draft()
        if d:
            self.deliver_me(d.get("clean") or d["uk"], d["en"], d.get("t0"))

    def draft_ticker(self) -> None:
        last_pub = 0.0
        while True:
            time.sleep(0.2)
            if DRAFT_CMD.exists():
                try:
                    cmd = DRAFT_CMD.read_text().strip()
                except OSError:
                    cmd = ""
                DRAFT_CMD.unlink(missing_ok=True)
                if cmd in ("send", "cancel") and not self.draft:
                    self.wait_cmd = cmd     # керує очікуванням «поки дочитають»
                    continue
                if cmd == "send":
                    self.send_draft()
                elif cmd == "cancel":
                    with self.draft_lock:
                        self.draft = None
                    self.publish_draft()
                    self.chat.typing(False)
                    log("чернетку скасовано")
                continue
            d = self.draft
            if not d:
                continue
            manual = float(self.cfg["draft_delay_s"]) < 0
            idle = not self.me_speaking and self.me_pending == 0
            if idle and d["paused"]:
                d["paused"] = False
                d["send_at"] = max(d["send_at"], time.monotonic() + 1.5)
            if idle and not manual and time.monotonic() >= d["send_at"]:
                self.send_draft()
            elif time.monotonic() - last_pub > 0.5:
                last_pub = time.monotonic()
                self.publish_draft()

    def handle_typed(self, text: str) -> None:
        """Написане у вікні: або точне виправлення (після «Мене не так»), або звичайне повідомлення без розпізнавання."""
        text = text.strip()
        if not text:
            return
        if self.correcting and not self.correcting.get("taken"):
            self.correcting["taken"] = True
            self.finish_correction(None, typed=text)
            return
        log(f"написано: {text!r}")
        self.chat.typing(True)
        out, _ = self.tr.translate("ME", text)
        self.deliver_me(self.tr.last_clean or text, out)

    def queue_my_phrase(self, pcm: bytes) -> None:
        # приблизний час кінця фрази мінус її довжина = коли почала говорити
        self.phrase_t0 = time.monotonic() - len(pcm) / (RATE * 2)
        with self.draft_lock:
            self.me_pending += 1      # чернетку не надсилаю, поки ця фраза не дописана
        self.work.put(("ME", pcm))

    def on_my_speech_end(self) -> None:
        self.me_speaking = False

    def on_my_speech_start(self) -> None:
        """«…друкує» над головою — лише коли фразу справді буде перекладено (не в м'юті з «НЕ перекладати»)."""
        if self.muted and not self.cfg["translate_when_muted"]:
            return
        self.me_speaking = True
        self.me_speaking = True
        with self.draft_lock:
            if self.draft:
                self.draft["paused"] = True   # говорить далі — чекаю, щоб дописати
        self.chat.typing(True)

    def handle(self, who: str, pcm: bytes) -> None:
        try:
            if who == "ME":
                text, _ = self.stt.transcribe("ME", pcm, self.cfg["my_language_code"],
                                              whisper_prompt(" ".join(self.my_prompt)))
            else:
                text, lang = self.stt.transcribe("THEM", pcm, None, whisper_prompt_others(), strict=True)
                if text and self.reader.is_echo(text):
                    return   # це перекладачка сама читала вголос
                if text and lang.lower() in ("ukrainian", "uk", "ukr"):
                    log(f"інші (українська, без перекладу): {text}")
                    return
        except Exception as e:  # noqa: BLE001
            log(f"Whisper збій: {e}")
            if who == "ME":
                self.chat.typing(False)
            return
        if who == "ME" and self.correcting and not self.correcting.get("taken"):
            self.correcting["taken"] = True
            self.chat.typing(False)
            self.finish_correction(text)
            return
        if who == "THEM" and text and len(text.split()) <= 1:
            log(f"інші (одне слово, без перекладу): {text}")
            return
        if who == "ME" and text and is_filler(text):
            log(f"лише звук, не надсилаю: {text}")
            with self.draft_lock:
                if self.draft:
                    self.draft["paused"] = False
            if not self.draft:
                self.chat.typing(False)
            return
        if who == "ME" and self.muted and not self.cfg["translate_when_muted"]:
            log(f"ти в м'юті — не перекладаю: {text}")
            self.chat.typing(False)
            return
        if not text:
            if who == "ME":
                with self.draft_lock:
                    if self.draft:
                        self.draft["paused"] = False
                        self.draft["send_at"] = time.monotonic() + max(float(self.cfg["draft_delay_s"]), 1)
                if not self.draft:
                    self.chat.typing(False)
            return
        if who == "ME":
            self.add_to_draft(text)
            return
        out, engine = self.tr.translate(who, text)
        if not out:
            return
        history(f"Інші: {text}  →  {out}")
        live("them", out, text)
        self.reader.say(out)
        self.last_them = {"orig": text, "tr": out, "pcm": pcm, "lang": lang}
        if self.cfg["notify"]:
            toast(out, text)

    # ── «Неправильно»: виправлення й навчання ──
    def watch_wrong(self) -> None:
        while True:
            time.sleep(0.4)
            if WRONG_FLAG.exists():
                WRONG_FLAG.unlink(missing_ok=True)
                self.start_correction()
            if TYPED_PATH.exists():
                try:
                    typed = TYPED_PATH.read_text(encoding="utf-8")
                except OSError:
                    typed = ""
                TYPED_PATH.unlink(missing_ok=True)
                self.work.put(("TYPED", typed))
            if NOT_SAID_FLAG.exists():
                NOT_SAID_FLAG.unlink(missing_ok=True)
                self.not_said()
            if PIN_PATH.exists():
                try:
                    pin_text = PIN_PATH.read_text(encoding="utf-8").strip()
                except OSError:
                    pin_text = ""
                PIN_PATH.unlink(missing_ok=True)
                self.work.put(("PIN", pin_text))
            if CLEAR_FLAG.exists():
                CLEAR_FLAG.unlink(missing_ok=True)
                self.chat.clear()
                live_state(pinned=None)
                log("чат стерто")
            if WRONG_THEM_FLAG.exists():
                WRONG_THEM_FLAG.unlink(missing_ok=True)
                if self.last_them:
                    toast("✏ Слухаю їх уважніше…", self.last_them["orig"])
                    self.work.put(("FIX_THEM", None))
                else:
                    toast("Нема що виправляти", "Інші ще нічого не сказали")
            c = self.correcting
            if c and time.monotonic() > c["deadline"] and not c.get("taken"):
                c["taken"] = True
                self.work.put(("FIX", None))  # не пояснила — Claude пробує сам

    def start_correction(self) -> None:
        if not self.last_me:
            toast("Нема що виправляти", "Спочатку скажи щось")
            return
        self.correcting = {**self.last_me, "deadline": time.monotonic() + 30}  # 30 с — встигнути написати
        live_state(correcting=True)
        toast("✏ Скажи або НАПИШИ у вікні, що ти мала на увазі", "Або зачекай — я спробую виправити сама")
        log(f"неправильно: {self.last_me}")

    def finish_correction(self, explanation: str | None, typed: str | None = None) -> None:
        c, self.correcting = self.correcting, None
        live_state(correcting=False)
        if not c:
            return
        ask = (f"FIX — the user pressed «wrong translation».\nRecognized speech: «{c['orig']}»\n"
               f"Your translation: «{c['tr']}»\n"
               + (f"The user TYPED the exact words they really said (exact text, NOT speech recognition): «{typed}»\n" if typed else
                  f"The user now explains what they meant (also speech-recognized): «{explanation}»\n" if explanation else
                  "The user did not explain — think again what they most likely meant (recognition errors, slang, context).\n")
               + 'Reply with ONLY one line of JSON: {"meant": "<what the user really said, cleanly written>", '
                 '"en": "<correct English translation>", "note": "<short lesson for the future, in English>", '
                 '"words": ["<Ukrainian words/names that speech recognition got wrong, in correct spelling>"]}')
        raw = self.tr.ask_raw(ask, timeout=20) or ""
        m = re.search(r"\{.*\}", raw, re.S)
        try:
            fix = json.loads(m.group(0)) if m else {}
        except ValueError:
            fix = {}
        if not fix.get("en"):
            log(f"виправлення не вдалось: {raw[:200]!r}")
            toast("Не вийшло виправити", "Спробуй сказати ще раз інакше")
            return
        meant, en = typed or fix.get("meant") or c["orig"], fix["en"]
        if typed or explanation:   # урок — лише з її пояснення; власні здогадки Claude не запам'ятовую (псували уроки)
            save_lesson({"time": time.strftime("%Y-%m-%d %H:%M"), "heard": c["orig"], "wrong": c["tr"],
                     "explained": explanation or typed or "", "typed": bool(typed), "meant": meant, "en": en, "note": fix.get("note", ""),
                     "words": [w for w in (fix.get("words") or []) if isinstance(w, str) and w.strip()][:8]})
        self.my_prompt.append(meant)
        self.last_me = {"orig": meant, "tr": en}
        log(f"виправлено: {c['orig']!r} → {meant!r} → {en!r} ({fix.get('note', '')})")
        history(f"ВИПРАВЛЕНО: {c['orig']} → {meant}  →  {en}")
        if self.cfg["chatbox_show_original"]:
            self.chat.send_pair("* " + en, meant)
        else:
            self.chat.send("* " + en)
        self.voice.say(en)
        live("me", "✏ " + en, meant)
        toast("✏ " + en, f"Запам'ятала: {meant}")

    def pin(self, text: str) -> None:
        """📌 Закріпити повідомлення над головою (напр. «АФК») — тримається, доки не відкріпиш або не зітреш."""
        if not text and self.chat.pinned:
            self.chat.unpin()
            live_state(pinned=None)
            toast("📌 Відкріплено", "")
            log("відкріплено")
            return
        if text:
            out, _ = self.tr.translate("ME", text)
            text = self.tr.last_clean or text
            if not out:
                toast("Не вийшло закріпити", "Claude не відповів")
                return
            msg = Chatbox.pair(out, text) if self.cfg["chatbox_show_original"] else out
            live("me", "📌 " + out, text)
        elif self.last_me:
            out, orig = self.last_me["tr"], self.last_me["orig"]
            msg = Chatbox.pair(out, orig) if self.cfg["chatbox_show_original"] else out
        else:
            toast("Нема що закріпити", "Напиши текст у вікні або скажи щось")
            return
        self.chat.pin(msg)
        live_state(pinned=msg)
        toast("📌 Закріплено над головою", msg)
        log(f"закріплено: {msg!r}")

    def not_said(self) -> None:
        """«Вони нічого не казали»: остання чужа фраза — музика/шум. Прибрати й запам'ятати."""
        c = self.last_them
        if not c:
            toast("Нема що прибирати", "")
            return
        self.last_them = None
        add_noise(c["orig"])
        save_lesson({"time": time.strftime("%Y-%m-%d %H:%M"), "kind": "noise", "heard": c["orig"]})
        live("retract", "", c["orig"])
        log(f"не казали (музика/шум): {c['orig']!r}")
        history(f"ШУМ, не мова: {c['orig']}")
        toast("🔇 Прибрала", f"Запам'ятала, що це не мова: {c['orig'][:80]}")

    def fix_them(self) -> None:
        """«Не так почула їх»: переслухати останню чужу фразу кращою моделлю, Claude перекладає заново, урок."""
        c = self.last_them
        if not c:
            return
        live_state(correcting_them=True)
        try:
            again, lang = self.stt.transcribe("THEM", c["pcm"], None, whisper_prompt_others(), best=True)
        except Exception as e:  # noqa: BLE001
            log(f"переслухати не вдалось: {e}")
            again, lang = "", c.get("lang", "")
        ask = (f"FIX — the user pressed «misheard the OTHER player».\nFirst recognition: «{c['orig']}»\n"
               f"Second recognition with a better model: «{again or '(nothing)'}» (language: {lang or c.get('lang')})\n"
               f"Your Ukrainian translation was: «{c['tr']}»\n"
               "Using both recognitions and the conversation, work out what they most likely really said.\n"
               'Reply with ONLY one line of JSON: {"said": "<what they really said, original language>", '
               '"uk": "<natural Ukrainian translation>", "note": "<short lesson for the future, in English>", '
               '"words": ["<words/names that recognition got wrong, correct spelling>"]}')
        raw = self.tr.ask_raw(ask, timeout=20) or ""
        live_state(correcting_them=False)
        m = re.search(r"\{.*\}", raw, re.S)
        try:
            fix = json.loads(m.group(0)) if m else {}
        except ValueError:
            fix = {}
        if not fix.get("uk"):
            log(f"виправлення (інші) не вдалось: {raw[:200]!r}")
            toast("Не вийшло виправити", "Попроси людину повторити")
            return
        said, uk = fix.get("said") or again or c["orig"], fix["uk"]
        save_lesson({"time": time.strftime("%Y-%m-%d %H:%M"), "kind": "them", "heard": c["orig"], "wrong": c["tr"],
                     "meant": said, "uk": uk, "note": fix.get("note", ""),
                     "words": [w for w in (fix.get("words") or []) if isinstance(w, str) and w.strip()][:8]})
        self.last_them = {**c, "orig": said, "tr": uk}
        log(f"виправлено (інші): {c['orig']!r} → {said!r} → {uk!r}")
        history(f"ВИПРАВЛЕНО (інші): {c['orig']} → {said}  →  {uk}")
        live("them", "✏ " + uk, said)
        toast("✏ " + uk, said)

    def worker(self) -> None:
        while True:
            who, pcm = self.work.get()
            if who == "FIX":
                self.finish_correction(None)
                continue
            if who == "PIN":
                self.pin(pcm)
                continue
            if who == "TYPED":
                self.handle_typed(pcm)
                continue
            if who == "FIX_THEM":
                self.fix_them()
                continue
            try:
                self.handle(who, pcm)
            finally:
                if who == "ME":
                    with self.draft_lock:
                        self.me_pending = max(0, self.me_pending - 1)

    def watch_config(self) -> None:
        """Кнопка «Голос» на годиннику міняє config.json — підхоплюю без перезапуску."""
        while True:
            time.sleep(1)
            try:
                m = CONFIG_PATH.stat().st_mtime
            except OSError:
                continue
            if m == self.cfg_mtime:
                continue
            self.cfg_mtime = m
            new = load_config()
            for k in ("chatbox_show_original", "chatbox_sound", "notify", "voice_name", "voice_rate",
                      "translate_when_muted", "own_voice", "chatbox_hold_s", "draft_delay_s", "append_window_s",
                      "max_read_wait_s", "read_others_aloud", "read_voice", "read_rate", "stt_me", "stt_others", "translator", "claude_model",
                      "elevenlabs_api_key", "openai_api_key", "gemini_api_key", "elevenlabs_model", "openai_model",
                      "gemini_model", "openai_stt_model"):
                self.cfg[k] = new[k]
            self.chat.hold_s = float(new["chatbox_hold_s"])
            live_state(engines={"stt_me": STT.NAMES.get(self.cfg["stt_me"]), "translator": self.tr.label()})
            if self.voice.enabled:
                self.voice.set_own_voice(bool(new["own_voice"]))
            self.chat.sound = bool(new["chatbox_sound"])
            if new["voice"] and not self.voice.enabled:
                self.voice.enable()
                notify("🔊 Голос перекладу увімкнено", "Інші чують переклад англійською")
            elif not new["voice"] and self.voice.enabled:
                self.voice.disable()
                notify("🔇 Голос перекладу вимкнено")

    def listen_vrchat_osc(self) -> None:
        """VRChat шле параметри аватара на 9001; MuteSelf = ти в м'юті."""
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.bind(("127.0.0.1", int(self.cfg["osc_listen_port"])))
        except OSError as e:
            log(f"порт {self.cfg['osc_listen_port']} зайнятий — не бачу м'ют VRChat: {e}")
            return
        while True:
            data, _ = sock.recvfrom(65535)
            if not data.startswith(b"/avatar/parameters/MuteSelf\0"):
                continue
            i = data.find(b",")
            muted = data[i + 1:i + 2] == b"T" if i >= 0 else False
            if muted != self.muted:
                self.muted = muted
                log(f"м'ют VRChat: {'так' if muted else 'ні'}")
                live_state(muted=muted)

    def keep_vrchat_routed(self) -> None:
        """VRChat перевідкриває мікрофон після зміни світу — повертаю його на «Мікрофон + переклад»."""
        while True:
            time.sleep(5)
            if self.voice.enabled:
                self.voice.route_vrchat()

    def open_window(self) -> None:
        """Вікно «Розмова» всередині WayVR — видно в шоломі, можна взяти й поставити де зручно."""
        if not self.cfg["window"] or not shutil.which("wayvrctl"):
            return
        here = Path(__file__).resolve().parent
        try:
            r = subprocess.run(["wayvrctl", "process-launch", "-n", "Переклад", sys.executable, "1180x1060",
                                "floating", str(here / "watch/perekladachka.svg"), str(here / "perekladachka-vikno.py")],
                               capture_output=True, text=True, timeout=10)
            handle = r.stdout.strip().splitlines()[-1] if r.stdout.strip() else ""
            if r.returncode == 0 and handle.startswith("{"):
                self.window_handle = handle
                log(f"вікно «Розмова» відкрито {handle}")
            else:
                log(f"вікно не відкрилось (WayVR не запущено?): {r.stderr.strip()[-200:]}")
        except (OSError, subprocess.TimeoutExpired) as e:
            log(f"вікно не відкрилось: {e}")

    def watch_vr_exit(self) -> None:
        """Вийшла з VR (кнопка «Вийти» / WayVR закрився) — перекладачка теж вимикається."""
        gone = 0
        while True:
            time.sleep(5)
            if not self.window_handle:
                continue
            try:
                ok = subprocess.run(["wayvrctl", "window-list"], capture_output=True, timeout=5).returncode == 0
            except (OSError, subprocess.TimeoutExpired):
                ok = False
            gone = 0 if ok else gone + 5
            if gone >= 20:
                log("WayVR закрився (вихід з VR) — вимикаюсь")
                self.window_handle = ""
                os.kill(os.getpid(), signal.SIGTERM)
                return

    def close_window(self) -> None:
        if self.window_handle:
            subprocess.run(["wayvrctl", "process-terminate", self.window_handle], capture_output=True, timeout=5)
            self.window_handle = ""

    def shutdown(self, *_):
        log("вимикаюсь")
        try:
            self.close_window()
        except Exception:  # noqa: BLE001
            pass
        for l in self.listeners:
            l.stop()
        self.voice.disable()
        if self.app_capture:
            self.app_capture.stop()
        self.tr.claude.stop()
        self.chat.clear()  # вимкнула — текст над головою теж прибрати
        READY_FLAG.unlink(missing_ok=True)
        os._exit(0)

    def run(self) -> None:
        signal.signal(signal.SIGTERM, self.shutdown)
        signal.signal(signal.SIGINT, self.shutdown)
        RUN_DIR.mkdir(parents=True, exist_ok=True)
        log(f"старт: мікрофон {self.mic}, Claude {self.cfg['claude_model']}, OSC {self.cfg['osc_port']}")
        if self.cfg["voice"]:
            self.voice.enable()
        # прогріваю Claude, щоб перша фраза не чекала запуску
        warm, _ = self.tr.translate("ME", "привіт")
        engine = (f"чує {STT.NAMES.get(self.cfg['stt_me'], 'Whisper')}, перекладає {self.tr.label()}"
                  + ("" if self.tr.engine() != "claude" or self.tr.claude.proc else " (Claude недоступний!)"))
        for t in (self.worker, self.watch_config, self.keep_vrchat_routed, self.listen_vrchat_osc, self.watch_wrong,
                  self.draft_ticker, self.watch_vr_exit):
            threading.Thread(target=t, daemon=True).start()
        for l in self.listeners:
            l.start()
        live_state(pinned=None, correcting=False, correcting_them=False, draft=None)
        READY_FLAG.write_text(str(os.getpid()))
        self.open_window()
        notify("🌐 Перекладачка працює — говори!", engine)
        while True:
            time.sleep(3600)


if __name__ == "__main__":
    App().run()
