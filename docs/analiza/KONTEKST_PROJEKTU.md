# Kontekst projektu — ROM Helper (`chd_buddy`)

> **Stan na dzień:** 2026-12-10 | **Commit Git:** `ba935af`  
> **Lokalne zmiany w repozytorium w chwili analizy:** zmodyfikowane `.gitattributes`, `.gitignore`; nieśledzone m.in. 58 plików testowych w `tests/`, `tests/conftest.py`, `report_states/`, `CLAUDE.md`, `CLI_HANDOFF.md`, `romhelper-refactor.patch`, `.claude/`.  
> **Ważne:** Dokument opisuje stan z analizy statycznej w tej sesji (bez uruchamiania aplikacji i testów). Przed wprowadzaniem zmian porównaj go z aktualnym kodem i `git status`.

---

## 1. Cel programu i główne scenariusze użycia

**ROM Helper** (`chd_buddy` v0.7.10) to przenośna (portable) aplikacja desktopowa (PySide6) i CLI (stdlib) do audytu, porządkowania, konwersji i naprawy kolekcji ROM-ów i obrazów płyt (Redump, No-Intro, 1G1R/Retool, MAME, FBNeo) — ze szczególnym naciskiem na pracę z **NAS/SMB**, natywne wsparcie **CHD/RVZ/TorrentZip/7z** i **jedną fizyczną kopię gry z hardlinkami** dla zestawów podrzędnych.

**Główne scenariusze:**
1. **Skan i raport kolekcji (GUI):** `SuiteWindow._collection_report` → przyrostowy skan `FileIndex` → głęboka identyfikacja CHD → dopasowanie w RAM (`matcher`) → zapis stanu i snapshotu w `chd_buddy_cache.sqlite3`.
2. **Podgląd i dwuetapowa naprawa (GUI):** `SuiteWindow._collection_fix` → `core/repair.py:repair_collection` (Etap 1 szybki: rename/move/hardlinki/czyszczenie `ToSort`; Etap 2 wolny: konwersja na RAM-dysku, odbudowa złych CHD, sprzątanie do `ToSort`, dedup, puste katalogi).
3. **Praca z pojedynczymi CHD (Klasyczne narzędzie CHD / CLI):** `audit`, `convert`, `fix --retype/--recompress`, `deepcheck` z weryfikacją round-trip i kwarantanną.
4. **Narzędzia poboczne (GUI i CLI):** indeks i duplikaty, ikony `.ico`, skróty `.lnk`/`.desktop`, playlisty `.m3u`, instalator BIOS-ów, aktualizator emulatorów, podmiana tłumaczeń fanowskich (V1 jednoplikowe), aktualizacja gry z edycją `.dat`, CLI `mirror`.

---

## 2. Mapa zmian: „Jeśli chcesz zmienić X, zacznij od Y”

