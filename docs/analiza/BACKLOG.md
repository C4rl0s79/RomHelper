# Backlog zadań — ROM Helper (`chd_buddy`)

**Data utworzenia:** 2026-12-10 (na podstawie analizy statycznej commitu `ba935af`).  
**Zasada:** żadne zadanie ani weryfikacja nie zostały jeszcze wykonane w tej sesji.

---

## A. Błędy wynikające z kodu

### BUG-01 — Błędne parametry `relaunch_as_admin()` w zamrożonym `.exe` (PyInstaller) + sprzeczność z README
- **Problem:** W `relaunch_as_admin()` na Windows zawsze przekazywane jest `args = "-m chd_buddy.main --no-elevate"` oraz `workdir = str(Path(__file__).resolve().parents[2])` do `ShellExecuteW(None, "runas", sys.executable, ...)`. W buildzie PyInstaller (`ROM Helper.exe`, `sys.frozen=True`) `sys.executable` to samo `.exe` (nie `python.exe`), a `parents[2]` wskazuje wnętrze tymczasowego `_MEIPASS`. Dodatkowo `Settings.auto_elevate` domyślnie ma wartość `True`, co stoi w sprzeczności z `README.md:24` (*„and no administrator rights”*) oraz z faktem, że hardlinki na tym samym woluminie nie wymagają admina.
  - *Wymagana decyzja właściciela:* czy domyślne `auto_elevate` ma zostać `True` (wtedy poprawić `README.md`), czy zmienić domyślnie na `False` (bo hardlinki nie wymagają UAC).
- **Dowód:** `chd_buddy/core/elevate.py:80-105` (`relaunch_as_admin`), `chd_buddy/core/settings.py:137` (`Settings.auto_elevate`), `README.md:24`.
- **Wpływ i priorytet:** **Wysoki (P1)** — dotyczy każdego użytkownika Windows uruchamiającego `ROM Helper.exe` bez uprawnień administratora (nieoczekiwany prompt UAC i nieprawidłowe argumenty/katalog roboczy podniesionego procesu).
- **Najmniejszy sensowny zakres zmiany:** W `relaunch_as_admin()` rozdzielić gałąź `getattr(sys, "frozen", False)` (`args = "--no-elevate"`, `workdir = str(Path(exe).resolve().parent)`) od gałęzi ze źródeł (`args = "-m chd_buddy.main --no-elevate"`, `workdir = parents[2]`). Po decyzji właściciela zsynchronizować domyślną wartość `auto_elevate` z `README.md`. Nie ruszać reszty `main.py` ani `linker.py`.
- **Kryteria odbioru:**
  1. Warunek: `sys.frozen=True`, `sys.executable="C:\\App\\ROM Helper.exe"` → wywołanie `relaunch_as_admin()` → `ShellExecuteW` dostaje `args="--no-elevate"` i `workdir="C:\\App"`.
  2. Warunek: `sys.frozen=False` → `ShellExecuteW` dostaje `args="-m chd_buddy.main --no-elevate"` i `workdir=<root projektu>`.
  3. Regresja: z `--no-elevate` w `sys.argv` funkcja `_maybe_elevate` nie wchodzi w pętlę restartów.
- **Weryfikacja (NIEWYKONANA):** Dopisać test jednostkowy z mockiem `ctypes.windll.shell32.ShellExecuteW` dla obu trybów (`frozen=True/False`); sprawdzić ręcznie uruchomienie `dist/ROM Helper.exe` jako zwykły użytkownik.

---

