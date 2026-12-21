<p align="center">
  <img src="docs/logo.svg" alt="ComputerUser" width="112" height="112" />
</p>

<h1 align="center">ComputerUser</h1>

<p align="center">
  <strong>Lokalny, kontrolowany przez użytkownika most AI do niezależnego pulpitu Linuksa.</strong>
</p>

<p align="center">
  <img src="https://img.shields.io/badge/version-0.3.0-43c477?style=flat-square" alt="Version 0.3.0" />
  <img src="https://img.shields.io/badge/python-3.10+-3776AB?style=flat-square&logo=python&logoColor=white" alt="Python 3.10+" />
  <img src="https://img.shields.io/badge/platform-Linux%20%7C%20Wayland%20%2F%20X11-202837?style=flat-square&logo=linux&logoColor=white" alt="Linux Wayland/X11" />
  <img src="https://img.shields.io/badge/MCP-stdio%20server-8e9dfc?style=flat-square" alt="MCP stdio server" />
  <img src="https://img.shields.io/badge/core%20deps-stdlib%20only-40b394?style=flat-square" alt="Zero core dependencies" />
</p>

<p align="center">
  <a href="#szybki-start">Szybki start</a> ·
  <a href="#mcp">MCP</a> ·
  <a href="#cli-i-integracja">CLI i integracja</a> ·
  <a href="#bezpieczeństwo">Bezpieczeństwo</a> ·
  <a href="docs/ROADMAP.md">Roadmap</a>
</p>

---

**ComputerUser** uruchamia osobny, wirtualny pulpit (X11/Xvfb lub eksperymentalny headless Sway) obsługiwany przez lokalnego daemona, opcjonalny system tray Qt i serwer **MCP stdio**. Agent może klikać, pisać i przeglądać sieć w swojej sesji — **nie zabierając Ci kursora ani aktywnego okna** i dopiero po ręcznym nadaniu dostępu.

## Najważniejsze funkcje

| Obszar | Opis |
| --- | --- |
| **Izolowany pulpit** | Osobny Xvfb (działa też na hoście Wayland/Hyprland) albo natywny headless Sway + prywatny `wayvnc` (bez TCP). |
| **Kontrola i zgoda** | Brak dostępu na starcie; ręczne `Grant access`, `Pause`, `Takeover` (np. do logowania), zatwierdzanie wrażliwych akcji i `Emergency stop`. |
| **Podgląd na żywo** | Opcjonalny tray Qt z podglądem (ok. 30 FPS przez bufor XWD na Xvfb, fallback PNG) i lokalnie rysowanym kursorem AI. |
| **Workspace Hyprland** | Natywna przestrzeń `special:computeruser` przełączana skrótem `Super+Shift+A` przez prywatne FIFO (fallback: pełny ekran). |
| **Trwałe profile (0.3.0)** | Opt-in oddzielne profile przeglądarek w `~/.local/share/computeruser/browser-profiles/` bez kopiowania danych hosta. |
| **Minimalne zależności** | Core, daemon, CLI i MCP korzystają wyłącznie ze standardowej biblioteki Pythona 3.10+. |

## Szybki start

Sprawdź środowisko i zainstaluj zależności backendu (przykład dla **Fedory**):

```bash
./scripts/run-local.sh cli doctor

# Zalecany backend X11/Xvfb (nie przełącza sesji Hyprland na Xorg)
sudo dnf install xorg-x11-server-Xvfb xorg-x11-xauth xdotool ImageMagick openbox python3-pyside6

# Opcjonalny natywny backend Wayland (eksperymentalny)
sudo dnf install sway wayvnc grim wtype python3-pyside6
```

Uruchom tray (sam wystartuje daemona w tle, jeśli nie działa) albo oba procesy osobno:

```bash
./scripts/run-local.sh tray
```

```bash
# Alternatywnie w osobnych terminalach (z logami daemona):
./scripts/run-local.sh daemon
./scripts/run-local.sh tray
```

