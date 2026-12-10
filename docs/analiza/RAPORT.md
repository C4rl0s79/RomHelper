# Audyt funkcjonalny i architektoniczny: ROM Helper (`chd_buddy`)

**Data analizy:** 2026-12-10  
**Commit Git:** `ba935af` (z lokalnymi zmianami w `.gitattributes`, `.gitignore` oraz nieśledzonymi plikami m.in. w `tests/`, `report_states/`, `CLI_HANDOFF.md`, `CLAUDE.md`, `romhelper-refactor.patch`)  
**Wersja w kodzie:** `0.7.10` (`chd_buddy/__init__.py:1`, `pyproject.toml:7`)  
**Metoda:** wyłącznie analiza statyczna kodu, manifestów, konfiguracji budowania i testów (aplikacja, testy i skrypty NIE były uruchamiane).

---

## 1. Streszczenie wykonawcze

**ROM Helper** (wewnętrznie pakiet Pythona `chd_buddy`, dawniej *CHD Buddy*) to desktopowo-konsolowe narzędzie do audytu, porządkowania, konwersji i naprawy kolekcji obrazów gier (ROM-ów kartridżowych i obrazów płyt CD/DVD) względem plików **DAT** (Redump, No-Intro, 1G1R/Retool, MAME, FinalBurn Neo). Program działa w modelu zbliżonym do **RomVaulta**, ale jest zoptymalizowany pod duże kolekcje na dyskach sieciowych (**NAS/SMB**), obsługuje natywnie kontenery **CHD**, **RVZ**, **ZIP** (w tym bitowo deterministyczny **TorrentZip**) i **7z** oraz utrzymuje jedną fizyczną kopię gry z **hardlinkami** (lub awaryjnie symlinkami) dla podrzędnych zestawów DAT.

Użytkownik podaje na wejściu katalog plików `.dat` (`dat_root`), katalog docelowy kolekcji (`rom_root`), katalog(i) na pliki nieposortowane (`ToSort`) oraz opcjonalnie katalog emulatorów (`emulators_dir`) i BIOS-ów (`bios_dir`). W wyniku otrzymuje trwały indeks sum kontrolnych (`chd_buddy_index.sqlite3`), raport kompletności per DAT i per gra (kolorowane drzewo w GUI lub tekst/CSV w CLI), uporządkowaną i zweryfikowaną kolekcję plików (z konwersją np. do CHD/RVZ/ZIP i deduplikacją hardlinkami), a także opcjonalne dodatki: playlisty `.m3u`, ikony `.ico`, skróty `.lnk`/`.desktop`, zainstalowane BIOS-y i zaktualizowane emulatory.

**Ogólna ocena gotowości:** Główny rdzeń aplikacji (indeksowanie, dopasowanie DAT, dwuetapowa naprawa z podglądem, konwersja CHD/RVZ/ZIP, odbudowa złych CHD wg `cues`, odporność na rozłączenie NAS, RAM-dysk, lokalny cache SQLite) jest **zaawansowany, spójny architektonicznie i szeroko pokryty testami** (67 plików testowych w `tests/`). Analiza statyczna ujawniła jednak **konkretne usterki i niedomknięcia przed wydaniem**, w tym: błąd importu przy bezpośrednim uruchomieniu `chd_buddy/main.py`, błąd parametrów auto-UAC (`relaunch_as_admin`) dla zamrożonego `.exe`, globalne ograniczenie `QThreadPool` do 1 wątku po otwarciu „Klasycznego narzędzia CHD”, niepodłączoną kontrolkę poziomu naprawy `cmb_fix` w głównym pasku GUI oraz kilka rozbieżności między CLI/README a implementacją.

---

## 2. Konkretny scenariusz użycia (wyprowadzony z kodu)

Scenariusz dla gracza/kolekcjonera z kolekcją na NAS (`Z:\ROMS`, `Z:\ToSort`) i plikami DAT (`Z:\DAT`):

1. **Start GUI:** Użytkownik uruchamia `ROM Helper.exe` (lub `chd-buddy-suite` / `python -m chd_buddy.main`). `chd_buddy/main.py:137-185` instaluje obsługę crashy (`chd_buddy_crash.log`), ładuje `chd_buddy_settings.json` (`core/settings.py:182-198`), ustawia język (`core/i18n.py:21-24`), a na Windows przy domyślnym `auto_elevate=True` (`core/settings.py:137`) prosi o UAC (`main.py:95-114`). Następnie otwiera `SuiteWindow` (`ui/suite_window.py:77-140`), w tle uruchamia RAM-dysk (`_init_ramdisk`, `suite_window.py:230-251`) i wczytuje zapisany snapshot drzewa DAT z `chd_buddy_cache.sqlite3` (`_startup_load`, `suite_window.py:141-177`).
2. **Konfiguracja ścieżek:** Na zakładce **Kolekcja (DAT)** użytkownik wskazuje `Katalog DAT-ów`, `Katalog ROM-ów` i `ToSort (nieznane)` (albo jeden katalog `Warsztat`, który automatycznie wykrywa podkatalogi przez `Settings.apply_workspace`, `core/settings.py:211-238`).
3. **Skan i raport:** Kliknięcie **🔍 Skanuj i raportuj** (`suite_window.py:2342-2661`) wywołuje `DatStore.discover` (`core/datstore.py`), nakłada reguły z `_reguly.json` (`core/dirrules.py`), skanuje przyrostowo włączone katalogi platform i `ToSort` przez `FileIndex` (`core/fileindex.py`), sonduje nieznane CHD (`_deep_probe_gui`, `ui/suite_workers.py:135`), dopasowuje pliki po sumach (`match_reports`, `core/matcher.py`) i zapisuje wynik w `chd_buddy_cache.sqlite3`. Drzewo pokazuje per DAT liczby: `gier | komplet | do naprawy | brak`.
4. **Podgląd i naprawa:** Użytkownik klika **🔎 Znajdź naprawy** (`_collection_fix(dry=True)`, `suite_window.py:2983`), co uruchamia `repair_collection` (`core/repair.py:89-537`) w trybie `dry=True` bez modyfikacji dysku. Po obejrzeniu planu klika **🔧 Napraw (wykonaj)**:
   - **Etap 1/2 (`repair.py:277-343`):** szybkie operacje na wszystkich katalogach (hardlinki dziecko→rodzic, przeniesienia, zmiany nazw, wypakowania z weryfikacją SHA-1, czyszczenie zbędnych archiwów i osieroconych `.cue` w `ToSort`).
   - **Etap 2/2 (`repair.py:344-537`):** wolne operacje katalog po katalogu — konwersja na RAM-dysku (`convert_from_source` / `convert_reports` w `core/convert.py`: kartridż→TorrentZip, płyta→CHD, GC/Wii→RVZ z weryfikacją round-trip / `DolphinTool verify`), odbudowa CHD o złym kontenerze/układzie torów (`core/chdrebuild.py`), przenoszenie nieznanych do `ToSort`, globalny dedup hardlinkami i usuwanie pustych katalogów (`core/prune.py`).
5. **Wynik:** Kolekcja w `rom_root` ma kanoniczne nazwy i formaty zgodne z DAT, podrzędne zestawy (np. 1G1R) są podlinkowane hardlinkami bez duplikacji danych, operację można przerwać w dowolnym momencie i wznowić, a pełny log trafia do `logs/<operacja>_<data>.log`.

---

## 3. Struktura projektu, technologie i punkty wejścia

### 3.1. Mapa katalogów i zależności

