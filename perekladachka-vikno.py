#!/usr/bin/env python3
"""Вікно «Розмова» Перекладачки: останні фрази великим шрифтом, не зникає.

Читає $XDG_RUNTIME_DIR/perekladachka/live.jsonl, який пише perekladachka.py.
Запускається всередині WayVR (wayvrctl process-launch), тож видно прямо в шоломі.
Код написано з допомогою Claude (AI).
"""
import html
import json
import os
import sys
from pathlib import Path

from PySide6.QtCore import QTimer, Qt
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (QApplication, QFrame, QHBoxLayout, QLabel, QLineEdit, QPushButton, QScrollArea,
                               QVBoxLayout, QWidget)

RUN = Path(os.environ.get("XDG_RUNTIME_DIR", "/tmp")) / "perekladachka"
LIVE = RUN / "live.jsonl"
STATE = RUN / "state.json"
CONFIG = Path.home() / ".config/perekladachka/config.json"
KEEP = 8
# вибір ШІ: (значення, підпис, потрібний ключ)
STT_OPTIONS = [("groq", "Whisper", "groq_api_key"), ("elevenlabs", "ElevenLabs Scribe", "elevenlabs_api_key"),
               ("openai", "OpenAI", "openai_api_key")]
TR_OPTIONS = [(("claude", "sonnet"), "Claude Sonnet", None), (("claude", "opus"), "Claude Opus", None),
              (("claude", "haiku"), "Claude Haiku", None), (("groq", None), "Groq gpt-oss", "groq_api_key"),
              (("openai", None), "OpenAI", "openai_api_key"), (("gemini", None), "Gemini", "gemini_api_key")]
KEY_FIELDS = [  # (ключ у config, назва, де взяти)
    ("elevenlabs_api_key", "ElevenLabs (Scribe — розпізнавання)", "elevenlabs.io → Developers → API Keys"),
    ("openai_api_key", "OpenAI (розпізнавання й переклад)", "platform.openai.com → API keys"),
    ("gemini_api_key", "Gemini (переклад)", "aistudio.google.com/apikey"),
    ("groq_api_key", "Groq (Whisper — розпізнавання)", "console.groq.com/keys"),
]

# налаштування часу: (ключ у config.json, підпис, мін, макс, за замовчуванням)
TIMINGS = [
    ("chatbox_hold_s", "Текст висить над головою", 3, 60, 10),
    ("draft_delay_s", "Затримка перед надсиланням", 0, 15, 0),
    ("max_read_wait_s", "Чекати, поки дочитають довге", 0, 20, 10),
]

ME_COLOR = "#d7b8ff"      # її фрази — бузкові
THEM_COLOR = "#8ff0d8"    # інші — бірюзові
ORIG_COLOR = "#9a9aa8"