### BUG-02 — `MainWindow` ogranicza globalny `QThreadPool` do 1 wątku dla całej aplikacji
- **Problem:** `MainWindow.__init__` (okno *Narzędzia → Klasyczne narzędzie CHD…*) pobiera `QThreadPool.globalInstance()` i ustawia `self.pool.setMaxThreadCount(1)`. Ponieważ główne okno `SuiteWindow` także używa `QThreadPool.globalInstance()`, jednorazowe otwarcie klasycznego narzędzia CHD trwale ogranicza pulę wątków całej aplikacji do 1 wątku (kolejkując m.in. `_init_ramdisk` i wszystkie kolejne `FnWorker`).
- **Dowód:** `chd_buddy/ui/main_window.py:127-128` (`MainWindow.__init__`), `chd_buddy/ui/suite_window.py:81` (`SuiteWindow.__init__`).
- **Wpływ i priorytet:** **Wysoki (P1)** — ukryta regresja wydajności/współbieżności dla każdego użytkownika, który otworzy klasyczne narzędzie CHD w trakcie sesji.
- **Najmniejszy sensowny zakres zmiany:** W `MainWindow.__init__` zastąpić `QThreadPool.globalInstance()` własną instancją `self.pool = QThreadPool(self)` z `self.pool.setMaxThreadCount(1)`. Nie zmieniać `SuiteWindow` ani `JobWorker`.
- **Kryteria odbioru:**
  1. Warunek: `QThreadPool.globalInstance().maxThreadCount()` wynosi `N > 1` → utworzenie `MainWindow(settings)` → `MainWindow.pool.maxThreadCount() == 1`, a `QThreadPool.globalInstance().maxThreadCount()` nadal wynosi `N`.
  2. Regresja: kolejka w `MainWindow` nadal przetwarza zadania ściśle sekwencyjnie (po jednym pliku naraz).
- **Weryfikacja (NIEWYKONANA):** Test jednostkowy PySide6 (lub sprawdzenie ręczne w GUI po otwarciu i zamknięciu okna CHD).

---

### BUG-03 — Kontrolka wyboru poziomu naprawy (`cmb_fix`) w głównym pasku GUI nie jest nigdzie podłączona
- **Problem:** Na zakładce *Kolekcja (DAT)* wyświetlany jest widoczny combo-box `naprawa:` (`self.cmb_fix`) z opcjami `Szybki / Normalny (zalecany) / Pełny / weryfikuj` (`FixLevel`), ale żadna metoda nie odczytuje jego wartości ani nie podpina sygnału. Funkcja `fix_verify_in_place` w `core/levels.py:73-75` nie ma żadnego wywołania w całym repozytorium. Użytkownik myśli, że steruje trybem naprawy/weryfikacji, a wybór nie ma żadnego efektu.
  - *Wymagana decyzja właściciela:* czy usunąć `cmb_fix` z paska (analogicznie do usuniętego wcześniej poziomu skanu — komentarz `suite_window.py:971-974`), czy realnie podłączyć `FixLevel` do `RepairOptions` i `repair_collection`.
- **Dowód:** `chd_buddy/ui/suite_window.py:970, 981-988, 1008` (`_build_tab_collection`), `chd_buddy/core/levels.py:38-75` (`FixLevel`, `fix_verify_in_place`).
- **Wpływ i priorytet:** **Średni (P2)** — mylący element UI na głównym ekranie (placebo).
- **Najmniejszy sensowny zakres zmiany:**
  - Wariant A (usunięcie): usunąć `cmb_fix` i etykietę `"naprawa:"` z `_build_tab_collection` (oraz opcjonalnie oznaczyć `FixLevel` jako nieużywane).
  - Wariant B (podłączenie): dodać pole `fix_level: FixLevel` do `RepairOptions` (`core/repair.py:31`), odczytywać `self.cmb_fix.currentData()` w `_collection_fix` i zaimplementować różnice w `repair_collection`/`Rebuilder`.
- **Kryteria odbioru:**
  - Wariant A: brak nieaktywnego selektora w pasku; układ przycisków spójny.
  - Wariant B: wybór `FixLevel.FULL` wywołuje re-weryfikację plików na miejscu i wykrywa uszkodzony plik w testowym zestawie.
- **Weryfikacja (NIEWYKONANA):** Test w `tests/test_repair_stages.py` (dla wariantu B) lub inspekcja GUI / `test_gui_tree_rules.py` (dla wariantu A).

---