- **Język i runtime:** Python `>=3.11` (`pyproject.toml:10`). Rdzeń i CLI nie wymagają zewnętrznych bibliotek (`dependencies = []`, `pyproject.toml:13`).
- **Zależności opcjonalne (`pyproject.toml:15-20`, `requirements.txt`):**
  - `gui`: `PySide6>=6.6`
  - `archives`: `py7zr>=0.21` (obsługa `.7z`)
  - `icons`: `Pillow>=10.0` (generowanie `.ico`)
  - `updater`: `requests>=2.31` (aktualizator emulatorów)
  - `dev`: `pytest>=8.0`, `ruff>=0.6`
- **Główne katalogi w repozytorium:**
  - `chd_buddy/` — główny pakiet: punkty wejścia (`main.py`, `suite.py`, `cli.py`), natywna biblioteka `bin/chd_zlib1.dll` (klasyczny zlib 1.3.2 mingw dla bitowej zgodności TorrentZip z RomVaultem), logika domenowa `core/` (44 moduły) i interfejs `ui/` (13 modułów).
  - `packaging/linux/` — skrypty instalacyjne i uruchomieniowe dla Linuksa (`install.sh`, `run.sh`, `cli.sh`, `requirements-linux.txt`, `DEPS.md`).
  - `assets/` — ikona aplikacji `icon.ico` (brak pliku `.png`).
  - `tools/` — skrypt audytu I/O `audit_planning_io.py` (profilowanie wywołań systemu plików podczas planowania `dry_run` na kopii bazy).
  - `tests/` — 67 plików testów jednostkowych i integracyjnych (`pytest`).
  - `.github/workflows/ci.yml` — CI na `ubuntu-latest` i `windows-latest` dla Pythona 3.11 i 3.12 (`ruff check` + `pytest -v`).
  - Pliki dystrybucyjne i pomocnicze w korzeniu: `chd_buddy.spec` (PyInstaller → `dist/ROM Helper.exe`), `build_linux.ps1` (buduje `dist/chd_buddy-<ver>-linux.zip`), `bios_manifest.json` (domyślny manifest BIOS-ów).

### 3.2. Punkty wejścia i różnice startu (źródła vs pakiet)

| Punkt wejścia | Jak uruchomić | Cel w kodzie | Uwagi |
|---|---|---|---|
| **GUI (główny)** | `chd-buddy-gui`, `chd-buddy-suite`, `python -m chd_buddy.main`, `ROM Helper.exe`, `./run.sh` | `chd_buddy/main.py:137` (`main`) → `SuiteWindow` | Wspólna ścieżka startu (`pyproject.toml:26-29`). |
| **GUI (alias modułu)** | `python -m chd_buddy.suite` | `chd_buddy/suite.py:24` → `chd_buddy.main:main` | Cienka delegacja do `main.py`. |
| **GUI (klasyczne narzędzie CHD)** | Menu *Narzędzia → Klasyczne narzędzie CHD…* w `SuiteWindow` | `ui/suite_window.py:893` → `ui/main_window.py:123` (`MainWindow`) | Nie jest osobnym punktem startowym; otwierane jako okno pomocnicze. |
| **CLI (headless)** | `chd-buddy <komenda>`, `python -m chd_buddy.cli`, `./cli.sh` | `chd_buddy/cli.py:687` (`main`) | 13 podkomend (nie uruchamia GUI ani auto-UAC). |
| **Narzędzie deweloperskie** | `python tools/audit_planning_io.py --out <dir>` | `tools/audit_planning_io.py:1-312` | Audyt liczby wywołań FS na NAS podczas `dry_run`. |

**Przebieg uruchomienia GUI (`chd_buddy/main.py:137-207`):**
1. `_install_crash_handlers()` (`main.py:42-92`) — włącza `faulthandler`, `sys.excepthook`, `threading.excepthook` z zapisem do `chd_buddy_crash.log`.
2. `_sweep_stale_mei()` (`main.py:117-134`) — **tylko w buildzie PyInstaller (`sys.frozen`)**: sprząta osierocone katalogi `_MEI*` w `%TEMP%`.
3. `Settings.load()` (`core/settings.py:182-198`) — wczytuje `chd_buddy_settings.json` z katalogu bazowego (`app_base_dir()`).
4. `i18n.set_language(settings.language)` (`core/i18n.py:21-24`).
5. `_maybe_elevate(settings)` (`main.py:95-114`) — na Windows, gdy `auto_elevate=True` i brak `--no-elevate` i proces nie jest adminem, wywołuje `relaunch_as_admin()` (`core/elevate.py:80-105`) i kończy pierwotny proces kodem 0.
6. Inicjalizacja `QApplication` (`main.py:179-184`), instalacja `qInstallMessageHandler` (logowanie komunikatów Qt do `chd_buddy_crash.log`), utworzenie i wyświetlenie `SuiteWindow(settings)`.
7. Zadania startowe w tle (`SuiteWindow.__init__`, `suite_window.py:131-139`): timer 50 ms → `_init_ramdisk()` (ImDisk lub `/dev/shm`), timer 150 ms → `_startup_load()` (szybkie odtworzenie drzewa ze snapshotu SQLite + wątek daemon `dat-games` doczytujący gry z cache).
8. Zakończenie (`SuiteWindow.closeEvent`, `suite_window.py:292-345` + `main.py:186-207`): zapis geometrii i zwiniętych grup, sygnalizacja `cancel_event`, oczekiwanie do 3 s na pulę wątków, usunięcie RAM-dysku, `close_all_connections(checkpoint=True)`, `run_shutdown_sequence()`, dołączenie wątków nie-daemon (timeout 1,5 s) i w razie wiszących wątków twarde `os._exit(rc)`.

**Różnice między startem ze źródeł a gotowym pakietem (`ROM Helper.exe` / paczka Linux):**
- **Katalog bazowy (`core/settings.py:21-26`):** w buildzie `sys.frozen` jest to katalog z `ROM Helper.exe` (tryb portable); ze źródeł to korzeń repozytorium (`parents[2]`).
- **Klasyczny `zlib` (`core/torrentzip.py:82-99`):** `chd_buddy.spec:18` pakuje `chd_buddy/bin/chd_zlib1.dll` do `_MEIPASS`; na Linuksie moduł szuka `libchd_zlib.so.1` lub systemowego `libz.so.1`.
- **Sprzątanie `_MEI*` (`main.py:117-134`):** aktywne wyłącznie przy `sys.frozen=True`.
- **Konsola (`chd_buddy.spec:39`):** `ROM Helper.exe` budowane jest z `console=False` (brak dostępu do CLI w samym `.exe`; CLI wymaga Pythona lub paczki linuksowej `./cli.sh`).
- **Paczka linuksowa (`build_linux.ps1`, `packaging/linux/install.sh`):** zawiera źródła (bez binarki), tworzy `.venv` i instaluje `requirements-linux.txt`; konwertuje końce linii `.sh` na LF i nadaje uprawnienia `0755`.

---

## 4. Tabela funkcji (stan faktyczny w kodzie)

