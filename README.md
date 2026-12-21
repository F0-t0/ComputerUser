# ComputerUser — lokalny most AI do pulpitu Linuksa

**0.3.0 / trwałe profile przeglądarek i launcher aplikacji.** Aplikacja działa poprzez prywatny daemon, opcjonalną ikonę w system trayu i lokalny serwer MCP. Jej celem jest umożliwienie agentowi pracy na niezależnym pulpicie, bez zabierania użytkownikowi kursora ani aktywnego okna.

## Szybki start na Fedorze + Hyprland

W tym katalogu (`/mnt/Projects/Repos/ComputerUser`):

```bash
./scripts/run-local.sh cli doctor
```

Wybierz backend. Na początek rekomendujemy sprawdzenie trybu X11/Xvfb, który działa również na hoście Wayland. Nie przełącza Twojej sesji Hyprland na Xorg.

```bash
sudo dnf install xorg-x11-server-Xvfb xorg-x11-xauth xdotool ImageMagick openbox python3-pyside6
```

Opcjonalny natywny backend Wayland (eksperymentalny):

```bash
sudo dnf install sway wayvnc grim wtype python3-pyside6
```

Te polecenia należy uruchomić samemu na docelowej Fedorze; repozytorium i skrypt instalacyjny nie instalują pakietów ani nie nadają uprawnień samodzielnie. `openbox` jest opcjonalny technicznie, ale zalecany do zarządzania oknami.

Przy pierwszym uruchomieniu wystarczy `./scripts/run-local.sh tray`. Jeśli wolisz mieć logi daemona w terminalu, uruchom go osobno:

```bash
# Terminal 1: serwis lokalny
./scripts/run-local.sh daemon
```

```bash
# Terminal 2: ikona system tray i podgląd
./scripts/run-local.sh tray
```

Jeśli używasz Waybara lub innego paska, musi on udostępniać system tray (StatusNotifierItem). Na GNOME potrzebne może być rozszerzenie AppIndicator/KStatusNotifierItem. Bez tray hosta nadal dostępne jest CLI. Wersja Qt jest opcjonalna; core i MCP korzystają wyłącznie ze standardowej biblioteki Pythona 3.10+.

Daemon automatycznie uruchamia wirtualny workspace przy swoim starcie; możesz wyłączyć to parametrem `--no-autostart-workspace`. Wystarczy także uruchomić `./scripts/run-local.sh tray` — gdy daemon nie działa, tray spróbuje uruchomić go w tle. W menu wybierz **Grant agent access** dopiero gdy jesteś gotów udostępnić sesję. Jeśli workspace został ręcznie zatrzymany, wybierz **Start AI workspace**. Możesz otworzyć podgląd, zatrzymać AI, przejąć kontrolę lub odebrać dostęp. Na starcie workspace nie jest udostępniony agentowi.

### CLI (również bez trayu)

```bash
# Jeśli workspace już działa, zatrzymaj go przed zmianą backendu.
./scripts/run-local.sh cli start --backend x11 --width 1280 --height 800
# albo --backend wayland (wymaga sway, wayvnc, grim, wtype)
./scripts/run-local.sh cli status
./scripts/run-local.sh cli enable
./scripts/run-local.sh cli viewer-toggle   # gdy tray działa
./scripts/run-local.sh cli pause
./scripts/run-local.sh cli takeover
./scripts/run-local.sh cli launch browser # tylko podczas ręcznego takeover
./scripts/run-local.sh cli finish-takeover
./scripts/run-local.sh cli resume
./scripts/run-local.sh cli emergency-stop # odcina MCP, nie zamyka programów
./scripts/run-local.sh cli stop           # odcina MCP i zamyka sesję
```

`start --backend auto` preferuje natywny Wayland jeśli wszystkie jego wymagane programy są obecne, w przeciwnym razie wybiera Xvfb. Błąd startu pozostawia sesję zatrzymaną, nie przekierowuje wejścia na rzeczywisty pulpit. Xvfb jest osobnym serwerem X11 z losowym Xauthority; natywny Wayland korzysta z osobnego headless Sway i prywatnego gniazda RFB Unix (bez portu TCP). Żaden backend nie wymaga zmiany używanego na co dzień DE/WM.