W menu trayu wybierz **Grant agent access**, gdy chcesz udostępnić sesję agentowi. Tray wymaga hosta StatusNotifierItem (np. moduł `tray` w Waybarze lub rozszerzenie AppIndicator na GNOME); bez niego wszystko działa z poziomu CLI.

## MCP

Podłącz lokalnego klienta MCP (np. Codex) przez transport **stdio**:

```bash
codex mcp add computeruser -- /ścieżka/do/ComputerUser/scripts/run-local.sh mcp
```

Lub dodaj do `config.toml`:

```toml
[mcp_servers.computeruser]
command = "/ścieżka/do/ComputerUser/scripts/run-local.sh"
args = ["mcp"]
```

Serwer odczytuje prywatny token sesji automatycznie (bez kopiowania sekretów i bez otwierania portów). Działa wyłącznie lokalnie — nie podłącza chmurowego ChatGPT bezpośrednio do komputera.

**Dostępne narzędzia (14):** `get_status`, `get_screenshot` (obsługuje deduplikację `if_changed_since` po SHA-256), `mouse_move`, `mouse_click`, `mouse_drag`, `mouse_scroll`, `keyboard_type`, `keyboard_shortcut`, `open_application`, `request_user_takeover`, `request_approval`, `delegate_task`, `list_delegated_tasks`, `task_status`. Agent nie ma narzędzia do przyznania ani wznowienia własnego dostępu.

## CLI i integracja

```bash
./scripts/run-local.sh cli start --backend x11 --width 1280 --height 800  # lub wayland / auto
./scripts/run-local.sh cli <status|enable|pause|resume>
./scripts/run-local.sh cli <takeover|finish-takeover|viewer-toggle>
./scripts/run-local.sh cli launch browser   # tylko podczas ręcznego takeover
./scripts/run-local.sh cli emergency-stop   # odcina MCP bez zamykania aplikacji
./scripts/run-local.sh cli stop             # odcina MCP i zamyka sesję
```

Opcjonalna instalacja użytkownika (`~/.local/bin`, `systemd --user`, wpis w menu aplikacji i autostart trayu):

```bash
python3 scripts/install-local.py --autostart-tray --enable
python3 scripts/install-local.py --hyprland-workspace   # reguły + Super+Shift+A (kopia .bak)
python3 scripts/install-local.py --persistent-profile   # opt-in trwałe profile przeglądarek
```

Gotowe szablony konfiguracji znajdziesz w [`packaging/hyprland/`](packaging/hyprland/) (Lua i legacy `.conf`) oraz [`packaging/waybar/`](packaging/waybar/).

> [!NOTE]
> LibreWolf domyślnie czyści ciasteczka przy zamknięciu — aby zachować logowanie z `--persistent-profile`, dodaj wyjątek dla konkretnej witryny w ustawieniach prywatności. Wyłączysz trwały profil, usuwając `~/.config/computeruser/persistent-browser-profile`.

## Bezpieczeństwo

- Prywatne gniazdo Unix (`0600`), katalog runtime (`0700`), weryfikacja UID i losowy token sesji; brak publicznych portów i wykonywania dowolnych komend shella przez MCP.
- Oddzielny `DISPLAY`, `HOME/XDG` i profile przeglądarek — bez przekazywania hostowych socketów Wayland, D-Bus ani SSH.
- **To nie jest pełny sandbox systemowy:** aplikacje nadal działają z UID użytkownika. Do pracy z nieufnymi agentami lub wrażliwymi danymi użyj osobnego użytkownika, kontenera lub VM.
- **Quit tray** zamyka tylko interfejs — daemon i sesja działają dalej (najpierw użyj **Stop AI workspace**, jeśli chcesz je zamknąć).

## Testy i stan projektu

```bash
python3 -m unittest discover -s tests -v
```

Testy jednostkowe pokrywają protokół MCP, uprawnienia daemona, token, blokadę zrzutów podczas `takeover`, backendy z mockami oraz mapowanie podglądu Qt (offscreen). Testy end-to-end rzeczywistej sesji graficznej (Xvfb/Sway/Waybar) i pełna lista kolejnych etapów znajdują się w [docs/ROADMAP.md](docs/ROADMAP.md).