| Funkcja | Jak ją uruchomić | Co robi krok po kroku | Wynik / efekt uboczny | Status | Dowód w kodzie |
|---|---|---|---|---|---|
| **Szybki start ze snapshotu i wczytanie DAT-ów** | Auto przy starcie lub przycisk **📋 Wczytaj DAT-y** | Odczytuje `collection_snapshot` + `report_states` z `chd_buddy_cache.sqlite3`; przy braku lub kliknięciu „Wczytaj DAT-y” skanuje `dat_root` (`DatStore.discover`), nakłada `_reguly.json` i zapisuje snapshot. | Drzewo DAT-ów w lewym panelu; zapis cache w `chd_buddy_cache.sqlite3`. | Gotowe w kodzie | `ui/suite_window.py:141-204`, `1792-1865`; `core/datstore.py`; `core/snapshot.py`; `core/viewdata.py` |
| **Skan kolekcji i raport DAT** | GUI: **🔍 Skanuj i raportuj**; CLI: `chd-buddy report --dats ... --roms ...` | Wykrywa katalogi włączonych platform i foldery-sieroty, skanuje przyrostowo do `FileIndex` (równoległe hashowanie wg nośnika NAS/SSD/HDD), sonduje CHD (`chdman info` + głęboka ekstrakcja), dopasowuje po SHA-1/MD5/CRC32 i buduje raport. | Aktualizacja `chd_buddy_index.sqlite3` i `chd_buddy_cache.sqlite3`; kolorowe drzewo + 3-panelowy widok DAT/Gry/Pliki. W GUI może przenieść zbyt duże obce pliki do `ToSort` na tym samym woluminie (`oversize_to`). | Gotowe w kodzie (w CLI `--scan-level full` nie uruchamia głębokiej ekstrakcji CHD) | `ui/suite_window.py:2342-2662`; `core/fileindex.py`; `core/matcher.py`; `cli.py:326-359` |
| **Wymuszony pełny re-skan katalogu** | GUI: **🔄 Wymuś pełny skan katalogu…** lub PPM na DAT/ToSort | Przelicza sumy wszystkich plików we wskazanym katalogu z pominięciem cache `(size, mtime)`. | Zaktualizowane sumy w `chd_buddy_index.sqlite3`. | Gotowe w kodzie | `ui/suite_window.py:2146-2195` |
| **Podgląd i dwuetapowa naprawa kolekcji** | GUI: **🔎 Znajdź naprawy** (`dry=True`) → **🔧 Napraw (wykonaj)** (`dry=False`) | **Etap 1:** sprzątanie pozostałości obok CHD, szybkie przeniesienia/zmiany nazw/hardlinki/wypakowania, czyszczenie zbędnych archiwów i osieroconych `.cue` w `ToSort`. **Etap 2:** konwersje (ZIP/TorrentZip, CHD, RVZ) w potoku pobierz→konwertuj→wyślij na RAM-dysku, odbudowa złych CHD, sprzątanie nieznanych do `ToSort`, globalny dedup hardlinkami i usuwanie pustych drzew. | Modyfikuje pliki w `rom_root` i `ToSort`, tworzy hardlinki/symlinki, zapisuje stan w SQLite i log w `logs/`. | Gotowe w kodzie (kontrolka `cmb_fix` w pasku nie jest podłączona) | `ui/suite_window.py:2983-3148`; `core/repair.py:89-537`; `core/rebuilder.py`; `core/convert.py`; `core/prune.py` |
| **Naprawa kolekcji w CLI (`rebuild`)** | `chd-buddy rebuild --dats ... --roms ... [--yes]` | Odkrywa DAT-y, skanuje źródła, dopasowuje i uruchamia bezpośrednio `Rebuilder.run()` (bez `repair_collection`). | Przenosi/przemianowuje/linkuje pliki (bez konwersji formatów i odbudowy CHD). | Częściowe względem GUI | `chd_buddy/cli.py:362-396` |
| **Odbudowa kanonicznych CHD wg `cues`** | GUI: **🔧 Odbuduj CHD wg cue** (oraz automatycznie w Etapie 2 naprawy z włączoną konwersją) | Sprawdza układ torów CHD względem DAT, wypakowuje (`extractcd -sb`), tnie sklejone BIN-y wg rozmiarów DAT, weryfikuje SHA-1 torów, dobiera `.cue` z `dat_root/cues` (`CueLibrary`), tworzy kanoniczny CHD + round-trip i podmienia atomowo. | Podmienia niekanoniczne pliki `.chd` i aktualizuje indeks. | Gotowe w kodzie (warunkowe: wymaga `chdman` i paczek cue) | `ui/suite_window.py:2077-2145`; `core/chdrebuild.py`; `core/cuelib.py` |
| **Hierarchia DAT-ów, reguły i kolejność katalogów** | GUI: **⚙ Zależności DAT-ów…**, **⚙ Ustawienia DAT-a…**, PPM na katalogu/DAT-ach, `Ctrl+↑`/`Ctrl+↓`, menu *Narzędzia → Ustawienia globalne…* | Edytuje kaskadowe reguły (`format`, `naming`, `arcade_format`, `skip`, `rom_root`, `platform`, `role`, `prefer_translations`) oraz priorytet rodzic→dzieci. | Zapisuje `_reguly.json`, `_priorytet.txt` i `_kolejnosc.json` w `dat_root`. | Gotowe w kodzie | `ui/hierarchy_dialog.py`; `ui/dat_settings_dialog.py`; `ui/folder_settings_dialog.py`; `ui/multi_dat_settings_dialog.py`; `core/dirrules.py`; `core/folder_order.py`; `core/hierarchy.py` |
| **Tłumaczenia fanowskie (podmiana i cofnięcie)** | GUI: PPM na grze → **🌐 Podmień na tłumaczenie…** / **🌐 Podmień plik ręcznie…** / **↩ Cofnij podmianę**; filtr `Język:` | Indeksuje warianty z DAT-ów o roli `translations`, przenosi oryginał do `ToSort/translated/<DAT>/`, wstawia link/plik tłumaczenia w slot kanoniczny i zapisuje wybór w `translations.json`. | Przenosi oryginał do `ToSort/translated/`, tworzy link/plik, zapisuje `rom_root/translations.json`. | Częściowe (V1: wyłącznie gry jednoplikowe) | `ui/suite_window.py:1456-1645`; `core/translations.py:1-585` |
| **Aktualizacja gry do nowszego zrzutu** | GUI: PPM na grze → **⬆ Aktualizuj z nowszej wersji…** | Wybiera nowe pliki/katalog, liczy sumy, przenosi starą wersję do `ToSort`, kopiuje nową i celowo podmienia `<rom>` w pliku `.dat` (z kopią `.bak`). | Modyfikuje pliki gry i edytuje plik `.dat` użytkownika! | Gotowe w kodzie | `ui/suite_window.py:1647-1785`; `core/update_game.py:1-245` |
| **Eksport list raportu** | GUI: **📄 Eksport list…** | Zapisuje 3 pliki tekstowe (`have`, `do_naprawy`, `brak`) z ostatniego raportu. | Tworzy 3 pliki `.txt` w `<baza>/logs/`. | Gotowe w kodzie | `ui/suite_window.py:433-489` |
| **Klasyczne narzędzie CHD (audyt/konwersja/rekompresja/retype/deepcheck)** | GUI: *Narzędzia → Klasyczne narzędzie CHD…*; CLI: `info`, `audit`, `fix`, `convert` | Sekwencyjna kolejka z drag&drop: audyt typu nośnika (DVD-jako-CD), rekompresja `chdman copy`, `retype` z walidacją round-trip i bramką DAT/kwarantanną, `deepcheck` (5 strategii ekstrakcji). | Tworzy/podmienia `.chd`, opcjonalnie kasuje źródła lub przenosi do kwarantanny; zapis CSV w CLI `audit`. | Gotowe w kodzie (bug w `MainWindow`: ogranicza globalny `QThreadPool` do 1 wątku) | `ui/main_window.py`; `ui/worker.py`; `ui/settings_dialog.py`; `core/audit.py`; `core/fixer.py`; `core/deepcheck.py`; `cli.py:45-183` |
| **Indeks i wyszukiwanie duplikatów** | GUI: zakładka **Indeks**; CLI: `index`, `dupes` | Skan przyrostowy wskazanych katalogów i raportowanie grup o tym samym SHA-1. | Aktualizuje `chd_buddy_index.sqlite3`, wypisuje duplikaty. | Gotowe w kodzie (nieaktualny komunikat o nieistniejącej komendzie `dedup`) | `ui/tabs_tools.py:35-160`; `cli.py:192-243` |
| **Ikony `.ico`, skróty `.lnk`/`.desktop`, playlisty `.m3u`** | GUI: zakładka **Ikony i skróty** (oraz PPM na grze/DAT); CLI: `icons`, `shortcuts`, `m3u` | Pobiera grafiki (Libretro, SteamGridDB; w `IconPickDialog` także IGDB i TheGamesDB) i konwertuje Pillowem do `.ico`; generuje skróty `.lnk` (PowerShell/COM) lub `.desktop` (Linux) z wykrywaniem emulatorów i rdzeni RetroArch; tworzy `.m3u` dla gier wielopłytowych. | Zapisuje `.ico`, `.lnk`/`.desktop`, `.m3u`; ruch HTTP do API grafik. | Gotowe w kodzie (warunkowe: wymaga `Pillow`, kluczy API dla fallbacków; batch nie używa IGDB/TGDB) | `ui/tabs_tools.py:164-362`; `ui/icon_picker.py`; `core/icons.py`; `core/shortcuts.py`; `core/playlists.py`; `cli.py:443-512` |
| **Menedżer BIOS-ów** | GUI: zakładka **BIOS**; CLI: `bios` | Skanuje katalog BIOS-ów (także wnętrza `.zip`/`.7z`) po MD5/wzorcu, instaluje do katalogów emulatorów wg `bios_manifest.json` lub eksportuje; importuje hashe z libretro `System.dat`. | Kopiuje/pakuje pliki BIOS do katalogów emulatorów; modyfikuje `bios_manifest.json`. | Gotowe w kodzie | `ui/tabs_tools.py:365-434`; `core/bios.py`; `cli.py:399-418` |
| **Aktualizator emulatorów** | GUI: zakładka **Aktualizacje**; CLI: `update` | Sprawdza wersje 20 emulatorów (GitHub Releases, Dolphin CDN, Libretro Buildbot, Eden), pobiera archiwa i rozpakowuje z ochroną configów/save'ów (`preserve`). | Nadpisuje binarki w `emulators_dir`, zapisuje `emu_versions.json`, ruch HTTP. | Warunkowe (tylko Windows — wzorce assetów wskazują binarki Windows; wymaga `requests` i 7-Zip dla `.7z`) | `ui/tabs_tools.py:437-544`; `core/updater.py`; `cli.py:421-440` |
| **Mirror drzewa ROM-ów symlinkami** | CLI: `chd-buddy mirror <src> <dst>` | Tworzy i synchronizuje drzewo symlinków (np. serwer → RetroBat) z wykluczeniem `images,manuals,videos`; usuwa wyłącznie reparse pointy. | Tworzy/usuwa symlinki w katalogu docelowym. | Gotowe w kodzie (tylko CLI; brak w GUI) | `chd_buddy/cli.py:246-263`; `core/linker.py:240-462` |
| **RAM-dysk na operacje tymczasowe** | Auto przy starcie GUI; konfiguracja w *Narzędzia → RAM dysk…* | Windows: tworzy/ponownie używa dysk ImDisk (domyślnie `R:`, 40 GB), usuwa przy wyjściu. Linux: katalog sesyjny w `/dev/shm` (lub `ROMHELPER_RAMDISK_DIR`). | Montuje/odmontowuje wolumin RAM lub tworzy katalog w `/dev/shm`. | Warunkowe (Windows: wymaga ImDisk + UAC; Linux: `/dev/shm`) | `ui/suite_window.py:230-251, 334-339, 725-788`; `core/ramdisk.py`; `core/scratch.py` |
| **Strażnik NAS (`netguard`) i strażnik ciszy (`watchdog`)** | Automatycznie w każdym zadaniu `SuiteWindow._run` | Wykrywa błędy sieciowe SMB (`NET_WINERR`), wstrzymuje operację do powrotu woluminu i blokuje uśpienie systemu; po 20 s ciszy loguje stos wątku. | Pauzuje/wznawia operacje I/O, loguje diagnostykę. | Gotowe w kodzie (głównie Windows SMB `winerror`) | `ui/suite_window.py:556-615`; `core/netguard.py`; `core/watchdog.py` |
| **Dwujęzyczność UI (PL/EN)** | Menu *Narzędzia → Język / Language…* | Słownik `_EN` w `core/i18n.py` (polski jako klucz), zmiana po restarcie. | Zapis `language` w `chd_buddy_settings.json`. | Gotowe w kodzie (częściowo nieprzetłumaczone logi i część napisów CLI/dialogów) | `core/i18n.py`; `ui/suite_window.py:857-892` |