### Podłączenie lokalnego agenta MCP (np. Codex)

Najpierw uruchom daemon i sesję oraz ręcznie włącz dostęp. Własny klient MCP powinien uruchamiać lokalny proces stdio:

```bash
codex mcp add computeruser -- /mnt/Projects/Repos/ComputerUser/scripts/run-local.sh mcp
```

Przykład konfiguracji `config.toml` dla zaufanego lokalnego klienta Codex:

```toml
[mcp_servers.computeruser]
command = "/mnt/Projects/Repos/ComputerUser/scripts/run-local.sh"
args = ["mcp"]
```

Inny lokalny klient MCP może użyć tej samej komendy jako transportu stdio. Serwer odczytuje prywatny token sesji przy każdym wywołaniu. Nie trzeba kopiować tokenu do konfiguracji ani publikować portu. Jeśli klient usuwa `XDG_RUNTIME_DIR` ze środowiska, aplikacja wykrywa bezpieczny katalog `/run/user/UID`. W razie używania niestandardowego katalogu runtime ustaw `COMPUTERUSER_RUNTIME_DIR` w środowisku daemona i klienta.

**To nie podłącza automatycznie ChatGPT w chmurze** do Twojego komputera. Lokalny klient musi mieć dostęp do tej samej maszyny i serwera MCP. Zdalna integracja wymagałaby odrębnego, autoryzowanego transportu; nie wystawiamy RPC do internetu w tej wersji.

Narzędzia MCP: `get_status`, `get_screenshot`, `mouse_move`, `mouse_click`, `mouse_drag`, `mouse_scroll`, `keyboard_type`, `keyboard_shortcut`, `open_application`, `request_user_takeover`, `request_approval`, `delegate_task`, `list_delegated_tasks`, `task_status`. Agent nie posiada narzędzi do włączania, wznawiania lub przyznawania sobie uprawnień. `get_screenshot` obsługuje opcjonalne `if_changed_since` z poprzednim SHA-256, aby nie przesyłać identycznych obrazów. Stan sesji i obraz są rozdzielone.

## Instalacja użytkownika i integracja Hyprland

Opcjonalnie utwórz wrappery w `~/.local/bin`, jednostkę `systemd --user`, launcher `~/.local/share/applications/computeruser.desktop` (lub XDG_DATA_HOME) i autostart trayu:

```bash
python3 scripts/install-local.py --autostart-tray --enable
```

Jeśli używasz Hyprland, możesz jednorazowo włączyć również dedykowany autostart trayu:

```bash
python3 scripts/install-local.py --autostart-tray --hyprland-autostart --enable
```

Przed włączeniem usługi zatrzymaj ręcznie uruchomionego daemona (Ctrl+C w jego terminalu) oraz zamknij stary tray. Opcjonalny przełącznik `--hyprland-autostart` dodaje oznaczony blok do istniejącego pliku `hyprland.lua` lub `hyprland.conf` i zachowuje jego kopię zapasową `.computeruser.bak`. Nie instaluje skrótów ani nie zmienia innych ustawień. Jeśli nie chcesz edycji konfiguracji, pomiń tę opcję. Skrypt nie nadpisuje różniących się wrapperów; bez jawnych opcji `--hyprland-autostart` lub `--hyprland-workspace` nie modyfikuje konfiguracji Hyprland/Waybara. Instalacja odwołuje się do aktualnego katalogu repozytorium; nie przenoś go bez reinstalacji wrapperów. Autostart zależy od tego, czy używana sesja uruchamia wpisy XDG Autostart. W Hyprland Lua można zamiast tej opcji użyć `hl.on("hyprland.start", function() hl.exec_cmd("computeruser-tray") end)`; legacy hyprlang używa `exec-once = computeruser-tray`.

Przykłady do ręcznego włączenia:

