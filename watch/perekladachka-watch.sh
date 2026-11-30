#!/usr/bin/env bash
# Кнопки годинника WayVR для Перекладачки.
#   press | active        — запустити; далі 1 натискання = сховати/показати вікно, 3 за 4 с = вимкнути (світиться — працює)
#   voice | voice-active  — голос перекладу у VRChat (світиться — інші чують переклад)
#   wrong | wrong-active  — «Не так почула мене»: виправити останню фразу й запам'ятати (світиться — слухаю пояснення)
#   wrong-them            — «Не так почула їх»: переслухати останню чужу фразу кращою моделлю
#   clear                 — стерти повідомлення над головою у VRChat
#   pin | pin-active      — 📌 закріпити останнє повідомлення над головою (ще раз — відкріпити; світиться — закріплено)
#   not-said              — «Вони нічого не казали»: остання чужа фраза була музикою/шумом — прибрати й запам'ятати
UNIT=perekladachka.service
READY="${XDG_RUNTIME_DIR:-/tmp}/perekladachka/ready"
CFG="$HOME/.config/perekladachka/config.json"
CLICKS="${READY%/*}/clicks"   # "кількість час" натискань «Переклад»
HIDDEN="${READY%/*}/hidden"   # вікно «Розмова» сховане
WIN="Перекладачка — розмова"
note() { notify-send -a "Перекладачка" -i preferences-desktop-locale -h string:x-canonical-private-synchronous:perekladachka "$1" "${2:-}"; }
running() { systemctl --user is-active --quiet "$UNIT"; }
voice_on() { python3 -c "import json,sys; sys.exit(0 if json.load(open('$CFG')).get('voice') else 1)" 2>/dev/null; }

case "${1:-}" in
  press)
    # 1 натискання — сховати / показати вікно «Розмова»; 3 натискання за 4 с — повністю вимкнути (як «Вийти з VR»)
    if ! running; then
      # VRCT і Перекладачка разом дублювали б повідомлення
      pgrep -x VRCT >/dev/null && "$HOME/.config/wayvr/watch-buttons/vrct-watch.py" stop >/dev/null 2>&1
      rm -f "$CLICKS" "$HIDDEN"
      systemctl --user start --no-block "$UNIT"; note "Запускаю перекладачку…" "Зачекай кілька секунд"
      exit 0
    fi
    if [[ ! -f $READY ]]; then note "Зачекай, перекладачка ще запускається…"; exit 0; fi
    now=$(date +%s); count=0; at=0
    [[ -f $CLICKS ]] && read -r count at < "$CLICKS"
    (( now - at >= 4 )) && count=0
    count=$((count + 1))
    if (( count >= 3 )); then
      rm -f "$CLICKS" "$HIDDEN"
      systemctl --user stop "$UNIT"; note "Перекладачку вимкнено"
      exit 0
    fi
    echo "$count $now" > "$CLICKS"
    if [[ -f $HIDDEN ]]; then
      wayvrctl window-set-visible "$WIN" 1 >/dev/null 2>&1; rm -f "$HIDDEN"
      note "Вікно «Розмова» показано" "Вимкнути зовсім — натисни ще $((3 - count)) раз(и) поспіль"
    else
      wayvrctl window-set-visible "$WIN" 0 >/dev/null 2>&1; touch "$HIDDEN"
      note "Вікно «Розмова» сховано — переклад працює" "Вимкнути зовсім — натисни ще $((3 - count)) раз(и) поспіль"
    fi ;;
  active) running && [[ -f $READY ]] ;;
  voice)
    [[ -f $CFG ]] || { note "Спочатку увімкни перекладачку"; exit 0; }
    python3 - "$CFG" <<'PY'
import json, sys
p = sys.argv[1]; d = json.load(open(p)); d["voice"] = not d.get("voice")
json.dump(d, open(p, "w"), ensure_ascii=False, indent=2)
PY
    running || { voice_on && note "🔊 Голос перекладу буде увімкнено" "Коли запустиш перекладачку" || note "🔇 Голос перекладу вимкнено"; } ;;
  voice-active) voice_on ;;
  wrong)
    if running && [[ -f $READY ]]; then touch "${READY%/*}/wrong"
    else note "Перекладачка вимкнена"; fi ;;
  wrong-them)
    if running && [[ -f $READY ]]; then touch "${READY%/*}/wrong_them"
    else note "Перекладачка вимкнена"; fi ;;
  wrong-them-active)
    python3 -c "import json,sys; sys.exit(0 if json.load(open('${READY%/*}/state.json')).get('correcting_them') else 1)" 2>/dev/null ;;
  clear)
    # через Перекладачку (щоб вона не показала текст знову), інакше — напряму в VRChat
    if running && [[ -f $READY ]]; then touch "${READY%/*}/clear"
    else python3 -c "
import socket
def s(x): b = x.encode() + b'\\0'; return b + b'\\0' * (-len(b) % 4)
socket.socket(socket.AF_INET, socket.SOCK_DGRAM).sendto(s('/chatbox/input') + s(',sTF') + s(''), ('127.0.0.1', 9000))"
    fi ;;
  clear-active) exit 1 ;;
  pin)
    if running && [[ -f $READY ]]; then : > "${READY%/*}/pin"
    else note "Перекладачка вимкнена"; fi ;;
  pin-active)
    python3 -c "import json,sys; sys.exit(0 if json.load(open('${READY%/*}/state.json')).get('pinned') else 1)" 2>/dev/null ;;
  not-said)
    if running && [[ -f $READY ]]; then touch "${READY%/*}/not_said"
    else note "Перекладачка вимкнена"; fi ;;
  wrong-active)
    python3 -c "import json,sys; sys.exit(0 if json.load(open('${READY%/*}/state.json')).get('correcting') else 1)" 2>/dev/null ;;
  *) echo "використання: $0 press|active|voice|voice-active|wrong|wrong-active|wrong-them|clear|not-said|pin" >&2; exit 2 ;;
esac