---

## 5. Mapa modułów i odpowiedzialności

### 5.1. Warstwa uruchomienia i CLI
- `chd_buddy/main.py` — główny punkt wejścia GUI: crash handler (`faulthandler` + `chd_buddy_crash.log`), sprzątanie `_MEI*`, ładowanie `Settings`, `i18n`, auto-UAC (`elevate`), uruchomienie `SuiteWindow`, bezpieczne zamykanie SQLite i wątków.
- `chd_buddy/suite.py` — cienki alias delegujący do `chd_buddy/main.py:main`.
- `chd_buddy/cli.py` — parser `argparse` dla 13 podkomend (`info`, `audit`, `fix`, `convert`, `index`, `dupes`, `mirror`, `report`, `rebuild`, `bios`, `update`, `m3u`, `icons`, `shortcuts`). Wywołuje bezpośrednio moduły `core/*`.

### 5.2. Warstwa interfejsu użytkownika (`chd_buddy/ui/`)
- `suite_window.py` — główne okno `SuiteWindow` (zakładka **Kolekcja (DAT)**, menu **Narzędzia**, buforowanie i zapis logów, koordynacja zadań przez `_run` + `netguard` + `watchdog` + `gcpause`, 3-panelowe drzewo DAT/Gry/Pliki, obsługa tłumaczeń i aktualizacji gry). Dziedziczy z `ToolsTabsMixin`.
- `tabs_tools.py` — `ToolsTabsMixin`: implementuje 4 zakładki narzędziowe (**Indeks**, **Ikony i skróty**, **BIOS**, **Aktualizacje**).
- `suite_workers.py` — `FnWorker` (`QRunnable`), sygnały postępu/slotów, `_PathRow`, wspólna funkcja `scan_paths` oraz `_deep_probe_gui`.
- `progress_dialog.py` — modeless okno postępu z dwoma paskami (ogólny i szczegółowy/sloty), statusem dostępności NAS, logiem na żywo i przyciskiem *Przerwij*.
- `main_window.py` + `worker.py` + `settings_dialog.py` — „Klasyczne narzędzie CHD” (`MainWindow` z drag&drop i tabelą zadań `JobTableModel`, `JobWorker`, dialog ustawień ścieżek `chdman`/`7-Zip`/kompresji/DAT).
- Dialogi konfiguracji kolekcji i grafik: `dat_settings_dialog.py`, `folder_settings_dialog.py`, `multi_dat_settings_dialog.py`, `hierarchy_dialog.py`, `icon_picker.py`.