### BUG-04 — Bezpośrednie uruchomienie `python chd_buddy/main.py` kończy się `ImportError`
- **Problem:** `chd_buddy/main.py:8` wykonuje relatywny import `from .core.diag import log_suppressed` zanim wykona się blok bootstrapu `if __package__ in (None, ""):` w liniach 13–24. Docstring pliku (`main.py:5`) wprost obiecuje obsługę bezpośredniego wywołania `py main.py`.
- **Dowód:** `chd_buddy/main.py:5, 8, 13-24`.
- **Wpływ i priorytet:** **Średni (P2)** — psuje udokumentowany sposób uruchamiania ze źródeł (nie wpływa na `python -m chd_buddy.main` ani `.exe`).
- **Najmniejszy sensowny zakres zmiany:** Przenieść `from .core.diag import log_suppressed` poniżej bloku `if __package__ in (None, ""):` (za linię 24). Nie zmieniać logiki `main()`.
- **Kryteria odbioru:**
  1. Warunek: katalog roboczy = repozytorium → `python chd_buddy/main.py --help` lub import bez pakietu nie rzuca `ImportError: attempted relative import with no known parent package`.
  2. Regresja: `python -m chd_buddy.main` i `python -m chd_buddy.suite` działają bez zmian.
- **Weryfikacja (NIEWYKONANA):** Test uruchomienia podprocesu lub importu w izolowanym teście (bez otwierania okna Qt, np. ze zmockowanym `main`).

---

### BUG-05 — CLI `report --scan-level full` nie uruchamia głębokiej ekstrakcji CHD
- **Problem:** `cli.py:603-606` opisuje `--scan-level full` jako *„przelicz wszystko + ekstrakcja CHD”*, a `_scan_level(args)` (`cli.py:291-300`) zwraca dla niego `chd_mode = "deep"`. Jednak `_maybe_deep_probe()` (`cli.py:303-307`) sprawdza wyłącznie `if not getattr(args, "chd_deep", False): return`, całkowicie ignorując `--scan-level full`.
- **Dowód:** `chd_buddy/cli.py:291-315` (`_scan_level`, `_maybe_deep_probe`), `chd_buddy/cli.py:603-606`.
- **Wpływ i priorytet:** **Średni (P2)** — użytkownik CLI wybierający `--scan-level full` nie dostaje obiecanej identyfikacji CD-CHD / DVD-jako-CD.
- **Najmniejszy sensowny zakres zmiany:** W `_maybe_deep_probe()` sprawdzać `_scan_level(args)[1] != "deep"` zamiast samego `args.chd_deep`. Nie ruszać `core/levels.py` ani `matcher.py`.
- **Kryteria odbioru:**
  1. Warunek: wywołanie `_maybe_deep_probe` z `args.scan_level = "full"` i `args.chd_deep = False` → wywołuje `deep_probe_chds(...)`.
  2. Regresja: `args.scan_level = "normal"` i `args.chd_deep = False` → NIE wywołuje `deep_probe_chds`.
- **Weryfikacja (NIEWYKONANA):** Nowy test jednostkowy dla `cli._maybe_deep_probe` z mockiem `deep_probe_chds` i `_make_chdman`.

---

### BUG-06 — Nadmiernie szeroki `except OSError` w `cli.py:main` błędnie raportuje każdy błąd OS jako awarię `chdman`
- **Problem:** W `chd_buddy/cli.py:707-711` blok `except OSError as e:` obejmuje wywołanie `args.func(args, settings)` dla wszystkich 13 podkomend (również `bios`, `update`, `icons`, `shortcuts`, `m3u`, `mirror`, `report`, `rebuild`) i zawsze wypisuje `Błąd uruchomienia chdman (...)`. Błąd braku uprawnień do zapisu CSV lub niedostępnego dysku zostaje przedstawiony jako brak/błąd `chdman.exe`.
- **Dowód:** `chd_buddy/cli.py:702-711` (`main`).
- **Wpływ i priorytet:** **Średni (P2)** — myląca diagnostyka błędów w CLI.
- **Najmniejszy sensowny zakres zmiany:** Zawęzić komunikat `chdman` do błędów z `CHDMan` (lub opakować `OSError` przy spawnie `chdman` w `CHDManError` w `core/chdman.py`), a ogólny `OSError` w `cli.main` wypisywać neutralnie (`Błąd systemu plików/OS: {e}`).
- **Kryteria odbioru:**
  1. Warunek: `cmd_audit --csv` do nieistniejącego katalogu → komunikat błędu podaje właściwą przyczynę `OSError`, bez wzmianki o `chdman`.
  2. Regresja: wskazanie uszkodzonego pliku jako `--chdman` nadal daje czytelny komunikat wskazujący `chdman`.
