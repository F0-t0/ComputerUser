# Roadmap ComputerUser

## Wersja 0.1.0 — kod MVP, testy jednostkowe

| Funkcja | Stan |
|---|---|
| Lokalny daemon + stdio MCP + CLI | Zaimplementowana; socket end-to-end do testu na hoście |
| Osobny Xvfb na hoście Wayland/X11 | Backend zaimplementowany; wymaga rzeczywistych testów |
| Natywny headless Sway + prywatny wayvnc | Eksperymentalny backend; wymaga rzeczywistych testów |
| Kursor, screenshoty (z opcją deduplikacji), mysz, klawiatura | API zaimplementowane |
| Lokalny Qt tray i podgląd/overlay z kursorem | Zaimplementowane; test offscreen |
| Przejmowanie sterowania, pauza, revocation | Zaimplementowane, testy polityki |
| Jawna prośba o zatwierdzenie wrażliwej czynności | Zaimplementowana; agent musi zgłosić prośbę |
| Wykrywanie hosta, przykładowe bindy Hyprland i Waybar | Zaimplementowane, ręczna konfiguracja |
| Uruchamianie aplikacji z allowlisty i prywatny profil | Backend zaimplementowany, bez pełnego sandboxa |
| Lokalna kolejka delegowania/odczytu/rozwiązania zadań | Zaimplementowana; bez automatycznego wywoływania zewnętrznego AI |
| Aktywność (bez rejestrowania treści i sekretów) | Ostatnie 256 zdarzeń w pamięci, CLI |
| Autostart systemd user, opcjonalny XDG tray autostart | Skrypt opt-in, bez instalowania pakietów systemowych |

## Wersja 0.1.1 — interfejs i autostart

- Kompaktowy pasek podglądu (36 px), pełny ekran, ciemna paleta menu.
- Zaokrąglony niebieski kursor, płynny ruch, efekt skali i ripple przy kliknięciu oraz animacja drag.
- Szybszy polling widocznego pulpitu z pomijaniem identycznych klatek.
- Automatyczny start wirtualnego workspace przy uruchomieniu daemona (bez uprawnień AI) i start daemona z trayu; pojedyncza instancja trayu.
- Opcjonalny instalator autostartu Hyprland Lua/legacy z kopią zapasową.

## Wersja 0.1.2 — opóźnienie podglądu

- Prywatny bufor XWD Xvfb (odczyt bez procesu PNG, fallback PNG gdy nieobsługiwany), docelowo ok. 30 FPS podczas widocznego podglądu.
- Rozdzielone kolejki obrazu i wejścia; koalescencja ruchu ręcznej myszki, prawdziwe press/drag/release i zwalnianie przycisku przy wyjściu z takeover.
- Krótszy niebieski kursor z czarnym obrysem i bez śladu; animacje kliknięć i przeciągnięcia pozostają.

## Wersja 0.2.0 — systemowy workspace AI

- Natywna powierzchnia `special:computeruser` na Hyprland, sterowana przez lokalny tray i hyprctl; oddzielna sesja AI pozostaje bez zmian.
- Bezramkowy pełnoekranowy fallback dla innych WM/DE, opcjonalny widok okienkowy.
- Pływające, automatycznie chowane sterowanie i wstrzymanie odczytu klatek niewidocznego workspace.
- Opt-in konfiguracja Hyprland z kopią zapasową, testy adaptera na symulowanym IPC oraz layoutu Qt. Natywne adaptery KDE/GNOME i innych compositorów oraz rzeczywiste testy integracyjne pozostają do wykonania.

## Wersja 0.2.1 — szybsze przełączanie

- Skrót budzi tray przez prywatny FIFO i QSocketNotifier; starsze tray/CLI nadal korzystają z licznika daemona.
- Szybszy odbiór wyniku IPC compositor'a, mniej zbędnych zapytań i brak ponownego ustawiania fullscreen przy każdym przełączeniu.

## Wersja 0.3.0 — trwały profil i launcher

- Opt-in osobne profile dla przeglądarek, zachowywane po restarcie obu backendów, bez kopiowania prywatnego HOME użytkownika.
- Wpis ComputerUser w menu aplikacji, przywołujący istniejący tray/workspace.
- Quit tray zamyka UI bez modalnego potwierdzenia i przerywa oczekujące połączenia klienckie, bez zatrzymywania daemona.

## Kolejny etap — testy integracyjne na Fedorze/Hyprland

- Zweryfikować start/stop obu backendów, izolację od hostowego kursora, obsługę monitorów, różne rozdzielczości, HiDPI, układ klawiatury, Unicode i przeglądarki.
- Przetestować instalację, tray host, rzeczywiste powiadomienia i skróty.
- Podłączyć lokalny klient Codex; sprawdzić pełny scenariusz MCP, ręczne logowanie i cofnięcie dostępu.
- Testy kompatybilności hostów GNOME/KDE/Sway/Niri i X11 WM; konfigurowalne skróty (portal GlobalShortcuts gdy dostępny, lokalny bind w pozostałych przypadkach).

## Późniejsze wersje

- Shared Desktop: wyłącznie za widoczną zgodą, XDG RemoteDesktop/ScreenCast + PipeWire/libei z wykrywaniem faktycznych możliwości hostowego portalu; nie używać globalnego wymuszania klawiatury jako obejścia uprawnień.
- Izolacja plików i sieci przez sandbox/osobnego użytkownika/VM, granularne reguły aplikacji i folderów, oddzielne tokeny agentów, jawna ścieżka zatwierdzania wrażliwych operacji.
- Kilka sesji agentów jednocześnie, niezależne uprawnienia, identyfikacja agentów, kolejka trwała, spójne delegowanie do skonfigurowanego klienta AI (bez podłączania kont bez zgody).
- Zarządzanie wieloma trwałymi profilami, lifecycle i przechowywanie ustawień oraz aktywności (SQLite), retencja danych i ich usuwanie.
- Szybki i energooszczędny strumień obrazu, GPU jeśli wspierane, opcjonalny widok PiP, konfiguracja FPS, optymalizacja zrzutów i wykorzystania tokenów.
- Hybrydowe Computer Use: AT-SPI i drzewo dostępności aplikacji, fallback do obrazu.
- Oficjalne pakietowanie RPM/DEB/Arch/Nix, CI, testy wielu środowisk, API pluginów, dokumentacja deweloperska; do wyboru licencja przed publicznym udostępnieniem projektu.

MVP nie przedstawia powyższych punktów jako gotowych funkcji. Brak zależności lub wsparcia danego hosta musi skutkować czytelnym błędem, nigdy sterowaniem fizycznym pulpitem jako fallbackiem.