### 5.3. Warstwa rdzenia — kolekcja, indeks i dopasowanie (`chd_buddy/core/`)
- `settings.py`, `paths.py`, `db.py`, `fileops.py`, `storage.py`, `diag.py`, `gcpause.py`, `i18n.py` — fundamenty: przenośna konfiguracja JSON, normalizacja ścieżek i ochrona `<ToSort>/cues`, centralny rejestr połączeń SQLite (WAL + checkpoint), atomowy zapis i kopiowanie/usuwanie plików read-only, detekcja nośnika (NAS/SSD/HDD), zamrażanie GC na długie operacje, tłumaczenia UI.
- `fileindex.py` + `fileindex_scan.py` — trwały indeks SQLite (`files`, `members`), równoległe hashowanie CRC32/MD5/SHA-1, indeksowanie wnętrza `.zip`/`.7z`, detekcja metod ZIP i TorrentZip, propagacja wiedzy CHD od bliźniaków (`fill_from_twins`), usuwanie „duchów” (`prune_ghosts`), RAM-cache dopasowania.
- `datfile.py`, `datstore.py`, `datcache.py`, `cachedb.py`, `snapshot.py`, `viewdata.py`, `mamesets.py`, `frontend.py` — parsowanie DAT-ów (Logiqx XML i clrmamepro), obsługa zestawów arcade parent/clone (`split`/`merged`/`non-merged`), filtrowanie plików frontendu (EmulationStation/RetroBat: `images`, `videos`, `gamelist.xml`), cache w `chd_buddy_cache.sqlite3`, snapshot startowy i budowa widoku drzewa w wątku roboczym.
- `dirrules.py`, `folder_order.py`, `hierarchy.py` — kaskadowe reguły `_reguly.json`, kolejność katalogów `_kolejnosc.json`, mapowanie nazw ES/Batocera, hierarchia rodzic→dzieci.
- `matcher.py` — dopasowanie `FileIndex × DatStore` w pamięci RAM, klasyfikacja `RomState` (`HAVE`, `HAVE_CHD`, `WRONG_NAME`, `ELSEWHERE`, `CREATABLE`, `MISSING`, `NO_HASH`), obsługa nadpisań tłumaczeniami i głębokiej identyfikacji CHD (`deep_probe_chds`).

### 5.4. Warstwa rdzenia — naprawa, konwersja i narzędzia CHD
- `repair.py` — centralny orkiestrator dwuetapowej naprawy kolekcji (`repair_collection`), niezależny od GUI.
- `rebuilder.py` + `rebuild_helpers.py` + `rebuild_cleanup.py` — silnik `Rebuilder`: przeniesienia, zmiany nazw, wypakowanie z weryfikacją w locie (`_VerifyingReader`), hardlinki/symlinki, deduplikacja, sprzątanie do `ToSort` i czyszczenie zbędnych archiwów.
- `convert.py` + `convert_formats.py` + `convert_pipeline.py` + `torrentzip.py` — konwersja do ZIP/TorrentZip (`chd_zlib1.dll`), 7z, CHD (`chdman`), RVZ (`DolphinTool`) oraz potok równoległy (pobranie z NAS → konwersja na RAM-dysku → wysyłka) z pełną weryfikacją przed usunięciem źródła.
- `chdman.py`, `audit.py`, `detector.py`, `scanner.py`, `presets.py`, `diskbudget.py`, `imageops.py`, `roundtrip.py`, `fixer.py`, `deepcheck.py`, `chdrebuild.py`, `cuelib.py`, `content.py` — obsługa `chdman`, detekcja nośnika CD/DVD, wykrywanie DVD spakowanych jako CD, deframing 2352→2048 B, walidacja round-trip, biblioteka `cues` i odbudowa kanonicznych CHD.
- `linker.py`, `elevate.py`, `prune.py`, `ramdisk.py`, `scratch.py`, `netguard.py`, `watchdog.py` — hardlinki/symlinki i `mirror_tree`, UAC, czyszczenie osieroconych `.cue` i pustych drzew, RAM-dysk ImDisk/`/dev/shm`, wybór scratcha, odporność na zanik NAS.

### 5.5. Warstwa rdzenia — dodatki kolekcji
- `translations.py` — warianty tłumaczeń fanowskich, `translations.json`, podmiana i cofanie.
- `update_game.py` — aktualizacja pojedynczej gry do nowszego zrzutu z celowaną edycją pliku `.dat`.
- `icons.py`, `shortcuts.py`, `playlists.py` — generowanie `.ico` (Libretro/SGDB/IGDB/TGDB), skrótów `.lnk`/`.desktop`, playlist `.m3u`.
- `bios.py`, `updater.py` — instalacja BIOS-ów wg `bios_manifest.json` i aktualizacja 20 emulatorów.

### 5.6. Kod niepodłączony, przestarzały i pomocniczy
- **Niepodłączony widget / martwa funkcja:** `SuiteWindow.cmb_fix` (`ui/suite_window.py:981-988, 1008`) oraz `core/levels.py:73-75` (`fix_verify_in_place`) — nigdzie nieużywane.
- **Niepodłączone ustawienie:** `Settings.seven_zip_path` (`core/settings.py:44`, edytowane w `ui/settings_dialog.py:44, 114`) — nigdzie nieodczytywane.
- **Pozostałości po wcześniejszych wersjach w korzeniu repozytorium:** `report_state_cache.pkl`, katalogi `dat_parse_cache/` i `report_states/` (stary cache zastąpiony przez `chd_buddy_cache.sqlite3`), `romhelper-refactor.patch`, `CLI_HANDOFF.md`.
- **Brak martwych modułów w `chd_buddy/core/`:** każdy z 44 modułów w `core/` jest importowany przez aktywną ścieżkę kodu.

---

## 6. Przepływ danych, formaty, zapisy i komunikacja zewnętrzna

### 6.1. Dane lokalne (odczyt i zapis obok aplikacji)
- `chd_buddy_settings.json` — ustawienia użytkownika (ścieżki, opcje naprawy, kompresja, RAM-dysk, **klucze API zapisywane otwartym tekstem**: `sgdb_api_key`, `igdb_client_id`, `igdb_client_secret`, `tgdb_api_key`, `core/settings.py:99-104`). Zapis atomowy z kopią `.bak`.
- `chd_buddy_index.sqlite3` — baza SQLite (WAL) z tabelami `files` (sumy CRC32/MD5/SHA-1, `data_sha1`, flagi kontenera/ZIP/TorrentZip/hardlinków) i `members` (wnętrza archiwów `.zip`/`.7z`).
- `chd_buddy_cache.sqlite3` — baza SQLite (WAL) ze skompresowanymi blobami JSON (`zlib`): `parsed_dats`, `report_states`, `collection_snapshot`, `dat_set_hashes` (`core/cachedb.py:25-58`). Auto-odbudowa przy `DatabaseError`.
- `bios_manifest.json`, `emu_versions.json` — manifest BIOS-ów i zapamiętane wersje emulatorów.
- `logs/*.log`, `logs/{have,do_naprawy,brak}_*.txt`, `chd_buddy_crash.log` — logi operacji, eksporty i raporty błędów.

### 6.2. Miejsca, w których program modyfikuje pliki użytkownika
- **`rom_root` (katalog kolekcji):** przenoszenie, zmiana nazw, wypakowywanie, tworzenie hardlinków/symlinków, konwersja i podmiana plików (ZIP/7z/CHD/RVZ), usuwanie źródeł po weryfikacji, tworzenie `translations.json`, podkatalogów `icons/`, `shortcuts/`, plików `.m3u`.
- **`ToSort`:** przenoszenie nieznanych plików z kolekcji (i zbyt dużych obcych plików przy skanie), przenoszenie oryginałów do `ToSort/translated/`, **kasowanie** potwierdzonych duplikatów (`fix_del_tosort=True` domyślnie!), zbędnych archiwów i osieroconych `.cue`/`.gdi`/`.toc` (z ochroną `<ToSort>/cues` przez `core/paths.py:44-63`).
- **`dat_root`:** zapis `_reguly.json`, `_priorytet.txt`, `_kolejnosc.json` oraz **bezpośrednia edycja pliku `.dat`** (z kopią `.bak`) przy funkcji *Aktualizuj z nowszej wersji* (`core/update_game.py:89-125`).
- **`emulators_dir`:** kopiowanie BIOS-ów (`core/bios.py`) i nadpisywanie plików emulatorów podczas aktualizacji (`core/updater.py:171-180`).
- **Dysk tymczasowy / RAM-dysk:** montowanie/odmontowanie dysku ImDisk (`R:`) lub katalogu w `/dev/shm`, czyszczenie tymczasowych katalogów na scratchu.