- `packaging/hyprland/computeruser.lua` — przykład autostartu i skrótów dla Lua.
- `packaging/hyprland/computeruser.conf` — skróty z klasyczną składnią Hyprland: Super+Shift+A/V przełącza podgląd, P pauzuje, C przejmuje kontrolę, Esc odcina agenta. W wersjach używających Lua zastosuj odpowiedniki `hl.bind`. Są to globalne skróty hosta, nie skróty wysyłane do wirtualnego pulpitu.
- `packaging/waybar/computeruser.jsonc` oraz `.css` — opcjonalny status AI na pasku. Sam tray wymaga modułu `tray`.
- Dla GNOME, KDE, Sway, Niri, i3, Xfce i pozostałych: przypisz skróty do tych samych komend `computeruserctl` w ustawieniach danego środowiska; wirtualne backendy nie zależą od hostowego WM.

Wyłączenie usługi: `systemctl --user disable --now computeruser.service`. Aby usunąć instalację użytkownika, usuń utworzone wrappery, plik jednostki, opcjonalny wpis autostart i oznaczony blok ComputerUser w konfiguracji Hyprland, potem wykonaj `systemctl --user daemon-reload`.

## Trwały profil przeglądarki (0.3.0)

Jeśli chcesz zachować dane przeglądarki AI (w tym logowania, jeżeli witryna
pozwala je zachować) nawet po zatrzymaniu workspace'u lub restarcie daemona,
włącz świadomie oddzielny profil:

```bash
python3 scripts/install-local.py --persistent-profile
```

Instalator tworzy wpis **ComputerUser** w menu aplikacji. Uruchomienie wpisu
otwiera workspace; gdy tray już działa, przywołuje go zamiast tworzyć drugą
instancję. Po aktualizacji do 0.3.0 zrestartuj wcześniej tray i usługę
`systemctl --user restart computeruser.service`. Restart zamknie stary,
tymczasowy pulpit i cofnie dostęp agenta; ponownie wybierz **Grant agent access**.

Profil jest przechowywany lokalnie w `~/.local/share/computeruser/browser-profiles/`
(lub w XDG_DATA_HOME), w katalogach 0700, rozdzielonych wg przeglądarki.
Nie kopiujemy żadnych danych z prywatnej przeglądarki hosta. Zwykłe pliki
HOME, gniazda, Xauthority i pozostałe dane wirtualnego pulpitu pozostają
tymczasowe. Domyślnie, bez opt-in, profile również nadal są tymczasowe.

LibreWolf domyślnie czyści ciasteczka przy zamknięciu. Aby zachować logowanie
do konkretnej witryny, przed logowaniem zaznacz w jej ikonę tarczy
`Always store cookies/data for this site` albo dodaj wyjątek w ustawieniach
prywatności. Nie wyłączamy automatycznie pozostałych zabezpieczeń przeglądarki.
Witryna nadal może wymagać ponownego logowania, np. po wygaśnięciu sesji.

Aby przestać używać trwałego profilu, usuń plik
`~/.config/computeruser/persistent-browser-profile` (lub w XDG_CONFIG_HOME)
przy zatrzymanym workspace i ponownie uruchom go. Dane profilu nie są wtedy
automatycznie usuwane; właściciel może je ręcznie usunąć po zamknięciu przeglądarki.
Odebranie uprawnień MCP nie wylogowuje witryn i nie usuwa zapisanych danych.

**Quit tray (workspace stays running)** zamyka sam interfejs bez okna
potwierdzenia. Daemon oraz aplikacje AI nadal działają. Aby zakończyć sesję,
wybierz wcześniej **Stop AI workspace**. Dostęp agenta można odebrać przez
**Revoke agent access**.

## Natywny workspace AI (0.2.x)

Na Hyprland tray automatycznie wykrywa compositor i otwiera swoją powierzchnię
w prawdziwym workspace `special:computeruser`. Aby zainstalować opcjonalne
reguły braku ramek i odstępów oraz skrót, wykonaj:

```bash
python3 scripts/install-local.py --hyprland-workspace
hyprctl reload
```

