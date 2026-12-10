# Plan wdrożenia — kolejność i granice zmian

**Data:** 2026-12-10 | **Podstawa:** `docs/analiza/BACKLOG.md` (commit `ba935af`).  
**Uwaga:** W tej sesji nie wdrożono żadnych zmian ani nie uruchomiono testów. Poniższy plan wyznacza bezpieczną kolejność prac w kolejnej sesji.

---

## 1. Pierwsze trzy rekomendowane zadania (w proponowanej kolejności)

### 1) `VERIFY-01` — Uruchomienie punktu odniesienia (`pytest -v` i `ruff check`)
- **Dlaczego jako pierwsze:** W repozytorium jest 67 plików testowych (w tym 58 nieśledzonych w Git), a podczas audytu nie uruchamiano żadnego kodu. Bez bazowego wyniku `pytest` i `ruff` nie da się wiarygodnie wykryć regresji po poprawkach ani ocenić, czy nieśledzone testy są aktualne.
- **Granica:** Zero zmian w kodzie — wyłącznie zebranie wyniku bazowego.

### 2) `BUG-02` — Odizolowanie puli wątków w `MainWindow` (`QThreadPool(self)`)
- **Dlaczego jako drugie:** To jednoznaczny, samowystarczalny błąd bez potrzeby decyzji produktowej (1-liniowa zmiana w `chd_buddy/ui/main_window.py:127`), który usuwa ukrytą regresję wydajności w głównym oknie `SuiteWindow` po otwarciu klasycznego narzędzia CHD. Bardzo niskie ryzyko skutków ubocznych.
- **Granica:** Zmiana wyłącznie w `MainWindow.__init__`; nie dotykać `SuiteWindow`, `JobWorker` ani `core/`.

### 3) `BUG-01` — Naprawa `relaunch_as_admin()` dla zamrożonego `.exe` (PyInstaller) + synchronizacja `auto_elevate` / `README.md`
- **Dlaczego jako trzecie:** Bezpośrednio wpływa na użytkowników końcowych uruchamiających `ROM Helper.exe` na Windows (pierwsze wrażenie przy starcie i poprawny katalog roboczy po podniesieniu UAC). Wymaga krótkiej decyzji właściciela dotyczącej domyślnej wartości `Settings.auto_elevate` (`True` vs `False`) oraz weryfikacji w zbudowanym `.exe` (`VERIFY-02`).
- **Granica:** Zmiana w `chd_buddy/core/elevate.py:80-105` (+ opcjonalnie `settings.py:137` i `README.md:24` po decyzji właściciela).

---

## 2. Mapa zależności i decyzji

| Kategoria | Zadania |
|---|---|
| **Punkt odniesienia (wykonać najpierw)** | `VERIFY-01` |
| **Niezależne poprawki (można wdrażać od razu po `VERIFY-01`)** | `BUG-02`, `BUG-04`, `BUG-05`, `BUG-06`, `BUG-07`, `BUG-08`, `IMP-01` |
| **Wymagają wcześniejszej decyzji właściciela** | `BUG-01` (czy `auto_elevate` domyślnie `True` czy `False`), `BUG-03` (usunąć czy podłączyć `cmb_fix`), `FEAT-01` (czy CLI `rebuild` ma używać `repair_collection`), `FEAT-02` (blokada vs wsparcie Linux w `updater.py`), `IMP-02` (które nieśledzone pliki dodać do Git) |
| **Wymagają weryfikacji w zbudowanym pakiecie (`.exe`)** | `VERIFY-02` (po poprawce `BUG-01`) |

---

## 3. Co sprawdzić przed zmianą i co powtórzyć po zmianie

### Przed pierwszą zmianą (punkt odniesienia)
1. `git status --short` — zapisać aktualny stan drzewa roboczego (zwłaszcza 58 nieśledzonych testów).
2. `ruff check chd_buddy tests` — zapisać ewentualne istniejące błędy lintera.
3. `pytest -v` — zapisać pełną listę testów przechodzących/pominiętych/padających.

### Po każdej zmianie (kontrola regresji)
1. Uruchomić nowe lub powiązane testy jednostkowe (np. dla `BUG-02` test `MainWindow` vs `QThreadPool.globalInstance()`; dla `BUG-01` test mockujący `ShellExecuteW` przy `sys.frozen=True/False`).
2. Powtórzyć `ruff check chd_buddy tests` i pełny `pytest -v` — wynik nie może być gorszy niż punkt odniesienia z `VERIFY-01`.
3. Dla `BUG-01` dodatkowo wykonać `VERIFY-02`: ręczny test uruchomienia `dist/ROM Helper.exe` jako zwykły użytkownik Windows i sprawdzenie `chd_buddy_crash.log`.

---

## 4. Podział: przed wydaniem vs do odłożenia

### Potrzebne przed wydaniem (blokery lub wyraźne wady funkcjonalne)
- `VERIFY-01` — potwierdzenie zielonych testów i lintera.
- `BUG-01` + `VERIFY-02` — poprawne zachowanie startu `ROM Helper.exe` i spójność z `README.md` w sprawie uprawnień admina.
- `BUG-02` — brak psucia globalnego `QThreadPool` przez klasyczne narzędzie CHD.
- `BUG-03` — usunięcie lub realne podłączenie kontrolki `cmb_fix` (brak mylącego placebo w głównym pasku).
- `BUG-04`, `BUG-05`, `BUG-06` — poprawa bezpośredniego startu `main.py`, `--scan-level full` w CLI i obsługi `OSError` w CLI.
- `IMP-02` — uporządkowanie nieśledzonych testów w Git, aby CI i `build_linux.ps1` odzwierciedlały właściwy stan projektu.

### Można odłożyć po wydaniu (niskie ryzyko lub rozszerzenia)
- `BUG-07` (`seven_zip_path` w `updater.py`) i `BUG-08` (komunikaty o `dedup`, ikona `.png` dla Linuksa).
- `FEAT-01` (pełna unifikacja CLI `rebuild` z `repair_collection`), `FEAT-02` (obsługa Linuksa w `updater.py`), `FEAT-03` (tłumaczenia wieloplikowe V2).
- `IMP-01` (ochrona Zip Slip w `updater.py` — zalecane przy najbliższej okazji, ale nie blokuje wydania przy zaufanych źródłach).