class Window(QWidget):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("Перекладачка — розмова")
        self.setStyleSheet("background:#111018;")
        self.pos = 0
        self.items: list[dict] = []

        self.text = QLabel()
        self.text.setWordWrap(True)
        self.text.setTextFormat(Qt.RichText)
        self.text.setAlignment(Qt.AlignLeft | Qt.AlignBottom)
        self.text.setFont(QFont("Noto Sans", 26))
        self.text.setStyleSheet("padding:18px; color:white;")

        self.scroll = QScrollArea()
        self.scroll.setWidget(self.text)
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QScrollArea.NoFrame)
        self.scroll.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)

        # кнопки зверху — великі, щоб влучати променем контролера
        self.btn_mute = QPushButton()
        self.btn_voice = QPushButton()
        self.btn_mute.clicked.connect(lambda: self.toggle("translate_when_muted"))
        self.btn_voice.clicked.connect(lambda: self.toggle("own_voice"))
        self.btn_wrong = QPushButton("❌ Мене не так почула")
        self.btn_wrong.clicked.connect(lambda: (RUN / "wrong").touch())
        self.btn_wrong_them = QPushButton("❌ Їх не так почула")
        self.btn_wrong_them.clicked.connect(lambda: (RUN / "wrong_them").touch())
        self.btn_not_said = QPushButton("🔇 Не казали")
        self.btn_not_said.clicked.connect(lambda: (RUN / "not_said").touch())
        self.btn_clear = QPushButton("🗑 Стерти")
        # рядок налаштувань: підпис зверху, під ним [−] N с [+]
        bar_t = QHBoxLayout()
        bar_t.setContentsMargins(14, 8, 14, 0)
        bar_t.setSpacing(14)
        self.timing_labels = {}
        for key, title, lo, hi, default in TIMINGS:
            col = QVBoxLayout()
            col.setSpacing(4)
            cap = QLabel(title)
            cap.setFont(QFont("Noto Sans", 14))
            cap.setStyleSheet("color:#b9b9c8;")
            cap.setAlignment(Qt.AlignCenter)
            val = QLabel()
            val.setFont(QFont("Noto Sans", 18, QFont.Bold))
            val.setStyleSheet("color:white;")
            val.setMinimumWidth(100)
            val.setAlignment(Qt.AlignCenter)
            self.timing_labels[key] = val
            row = QHBoxLayout()
            row.setSpacing(6)
            for sign in (-1, +1):
                b = QPushButton("−" if sign < 0 else "+")
                b.setFont(QFont("Noto Sans", 22, QFont.Bold))
                b.setFixedSize(60, 52)
                b.setCursor(Qt.PointingHandCursor)
                b.setStyleSheet("QPushButton{background:#2d3a5a;color:white;border-radius:12px;}"
                                "QPushButton:hover{background:#3a4a72;}")
                b.clicked.connect(lambda _=False, k=key, d=sign, lo=lo, hi=hi, df=default: self.change_timing(k, d, lo, hi, df))
                row.addWidget(b)
                if sign < 0:
                    row.addWidget(val)
            col.addWidget(cap)
            col.addLayout(row)
            frame = QFrame()
            frame.setStyleSheet("QFrame{background:#191826;border-radius:14px;} QLabel{background:transparent;}")
            frame.setLayout(col)
            col.setContentsMargins(10, 8, 10, 8)
            bar_t.addWidget(frame, 1)

        # хто чує / хто перекладає (натискай — перемикає; без ключа варіант пропускається)
        self.btn_stt_me = QPushButton()
        self.btn_stt_them = QPushButton()
        self.btn_tr = QPushButton()
        self.btn_stt_me.clicked.connect(lambda: self.toggle_menu("stt_me"))
        self.btn_stt_them.clicked.connect(lambda: self.toggle_menu("stt_others"))
        self.btn_tr.clicked.connect(lambda: self.toggle_menu("translator"))
        # меню, що розгортається під кнопками (всередині вікна — у VR окремі спливні вікна ненадійні)
        self.menu_box = QFrame()
        self.menu_box.setStyleSheet("QFrame{background:#1b2236;border:2px solid #3a4a72;border-radius:14px;}")
        self.menu_lay = QHBoxLayout(self.menu_box)
        self.menu_lay.setContentsMargins(10, 10, 10, 10)
        self.menu_lay.setSpacing(10)
        self.menu_box.setVisible(False)
        self.menu_kind = None
        bar_e = QHBoxLayout()
        bar_e.setContentsMargins(14, 8, 14, 0)
        bar_e.setSpacing(12)
        for b in (self.btn_stt_me, self.btn_stt_them, self.btn_tr):
            b.setFont(QFont("Noto Sans", 15))
            b.setMinimumHeight(54)
            b.setCursor(Qt.PointingHandCursor)
            bar_e.addWidget(b, 1)
        self.btn_clear.clicked.connect(lambda: (RUN / "clear").touch())
        self.btn_read = QPushButton()
        self.btn_read.clicked.connect(lambda: self.toggle("read_others_aloud", default=False))
        self.btn_settings = QPushButton("⚙")
        self.btn_settings.setToolTip("Налаштування: звук, час, які ШІ")
        self.btn_settings.clicked.connect(self.toggle_settings)
        self.mute_label = QLabel()
        self.mute_label.setFont(QFont("Noto Sans", 18, QFont.Bold))

        # ── верхній ряд: те, що треба під час розмови ──
        bar = QHBoxLayout()
        bar.setContentsMargins(14, 12, 14, 0)
        bar.setSpacing(10)
        for b in (self.btn_wrong, self.btn_wrong_them, self.btn_not_said, self.btn_clear):
            b.setFont(QFont("Noto Sans", 15))
            b.setMinimumHeight(58)
            b.setCursor(Qt.PointingHandCursor)
            bar.addWidget(b, 1)
        self.btn_settings.setFont(QFont("Noto Sans", 24))
        self.btn_settings.setFixedSize(70, 58)
        self.btn_settings.setCursor(Qt.PointingHandCursor)
        bar.addWidget(self.mute_label)
        bar.addWidget(self.btn_settings)

        # ── ⚙ налаштування (сховані, поки не натиснеш ⚙) ──
        self.settings = QFrame()
        self.settings.setStyleSheet("QFrame#settings{background:#16151f;border:2px solid #2d3a5a;border-radius:16px;}")
        self.settings.setObjectName("settings")
        sl = QVBoxLayout(self.settings)
        sl.setContentsMargins(12, 10, 12, 12)
        sl.setSpacing(6)

        def section(title: str):
            t = QLabel(title)
            t.setFont(QFont("Noto Sans", 13, QFont.Bold))
            t.setStyleSheet("color:#8d8aa8; background:transparent; border:none;")
            sl.addWidget(t)

        section("ЗВУК")
        bar_s = QHBoxLayout()
        bar_s.setSpacing(10)
        for b in (self.btn_mute, self.btn_voice, self.btn_read):
            b.setFont(QFont("Noto Sans", 15))
            b.setMinimumHeight(56)
            b.setCursor(Qt.PointingHandCursor)
            bar_s.addWidget(b, 1)
        sl.addLayout(bar_s)
        section("ЧАС")
        bar_t.setContentsMargins(0, 0, 0, 0)
        sl.addLayout(bar_t)
        section("ХТО ЧУЄ Й ПЕРЕКЛАДАЄ")
        bar_e.setContentsMargins(0, 0, 0, 0)
        sl.addLayout(bar_e)
        sl.addWidget(self.menu_box)
        self.settings.setVisible(False)
        swrap = QHBoxLayout()
        swrap.setContentsMargins(14, 8, 14, 0)
        swrap.addWidget(self.settings)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        # поле для письма: точний текст без розпізнавання голосу
        self.input = QLineEdit()
        self.input.setFont(QFont("Noto Sans", 20))
        self.input.setMinimumHeight(64)
        self.input.setStyleSheet("QLineEdit{background:#1d1b28;color:white;border:2px solid #4b3f73;"
                                 "border-radius:14px;padding:4px 14px;} QLineEdit:focus{border-color:#a98bff;}")
        self.input.returnPressed.connect(self.send_typed)
        self.btn_send = QPushButton("➤")
        self.btn_send.setFont(QFont("Noto Sans", 22))
        self.btn_send.setFixedSize(84, 64)
        self.btn_send.setCursor(Qt.PointingHandCursor)
        self.btn_send.setStyleSheet("QPushButton{background:#5b3fa8;color:white;border-radius:14px;}"
                                    "QPushButton:hover{background:#7150c8;}")
        self.btn_send.clicked.connect(self.send_typed)
        self.btn_pin = QPushButton("📌")
        self.btn_pin.setFont(QFont("Noto Sans", 22))
        self.btn_pin.setFixedSize(84, 64)
        self.btn_pin.setCursor(Qt.PointingHandCursor)
        self.btn_pin.setToolTip("Закріпити над головою: написаний текст або останнє повідомлення (ще раз — відкріпити)")
        self.btn_pin.clicked.connect(self.pin)
        bar3 = QHBoxLayout()
        bar3.setContentsMargins(14, 6, 14, 14)
        bar3.setSpacing(12)
        bar3.addWidget(self.input, 1)
        bar3.addWidget(self.btn_send)
        bar3.addWidget(self.btn_pin)
        self.pin_label = QLabel()
        self.pin_label.setFont(QFont("Noto Sans", 17))
        self.pin_label.setWordWrap(True)
        self.pin_label.setStyleSheet("color:#ffd27a; padding:0 16px;")

        lay.addLayout(bar)
        lay.addLayout(swrap)
        lay.addWidget(self.scroll, 1)
        # чернетка: що почула, поки не надіслано
        self.draft_box = QFrame()
        self.draft_box.setStyleSheet("QFrame{background:#221d33;border:2px solid #6a54b0;border-radius:16px;}"
                                     "QLabel{border:none;background:transparent;}")
        self.draft_uk = QLabel()
        self.draft_uk.setWordWrap(True)
        self.draft_uk.setFont(QFont("Noto Sans", 21, QFont.DemiBold))
        self.draft_uk.setStyleSheet("color:white;")
        self.draft_en = QLabel()
        self.draft_en.setWordWrap(True)
        self.draft_en.setFont(QFont("Noto Sans", 18))
        self.draft_en.setStyleSheet("color:#d7b8ff;")
        self.draft_status = QLabel()
        self.draft_status.setFont(QFont("Noto Sans", 15))
        self.draft_status.setStyleSheet("color:#ffd27a;")
        dbtns = QHBoxLayout()
        dbtns.setSpacing(10)
        self.btn_dsend = QPushButton("➤ Надіслати зараз")
        self.btn_dedit = QPushButton("✏ Змінити")
        self.btn_dcancel = QPushButton("✖ Скасувати")
        for b, bg, hv in ((self.btn_dsend, "#5b3fa8", "#7150c8"), (self.btn_dedit, "#3a3446", "#4a4258"),
                          (self.btn_dcancel, "#4a2530", "#62303f")):
            b.setFont(QFont("Noto Sans", 16))
            b.setMinimumHeight(56)
            b.setCursor(Qt.PointingHandCursor)
            b.setStyleSheet(f"QPushButton{{background:{bg};color:white;border-radius:12px;border:none;}}"
                            f"QPushButton:hover{{background:{hv};}}")
            dbtns.addWidget(b, 2 if b is self.btn_dsend else 1)
        self.btn_dsend.clicked.connect(lambda: self.draft_cmd("send"))
        self.btn_dcancel.clicked.connect(lambda: self.draft_cmd("cancel"))
        self.btn_dedit.clicked.connect(self.edit_draft)
        dl = QVBoxLayout(self.draft_box)
        dl.setContentsMargins(16, 12, 16, 12)
        dl.setSpacing(4)
        dl.addWidget(self.draft_status)
        dl.addWidget(self.draft_uk)
        dl.addWidget(self.draft_en)
        dl.addLayout(dbtns)
        self.draft_box.setVisible(False)
        self.draft_text = ""
        wrap = QHBoxLayout()
        wrap.setContentsMargins(14, 0, 14, 0)
        wrap.addWidget(self.draft_box)

        lay.addWidget(self.pin_label)
        lay.addLayout(wrap)
        lay.addLayout(bar3)
        self.update_buttons()

        self.render()
        timer = QTimer(self)
        timer.timeout.connect(self.poll)
        timer.start(250)

    @staticmethod
    def config() -> dict:
        try:
            return json.loads(CONFIG.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def toggle_settings(self):
        self.settings.setVisible(not self.settings.isVisible())
        if not self.settings.isVisible():
            self.menu_box.setVisible(False)
            self.menu_kind = None
        self.update_buttons()

    def toggle(self, key: str, default: bool = True):
        cfg = self.config()
        if not cfg:
            return
        cfg[key] = not cfg.get(key, default)
        tmp = CONFIG.with_suffix(".tmp")
        tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, CONFIG)
        self.update_buttons()

    def send_typed(self):
        text = self.input.text().strip()
        if not text:
            return
        tmp = RUN / "typed.tmp"
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, RUN / "typed.txt")
        self.input.clear()

    def draft_cmd(self, cmd: str):
        tmp = RUN / "draft_cmd.tmp"
        tmp.write_text(cmd, encoding="utf-8")
        os.replace(tmp, RUN / "draft_cmd")
        self.draft_box.setVisible(False)

    def edit_draft(self):
        """Чернетку — у поле для письма: виправ і натисни Enter."""
        if self.draft_text:
            self.input.setText(self.draft_text)
            self.input.setFocus()
        self.draft_cmd("cancel")

    def save_cfg(self, cfg: dict):
        tmp = CONFIG.with_suffix(".tmp")
        tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, CONFIG)
        self.update_buttons()

    def toggle_menu(self, kind: str):
        if self.menu_box.isVisible() and self.menu_kind == kind:
            self.menu_box.setVisible(False)
            self.menu_kind = None
            return
        self.menu_kind = kind
        while self.menu_lay.count():
            w = self.menu_lay.takeAt(0).widget()
            if w:
                w.deleteLater()
        cfg = self.config()
        if kind == "translator":
            cur = (cfg.get("translator", "claude"),
                   cfg.get("claude_model", "sonnet") if cfg.get("translator", "claude") == "claude" else None)
            opts = [(val, name, need) for val, name, need in TR_OPTIONS]
        else:
            cur = cfg.get(kind, "groq")
            opts = STT_OPTIONS
        for val, name, need in opts:
            has_key = not need or cfg.get(need) or (need == "groq_api_key")
            chosen = val == cur
            b = QPushButton(("✔ " if chosen else "") + name + ("" if has_key else "\n(нема ключа)"))
            b.setFont(QFont("Noto Sans", 15, QFont.Bold if chosen else QFont.Normal))
            b.setMinimumHeight(64)
            b.setCursor(Qt.PointingHandCursor)
            b.setEnabled(bool(has_key))
            bg = "#5b3fa8" if chosen else ("#2d3a5a" if has_key else "#22222a")
            b.setStyleSheet(f"QPushButton{{background:{bg};color:{'white' if has_key else '#777'};border-radius:12px;border:none;}}"
                            "QPushButton:hover{background:#3a4a72;}")
            b.clicked.connect(lambda _=False, v=val: self.choose(kind, v))
            self.menu_lay.addWidget(b, 1)
        self.menu_box.setVisible(True)

    def choose(self, kind: str, val):
        cfg = self.config()
        if kind == "translator":
            cfg["translator"] = val[0]
            if val[1]:
                cfg["claude_model"] = val[1]
        else:
            cfg[kind] = val
        self.menu_box.setVisible(False)
        self.menu_kind = None
        self.save_cfg(cfg)

    def change_timing(self, key: str, delta: int, lo: int, hi: int, default: int):
        cfg = self.config()
        if not cfg:
            return
        cur = cfg.get(key, default)
        cur = default if cur < lo else cur
        cfg[key] = max(lo, min(hi, cur + delta))
        tmp = CONFIG.with_suffix(".tmp")
        tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, CONFIG)
        self.update_buttons()

    def pin(self):
        text = self.input.text().strip()
        tmp = RUN / "pin.tmp"
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, RUN / "pin")
        self.input.clear()

    def update_buttons(self):
        cfg = self.config()
        style = ("QPushButton{{background:{bg};color:white;border-radius:14px;padding:6px 14px;}}"
                 "QPushButton:hover{{background:{hv};}}")
        on = cfg.get("translate_when_muted", True)
        self.btn_mute.setText("У м'юті: перекладати ✔" if on else "У м'юті: НЕ перекладати")
        self.btn_mute.setStyleSheet(style.format(bg="#3b2a63" if on else "#5a2330", hv="#4d3880" if on else "#73303f"))
        voice = cfg.get("voice", False)
        own = cfg.get("own_voice", True)
        if not voice:
            self.btn_voice.setText("Голос перекладу вимкнено")
            self.btn_voice.setStyleSheet(style.format(bg="#2a2a33", hv="#34343f"))
        else:
            self.btn_voice.setText("Мій голос: чути ✔" if own else "Мій голос: не чути (лише переклад)")
            self.btn_voice.setStyleSheet(style.format(bg="#1f4f48" if own else "#5a4a1f", hv="#286259" if own else "#735f28"))
        try:
            state = json.loads(STATE.read_text())
        except (OSError, ValueError):
            state = {}
        muted = state.get("muted", False)
        names = {o[0]: o[1] for o in STT_OPTIONS}
        self.btn_stt_me.setText(f"🎤 Мене чує: {names.get(cfg.get('stt_me', 'groq'), '?')}  ▾")
        self.btn_stt_them.setText(f"👂 Їх чує: {names.get(cfg.get('stt_others', 'groq'), '?')}  ▾")
        tr = cfg.get("translator", "claude")
        tr_name = next((o[1] for o in TR_OPTIONS if o[0][0] == tr and (tr != "claude" or o[0][1] == cfg.get("claude_model", "sonnet"))), tr)
        self.btn_tr.setText(f"🧠 Перекладає: {tr_name}  ▾")
        for b in (self.btn_stt_me, self.btn_stt_them, self.btn_tr):
            b.setStyleSheet(style.format(bg="#24304a", hv="#31405f"))
        for key, _title, lo, _hi, default in TIMINGS:
            v = cfg.get(key, default)
            if key == "draft_delay_s" and v <= 0:
                self.timing_labels[key].setText("одразу")
            else:
                self.timing_labels[key].setText(f"{v} с")
        d = state.get("draft")
        self.draft_box.setVisible(bool(d))
        if d:
            self.draft_text = d.get("uk", "")
            self.draft_uk.setText("Чую: " + html.escape(self.draft_text))
            self.draft_en.setText("→ " + html.escape(d.get("en", "")))
            if d.get("waiting"):
                self.draft_status.setText(f"Чекаю, поки дочитають попереднє — надішлю через {max(1, round(d.get('send_in', 0)))} с")
            elif d.get("paused"):
                self.draft_status.setText("⏸ Слухаю далі — допишу…")
            elif d.get("manual"):
                self.draft_status.setText("Натисни «Надіслати», коли все правильно")
            else:
                self.draft_status.setText(f"Надішлю сама через {max(0, round(d.get('send_in', 0)))} с")
        pinned = state.get("pinned")
        self.pin_label.setText(f"📌 Закріплено: {pinned.replace(chr(10), ' / ')}  (📌 ще раз — відкріпити)" if pinned else "")
        self.pin_label.setVisible(bool(pinned))
        self.btn_pin.setStyleSheet("QPushButton{background:%s;color:white;border-radius:14px;}"
                                   "QPushButton:hover{background:#9a7a20;}" % ("#8a6a10" if pinned else "#3a3446"))
        self.input.setPlaceholderText("✏ Напиши, що ти сказала насправді, і натисни Enter" if state.get("correcting")
                                      else "Напиши тут — перекладу й надішлю в чат (Enter)")
        if state.get("correcting"):
            self.btn_wrong.setText("✏ Скажи / напиши…")
            self.btn_wrong.setStyleSheet(style.format(bg="#8a5a00", hv="#a06a00"))
        else:
            self.btn_wrong.setText("❌ Мене не так")
            self.btn_wrong.setStyleSheet(style.format(bg="#4a2530", hv="#62303f"))
        if state.get("correcting_them"):
            self.btn_wrong_them.setText("✏ Слухаю ще раз…")
            self.btn_wrong_them.setStyleSheet(style.format(bg="#8a5a00", hv="#a06a00"))
        else:
            self.btn_wrong_them.setText("❌ Їх не так")
            self.btn_wrong_them.setStyleSheet(style.format(bg="#4a2530", hv="#62303f"))
        self.btn_clear.setStyleSheet(style.format(bg="#2a2a33", hv="#3a3a46"))
        self.btn_not_said.setStyleSheet(style.format(bg="#2f3a4a", hv="#3c4a5e"))
        self.mute_label.setText("🔇 м'ют" if muted else "")
        rd = cfg.get("read_others_aloud", False)
        self.btn_read.setText("🔊 Читати мені інших ✔" if rd else "🔈 Читати мені інших: ні")
        self.btn_read.setStyleSheet(style.format(bg="#1f4f48" if rd else "#2a2a33", hv="#286259" if rd else "#34343f"))
        sv = self.settings.isVisible()
        self.btn_settings.setStyleSheet("QPushButton{background:%s;color:white;border-radius:14px;}"
                                        "QPushButton:hover{background:#3a4a72;}" % ("#5b3fa8" if sv else "#2d3a5a"))
        self.mute_label.setStyleSheet("color:#ff8a9a;")

    def poll(self):
        self.tick = getattr(self, "tick", 0) + 1
        if self.tick % 2 == 0:   # двічі на секунду: кнопки, м'ют, чернетка
            self.update_buttons()
        try:
            size = LIVE.stat().st_size
        except OSError:
            return
        if size < self.pos:      # файл почато заново (перезапуск)
            self.pos = 0
            self.items.clear()
        if size == self.pos:
            return
        with LIVE.open("rb") as f:
            f.seek(self.pos)
            data = f.read()
        self.pos += len(data)
        for line in data.decode("utf-8", "replace").splitlines():
            try:
                it = json.loads(line)
            except ValueError:
                continue
            if it.get("who") == "retract":   # «Вони нічого не казали» — прибрати ту чужу фразу
                for i in range(len(self.items) - 1, -1, -1):
                    if self.items[i].get("who") == "them" and self.items[i].get("orig") == it.get("orig"):
                        del self.items[i]
                        break
                continue
            self.items.append(it)
        self.items = self.items[-KEEP:]
        self.render()

    def render(self):
        if not self.items:
            self.text.setText(f"<p style='color:{ORIG_COLOR}'>Говори — переклад з'явиться тут.</p>")
            return
        rows = []
        for it in self.items:
            me = it.get("who") == "me"
            label = "Я" if me else "Вони"
            color = ME_COLOR if me else THEM_COLOR
            rows.append(
                f"<p style='margin:0 0 4px 0'><span style='color:{color};font-weight:700'>{label}:</span> "
                f"<span style='color:white;font-weight:600'>{html.escape(it.get('tr', ''))}</span></p>"
                f"<p style='margin:0 0 20px 0;color:{ORIG_COLOR};font-size:20pt'>{html.escape(it.get('orig', ''))}</p>")
        self.text.setText("".join(rows))
        QTimer.singleShot(0, lambda: self.scroll.verticalScrollBar().setValue(self.scroll.verticalScrollBar().maximum()))