Instalator zachowuje kopię konfiguracji `.computeruser-workspace.bak`.
Jeśli masz już własny bind **Super+Shift+A**, sprawdź go przed dodaniem skrótu
lub wybierz inną kombinację w oznaczonym bloku konfiguracji. Przy aktualizacji
z 0.1.2 wystarczy zamknąć sam tray (potwierdzając, że AI może dalej pracować)
i uruchomić `~/.local/bin/computeruser-tray`; nie trzeba restartować daemona.

- **Super+Shift+A** lub pozycja **View AI workspace** otwiera natywny workspace;
  kolejny skrót go zamyka, nie zatrzymując AI ani otwartych aplikacji.
- Cały ekran zajmuje obraz wirtualnego pulpitu. Mały uchwyt **•••** u góry
  otwiera pływający pasek sterowania, który chowa się automatycznie.
- **Open windowed preview** w trayu pozwala wrócić do zwykłego okna podglądu.
- Na pozostałych WM/DE, albo gdy natywna integracja nie może otworzyć workspace,
  tray otwiera bezramkowy pełny ekran. Skrót można przypisać do
  `computeruserctl viewer-toggle`. Ustawienie
  `COMPUTERUSER_NATIVE_WORKSPACE=0` wymusza ten fallback także w Hyprland.
- Ukryty natywny workspace nie pobiera nowych klatek; agent dalej pracuje.
  Obraz może mieć niewielkie czarne pasy, jeśli proporcje wirtualnego
  pulpitu i monitora się różnią.

Od 0.2.1 skrót `computeruserctl viewer-toggle` budzi tray bezpośrednio
przez prywatny lokalny FIFO i notyfikację Qt, bez czekania na odpytywanie daemona.
W razie braku nowego trayu CLI korzysta ze starszego mechanizmu licznika w daemonie.
Natywny adapter nie ustawia ponownie pełnego ekranu przy każdym przełączeniu,
jeżeli okno jest już pełnoekranowe. Po aktualizacji zrestartuj tylko tray;
nie trzeba zmieniać bindu. Czas pierwszego otwarcia oraz animacja compositor'a
nadal zależą od środowiska.

Natywny workspace jest warstwą prezentacji istniejącego, oddzielnego pulpitu,
nie przenosi przeglądarki ani innych aplikacji AI na fizyczną sesję hosta.
Polecenia Hyprland są wykonywane wyłącznie przez lokalny tray i dotyczą jego
własnego okna. MCP nadal nie ma dostępu do hostowego sterowania.

## Podgląd i wydajność (od 0.1.2)

Podgląd ma kompaktowy pasek 36 px z przyciskami sterowania, pauzy i pełnego ekranu. Nie wpływa on na rozdzielczość samego pulpitu. Niebieski zaokrąglony kursor z poświatą jest rysowany lokalnie, bez etykiety, i nie stanowi części obrazów przekazywanych AI. Zdarzenia ruchu, kliknięcia i przeciągnięcia biegną do podglądu razem z klatkami, a animacje są interpolowane osobno (timer 16 ms, niezależny od szybkości screenshotów). Kliknięcie powoduje krótki efekt skali oraz puls. Przeciąganie zachowuje płynną animację i zmianę skali, ale bez rysowania śladu. Kursor to krótki niebieski grot z czarnym obrysem. Backend Xvfb udostępnia prywatny bufor XWD bezpośrednio lokalnemu trayowi: bez ImageMagick, PNG, base64 ani blokowania kolejki wejścia dla każdej klatki. Podgląd dąży do ok. 30 FPS, pomijając identyczne klatki, a ruch/kliknięcia agenta pozostają animowane lokalnie. Gdy format bufora nie jest obsługiwany lub backend to Wayland, automatycznie używany jest bezpieczny fallback PNG z osobną kolejką wejścia. Xvfb obsługuje też ręczne wciśnięcie/przesuwanie/zwolnienie przycisku na żywo. Realna płynność zależy od konfiguracji i obciążenia systemu; nowy szybki backend wymaga testu po restarcie na docelowym komputerze.

## Ręczne logowanie i przekazywanie zadań