| Obszar | Plik | Funkcja / klasa | Powiązane moduły | Istniejące testy |
|---|---|---|---|---|
| **Start GUI, crash-handler, auto-UAC, zamykanie** | `chd_buddy/main.py` | `main`, `_maybe_elevate`, `_install_crash_handlers`, `_sweep_stale_mei` | `core/settings.py`, `core/elevate.py`, `core/db.py`, `core/i18n.py` | `test_db.py`, `test_i18n.py` |
| **Interfejs główny, drzewo DAT, pasek naprawy, logi** | `chd_buddy/ui/suite_window.py` | `SuiteWindow`, `_startup_load`, `_collection_report`, `_collection_fix`, `_run` | `ui/suite_workers.py`, `ui/progress_dialog.py`, `core/viewdata.py`, `core/snapshot.py` | `test_gui_tree_rules.py`, `test_099_snapshot_start.py`, `test_view_in_worker.py`, `test_progress_overflow.py` |
| **Zakładki: Indeks, Ikony/skróty, BIOS, Aktualizacje** | `chd_buddy/ui/tabs_tools.py` | `ToolsTabsMixin` | `core/fileindex.py`, `core/icons.py`, `core/shortcuts.py`, `core/bios.py`, `core/updater.py` | `test_icons.py`, `test_shortcuts.py`, `test_shortcuts_desktop.py`, `test_bios_updater.py`, `test_playlists_rules.py` |
| **Klasyczne narzędzie CHD (drag&drop)** | `chd_buddy/ui/main_window.py` | `MainWindow`, `JobTableModel` | `ui/worker.py`, `ui/settings_dialog.py`, `core/fixer.py`, `core/deepcheck.py` | `test_core.py` |
| **Interfejs CLI (13 podkomend)** | `chd_buddy/cli.py` | `build_parser`, `main`, `cmd_*` | Większość `core/*` | Brak dedykowanego `test_cli.py` (do rozważenia) |
| **Ustawienia przenośne (JSON)** | `chd_buddy/core/settings.py` | `Settings`, `app_base_dir` | `core/fileops.py`, `core/ramdisk.py` | `test_ramdisk_settings.py` |
| **Indeks plików SQLite i skan przyrostowy** | `chd_buddy/core/fileindex.py` | `FileIndex`, `scan`, `build_match_cache`, `prune_ghosts` | `core/fileindex_scan.py`, `core/db.py`, `core/storage.py`, `core/netguard.py` | `test_fileindex.py`, `test_fileindex_unit.py`, `test_0706_perf.py`, `test_0709_identity_by_sums.py` |
| **Cache DAT-ów, raporty, snapshot** | `chd_buddy/core/cachedb.py` | `CacheDB` | `core/datcache.py`, `core/snapshot.py`, `core/viewdata.py`, `core/db.py` | `test_datcache.py`, `test_datcache_snapshot.py`, `test_099_snapshot_start.py` |
| **Parsowanie DAT-ów, reguły, hierarchia, kolejność** | `chd_buddy/core/dirrules.py`, `core/datstore.py` | `DirRules`, `DatStore`, `apply_rule_targets` | `core/datfile.py`, `core/hierarchy.py`, `core/folder_order.py`, `core/frontend.py`, `core/mamesets.py` | `test_datfile.py`, `test_dat_collision.py`, `test_dat_load_safety.py`, `test_hierarchy.py`, `test_hierarchy_group.py`, `test_folder_order.py`, `test_arcade_fbneo.py`, `test_mamesets.py` |
| **Dopasowanie kolekcji (Matcher)** | `chd_buddy/core/matcher.py` | `match_reports`, `match_game`, `deep_probe_chds` | `core/fileindex.py`, `core/translations.py`, `core/datstore.py` | `test_format_match.py`, `test_same_file_two_descriptions.py`, `test_0700_source_choice.py` |
| **Orkiestracja naprawy 2-etapowej** | `chd_buddy/core/repair.py` | `repair_collection`, `RepairOptions`, `stage_progress` | `core/rebuilder.py`, `core/convert.py`, `core/chdrebuild.py`, `core/prune.py`, `core/paths.py` | `test_repair_stages.py`, `test_repair_awareness.py`, `test_repair_rvz_zip.py`, `test_0710_repair_complete.py` |
| **Placement, linki, sprzątanie** | `chd_buddy/core/rebuilder.py` | `Rebuilder`, `CleanupMixin` (`rebuild_cleanup.py`) | `core/rebuild_helpers.py`, `core/linker.py`, `core/frontend.py` | `test_rebuilder.py`, `test_rebuilder_helpers.py`, `test_0701_same_game_relink.py`, `test_0702_tosort_unknown.py`, `test_0703_link_conflict_disk.py`, `test_0704_exact_names.py`, `test_097_progress_links.py`, `test_098_redundant_archive.py`, `test_clean_redundant.py` |
| **Konwersja ZIP/TorrentZip/CHD/RVZ i potok** | `chd_buddy/core/convert.py` | `convert_from_source`, `convert_reports` | `core/convert_formats.py`, `core/convert_pipeline.py`, `core/torrentzip.py`, `core/chdman.py`, `core/ramdisk.py`, `core/scratch.py` | `test_convert.py`, `test_convert_hierarchy.py`, `test_convert_pipeline.py`, `test_pipeline_io.py`, `test_torrentzip.py`, `test_torrentzip_unit.py`, `test_format_consistency.py`, `test_repack_log.py` |
| **Odbudowa złych CHD wg `cues`** | `chd_buddy/core/chdrebuild.py` | `rebuild_bad_chds` | `core/cuelib.py`, `core/chdman.py`, `core/fixer.py` | `test_chdrebuild.py`, `test_cue_library.py` |
| **Tłumaczenia i aktualizacja gry (edycja DAT)** | `chd_buddy/core/translations.py`, `core/update_game.py` | `TranslationStore`, `apply_substitution`, `apply_update` | `ui/suite_window.py`, `core/matcher.py` | `test_translations.py`, `test_update_game.py` |
| **RAM-dysk, NAS guard, sieć, uprawnienia** | `chd_buddy/core/ramdisk.py`, `core/netguard.py`, `core/elevate.py` | `create`/`remove`, `configure`/`wait_until_back`, `relaunch_as_admin` | `core/scratch.py`, `core/linker.py`, `core/storage.py` | `test_ramdisk_linux.py`, `test_ramdisk_settings.py`, `test_scratch.py`, `test_netguard.py`, `test_linker_smb.py`, `test_storage.py`, `test_disks.py` |

---

## 3. Zachowania, które trzeba zachować (niezmienniki projektu)