### 6.3. Komunikacja sieciowa i uruchamiane procesy
- **Zewnętrzne procesy:** `chdman` (`core/chdman.py`), `DolphinTool` (`core/convert_formats.py`), `imdisk` + `powershell` (`core/ramdisk.py`), `7z`/`7zz`/`7za` (`core/updater.py`), `powershell` + `WScript.Shell` (`core/shortcuts.py` na Windows), `flatpak` (`core/shortcuts.py` na Linux).
- **Połączenia wychodzące HTTP/HTTPS (wyłącznie na żądanie użytkownika w narzędziach grafik i aktualizacji):**
  - `raw.githubusercontent.com/libretro-thumbnails`, `api.github.com/repos/libretro-thumbnails/...` (bez klucza; pobieranie okładek i list plików).
  - `www.steamgriddb.com/api/v2` (wysyła `sgdb_api_key` w nagłówku `Authorization: Bearer`).
  - `id.twitch.tv/oauth2/token` i `api.igdb.com/v4` (wysyła `igdb_client_id` i `igdb_client_secret`).
  - `api.thegamesdb.net/v1/Games/ByGameName` i `cdn.thegamesdb.net` (wysyła `tgdb_api_key` w parametrze URL `apikey`).
  - `api.github.com/repos/...` (opcjonalnie czyta zmienną środowiskową `GITHUB_TOKEN`, `core/updater.py:100`), `dl.dolphin-emu.org`, `buildbot.libretro.com`, `git.eden-emu.dev`, `stable.eden-emu.dev`.
- Program **nie wysyła żadnej telemetrii** ani danych kolekcji poza nazwami gier w zapytaniach do API okładek.

---

## 7. Szczegółowy przebieg trzech najważniejszych operacji

### Operacja 1: Skanowanie i raportowanie kolekcji (GUI)
1. **Akcja użytkownika:** kliknięcie **🔍 Skanuj i raportuj** (`ui/suite_window.py:924-928`).
2. **Obsługa:** `SuiteWindow._collection_report` (`suite_window.py:2342-2661`) pobiera zaznaczone platformy w wątku GUI i uruchamia `job()` przez `SuiteWindow._run` (`suite_window.py:515-650`) w `QThreadPool` z oknem `ProgressDialog`, `netguard` (pauza przy zaniku NAS), `StallWatch` (20 s) i `long_operation()` (zamrożenie GC).
3. **Przepływ modułów:**
   - `DatStore.discover` (`core/datstore.py`) wczytuje DAT-y (z `chd_buddy_cache.sqlite3` jeśli `mtime+size` bez zmian).
   - `DirRules` + `apply_rule_targets` (`core/dirrules.py`) wylicza docelowe katalogi, wyklucza DAT-y ze `skip=True`, wyznacza `platform_scan_roots` i `stray_dirs` oraz limity rozmiaru (`root_caps`) per katalog.
   - `scan_paths` (`ui/suite_workers.py`) → `FileIndex.scan` (`core/fileindex.py`): najpierw skanuje wybraną platformę (Faza 1); jeśli po `_deep_probe_gui` i `match_game` jest kompletna, pomija resztę kolekcji. W przeciwnym razie skanuje pozostałe katalogi + `ToSort` (Faza 2), czyści wpisy nieistniejących plików (`prune_ghosts`) i sonduje pozostałe CHD.
   - `match_reports` (`core/matcher.py`) ładuje indeks do RAM (`build_match_cache`), dopasowuje wszystkie włączone DAT-y (uwzględniając `translations.json`) i zwalnia cache.
   - `prepare_view` (`core/viewdata.py`) zapisuje stany w `chd_buddy_cache.sqlite3` i buduje dane drzewa.
4. **Rezultat:** `_fill_reports` (`suite_window.py:2663`) odświeża drzewo DAT-ów (kolory zielony/żółty/czerwony) i zapisuje log w `logs/`.
5. **Obsługa typowych błędów:**
   - Krytyczny błąd `_reguly.json` (`rules.fatal`) → przerwanie przed dotknięciem plików (`suite_window.py:2369-2373`).
   - Odłączenie NAS → `netguard` wykrywa `NET_WINERR`, wstrzymuje pętlę i czeka na powrót woluminu (`core/netguard.py`).
   - Przerwanie przyciskiem *Przerwij* → natychmiastowy stop bez wielominutowego dopasowania; dotychczasowe sumy w SQLite zostają zachowane (`suite_window.py:2632-2636`).

### Operacja 2: Dwuetapowa naprawa kolekcji (GUI)
1. **Akcja użytkownika:** kliknięcie **🔧 Napraw (wykonaj)** (`ui/suite_window.py:935-940`).
2. **Obsługa:** `SuiteWindow._collection_fix(dry=False)` (`suite_window.py:2983-3148`) sprawdza `missing_roots` (pyta użytkownika czy utworzyć brakujące `rom_root`), prosi o potwierdzenie i wywołuje `repair_collection` (`core/repair.py:89-537`) w wątku roboczym.
3. **Przepływ modułów:**
   - Ochrona bibliotek `<ToSort>/cues` (`core/paths.py:50-63`), czyszczenie śmieci na scratchu (`purge_temp_artifacts`), usunięcie zerwanych symlinków (`remove_broken_links`), propagacja wiedzy CHD od bliźniaków (`idx.fill_from_twins`).
   - Dopasowanie z indeksu (`match_reports`, bez ponownego skanu dysku).
   - **Etap 1/2 (`repair.py:277-343`):** `Rebuilder` z `defer_slow=True` wykonuje szybkie przeniesienia, zmiany nazw, hardlinki dziecko→rodzic (`core/linker.py:create_link`) i wypakowania z weryfikacją SHA-1, a także czyści zbędne archiwa i osierocone `.cue` w `ToSort` (`core/prune.py`). Zapisuje stany per DAT i emituje zdarzenia na żywo (`on_game`).
   - **Etap 2/2 (`repair.py:344-537`):** ponowne dopasowanie z zaktualizowanego indeksu; katalog po katalogu uruchamia `convert_from_source` (potok równoległy `core/convert_pipeline.py` na RAM-dysku: ZIP/TorrentZip, CHD z round-trip, RVZ z `DolphinTool verify`), `Rebuilder.run` (placement + fallback `convert_reports` + `clean` → `ToSort`), `rebuild_bad_chds` (`core/chdrebuild.py`), kasowanie zweryfikowanych źródeł. Na końcu: globalny dedup hardlinkami i `prune_empty_trees`.
4. **Rezultat:** aktualizacja drzewa na żywo, podsumowanie w logu i zapis snapshotu.
5. **Obsługa typowych błędów:**
   - Brakujący `rom_root` → bezpiecznik zwraca `None`, nic nie jest modyfikowane (`repair.py:132-137`).
   - Brak uprawnień do symlinków na innym woluminie → `LinkPrivilegeError` / `links_skipped`, **nic nie jest kopiowane** w zamian (`core/elevate.py:5-6`, `suite_window.py:3110-3114`).
   - Brak miejsca na scratchu/RAM-dysku → zadanie pomijane (`skipped_space`), nie nadpisuje oryginału (`core/chdrebuild.py:52-80`).
   - Przerwanie → postęp zapisany w indeksie per operacja; ponowne *Napraw* wznawia od przerwanego miejsca.