1. Agent wywołuje `request_user_takeover` z powodem (np. „zaloguj się do serwisu”).
2. Daemon przełącza się na `takeover`, blokuje nowe wejście i zrzuty ekranu dla MCP; tray powiadamia użytkownika.
3. Otwórz podgląd. Tylko lokalny użytkownik może teraz wysyłać kliknięcia i znaki do wirtualnego pulpitu.
4. Zakończ takeover. Stan pozostaje `paused`; dopiero **Resume agent** wznowi dostęp.

`request_approval` zawiesza agenta, przedstawia opis wrażliwej czynności w trayu i wymaga decyzji oraz jawnego wznowienia; przez CLI można użyć `computeruserctl resolve-approval ID approved` (lub `rejected`). Jest to mechanizm współpracy z agentem, a nie automatyczny wykrywacz zakupów czy publikacji.

`delegate_task` tworzy lokalną kolejkę zadań, dostępną w trayu lub `computeruserctl tasks`. Inny zaufany klient może odczytać `list_delegated_tasks`. Zadania można ręcznie oznaczyć jako wykonane lub odrzucone. Kolejka nie uruchamia automatycznie modelu w chmurze. Nie umieszczaj w niej haseł ani kodów MFA.

## Granice bezpieczeństwa

- Prywatne gniazdo Unix o uprawnieniach 0600, katalog runtime 0700, sprawdzanie lokalnego UID i losowy token sesji w pliku 0600.
- Wymagane ręczne nadanie dostępu, pauza, takeover, odcięcie tokenu i zatrzymanie pulpitu. Już dostarczonych screenshotów nie można cofnąć.
- Osobny ekran, środowisko HOME/XDG i profile przeglądarek; brak przekazywania hostowych socketów Wayland, D-Bus i SSH.
- Żadnego publicznego portu, wykonywania dowolnych poleceń powłoki z MCP ani automatycznego uruchamiania AI przy logowaniu. Daemon oraz pusty wirtualny workspace mogą uruchamiać się automatycznie, lecz dostęp agenta nadal wymaga ręcznego przyznania.
- Lokalny CLI i tray mają uprawnienia właściciela sesji. Token nie chroni przed złośliwym procesem działającym z tym samym UID ani agentem mającym osobny dostęp do hostowej powłoki.
- **To nie jest pełny sandbox systemowy.** Aplikacje uruchomione przez ComputerUser nadal działają jako użytkownik systemu; mogą mieć dostęp do plików przez bezwzględne ścieżki, sieci i mechanizmów danego programu. Nie używaj nieufnych agentów do pracy z wrażliwymi danymi. Do rygorystycznej izolacji potrzebny jest odrębny użytkownik/container/VM, z polityką plików i sieci.
- Zakończenie sesji usuwa tymczasowy pulpit i standardowo tymczasowy profil. Po jawnej aktywacji trwałego profilu przeglądarki jej dane pozostają na dysku. Nie gwarantujemy bezpiecznego nadpisania danych przy usuwaniu ani utrzymania sesji logowania przez konkretną witrynę. 
- Awaryjne odcięcie blokuje kolejne żądania MCP po zakończeniu bieżącej, ograniczonej czasowo operacji. Nie cofa skutków wcześniej wykonanych kliknięć. Zakupy i publikowanie wymagają świadomego nadzoru; model nie rozpoznaje automatycznie wszystkich wrażliwych operacji.

## Testy i stan projektu

```bash
python3 -m unittest discover -s tests -v
```

Testy jednostkowe obejmują protokół MCP, stan i uprawnienia daemona, prywatny token, blokadę screenshotów podczas takeover, kolejkę zadań, backendy z mockami oraz mapowanie pozycji w podglądzie. W środowisku deweloperskim nie ma zainstalowanych Xvfb/xdotool ani sway/wayvnc; dodatkowo sandbox nie pozwala na bind gniazda Unix. Dlatego nie został wykonany test end-to-end rzeczywistych sesji graficznych ani rzeczywistego trayu/Waybara. Podgląd Qt przetestowano offscreen na danych testowych.

Zobacz [ROADMAP.md](docs/ROADMAP.md) dla pozostałych etapów i ograniczeń implementacji.