- **Weryfikacja (NIEWYKONANA):** Test jednostkowy `cli.main(...)` dla obu przypadków.

---

### BUG-07 — Ignorowane ustawienie `seven_zip_path` (edytowalne w UI, nigdzie nieużywane)
- **Problem:** `Settings.seven_zip_path` jest zapisywane przez `SettingsDialog` (`ui/settings_dialog.py:44, 114`), ale `core/updater.py:140-147` (`_find_7z()`) nigdy go nie odczytuje i szuka wyłącznie w PATH oraz pod sztywnymi ścieżkami `C:\Program Files\7-Zip\7z.exe`.
- **Dowód:** `chd_buddy/core/settings.py:44`, `chd_buddy/ui/settings_dialog.py:44, 114`, `chd_buddy/core/updater.py:140-147`.
- **Wpływ i priorytet:** **Niski (P3)** — dotyczy użytkowników mających 7-Zip w niestandardowej lokalizacji i korzystających z aktualizacji emulatorów `.7z`.
- **Najmniejszy sensowny zakres zmiany:** Przekazać opcjonalny `seven_zip_path` (lub odczytać `Settings.load().seven_zip_path` jako pierwszego kandydata w `_find_7z()`).
- **Kryteria odbioru:** Ustawienie `seven_zip_path` na istniejącą ścieżkę sprawia, że `_find_7z()` zwraca ją przed ścieżkami domyślnymi.
- **Weryfikacja (NIEWYKONANA):** Test jednostkowy w `tests/test_bios_updater.py`.

---

### BUG-08 — Nieaktualne komunikaty o nieistniejącej komendzie `dedup` oraz brak `assets/chd_buddy.png` na Linuksie
- **Problem:**
  1. `cli.py:242` (`cmd_dupes`) wypisuje `(uruchom 'dedup', by zastąpić duplikaty symlinkami)`, a `ui/tabs_tools.py:158` (`_index_dupes`) loguje `(Dedup zastąpi je symlinkami)` — ani komenda CLI `dedup`, ani przycisk GUI *Dedup* nie istnieją (deduplikację wykonuje *Napraw* wg hierarchii DAT-ów).
  2. `packaging/linux/install.sh:120` szuka `assets/chd_buddy.png` dla wpisu `.desktop`, ale w `assets/` znajduje się wyłącznie `icon.ico`.
- **Dowód:** `chd_buddy/cli.py:241-242`, `chd_buddy/ui/tabs_tools.py:157-158`, `packaging/linux/install.sh:120`, zawartość katalogu `assets/`.
- **Wpływ i priorytet:** **Niski (P3)** — drobne błędy UX i brak ikony w menu aplikacji na Linuksie.
- **Najmniejszy sensowny zakres zmiany:** Zaktualizować komunikaty tekstowe w `cli.py:242` i `tabs_tools.py:158` (wskazać `rebuild` / *Napraw*), oraz dodać `assets/chd_buddy.png` (np. wyeksportowaną z `icon.ico`) lub zaktualizować `install.sh`.
- **Kryteria odbioru:** Komunikaty nie odsyłają do nieistniejącej komendy/przycisku; `./install.sh --desktop` znajduje plik ikony.
- **Weryfikacja (NIEWYKONANA):** Przegląd komunikatów w testach / ręczne uruchomienie `chd-buddy dupes`.

---

## B. Hipotezy i elementy do weryfikacji uruchomieniowej

### VERIFY-01 — Uruchomienie pełnego pakietu `pytest` i `ruff` na bieżącym stanie repozytorium
- **Problem:** W repozytorium znajduje się 67 plików testowych (w tym 58 nieśledzonych w git) oraz konfiguracja CI (`.github/workflows/ci.yml`), ale w tej sesji nic nie było uruchamiane. Nie wiadomo, czy obecny stan (commit `ba935af` + nieśledzone testy) przechodzi `pytest` i `ruff check`.
- **Dowód:** `.github/workflows/ci.yml:23-26`, `git status --short` (58 nieśledzonych `tests/test_*.py`).
- **Wpływ i priorytet:** **Wysoki (P1)** — punkt odniesienia przed jakimikolwiek poprawkami.
- **Zakres:** Brak zmian w kodzie; tylko uruchomienie `ruff check chd_buddy tests` i `pytest -v`.
- **Kryteria odbioru:** Pełny raport przechodzących/padających testów i ewentualnych ostrzeżeń `ruff`.
- **Weryfikacja (NIEWYKONANA):** Uruchomienie po zgodzie właściciela.