### Operacja 3: Konwersja / naprawa typu CHD w klasycznym narzędziu lub CLI (`fix --retype`)
1. **Akcja użytkownika:** CLI `chd-buddy fix <ścieżka> --retype` (`cli.py:97-153`) lub `MainWindow` → *Start* / *Napraw wykryte* (`ui/main_window.py:203-209, 318-337`).
2. **Obsługa:** `cmd_fix` / `JobWorker._run_retype` (`ui/worker.py:100-114`) wywołuje `fixer.retype_file` (`core/fixer.py`).
3. **Przepływ modułów:**
   - `audit.classify_info` (`core/audit.py`) wykrywa DVD spakowane jako CD (`logical_bytes > cd_max_logical_bytes`).
   - `diskbudget` sprawdza wolne miejsce (z trybem `aggressive_low_disk`).
   - `chdman.extract("extractcd", ...)` → `imageops` (deframe 2352→2048 B do `.iso`) → opcjonalna walidacja SHA-1 w `DatIndex` (`core/datfile.py`).
   - `chdman.create("createdvd", ...)` z presetem z `core/presets.py` → `roundtrip` (ekstrakcja i porównanie SHA-1 bajt-w-bajt) → atomowa podmiana `.new` → `.bak` → docelowy plik (`fileops.replace_rw`).
4. **Rezultat:** naprawiony plik `.chd` (DVD) lub przeniesienie niezweryfikowanego oryginału do kwarantanny.
5. **Obsługa błędów:** rollback na każdym etapie z zachowaniem oryginału; brak miejsca → status `BLOCKED_DISK`; brak trafienia w DAT → `QUARANTINED`.

---

## 8. Ocena gotowości i rozbieżności z dokumentacją

### Co jest zaimplementowane i podłączone
- Cały główny przepływ GUI (**Kolekcja (DAT)**): snapshot startowy, wczytanie DAT-ów, przyrostowy skan z równoległym hashowaniem, dopasowanie w RAM, dwuetapowa naprawa z podglądem, konwersja ZIP/TorrentZip/CHD/RVZ, odbudowa złych CHD wg `cues`, hierarchia i reguły DAT, aktualizacja gry z edycją DAT, eksport list, `netguard`, `watchdog`, `ramdisk`, zakładki **Indeks**, **Ikony i skróty**, **BIOS**.
- 67 plików testów w `tests/` (wniosek z lektury listy i konfiguracji CI — **nieuruchamiane podczas audytu**).

### Co działa warunkowo
- **Konwersja/audyt CHD:** wymaga zewnętrznego `chdman` w PATH lub w ustawieniach.
- **Konwersja/weryfikacja RVZ:** wymaga `DolphinTool` w `emulators_dir`.
- **RAM-dysk:** na Windows wymaga ImDisk (i uprawnień UAC); na Linuksie `/dev/shm` lub `ROMHELPER_RAMDISK_DIR`.
- **Symlinki między woluminami (Windows):** wymagają trybu dewelopera lub uprawnień administratora (hardlinki na tym samym woluminie działają bez nich).
- **Aktualizator emulatorów (`core/updater.py`):** wyłącznie Windows (wszystkie 20 wzorców assetów pobiera buildy Windows); dla `.7z`/SFX wymaga `7-Zip`; wymaga pakietu `requests`.
- **Ikony `.ico`:** wymaga `Pillow`; źródła fallbackowe wymagają kluczy API (a IGDB/TheGamesDB działają tylko w `IconPickDialog`, nie w trybie wsadowym).

### Co jest częściowe, rozbieżne z README lub niepodłączone
- **Rozbieżność README vs kod (uprawnienia administratora):** `README.md:24` twierdzi *„and no administrator rights”*, podczas gdy `Settings.auto_elevate` domyślnie ma wartość `True` (`core/settings.py:137`), co powoduje automatyczny prompt UAC przy każdym starcie GUI na Windows (`chd_buddy/main.py:107, 154`).
- **Niepodłączona kontrolka GUI:** `SuiteWindow.cmb_fix` (`ui/suite_window.py:981-988, 1008`) — wybór poziomu naprawy (*Szybki / Normalny / Pełny*) nie jest nigdzie odczytywany.
- **Niepodłączone ustawienie:** `Settings.seven_zip_path` (`core/settings.py:44`, `ui/settings_dialog.py:44, 114`) nie jest używane przez `core/updater.py:140-147`.
- **Tłumaczenia fanowskie (V1):** ograniczone do gier jednoplikowych (`core/translations.py:13`, `ui/suite_window.py:1508-1514`).
- **CLI `rebuild` vs GUI `Napraw`:** CLI `chd-buddy rebuild` (`cli.py:362-396`) omija `core/repair.py` i nie obsługuje dwuetapowej naprawy, konwersji ani odbudowy CHD.
- **Nieaktualne komunikaty o `dedup`:** `cli.py:242` i `ui/tabs_tools.py:158` odsyłają do usuniętej komendy/przycisku `dedup`.

### Czego nie da się rozstrzygnąć statycznie (wymaga uruchomienia)
- Czy wszystkie 67 plików testowych w `tests/` przechodzi aktualnie na `ba935af` (część testów jest nieśledzona w git).
- Rzeczywiste zachowanie `ROM Helper.exe` przy auto-UAC (`relaunch_as_admin`), sprzątaniu `_MEI*` oraz ładowaniu `chd_zlib1.dll`.
- Aktualność zewnętrznych endpointów HTTP w `core/updater.py` (20 repozytoriów/stron) i `core/icons.py` (Libretro/SGDB/IGDB/TGDB).
- Wydajność i stabilność GUI na dużej kolekcji NAS/SMB oraz brak wycieków uchwytów przy zamykaniu okna podczas aktywnych podprocesów `chdman`.

---

## 9. Priorytetowa lista braków i ryzyk

