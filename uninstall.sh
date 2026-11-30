#!/usr/bin/env bash
# Видаляє Перекладачку (налаштування, ключі й уроки в ~/.config/perekladachka лишаються).
set -uo pipefail
systemctl --user stop perekladachka 2>/dev/null
rm -f ~/.config/systemd/user/perekladachka.service ~/.local/share/applications/perekladachka-kluchi.desktop
systemctl --user daemon-reload
rm -f ~/.config/wayvr/watch-buttons/perekladachka*
[[ -f ~/.config/wayvr/watch-buttons/vrct.json.off ]] && mv ~/.config/wayvr/watch-buttons/vrct.json.off ~/.config/wayvr/watch-buttons/vrct.json
[[ -d ~/.local/share/perekladachka/app ]] && rm -rf ~/.local/share/perekladachka/app
echo "Видалено. Налаштування й ключі: ~/.config/perekladachka (видали вручну, якщо треба)."