### VERIFY-02 — Sprawdzenie zachowania `ROM Helper.exe` przy starcie bez admina i przy zamykaniu w trakcie pracy
- **Problem:** Statycznie widać ryzyko w `relaunch_as_admin()` (BUG-01) oraz twarde `os._exit()` w `main.py:206` przy wiszących wątkach. Należy potwierdzić w realnym `.exe`: (a) czy prompt UAC uruchamia się poprawnie, (b) czy `_MEI*` jest sprzątane, (c) czy `chd_zlib1.dll` ładuje się poprawnie z `_MEIPASS`.
- **Dowód:** `chd_buddy/main.py:117-134, 196-207`, `chd_buddy/core/elevate.py:80-105`, `chd_buddy/core/torrentzip.py:82-99`, `chd_buddy.spec:18`.
- **Wpływ i priorytet:** **Wysoki (P1)** — kluczowe przed wydaniem binarki Windows.
- **Kryteria odbioru:** Potwierdzone logi startu/zamknięcia oraz brak błędów `Failed to remove temporary directory` i brak błędów ładowania `chd_zlib1.dll`.
- **Weryfikacja (NIEWYKONANA):** Ręczny test zbudowanego `dist/ROM Helper.exe` na Windows.

---

## C. Niedokończone lub ograniczone funkcje

### FEAT-01 — Rozbieżność możliwości CLI `rebuild` względem GUI `Napraw`
- **Problem:** GUI korzysta z dwuetapowego `core/repair.py:repair_collection` (konwersje, odbudowa CHD, czyszczenie osieroconych `.cue`, filtrowanie `skip` przed dopasowaniem), natomiast `cli.py:cmd_rebuild` (`cli.py:362-396`) woła bezpośrednio `Rebuilder.run()` bez `repair_collection` i bez filtrowania `skip` przed `match_store`.
  - *Wymagana decyzja właściciela:* czy ujednolicić CLI `rebuild` przez `repair_collection()`, czy utrzymać obecny minimalistyczny zakres.
- **Dowód:** `chd_buddy/cli.py:362-396` vs `chd_buddy/core/repair.py:89-537`.
- **Wpływ i priorytet:** **Średni (P2)** — dotyczy użytkowników automatyzujących naprawę w CLI.
- **Najmniejszy sensowny zakres zmiany:** Przynajmniej odfiltrować `skip` przed `match_store` (jak w `cmd_report:332-335`); opcjonalnie przepiąć `cmd_rebuild` na `repair_collection()`.
- **Kryteria odbioru:** DAT z regułą `skip: true` nie jest raportowany ani naprawiany przez `chd-buddy rebuild`.
- **Weryfikacja (NIEWYKONANA):** Test integracyjny dla `cmd_rebuild`.

### FEAT-02 — Aktualizator emulatorów (`core/updater.py`) obsługuje wyłącznie binarki Windows
- **Problem:** Wszystkie 20 wpisów w `EMULATORS_UPDATE` (`core/updater.py:31-79`) używa wzorców assetów Windows (`Windows`, `win64`, `.exe`), mimo że projekt dystrybuuje paczkę linuksową (`build_linux.ps1`). Na Linuksie zakładka *Aktualizacje* i komenda `chd-buddy update` pobiorą archiwa Windows.
  - *Wymagana decyzja właściciela:* zablokować/oznaczyć funkcję jako „tylko Windows” na Linuksie, czy dodać wzorce assetów Linux (AppImage/tar.xz).