class KeysWindow(QWidget):
    """Ключі ШІ — на звичайному робочому столі (вставити ключ у VR незручно)."""

    def __init__(self):
        super().__init__()
        self.setWindowTitle("Chatterbox VR — ключі ШІ")
        self.setStyleSheet("QWidget{background:#14121c;color:white;} QLineEdit{background:#1d1b28;border:2px solid #4b3f73;"
                           "border-radius:10px;padding:6px 10px;} QLineEdit:focus{border-color:#a98bff;}")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 18)
        lay.setSpacing(6)
        cfg = Window.config()
        self.fields = {}
        for key, title, where in KEY_FIELDS:
            t = QLabel(title)
            t.setFont(QFont("Noto Sans", 13, QFont.Bold))
            w = QLabel(f"Де взяти: {where}")
            w.setStyleSheet("color:#9a9aa8;")
            e = QLineEdit()
            e.setEchoMode(QLineEdit.Password)
            from_vrct = key == "groq_api_key" and (Path.home() / ".local/share/VRCT/config.json").exists()
            e.setPlaceholderText("✓ збережено (встав новий, щоб замінити)" if cfg.get(key) else
                                 "✓ береться з VRCT (можна вставити інший)" if from_vrct else "встав ключ сюди")
            self.fields[key] = e
            lay.addWidget(t)
            lay.addWidget(w)
            lay.addWidget(e)
            lay.addSpacing(8)
        self.status = QLabel()
        self.status.setStyleSheet("color:#8ff0d8;")
        save = QPushButton("Зберегти")
        save.setMinimumHeight(44)
        save.setStyleSheet("QPushButton{background:#5b3fa8;border-radius:10px;font-size:15px;} QPushButton:hover{background:#7150c8;}")
        save.clicked.connect(self.save)
        lay.addWidget(self.status)
        lay.addWidget(save)

    def save(self):
        cfg = Window.config()
        if not cfg:
            self.status.setText("Спочатку запусти Перекладачку один раз (створиться налаштування)")
            return
        changed = []
        for key, e in self.fields.items():
            v = e.text().strip()
            if v:
                cfg[key] = v
                changed.append(key)
                e.clear()
                e.setPlaceholderText("✓ збережено (встав новий, щоб замінити)")
        # новий ключ ElevenLabs — одразу слухати тебе через Scribe
        if "elevenlabs_api_key" in changed and cfg.get("stt_me", "groq") == "groq":
            cfg["stt_me"] = "elevenlabs"
        tmp = CONFIG.with_suffix(".tmp")
        tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
        os.chmod(tmp, 0o600)
        os.replace(tmp, CONFIG)
        self.status.setText("Збережено ✓ Перекладачка підхопить без перезапуску." if changed else "Нічого не вставлено.")


if __name__ == "__main__":
    app = QApplication(sys.argv)
    if "--keys" in sys.argv:
        app.setApplicationName("perekladachka-kluchi")
        k = KeysWindow()
        k.resize(620, 520)
        k.show()
        sys.exit(app.exec())
    app.setApplicationName("perekladachka-vikno")
    w = Window()
    w.resize(1180, 1060)
    w.show()
    sys.exit(app.exec())