### Obserwowane w kodzie (muszą pozostać spójne przy poprawkach)
- **Tryb portable (brak AppData):** `chd_buddy_settings.json`, `chd_buddy_index.sqlite3`, `chd_buddy_cache.sqlite3`, `bios_manifest.json`, `emu_versions.json` i `logs/` leżą obok `.exe` (lub korzenia projektu) — `core/settings.py:21-26, 174-179`.
- **Zgodność schematów SQLite WAL:** bazy są otwierane wyłącznie przez `core/db.py:open_sqlite` z trybem WAL i rejestrem bezpiecznego zamykania (`close_all_connections`). `FileIndex` wykonuje migracje `ALTER TABLE` z zachowaniem starych baz (`core/fileindex.py:160-200`).
- **Bitowa zgodność TorrentZip z RomVaultem:** `core/torrentzip.py:42-99` ładuje klasyczny `chd_zlib1.dll` (spakowany przez `chd_buddy.spec:18`), ponieważ Python 3.14 na Windows używa `zlib-ng`. Nie zastępować zwykłym `zlib` bez zachowania tego mechanizmu.
- **Brak nadpisywania i brak kopiowania zamiast linków:**
  - `core/elevate.py:5-6` i `core/linker.py`: jeśli nie da się utworzyć hardlinku/symlinku, **nic nie jest kopiowane** (miejsce zostaje puste).
  - `core/linker.py:7-9`: usuwane są wyłącznie reparse pointy, nigdy zwykłe pliki/katalogi użytkownika.
  - `core/paths.py:44-63`: katalogi `<ToSort>/cues` są chronione (tylko do odczytu).
  - `core/frontend.py`: foldery mediów frontendu (`images`, `videos`, `manuals`, `gamelist*`) są wykluczane z wczytywania DAT-ów, konwersji i sprzątania.
- **Planowanie `dry_run` nie dotyka NAS:** projekt ma osobny skrypt audytowy `tools/audit_planning_io.py` pilnujący, by planowanie opierało się na indeksie SQLite zamiast robić tysiące wywołań SMB.
- **Weryfikacja przed usunięciem źródła:** każda konwersja (ZIP/7z/CHD/RVZ) i odbudowa CHD weryfikuje wynik (SHA-1 / round-trip / `DolphinTool verify`) przed atomową podmianą i skasowaniem oryginału.
- **Zgodność z istniejącymi plikami użytkownika:** `_reguly.json`, `_priorytet.txt`, `_kolejnosc.json`, `translations.json`, `chd_buddy_settings.json` (nieznane pola w JSON są ignorowane przy `Settings.load()`).

### Wymagania do potwierdzenia przez właściciela projektu
- Czy `Settings.auto_elevate` powinno domyślnie zostać `True` (z aktualizacją `README.md`), czy zmienić domyślną wartość na `False` (skoro od 0.6.x głównym mechanizmem na tym samym woluminie są hardlinki, które nie wymagają uprawnień administratora)?
- Czy kontrolka `cmb_fix` (`FixLevel`) w `SuiteWindow` ma zostać podłączona do `repair_collection` (w tym pełna re-weryfikacja w miejscu dla `FixLevel.FULL`), czy usunięta z paska (tak jak wcześniej usunięto globalny wybór poziomu skanu — komentarz w `suite_window.py:971-974`)?
- Czy CLI `chd-buddy rebuild` ma zostać zrównane z GUI (wywołanie `core/repair.py:repair_collection`), czy celowo pozostaje lekkim trybem bez konwersji?
- Co zrobić z 58 nieśledzonymi plikami testów oraz `romhelper-refactor.patch` / `CLI_HANDOFF.md` w katalogu roboczym?

---

## 4. Miejsca sprzężone (gdzie jedna zmiana wpływa na wiele funkcji)

1. **Globalny `QThreadPool.globalInstance()` (`ui/suite_window.py:81`, `ui/main_window.py:127-128`):** współdzielony między `SuiteWindow` (wszystkie 5 zakładek + `_init_ramdisk`) a `MainWindow`. Każda zmiana `maxThreadCount` (jak obecny bug `setMaxThreadCount(1)` w `MainWindow`) wpływa na całą aplikację.
2. **`core/dirrules.py` (`DEFAULT_RULES`, `apply_rule_targets`) oraz `core/datstore.py`:** zmiana struktury reguł lub `platform_key` wpływa jednocześnie na skan (`platform_scan_roots`, `stray_dirs`), matcher, hierarchię rodzic→dzieci, dziedziczenie `store_format`, 4 dialogi ustawień UI i CLI (`report`/`rebuild`).
3. **`core/fileindex.py` (schemat tabeli `files` i `build_match_cache`):** modyfikacja kolumn lub cache w RAM wpływa na skan, matcher, rebuilder, konwersję, odbudowę CHD, czyszczenie osieroconych `.cue` (`prune.py`), usuwanie zerwanych linków (`linker.py`) i wydajność planowania `dry_run`.
4. **`core/settings.py` (`app_base_dir`, pola `Settings`):** używane przez niemal wszystkie moduły do wyznaczania lokalizacji baz SQLite, logów, manifestów, kluczy API, parametrów kompresji i RAM-dysku.
5. **`core/paths.py` (`protect`, `_PROTECTED`):** globalny stan procesu ustawiany przez `repair_collection`; wpływa na `rebuilder.py`, `convert.py` i `prune.py`.
6. **`core/netguard.py` (`_state`):** globalny stan procesu konfigurowany w `SuiteWindow._run`; wpływa na wszystkie operacje plikowe w `fileindex.py`, `rebuilder.py` i `convert.py` podczas trwania zadania.