- **Dowód:** `chd_buddy/core/updater.py:31-79`, `chd_buddy/ui/tabs_tools.py:437-544`.
- **Wpływ i priorytet:** **Niski (P3)** — dotyczy użytkowników Linuksa.
- **Najmniejszy sensowny zakres zmiany:** Minimalnie: czytelna blokada/komunikat na `os.name != "nt"` w GUI i CLI, aby uniknąć pobierania plików `.exe` na Linuksie.
- **Kryteria odbioru:** Na Linuksie `update` nie pobiera binarek Windows (wyświetla jasny komunikat albo pobiera właściwy build Linux).
- **Weryfikacja (NIEWYKONANA):** Test jednostkowy z mockiem `os.name = "posix"`.

### FEAT-03 — Tłumaczenia fanowskie (V1) ograniczone do gier jednoplikowych
- **Problem:** `SuiteWindow._game_canonical` (`suite_window.py:1508-1514`) i `core/translations.py:13` celowo blokują podmianę tłumaczeń dla gier wieloplikowych (np. `bin/cue`, MSU-1). Jest to świadome ograniczenie V1, ale `README.md:37` nie wspomina o tym ograniczeniu.
- **Dowód:** `chd_buddy/core/translations.py:13`, `chd_buddy/ui/suite_window.py:1508-1514, 1546-1549`.
- **Wpływ i priorytet:** **Niski (P3)** — dokumentacja vs oczekiwania użytkownika.
- **Najmniejszy sensowny zakres zmiany:** Doprecyzować w `README.md` (i/lub wiki), że podmiana działa dla gier jednoplikowych (kartridże, pojedyncze CHD/ISO); rozszerzenie na wieloplikowe potraktować jako osobny etap V2.
- **Kryteria odbioru:** Opis w dokumentacji zgodny z zachowaniem programu.
- **Weryfikacja (NIEWYKONANA):** Przegląd `README.md`.

---

## D. Opcjonalne usprawnienia i bezpieczeństwo

### IMP-01 — Ochrona przed Zip Slip w `core/updater.py:_extract`
- **Problem:** `core/updater.py:157-158` wywołuje `z.extractall(tmp)` bez sprawdzenia, czy wpisy w archiwum nie wychodzą poza katalog `tmp` (np. `../../`). Źródła to oficjalne repozytoria emulatorów, więc ryzyko jest niskie, ale walidacja ścieżek jest dobrą praktyką bezpieczeństwa.
- **Dowód:** `chd_buddy/core/updater.py:156-158`.
- **Wpływ i priorytet:** **Niski (P3)** — hardening bezpieczeństwa.
- **Najmniejszy sensowny zakres zmiany:** Przed rozpakowaniem zweryfikować dla każdego `info.filename`, że `(tmp / info.filename).resolve()` leży wewnątrz `tmp.resolve()`.
- **Kryteria odbioru:** Archiwum ZIP z wpisem `../evil.txt` jest odrzucane wyjątkiem przed zapisem na dysk.
- **Weryfikacja (NIEWYKONANA):** Test jednostkowy w `tests/test_bios_updater.py`.

### IMP-02 — Uporządkowanie stanu Git i starych plików cache w katalogu roboczym
- **Problem:** W korzeniu repozytorium leży 58 nieśledzonych plików testowych, `romhelper-refactor.patch` (379 KB), `CLI_HANDOFF.md`, `report_state_cache.pkl`, `dat_parse_cache/`, `report_states/`. Ponieważ `build_linux.ps1:31` pakuje cały katalog `tests/`, brak jasnego statusu w Git utrudnia powtarzalność wydań i CI.
- **Dowód:** `git status --short`, `build_linux.ps1:31-33`.
- **Wpływ i priorytet:** **Średni (P2)** — higiena repozytorium i CI (zależne od decyzji właściciela).
- **Najmniejszy sensowny zakres zmiany:** Po weryfikacji `VERIFY-01` zdecydować, które z 58 testów dodać do Git, a tymczasowe pliki robocze (`romhelper-refactor.patch`, stare cache `.pkl`) przenieść poza repo lub dopisać do `.gitignore`.
- **Kryteria odbioru:** Czyste `git status` i spójne uruchamianie wszystkich zamierzonych testów w CI.
- **Weryfikacja (NIEWYKONANA):** `git status` i przebieg CI.