| Priorytet | Kategoria | Opis i dowód w kodzie | Kogo dotyczy | Jak ręcznie potwierdzić |
|---|---|---|---|---|
| **P1** | **Błąd** | **Błędne wywołanie `relaunch_as_admin()` w buildzie `.exe` + sprzeczność z README.** `core/elevate.py:92-105` uruchamia `sys.executable` z argumentami `"-m chd_buddy.main --no-elevate"` i `workdir` w `parents[2]` (w PyInstaller = `_MEIPASS`). Dodatkowo `settings.py:137` ma `auto_elevate=True`, wbrew `README.md:24`. | Użytkownicy Windows uruchamiający `ROM Helper.exe` bez uprawnień admina. | Uruchomić `ROM Helper.exe` jako zwykły użytkownik na Windows z domyślnymi ustawieniami; sprawdzić prompt UAC, argumenty podniesionego procesu i jego katalog roboczy. |
| **P1** | **Błąd** | **Globalne ograniczenie `QThreadPool` do 1 wątku po otwarciu „Klasycznego narzędzia CHD”.** `ui/main_window.py:127-128` wywołuje `QThreadPool.globalInstance().setMaxThreadCount(1)`, co trwale blokuje równoległość `SuiteWindow` (`ui/suite_window.py:81`). | Użytkownicy GUI otwierający okno *Narzędzia → Klasyczne narzędzie CHD…* w trakcie sesji. | Otworzyć `SuiteWindow`, otworzyć *Klasyczne narzędzie CHD…*, zamknąć je i sprawdzić `QThreadPool.globalInstance().maxThreadCount()` (spadnie do 1). |
| **P2** | **Błąd** | **Niepodłączony wybór poziomu naprawy (`cmb_fix`).** `ui/suite_window.py:981-988, 1008` pokazuje listę `FixLevel` (*Szybki / Normalny / Pełny*), ale nigdy jej nie odczytuje; `core/levels.py:73-75` (`fix_verify_in_place`) nie ma żadnego wywołania. | Wszyscy użytkownicy GUI na zakładce *Kolekcja (DAT)*. | Zmienić listę *naprawa:* na *Pełny / weryfikuj*, uruchomić *Napraw* na lekko uszkodzonym pliku już będącym na miejscu — plik nie zostanie zweryfikowany. |
| **P2** | **Błąd** | **Bezpośrednie uruchomienie `chd_buddy/main.py` rzuca `ImportError`.** Linia `chd_buddy/main.py:8` (`from .core.diag import log_suppressed`) wykonuje import relatywny przed blokiem bootstrapu `if __package__ in (None, ""):` (`main.py:13-24`). | Deweloperzy i użytkownicy uruchamiający `python chd_buddy/main.py` (zgodnie z docstringiem `main.py:5`). | Uruchomić `python chd_buddy/main.py` — natychmiastowy `ImportError`. |
| **P2** | **Błąd** | **CLI `report --scan-level full` nie uruchamia głębokiej ekstrakcji CHD.** `cli.py:303-307` (`_maybe_deep_probe`) sprawdza wyłącznie `args.chd_deep`, ignorując `--scan-level full` (`cli.py:603-606`). | Użytkownicy CLI korzystający z `--scan-level full`. | Uruchomić `chd-buddy report --dats ... --roms ... --scan-level full` na CD-CHD bez `data_sha1` — brak komunikatu `CHD zidentyfikowane:`. |
| **P2** | **Błąd** | **Nadmiernie szeroki `except OSError` w `cli.py:707-711`.** Każdy błąd `OSError` z dowolnej z 13 komend CLI wypisuje mylący komunikat `Błąd uruchomienia chdman (...)`. | Użytkownicy CLI przy dowolnym błędzie uprawnień/dysku. | Wywołać np. `chd-buddy audit ... --csv /nieistniejacy/katalog/a.csv` — komunikat wskaże błąd `chdman`. |
| **P3** | **Błąd** | **Ignorowane ustawienie `seven_zip_path`.** Pole z `core/settings.py:44` i `ui/settings_dialog.py:44, 114` nie jest przekazywane do `core/updater.py:140-147` (`_find_7z()`). | Użytkownicy z niestandardową lokalizacją `7z.exe`. | Ustawić ścieżkę do `7z.exe` w *Klasyczne narzędzie CHD → Ustawienia* przy braku 7-Zip w PATH i uruchomić aktualizację PCSX2/RPCS3. |
| **P3** | **Błąd / UX** | **Nieaktualne podpowiedzi o `dedup` oraz brak `assets/chd_buddy.png` na Linuksie.** `cli.py:242` i `ui/tabs_tools.py:158` wskazują nieistniejącą komendę/przycisk `dedup`; `packaging/linux/install.sh:120` szuka nieistniejącego `assets/chd_buddy.png`. | Użytkownicy CLI (`dupes`), GUI (*Indeks*) i Linuksa (`install.sh --desktop`). | Uruchomić `chd-buddy dupes` lub sprawdzić zawartość `assets/` (jest tylko `icon.ico`). |
| **P3** | **Ryzyko** | **Brak walidacji ścieżek w `ZipFile.extractall` w `core/updater.py:157-158` (Zip Slip) oraz Windows-only assety w `EMULATORS_UPDATE`.** Dodatkowo klucze API w `chd_buddy_settings.json` są przechowywane otwartym tekstem (zgodne z trybem portable, ale warte ostrzeżenia w dokumentacji). | Użytkownicy funkcji aktualizacji emulatorów (szczególnie na Linuksie). | Sprawdzić `EMULATORS_UPDATE` (`updater.py:31-79`) pod Linuksem — pobierze archiwa Windows. |
| **P3** | **Ryzyko (higiena repo)** | **Duża liczba nieśledzonych plików w katalogu roboczym.** W `git status` jest 58 nieśledzonych testów, `romhelper-refactor.patch`, `CLI_HANDOFF.md`, `CLAUDE.md`, `report_states/`, a także stare pliki cache (`report_state_cache.pkl`, `dat_parse_cache/`). | Utrzymanie projektu, CI i powtarzalność wydań (`build_linux.ps1` pakuje cały `tests/`). | Sprawdzić `git status --short`. |

---

## 10. Instrukcja uruchomienia (wyprowadzona z projektu — NIEWYKONANA podczas analizy)

> **Uwaga:** Poniższe polecenia zostały wyprowadzone statycznie z `pyproject.toml`, `README.md`, `chd_buddy.spec` i `packaging/linux/install.sh`. **Nie były uruchamiane w tej sesji.**

### Uruchomienie ze źródeł (Windows / Linux, Python 3.11+)
```bash
pip install -e ".[gui,archives,icons,updater,dev]"
chd-buddy-suite          # lub: python -m chd_buddy.main
chd-buddy --help         # interfejs CLI
pytest -v                # uruchomienie testów
ruff check chd_buddy tests
```

### Budowa wersji dystrybucyjnych
- **Windows portable `.exe`:** `pyinstaller --noconfirm chd_buddy.spec` → `dist/ROM Helper.exe`
- **Linux paczka źródłowa:** `.\build_linux.ps1` → `dist/chd_buddy-0.7.10-linux.zip` (na Linuksie: `./install.sh`, następnie `./run.sh` lub `./cli.sh --help`).

---

## 11. Zakres przeglądu repozytorium

**Przejrzano szczegółowo:**
- Manifesty i budowanie: `pyproject.toml`, `requirements.txt`, `chd_buddy.spec`, `build_linux.ps1`, `.github/workflows/ci.yml`, `packaging/linux/{install.sh,run.sh,cli.sh}`, `README.md`, `CLAUDE.md`.
- Punkty wejścia: `chd_buddy/__init__.py`, `chd_buddy/main.py`, `chd_buddy/suite.py`, `chd_buddy/cli.py`.
- Interfejs GUI: `chd_buddy/ui/suite_window.py` (kluczowe sekcje i kompletna mapa metod), `tabs_tools.py`, `main_window.py`, przegląd struktur `progress_dialog.py`, `icon_picker.py`, dialogów ustawień i `suite_workers.py`.
- Moduły rdzenia: `settings.py`, `paths.py`, `db.py`, `elevate.py`, `levels.py`, `frontend.py`, `prune.py`, `repair.py`, `chdman.py`, `cachedb.py`, `fileindex.py` (schemat i API), `updater.py`, `bios.py`, `ramdisk.py`, `torrentzip.py`, `linker.py`, `netguard.py`, `dirrules.py`, `datstore.py`, `matcher.py`, `convert.py`, `chdrebuild.py`, `icons.py`, `shortcuts.py`, `translations.py`, `update_game.py`, `rebuilder.py`, `fixer.py`, `deepcheck.py`, `i18n.py`, `tools/audit_planning_io.py`.

**Pominięto lub przejrzano jedynie pobieżnie:**
- Pełna lektura linia po linii największych plików implementacyjnych (`rebuilder.py` 3222 linie, `convert.py` 2367 linii, `fileindex.py` 1674 linie, `matcher.py` 1371 linii, `chdrebuild.py` 1135 linii) — skupiono się na interfejsach, przepływie sterowania, punktach I/O, integracjach i miejscach ryzykownych.
- Treść 67 plików w `tests/` (sprawdzono listę i konfigurację CI; nie czytano poszczególnych asercji ani nie uruchamiano `pytest`).
- Katalogi wygenerowane/cache/binarne: `build/`, `dist/`, `.pytest_cache/`, `dat_parse_cache/`, `libretro_cache/`, `report_states/`, `graphify-out/`, `CHANGELOG.md` (256 KB), `romhelper-refactor.patch` (379 KB), bazy `.sqlite3`, `chd_buddy_crash.log`, `build_chd.log`.
