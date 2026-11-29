"""ROM Kombajn — główne okno pakietu (drzewo kolekcji á la RomVault).

Zakładki:
  * Kolekcja (DAT) — DatRoot→RomRoot, raport per DAT z kolorami
    (zielony = komplet, żółty = do naprawy, czerwony = braki) i Napraw
    (podgląd/wykonaj) z ToSort;
  * Indeks — skan przyrostowy katalogów do bazy, duplikaty, dedup symlinkami;
  * Ikony i skróty — boxarty .ico + skróty .lnk per emulator.

Wszystkie operacje chodzą w QThreadPool (GUI nie zamiera); FileIndex
(SQLite) jest otwierany WEWNĄTRZ wątku roboczego (check_same_thread).
Klasyczne narzędzie CHD otwiera się z menu jako osobne okno.
"""
from __future__ import annotations

import os
import sys
import traceback
from pathlib import Path
from typing import Callable, Optional

from PySide6.QtCore import QObject, QRunnable, Qt, QThreadPool, Signal, Slot
from PySide6.QtGui import QAction, QBrush, QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMessageBox,
    QComboBox,
    QMenu,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..core.settings import Settings
from ..core.i18n import tr

# marker leniwego rozwijania (węzeł ma prawdziwą treść dopiero po kliknięciu)
_LAZY = "__lazy__"

# kolory statusów (pastelowe tła — czytelne w jasnym i ciemnym motywie)
_GREEN = QColor(46, 160, 67, 60)
_YELLOW = QColor(210, 153, 34, 60)
_RED = QColor(248, 81, 73, 60)


def _pulse(log: Callable[[str], None], progress=None, total: int = 0,
           base=None, every: int = 200):
    """Callback postępu skanu (`on_file`): steruje paskiem OGÓLNYM licząc pliki.

    total>0 → pasek określony „plik X z Y" (mianownik z szybkiego pre-countu);
    total=0 → nieokreślony „skan… X plików". base=[int] akumuluje licznik
    między kolejnymi katalogami. Raportuje OD PIERWSZEGO pliku (n==1), a nie
    dopiero po 20 — inaczej przy wielkich plikach (CHD/ISO) pasek długo stoi."""
    def cb(n: int, path: Path) -> None:
        g = (base[0] if base else 0) + n
        if progress is not None and (n == 1 or n % 5 == 0):
            # `total` to SZACUNEK z indeksu (poprzedni skan) — nowe pliki mogą
            # go przekroczyć; wtedy pasek nieokreślony zamiast >100%
            if total and g <= total:
                progress(g, total, tr("plik {i} z {n}: {name}").format(
                    i=g, n=f"~{total}", name=path.name))
            else:
                progress(0, 0, tr("skan… {n} plików ({name})").format(
                    n=g, name=path.name))
        if n % every == 0:
            tail = f"/{total}" if total else ""
            log(f"  … {g}{tail} plików ({path})")
    return cb


def scan_paths(idx, paths, *, settings, full, prober, grand, log, progress,
               detail, slot, cancel, cap_for=None, oversize_to=None,
               base=None, skip=None) -> int:
    """WSPÓLNY rdzeń skanu dla WSZYSTKICH przycisków skanujących (raport kolekcji,
    „Wymuś pełny skan", skan indeksu). „Skan to skan": jedna ścieżka kodu →
    zawsze te same własności — RÓWNOLEGŁE hashowanie wg nośnika (NAS/SSD wiele,
    HDD 1), sloty postępu, size-cap per katalog (przez `cap_for`), oversize→ToSort.

    `cap_for(path) -> int|None` zwraca limit rozmiaru NOWYCH plików surowych dla
    danego katalogu (None = bez limitu). `base` [int] akumuluje licznik na wspólny
    pasek (zerowany na wejściu — każde wywołanie liczy własne `grand`). Zwraca
    łączną liczbę widzianych wpisów."""
    from ..core.storage import storage_kind, workers_for_kind
    if base is None:
        base = [0]
    base[0] = 0
    seen_total = 0
    for r in paths:
        if cancel.is_set():
            break
        cap = cap_for(r) if cap_for is not None else None
        kind = storage_kind(r, settings.storage_overrides)
        wk = workers_for_kind(kind, settings.scan_workers_nas,
                              settings.scan_workers_ssd, 1)
        log(f"Skan: {r}  [{kind}, {wk} wątk.]"
            + (f"  limit {cap / 2**20:.1f} MiB" if cap else ""))
        st = idx.scan(Path(r), full=full, chd_prober=prober, max_size=cap,
                      oversize_to=oversize_to, workers=wk,
                      on_file=_pulse(log, progress, total=grand, base=base),
                      detail=detail, slot_progress=slot, cancel=cancel,
                      skip_dirs=skip)
        base[0] += st.seen
        seen_total += st.seen
        log(f"  {st.summary()}")
    return seen_total


def _chd_prober(settings, log):
    """Prober SHA-1 zawartości CHD z nagłówka (chdman info) — tani, DVD."""
    from ..core.chdman import CHDMan, CHDManNotFound
    try:
        chd = CHDMan(settings.chdman_path or None)
    except CHDManNotFound as e:
        log(f"CHD: pominięto sondę nagłówka — {e}")
        return None

    from ..core.models import CD_METADATA_TAGS

    def prober(p: Path):
        # jeden odczyt nagłówka → profil zawartości ORAZ układ (liczba ścieżek
        # CD, typ kontenera) do indeksu; planowanie naprawy nie czyta go ponownie
        try:
            i = chd.info(p)
        except OSError:
            return ""
        tracks = sum(1 for t in i.metadata_tags if t in CD_METADATA_TAGS)
        return (i.data_sha1 or i.sha1 or "", tracks, 1 if i.is_cd_typed else 0)
    return prober


_DISC_EXT = (".cue", ".gdi", ".iso", ".chd", ".cdi", ".toc")


def _is_disc_entry(entry) -> bool:
    """Czy DAT opisuje gry PŁYTOWE (tylko takie mogą mieć CHD do identyfikacji).

    Format katalogu chd/rvz przesądza; inaczej patrzymy w treść DAT-u. DAT-y
    kartridżowe (np. kolekcje tłumaczeń [T-En] SNES/MSX) nie mają po co
    uruchamiać sondy CHD — a ta potrafi wypakowywać pełne obrazy z NAS-a."""
    if (getattr(entry, "store_format", "") or "").lower() in ("chd", "rvz"):
        return True
    try:
        for g in entry.load().games:
            for r in g.roms:
                if r.name.lower().endswith(_DISC_EXT):
                    return True
    except Exception:
        return False
    return False


def _deep_probe_gui(idx, entries, settings, chd_mode: str,
                    roots, log: Callable[[str], None], cancel=None,
                    on_progress=None, detail=None, slot=None) -> None:
    """Identyfikacja CHD wg trybu: 'deep' = ekstrakcja (CD/DVD-jako-CD).
    ('header'/'none' są obsłużone przez prober przy samym skanie).
    on_progress/detail/slot — postęp ogólny, szczegółowy i RÓWNOLEGŁY (pasek
    per plik). Sonda działa RÓWNOLEGLE: tani nagłówek wg nośnika (NAS/SSD),
    głęboka ekstrakcja gated liczbą mieszczącą się na RAM-dysku."""
    if chd_mode != "deep":
        return
    disc = [e for e in entries if _is_disc_entry(e)]
    if not disc:
        log(f"CHD: wśród {len(entries)} DAT-ów tego etapu brak płytowych — "
            f"pomijam identyfikację CHD")
        return
    entries = disc
    from ..core.chdman import CHDMan, CHDManNotFound
    from ..core.matcher import deep_probe_chds
    try:
        chd = CHDMan(settings.chdman_path or None)
    except CHDManNotFound as e:
        log(f"CHD: pominięto identyfikację — {e}")
        return
    clean = [r for r in roots if r]
    # WĄTKI: tani nagłówek skaluje się z nośnikiem (NAS wiele strumieni ukrywa
    # latencję SMB; HDD=1). Bierzemy MAKS z nośników korzeni (sonda i tak czyta
    # głównie z NAS-a). Głęboka ekstrakcja ograniczona miejscem na RAM-dysku:
    # każda wypakowuje pełny obraz (~9 GB DVD) → tyle ilu się MIEŚCI, min. 1.
    from ..core.storage import storage_kind, workers_for_kind
    _ov = settings.storage_overrides
    head_workers = 1
    for r in clean:
        k = storage_kind(r, _ov)
        head_workers = max(head_workers,
                           workers_for_kind(k, settings.scan_workers_nas,
                                            settings.scan_workers_ssd, 1))
    # BUDŻET scratcha = WOLNE MIEJSCE NA RAM-DYSKU R: (do ~40 GB), a NIE wolny
    # fizyczny RAM. RAM-dysk ma DEDYKOWANĄ pamięć — proces System trzyma jego
    # rozmiar, więc zapis w wolne miejsce R: reużywa już przypisanego RAM-u i
    # NIE uszczupla „Dostępnej" w Menedżerze. Pojemność ramdysku jest kontraktem
    # na scratch. (Wcześniejszy błąd: liczyłem `avail_phys`, co PODWÓJNIE liczyło
    # pamięć już oddaną ramdyskowi → dławiło do ~2 ekstrakcji, choć R: miał
    # dziesiątki GB wolne.) Każda ekstrakcja rezerwuje tyle, ile REALNIE
    # potrzebuje (~2 GB gra CD, ~9 GB DVD), więc małych mieści się WIĘCEJ naraz
    # (więcej strumieni z NAS = wyżej LAN). Górny cap = liczba wątków nagłówka.
    deep_cap = max(1, head_workers)
    deep_budget = 0
    try:
        import shutil as _sh
        from ..core import ramdisk as _rd
        ram = _rd.active_root()
        if ram:
            free = _sh.disk_usage(str(ram)).free
            deep_budget = max(0, free - 2 * (1 << 30))   # ~2 GB luzu na wolumenie
        else:
            # bez RAM-dysku scratch idzie na dysk fizyczny — wolne miejsce tam
            deep_budget = _sh.disk_usage(settings.work_dir or ".").free
    except Exception:
        deep_budget = 0
    log(f"CHD sonda: {head_workers} wątk. (nagłówek), do {deep_cap} ekstrakcji, "
        f"budżet scratch {deep_budget / (1 << 30):.0f} GB")
    n = deep_probe_chds(
        idx, entries, chd, roots=clean,
        work_dir=Path(settings.work_dir) if settings.work_dir else None,
        log=log, cancel_event=cancel, on_progress=on_progress, detail=detail,
        slot_progress=slot, scratch_fallback=settings.scratch_dir or None,
        workers=head_workers, deep_workers=deep_cap, deep_budget=deep_budget)
    if detail is not None:
        detail(-1, 0, "")                 # schowaj pasek szczegółowy po CHD
    log(f"CHD zidentyfikowane (ekstrakcja): {n}")


class _LiveSignals(QObject):
    """Stan NA ŻYWO w trakcie naprawy (jak RomVault): wątek naprawy emituje,
    okno (wątek GUI) przestawia liczby DAT-u. Połączenie kolejkowane Qt."""
    game = Signal(str, str, object)          # dat_key, gra, {rom_lower: RomState}
    reload = Signal(object)                  # stan wszystkich DAT-ów po etapie 1


def _game_cat(states) -> str:
    """Kategoria gry (wspólna reguła z matchera): 'c'/'f'/'m'."""
    from ..core.matcher import game_category
    return game_category(states)


class _FnSignals(QObject):
    log = Signal(str)
    # object (nie int!) — postęp BAJTOWY dużych plików (CHD/ISO > 2,1 GB)
    # przekracza C++ int i emit Signal(int) rzuca OverflowError. object
    # przepuszcza Python int bez konwersji; skalowanie do paska robi UI.
    progress = Signal(object, object, str)   # OGÓLNY: done, total (0=nieokreślony)
    detail = Signal(object, object, str)     # SZCZEGÓŁOWY: bieżący plik
    slot = Signal(object, object, object, str)  # RÓWNOLEGŁY: slot, done, total, plik
    done = Signal(object, str)               # wynik, błąd ("" gdy ok)


class FnWorker(QRunnable):
    """Uruchamia funkcję w puli wątków; log i postęp przez sygnały.

    Funkcja dostaje (log, progress); progress(done, total, tekst) —
    total=0 oznacza pasek nieokreślony (samo „coś się dzieje").
    """

    def __init__(self, fn: Optional[Callable]):
        super().__init__()
        self.fn = fn                 # można ustawić po utworzeniu (przed start)
        self.signals = _FnSignals()

    @Slot()
    def run(self) -> None:
        try:
            result = self.fn(self.signals.log.emit, self.signals.progress.emit)
        except Exception as e:  # nie ubijaj GUI wyjątkiem wątku
            self.signals.done.emit(None, f"{e}\n{traceback.format_exc()}")
            return
        self.signals.done.emit(result, "")


class _PathRow(QWidget):
    """Etykieta + pole ścieżki + przycisk wyboru katalogu."""

    def __init__(self, label: str, value: str = "",
                 on_change: Optional[Callable[[str], None]] = None,
                 on_storage: Optional[Callable[[str], None]] = None,
                 storage_value: str = ""):
        super().__init__()
        self._on_change = on_change
        self._on_storage = on_storage
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(QLabel(label))
        self.edit = QLineEdit(value)
        self.edit.editingFinished.connect(self._changed)
        lay.addWidget(self.edit, 1)
        btn = QPushButton("…")
        btn.setFixedWidth(28)
        btn.clicked.connect(self._browse)
        lay.addWidget(btn)
        self.storage = None
        if on_storage is not None:
            self.storage = QComboBox()
            self.storage.addItem(tr("Auto"), "")
            self.storage.addItem(tr("🌐 NAS/sieć"), "nas")
            self.storage.addItem(tr("⚡ SSD/NVMe"), "ssd")
            self.storage.addItem(tr("💽 HDD"), "hdd")
            self.storage.setToolTip(tr(
                "Nośnik katalogu → liczba wątków skanu. NAS/SSD: kilka odczytów "
                "naraz (szybciej); HDD: 1 (równoległość szkodzi). Auto wykrywa "
                "dysk sieciowy."))
            ix = self.storage.findData(storage_value or "")
            self.storage.setCurrentIndex(ix if ix >= 0 else 0)
            self.storage.currentIndexChanged.connect(
                lambda _i: self._on_storage(self.storage.currentData())
                if self._on_storage else None)
            lay.addWidget(self.storage)

    def _browse(self) -> None:
        d = QFileDialog.getExistingDirectory(self, tr("Wybierz katalog"),
                                             self.edit.text() or "")
        if d:
            self.edit.setText(os.path.normpath(d))
            self._changed()

    def _changed(self) -> None:
        if self._on_change:
            self._on_change(self.edit.text().strip())

    @property
    def path(self) -> str:
        return self.edit.text().strip()


class SuiteWindow(QMainWindow):
    def __init__(self, settings: Settings):
        super().__init__()
        self.settings = settings
        self.pool = QThreadPool.globalInstance()
        self._busy = False
        self._workers: list[FnWorker] = []   # referencje na czas życia zadań
        from .. import __version__ as _ver
        self.setWindowTitle(tr("ROM Kombajn — chd_buddy") + f"  v{_ver}")
        self.resize(1080, 720)
        self._restore_geometry()      # pozycja/rozmiar z poprzedniej sesji

        central = QWidget()
        root = QVBoxLayout(central)
        self.row_workspace = _PathRow("Warsztat (katalog główny):",
                                      self.settings.workspace_dir,
                                      self._apply_workspace)
        self.row_workspace.setToolTip(tr(
            "Jeden katalog z podkatalogami: Emulatory, roms, bios, dat, "
            "to sort — ustawienie go wypełnia wszystkie ścieżki."))
        root.addWidget(self.row_workspace)
        self.tabs = QTabWidget()
        root.addWidget(self.tabs, 3)
        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.progress.setTextVisible(True)
        self.progress.setFormat("")
        root.addWidget(self.progress)
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(5000)
        self.log.setPlaceholderText(tr("Log operacji…"))
        root.addWidget(self.log, 1)
        # BUFOR LOGU: linie z wątku roboczego zbierane i dopisywane PACZKĄ co
        # 100 ms (jedno appendPlainText + jeden zapis pliku). Dawniej KAŻDA linia
        # osobno (2 widżety + zapis + flush) — przy seriach tysięcy linii
        # (podgląd: 110 tys. w 11 min, 23 tys./min) okno przycinało się 0,5–2 s.
        from PySide6.QtCore import QTimer as _QT
        self._log_buf: list = []
        self._log_timer = _QT(self)
        self._log_timer.timeout.connect(self._flush_log)
        self._log_timer.start(100)
        self.setCentralWidget(central)

        self._build_menu()
        self._build_tab_collection()
        self._build_tab_index()
        self._build_tab_art()
        self._build_tab_bios()
        self._build_tab_update()

        # START (0.6.99, model RomVaulta): drzewo z PLIKU STANU kolekcji — bez
        # NAS i bez liczenia; brak pliku stanu → pełne wczytanie DAT-ów
        if self.row_dats.path:
            from PySide6.QtCore import QTimer
            QTimer.singleShot(150, self._startup_load)

        # RAM DYSK na operacje tymczasowe — tworzymy w tle (inicjalizacja trwa),
        # by był gotowy zanim ruszy skan; usuwamy przy zamknięciu programu.
        if self.settings.ramdisk_enabled:
            from PySide6.QtCore import QTimer
            QTimer.singleShot(50, self._init_ramdisk)

    def _startup_load(self) -> None:
        """Start z pliku stanu kolekcji: lista DAT-ów, liczby (indeks liczb),
        skip, ToSort, kolejność katalogów — lokalne pliki, bez NAS. Gry DAT-ów
        doczytywane w tle z lokalnego cache; stan gier leniwie per DAT. Gdy
        pliku stanu nie ma (pierwszy start, inne DatRoot/rom_root) albo brak
        indeksu liczb — dotychczasowe pełne „Wczytaj DAT-y"."""
        import time as _t
        t0 = _t.monotonic()
        dats = self.row_dats.path
        roms = self.row_roms.path or dats
        from ..core.snapshot import load_snapshot
        snap = load_snapshot(dats, roms)
        counts: dict = {}
        saved_at = None
        if snap is not None:
            from ..core.datcache import load_counts
            saved_at, counts = load_counts(
                [self._dat_key(e) for e in snap.entries], build_missing=False)
        if snap is None or not counts:
            self._collection_load_dats()
            return
        from ..core.datcache import LazyStates
        from ..core.datstore import set_failed_dats
        set_failed_dats(snap.failed)
        self._entries = snap.entries
        self._reports_by_id = {}
        self._saved_at = saved_at
        self._saved_states = LazyStates(any_saved=True)
        self._folder_order = snap.order
        view = {"counts": counts, "skip": snap.skip, "tosort": snap.tosort,
                "order": snap.order}
        self._fill_dats(snap.entries, with_stats=True, view=view)
        self._log(f"Start z zapisanego stanu kolekcji ({len(snap.entries)} "
                  f"DAT-ów, wynik z {saved_at}, {_t.monotonic() - t0:.1f} s). "
                  f"Zmiany w katalogu DAT-ów (nowe/zmienione pliki .dat) — "
                  f"przycisk „Wczytaj DAT-y”.")
        self._start_games_loader(snap.entries)

    def _start_games_loader(self, entries) -> None:
        """Gry DAT-ów z lokalnego `dat_parse_cache` w TLE (bez NAS) — drzewo
        już jest; zadania (skan/naprawa) czekają na koniec (`_wait_games`)."""
        import threading
        ev = threading.Event()
        self._games_ready = ev
        ents = list(entries)

        def run():
            try:
                from ..core.gcpause import settle
                for e in ents:
                    if getattr(self, "_closing", False):
                        break
                    try:
                        e.load()
                    except Exception:
                        pass            # zadanie doczyta / zgłosi samo
                    # zamroź PO KAŻDYM DAT-cie (jak discover): bez tego pełne
                    # GC przeglądało rosnącą stertę milionów obiektów przy
                    # każdym kolejnym — 340 s zamiast kilku (pomiar 03.10)
                    settle()
            finally:
                ev.set()
        threading.Thread(target=run, name="dat-games", daemon=True).start()

    def _resave_snapshot(self) -> None:
        """Plik stanu z bieżących danych okna (np. po zmianie kolejności
        katalogów) — lokalny zapis, bez NAS poza kolejnością katalogów."""
        try:
            from ..core.datstore import failed_dats
            from ..core.folder_order import load_order
            from ..core.snapshot import save_snapshot
            dats = self.row_dats.path
            tv = getattr(self, "_tree_view", None) or {}
            self._folder_order = load_order(Path(dats))
            save_snapshot(self._entries or [], dats, self.row_roms.path or dats,
                          skip=tv.get("skip"), tosort=tv.get("tosort"),
                          order=self._folder_order, failed=failed_dats())
        except Exception as e:
            self._log(f"UWAGA: nie zapisano pliku stanu kolekcji: {e}")

    def _wait_games(self, progress=None) -> None:
        """Wątek ZADANIA: poczekaj, aż gry DAT-ów doczytają się w tle."""
        ev = getattr(self, "_games_ready", None)
        if ev is None or ev.is_set():
            return
        if progress is not None:
            progress(0, 0, tr("wczytuję DAT-y z cache…"))
        ev.wait()

    def _init_ramdisk(self) -> None:
        # tworzymy w tle BEZ blokady przycisków/okna postępu (nie przeszkadza
        # w auto-wczytaniu DAT-ów); log leci na żywo do dolnego panelu
        from ..core import ramdisk
        if not ramdisk.available():
            self._log("RAM dysk: brak ImDisk — operacje tymczasowe pójdą na "
                      "dysk z wolnym miejscem. (zainstaluj ImDisk, by trzymać "
                      "je w RAM)")
            return
        size = int(self.settings.ramdisk_size_gb or 40)
        letter = (self.settings.ramdisk_letter or "R")[:1]
        # SYNCHRONICZNIE: jeśli RAM dysk z poprzedniej sesji już istnieje,
        # zarejestruj go OD RAZU — inaczej pierwsza naprawa/konwersja mogłaby
        # zjechać na dysk fizyczny, zanim create() w tle ustawi _ACTIVE.
        if ramdisk.reuse_if_exists(letter):
            self._log(f"RAM dysk: wykryto istniejący {letter}: — używam.")
        worker = FnWorker(
            lambda log, prog: ramdisk.create(size_gb=size, letter=letter,
                                             log=log))
        worker.signals.log.connect(self._log)
        self._workers.append(worker)
        self.pool.start(worker)

    def _restore_geometry(self) -> None:
        """Przywraca pozycję/rozmiar okna z poprzedniej sesji (jeśli zapisane)."""
        g = getattr(self.settings, "ui_geometry", "") or ""
        if not g:
            return
        try:
            from PySide6.QtCore import QByteArray
            self.restoreGeometry(QByteArray.fromBase64(g.encode("ascii")))
        except Exception:
            pass

    def _collapsed_group_keys(self) -> list[str]:
        """Klucze grup-katalogów, które są ZWINIĘTE w drzewie DAT-ów."""
        out: list[str] = []

        def walk(item) -> None:
            data = item.data(0, Qt.ItemDataRole.UserRole)
            if (isinstance(data, str) and item.childCount()
                    and not item.isExpanded()):
                out.append(data)
            for i in range(item.childCount()):
                walk(item.child(i))

        for i in range(self.tree.topLevelItemCount()):
            walk(self.tree.topLevelItem(i))
        return out

    def _on_group_toggle(self, item) -> None:
        """Zapamiętuje zwinięcie/rozwinięcie grupy między sesjami."""
        if getattr(self, "_filling", False):
            return
        if not isinstance(item.data(0, Qt.ItemDataRole.UserRole), str):
            return
        try:
            self.settings.ui_collapsed_groups = self._collapsed_group_keys()
            self.settings.save()
        except Exception:
            pass

    def closeEvent(self, event) -> None:
        self._closing = True             # wątek doczytywania gier DAT-ów: stop
        # zapamiętaj pozycję/rozmiar okna i zwinięte grupy
        try:
            self.settings.ui_geometry = bytes(
                self.saveGeometry().toBase64()).decode("ascii")
            self.settings.ui_collapsed_groups = self._collapsed_group_keys()
            self.settings.save()
        except Exception:
            pass
        # DOMKNIĘCIE PRACY W TLE przed wyjściem. Zamknięcie okna gdy wątek/
        # podproces (skan/konwersja/chdman) WCIĄŻ działa = proces kończy się
        # „nieczysto" i bootloader PyInstaller nie może skasować katalogu
        # tymczasowego _MEI… (stąd „Failed to remove temporary directory").
        # Prosimy o przerwanie i CZEKAMY na zakończenie zadań (z limitem).
        try:
            if getattr(self, "_cancel_event", None) is not None:
                self._cancel_event.set()
            active = self.pool.activeThreadCount()
            if active:
                # krótko (wątek GUI stoi w tym czasie) — resztę ucina twarde
                # wyjście w main() po zamknięciu okna
                self._log(f"Zamykanie: czekam na {active} zadań w tle "
                          f"(do 3 s)…")
                self.pool.waitForDone(3000)
                still = self.pool.activeThreadCount()
                if still:
                    self._log(f"UWAGA: {still} zadań wciąż działa — może to "
                              f"blokować sprzątanie katalogu _MEI.")
            # DIAGNOSTYKA: żywe wątki i katalog _MEI (do namierzenia blokady)
            import threading
            alive = [t.name for t in threading.enumerate()
                     if t.is_alive() and t is not threading.main_thread()]
            if alive:
                self._log(f"Zamykanie: żywe wątki: {', '.join(alive[:8])}"
                          + (" …" if len(alive) > 8 else ""))
            mei = getattr(sys, "_MEIPASS", "")
            if mei:
                self._log(f"Zamykanie: katalog tymczasowy build (_MEI): {mei}")
        except Exception:
            pass
        # usuń ulotny RAM dysk przy zamknięciu (dane tymczasowe znikają z nim)
        try:
            from ..core import ramdisk
            letter = (self.settings.ramdisk_letter or "R")[:1]
            ramdisk.remove(letter=letter, log=self._log, attempts=2)
        except Exception:
            pass
        try:
            from ..core.db import close_all_connections
            close_all_connections(checkpoint=True)
        except Exception:
            pass
        super().closeEvent(event)

    def _apply_workspace(self, ws: str) -> None:
        if not ws:
            return
        if not Path(ws).is_dir():
            self._log(f"Warsztat (pole „Warsztat (katalog główny)” na górze "
                      f"okna): „{ws}” nie jest istniejącym katalogiem — "
                      f"zignorowano. To pole wskazuje JEDEN katalog-matkę "
                      f"(z podkatalogami Emulatory/roms/bios/dat/to sort); "
                      f"zostaw puste, jeśli ścieżki ustawiasz osobno.")
            return
        for msg in self.settings.apply_workspace(ws):
            self._log(f"Warsztat — {msg}")
        self.settings.save()
        # odśwież pola w zakładkach
        self.row_dats.edit.setText(self.settings.dat_root)
        self.row_roms.edit.setText(self.settings.rom_root)
        self.row_tosort.edit.setText(self.settings.tosort_dir)
        self.row_art.edit.setText(self.settings.rom_root)
        self.row_emus.edit.setText(self.settings.emulators_dir)
        self.row_bios.edit.setText(self.settings.bios_dir)

    # ── infrastruktura ────────────────────────────────────────────────────

    def _log(self, msg: str) -> None:
        """Linia logu → BUFOR (znacznik czasu z chwili zdarzenia); do widżetu i
        pliku trafia paczką w `_flush_log` (timer 100 ms)."""
        from datetime import datetime
        self._log_buf.append((datetime.now(), msg))

    _LOG_WIDGET_MAX = 5000               # = setMaximumBlockCount widżetu

    def _flush_log(self) -> None:
        buf = self._log_buf
        if not buf:
            return
        self._log_buf = []
        # widżet trzyma 5000 linii — starsze i tak by wypadły; dopisz tylko ogon
        self.log.appendPlainText(
            "\n".join(m for _t, m in buf[-self._LOG_WIDGET_MAX:]))
        # KOPIA DO PLIKU: gdy trwa operacja z otwartym logiem (skan/rebuild/…),
        # każda linia trafia też na dysk ze znacznikiem czasu. Awaria I/O nie
        # może ubić GUI — logujemy tylko do widżetu.
        fh = getattr(self, "_logf", None)
        if fh is not None:
            try:
                fh.write("".join(f"{t:%H:%M:%S}  {m}\n" for t, m in buf))
                fh.flush()
            except (OSError, ValueError):
                pass

    def _open_log_file(self, title: str) -> None:
        """Otwiera NOWY, datowany plik logu dla operacji (osobny dla skanu i dla
        rebuildu). Nazwa: <slug tytułu>_RRRR-MM-DD_GG-MM-SS.log w <baza>/logs.
        Data w nazwie = moment ROZPOCZĘCIA. Błąd I/O = pracujemy bez pliku."""
        self._flush_log()                  # linie sprzed operacji — nie do nowego
        self._close_log_file()
        self._logf = None
        self._logf_path = None
        try:
            import re as _re
            from datetime import datetime
            from ..core.settings import app_base_dir
            slug = _re.sub(r"[^\w]+", "_", title.strip().lower()).strip("_") or "log"
            d = app_base_dir() / "logs"
            d.mkdir(parents=True, exist_ok=True)
            ts = datetime.now()
            p = d / f"{slug}_{ts:%Y-%m-%d_%H-%M-%S}.log"
            fh = open(p, "w", encoding="utf-8")
            fh.write(f"# {title}\n# start: {ts:%Y-%m-%d %H:%M:%S}\n\n")
            fh.flush()
            self._logf = fh
            self._logf_path = p
        except OSError:
            self._logf = None
            self._logf_path = None

    def _close_log_file(self) -> None:
        self._flush_log()                  # dopisz zbuforowane linie przed zamknięciem
        fh = getattr(self, "_logf", None)
        if fh is not None:
            try:
                fh.close()
            except OSError:
                pass
        self._logf = None

    def _export_lists(self) -> None:
        """Eksport gier z OSTATNIEGO raportu do trzech datowanych plików .txt
        w <baza>/logs: have (komplet), do_naprawy, brak. Każda linia:
        'DAT :: gra   [stan]   ścieżka'. Wymaga wcześniejszego skanu/raportu."""
        reports = getattr(self, "_reports", None)
        if not reports:
            QMessageBox.information(
                self, tr("Kombajn"),
                tr("Najpierw uruchom „Skanuj i raportuj” albo „Znajdź naprawy”."))
            return
        from ..core.matcher import RomState
        rank = {RomState.MISSING: 3, RomState.NO_HASH: 3,
                RomState.WRONG_NAME: 2, RomState.ELSEWHERE: 2,
                RomState.CREATABLE: 2, RomState.HAVE: 1, RomState.HAVE_CHD: 1}
        have: list[str] = []
        tofix: list[str] = []
        miss: list[str] = []
        for rep in reports:
            dat = rep.entry.name
            worst: dict = {}
            for s in rep.statuses:
                cur = worst.get(s.game)
                if cur is None or rank[s.state] > rank[cur.state]:
                    worst[s.game] = s
            for gname, s in sorted(worst.items()):
                st = s.state
                if st in (RomState.HAVE, RomState.HAVE_CHD):
                    have.append(f"{dat} :: {gname}\t{s.source_path or s.canonical_path}")
                elif st in (RomState.WRONG_NAME, RomState.ELSEWHERE,
                            RomState.CREATABLE):
                    where = s.source_path or "(konwersja ze źródła)"
                    tofix.append(f"{dat} :: {gname}\t[{st.name}]\t"
                                 f"{where} -> {s.canonical_path}")
                else:
                    miss.append(f"{dat} :: {gname}\t[{st.name}]")
        try:
            from datetime import datetime
            from ..core.settings import app_base_dir
            d = app_base_dir() / "logs"
            d.mkdir(parents=True, exist_ok=True)
            ts = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
            paths = []
            for name, rows in (("have", have), ("do_naprawy", tofix),
                               ("brak", miss)):
                p = d / f"{name}_{ts}.txt"
                p.write_text(f"# {name}: {len(rows)} gier ({ts})\n\n"
                             + "\n".join(rows) + "\n", encoding="utf-8")
                paths.append(p)
            self._log(f"Eksport list: HAVE={len(have)}, do naprawy={len(tofix)}, "
                      f"brak={len(miss)} → {d}")
            QMessageBox.information(
                self, tr("Kombajn"),
                tr("Zapisano listy:") + "\n" + "\n".join(str(p) for p in paths))
        except OSError as e:
            self._log(f"BŁĄD eksportu list: {e}")
            QMessageBox.warning(self, tr("Kombajn"), str(e))

    def _save_setting(self, name: str, value: object) -> None:
        setattr(self.settings, name, value)
        self.settings.save()

    def _storage_override_for(self, path: str) -> str:
        """Zapisane ręczne nadpisanie nośnika dla katalogu ('' = auto)."""
        ov = self.settings.storage_overrides or {}
        return str(ov.get(os.path.normcase(os.path.abspath(str(path))), ""))

    def _set_storage_override(self, path: str, kind: str) -> None:
        """Zapisuje wybór nośnika katalogu (NAS/SSD/HDD) albo kasuje = Auto."""
        if not path:
            return
        ov = dict(self.settings.storage_overrides or {})
        key = os.path.normcase(os.path.abspath(str(path)))
        if kind:
            ov[key] = kind
        else:
            ov.pop(key, None)
        self.settings.storage_overrides = ov
        self.settings.save()
        from ..core.storage import storage_kind
        eff = storage_kind(path, ov)
        self._log(f"Nośnik [{path}]: {kind or 'auto'} (efektywnie: {eff}).")

    def _run(self, fn: Callable, on_done: Callable[[object], None],
             *, title: str = "") -> None:
        """Odpala funkcję w tle; blokuje przyciski i EDYCJĘ DAT-ów na czas pracy.

        `fn` dostaje (log, progress) — a jeśli przyjmuje trzeci argument,
        także `cancel` (threading.Event) do przerwania w dowolnym momencie.
        Gdy podano `title`, pokazujemy OSOBNE OKNO POSTĘPU z logiem na żywo
        i przyciskiem Przerwij.
        """
        import inspect
        import threading
        if self._busy:
            QMessageBox.information(self, tr("Kombajn"),
                                    tr("Poczekaj na zakończenie bieżącej operacji."))
            return
        self._busy = True
        self._set_buttons_enabled(False)
        self.progress.setRange(0, 0)          # nieokreślony do 1. sygnału
        self.progress.setFormat(tr("pracuję…"))
        cancel = threading.Event()
        self._cancel_event = cancel
        # ZAPIS LOGU DO PLIKU: osobny, datowany plik per operacja (skan vs
        # rebuild rozróżnia tytuł). Otwieramy tylko dla operacji nazwanych.
        if title:
            self._open_log_file(title)
        dlg = None
        if title:
            from .progress_dialog import ProgressDialog
            dlg = ProgressDialog(self, title, cancel)
            dlg.show()

        # ile argumentów przyjmuje fn: (log, prog) | +cancel | +detail
        try:
            nparams = len(inspect.signature(fn).parameters)
        except (TypeError, ValueError):
            nparams = 2
        worker = FnWorker(None)
        self._workers.append(worker)
        # STRAŻNIK CISZY: każde zdarzenie go „dotyka"; po 20 s ciszy sam loguje,
        # w której funkcji i na jakim pliku/grze stoi praca (każda faza, bez
        # łatania pętli po kolei). Emituje SUROWYM logiem (bez touch).
        from ..core.watchdog import StallWatch
        _watch = StallWatch(worker.signals.log.emit)

        def detail_emit(*a, _e=worker.signals.detail.emit):
            _watch.touch()
            _e(*a)

        def slot_emit(*a, _e=worker.signals.slot.emit):
            _watch.touch()
            _e(*a)
        if nparams >= 5:      # (log, prog, cancel, detail, slot)
            worker.fn = lambda log, prog: fn(log, prog, cancel, detail_emit,
                                             slot_emit)
        elif nparams == 4:    # (log, prog, cancel, detail)
            worker.fn = lambda log, prog: fn(log, prog, cancel, detail_emit)
        elif nparams == 3:    # (log, prog, cancel)
            worker.fn = lambda log, prog: fn(log, prog, cancel)
        else:                 # (log, prog)
            worker.fn = fn
        # gry DAT-ów doczytywane w tle po starcie z pliku stanu (0.6.99) —
        # każde zadanie najpierw czeka na komplet (w SWOIM wątku, nie okna)
        _fn0 = worker.fn

        def _after_games(log, prog, _f=_fn0):
            self._wait_games(prog)
            return _f(log, prog)
        worker.fn = _after_games

        # STRAŻ NAS + BEZ USYPIANIA na czas zadania: gdy dysk sieciowy zniknie
        # (uśpienie laptopa, restart routera) praca CZEKA z komunikatem i
        # wznawia się sama, zamiast sypać błędami/gubić pliki w indeksie.
        from ..core import netguard
        _nas_roots = [self.settings.rom_root, self.settings.dat_root,
                      *list(self.settings.tosort_dirs)]
        _inner = worker.fn

        def _guarded(log, prog, _inner=_inner):
            def _log(m, _l=log):
                _watch.touch()
                _l(m)

            def _prog(d, t, x, _p=prog):
                _watch.touch()
                _p(d, t, x)
            netguard.configure(_nas_roots, log=_log,
                               status=lambda m: _prog(0, 0, m), cancel=cancel)
            _watch.start()
            from ..core.gcpause import long_operation
            try:
                # zamrożenie wielkich struktur (DAT-y itd.) przed GC na czas
                # operacji — okno nie przycina się co kilkanaście s (pełne GC)
                with netguard.keep_awake(), long_operation():
                    return _inner(_log, _prog)
            finally:
                _watch.stop()
                netguard.reset()
        worker.fn = _guarded
        if dlg is not None:
            dlg.set_nas_roots([netguard.anchor(r) for r in _nas_roots if r])

        def _finish(result: object, err: str) -> None:
            self._busy = False
            self._cancel_event = None
            self._set_buttons_enabled(True)
            self.progress.setRange(0, 100)
            self.progress.setValue(100 if not err else 0)
            self.progress.setFormat(tr("gotowe") if not err else tr("błąd"))
            self._workers.remove(worker)
            if dlg is not None:
                dlg.finish(err)
            if err:
                self._log(f"BŁĄD: {err}")
            elif cancel.is_set():
                self._log("Operacja PRZERWANA — postęp zapisany, można wznowić.")
            # DOMKNIJ PLIK LOGU (po zapisaniu ostatnich linii: błąd/przerwanie)
            _lp = getattr(self, "_logf_path", None)
            if _lp is not None:
                self._log(f"Log zapisany: {_lp}")
                self._close_log_file()
                self._logf_path = None
            if err:
                QMessageBox.warning(self, tr("Kombajn"), tr("Operacja nie powiodła się:") + f"\n{err}")
                return
            on_done(result)

        worker.signals.log.connect(self._log)
        worker.signals.progress.connect(self._on_progress)
        if dlg is not None:
            worker.signals.log.connect(dlg.append_log)
            worker.signals.progress.connect(dlg.set_progress)
            worker.signals.detail.connect(dlg.set_detail)
            worker.signals.slot.connect(dlg.set_slot)
        worker.signals.done.connect(_finish)
        self.pool.start(worker)

    def _on_progress(self, done: int, total: int, text: str) -> None:
        if total > 0:
            # QProgressBar bierze 32-bit int — skaluj wielkie wartości (bajty)
            if total > 1_000_000:
                done = int(done * 1_000_000 / total)
                total = 1_000_000
            self.progress.setRange(0, total)
            self.progress.setValue(done)
            self.progress.setFormat(f"{text}  (%v/%m)")
        else:
            self.progress.setRange(0, 0)      # tryb nieokreślony
            self.progress.setFormat(text)

    def _set_buttons_enabled(self, on: bool) -> None:
        for b in self._action_buttons:
            b.setEnabled(on)

    def _build_menu(self) -> None:
        m = self.menuBar().addMenu(tr("Narzędzia"))
        act_glob = QAction(tr("Ustawienia globalne DAT-ów (format / nazwy / "
                              "rom_root)…"), self)
        act_glob.triggered.connect(lambda: self._folder_settings("*"))
        m.addAction(act_glob)
        act_keys = QAction(tr("Klucze API grafik (SGDB / IGDB / TheGamesDB)…"),
                           self)
        act_keys.triggered.connect(self._edit_api_keys)
        m.addAction(act_keys)
        act_ram = QAction(tr("RAM dysk (operacje tymczasowe)…"), self)
        act_ram.triggered.connect(self._edit_ramdisk)
        m.addAction(act_ram)
        act_comp = QAction(tr("Kompresja (CHD / ZIP / RVZ)…"), self)
        act_comp.triggered.connect(self._edit_compression)
        m.addAction(act_comp)
        act_lang = QAction(tr("Język / Language…"), self)
        act_lang.triggered.connect(self._edit_language)
        m.addAction(act_lang)
        m.addSeparator()
        act = QAction(tr("Klasyczne narzędzie CHD…"), self)
        act.triggered.connect(self._open_chd_tool)
        m.addAction(act)

    def _edit_api_keys(self) -> None:
        """Prosty dialog z kluczami API źródeł grafik."""
        from PySide6.QtWidgets import QDialog, QDialogButtonBox, QFormLayout
        dlg = QDialog(self)
        dlg.setWindowTitle(tr("Klucze API — źródła grafik"))
        dlg.resize(560, 220)
        form = QFormLayout(dlg)
        e_sgdb = QLineEdit(self.settings.sgdb_api_key)
        e_igdb_id = QLineEdit(self.settings.igdb_client_id)
        e_igdb_sec = QLineEdit(self.settings.igdb_client_secret)
        e_tgdb = QLineEdit(self.settings.tgdb_api_key)
        form.addRow(tr("SteamGridDB — klucz:"), e_sgdb)
        form.addRow(tr("IGDB — Client ID:"), e_igdb_id)
        form.addRow(tr("IGDB — Client Secret:"), e_igdb_sec)
        form.addRow(tr("TheGamesDB — klucz:"), e_tgdb)
        note = QLabel(tr("IGDB: dev.twitch.tv → Application (Client ID + Secret). "
                      "TheGamesDB: forums.thegamesdb.net. Puste = źródło "
                      "wyłączone. Libretro działa bez klucza."))
        note.setWordWrap(True)
        form.addRow(note)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok
                              | QDialogButtonBox.StandardButton.Cancel)
        bb.accepted.connect(dlg.accept)
        bb.rejected.connect(dlg.reject)
        form.addRow(bb)
        if dlg.exec():
            self.settings.sgdb_api_key = e_sgdb.text().strip()
            self.settings.igdb_client_id = e_igdb_id.text().strip()
            self.settings.igdb_client_secret = e_igdb_sec.text().strip()
            self.settings.tgdb_api_key = e_tgdb.text().strip()
            self.settings.save()
            self._log("Klucze API zapisane.")

    def _edit_ramdisk(self) -> None:
        """Ustawienia RAM dysku (ImDisk) na operacje tymczasowe."""
        from PySide6.QtWidgets import (QDialog, QDialogButtonBox, QFormLayout,
                                       QSpinBox)
        from ..core import ramdisk
        dlg = QDialog(self)
        dlg.setWindowTitle(tr("RAM dysk — operacje tymczasowe"))
        dlg.resize(560, 240)
        form = QFormLayout(dlg)
        chk_en = QCheckBox(tr("Używaj RAM dysku (ImDisk) do wypakowania/przepakowania"))
        chk_en.setChecked(bool(self.settings.ramdisk_enabled))
        chk_admin = QCheckBox(tr(
            "Uruchamiaj CAŁY program jako administrator (UAC przy starcie)"))
        chk_admin.setChecked(bool(getattr(self.settings, "auto_elevate", True)))
        chk_admin.setToolTip(tr(
            "Potrzebne do SYMLINKÓW, gdy tryb dewelopera Windows jest wyłączony "
            "(ten sam przełącznik co „uruchamiaj jako administrator (auto)” w "
            "pasku). Bez admina RAM dysk tworzony jest osobnym promptem UAC. "
            "Zmiana działa po restarcie programu."))
        sp_size = QSpinBox()
        sp_size.setRange(2, 512)
        sp_size.setSuffix(" GB")
        sp_size.setValue(int(self.settings.ramdisk_size_gb or 40))
        e_letter = QLineEdit((self.settings.ramdisk_letter or "R")[:1])
        e_letter.setMaxLength(1)
        e_letter.setFixedWidth(40)
        e_scratch = _PathRow(tr("Katalog tymczasowy (fallback):"),
                             self.settings.scratch_dir)
        e_scratch.setToolTip(tr(
            "Gdy RAM dysk jest nieaktywny albo za mały na daną operację — "
            "pliki tymczasowe idą TUTAJ (a nie na dysk kolekcji). Puste = "
            "automatyczny wybór dysku z największym zapasem."))
        avail = tr("ImDisk wykryty") if ramdisk.available() else \
            tr("ImDisk NIEwykryty — operacje pójdą na dysk fizyczny")
        note = QLabel(
            f"{avail}.\n\nRAM dysk trzyma pliki tymczasowe (wypakowany obraz, "
            "przepakowanie CHD) w pamięci — nie zapycha dysku kolekcji i nic "
            "nie zostaje po przerwaniu. Kolejność scratcha: RAM dysk → katalog "
            "tymczasowy (fallback) → automat. Rozmiar musi zmieścić NAJWIĘKSZE "
            "pojedyncze wypakowanie (duże PS2/DVD ≈ 8 GB). Za duży rozmiar na "
            "mało RAM = błąd „za mało pamięci” (wtedy zmniejsz). Zmiana działa "
            "po restarcie programu.")
        note.setWordWrap(True)
        form.addRow(chk_en)
        form.addRow(chk_admin)
        form.addRow(tr("Rozmiar:"), sp_size)
        form.addRow(tr("Litera dysku:"), e_letter)
        form.addRow(e_scratch)
        form.addRow(note)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok
                              | QDialogButtonBox.StandardButton.Cancel)
        bb.accepted.connect(dlg.accept)
        bb.rejected.connect(dlg.reject)
        form.addRow(bb)
        if dlg.exec():
            self.settings.ramdisk_enabled = chk_en.isChecked()
            self.settings.auto_elevate = chk_admin.isChecked()
            self.settings.ramdisk_size_gb = int(sp_size.value())
            self.settings.ramdisk_letter = (e_letter.text().strip() or "R")[:1].upper()
            self.settings.scratch_dir = e_scratch.path
            self.settings.save()
            self._log(f"RAM dysk: zapisano (włączony={self.settings.ramdisk_enabled}, "
                      f"{self.settings.ramdisk_size_gb} GB, "
                      f"{self.settings.ramdisk_letter}:). Zmiana po restarcie.")

    def _edit_compression(self) -> None:
        """Poziomy kompresji CHD / ZIP / RVZ (używane przy naprawie/konwersji)."""
        from PySide6.QtWidgets import (QDialog, QDialogButtonBox, QFormLayout,
                                       QComboBox, QSpinBox)
        from ..core import presets
        dlg = QDialog(self)
        dlg.setWindowTitle(tr("Kompresja (CHD / ZIP / RVZ)"))
        dlg.resize(560, 260)
        form = QFormLayout(dlg)
        cmb = QComboBox()
        cmb.addItems(presets.PRESET_NAMES)
        cmb.setCurrentText(self.settings.compression_preset)
        cmb.setToolTip(tr("CHD: dobór kodeków chdman. default = chdman decyduje; "
                          "max = najlepsza kompresja (wolniej); fast = szybciej; "
                          "none = bez kompresji."))
        sp_zip = QSpinBox(); sp_zip.setRange(0, 9)
        sp_zip.setValue(int(self.settings.zip_level))
        sp_zip.setToolTip(tr("ZIP: poziom kompresji. 0 = bez kompresji (szybko), "
                             "6 = domyślny, 9 = najmniejszy plik (wolniej)."))
        cmb_zipm = QComboBox()
        cmb_zipm.addItems(["deflate", "zstd"])
        cmb_zipm.setCurrentText(getattr(self.settings, "zip_method", "deflate"))
        cmb_zipm.setToolTip(tr(
            "Metoda ZIP: deflate = działa w KAŻDYM emulatorze/scraperze "
            "(zalecane). zstd = mniejszy plik, ale wiele narzędzi go NIE czyta "
            "(błąd „Failed to inflate”)."))
        sp_rvz = QSpinBox(); sp_rvz.setRange(1, 22)
        sp_rvz.setValue(int(self.settings.rvz_level))
        sp_rvz.setToolTip(tr("RVZ (GameCube/Wii): poziom zstd 1–22. 5 = domyślny; "
                             "wyżej = mniejszy plik, wolniej."))
        sp_blk = QSpinBox(); sp_blk.setRange(32, 2048); sp_blk.setSingleStep(32)
        sp_blk.setSuffix(" KB"); sp_blk.setValue(int(self.settings.rvz_block_kb))
        sp_blk.setToolTip(tr("RVZ: rozmiar bloku (128 KB = domyślny)."))
        form.addRow(tr("Preset kompresji CHD:"), cmb)
        form.addRow(tr("Poziom ZIP (0–9):"), sp_zip)
        form.addRow(tr("Metoda ZIP:"), cmb_zipm)
        form.addRow(tr("Poziom RVZ (zstd 1–22):"), sp_rvz)
        form.addRow(tr("Blok RVZ:"), sp_blk)
        note = QLabel(tr("Poziomy działają przy naprawie/konwersji do formatu "
                         "docelowego. CHD to wybór kodeków (nie liczba). Zmiana "
                         "działa od następnej konwersji."))
        note.setWordWrap(True)
        form.addRow(note)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok
                              | QDialogButtonBox.StandardButton.Cancel)
        bb.accepted.connect(dlg.accept)
        bb.rejected.connect(dlg.reject)
        form.addRow(bb)
        if dlg.exec():
            self.settings.compression_preset = cmb.currentText()
            self.settings.zip_level = int(sp_zip.value())
            self.settings.zip_method = cmb_zipm.currentText()
            self.settings.rvz_level = int(sp_rvz.value())
            self.settings.rvz_block_kb = int(sp_blk.value())
            self.settings.save()
            self._log(tr("Kompresja zapisana:") +
                      f" CHD={self.settings.compression_preset}, "
                      f"ZIP={self.settings.zip_level}/"
                      f"{self.settings.zip_method}, "
                      f"RVZ=zstd{self.settings.rvz_level}/"
                      f"{self.settings.rvz_block_kb}KB.")
            if self.settings.zip_method == "zstd":
                QMessageBox.warning(self, tr("Kompresja ZIP"), tr(
                    "Wybrano ZSTD dla ZIP. Mniejsze pliki, ale wiele emulatorów "
                    "i scraperów NIE odczyta takich archiwów (błąd „Failed to "
                    "inflate”). Użyj tylko, gdy Twoje narzędzia wspierają ZSTD."))

    def _edit_language(self) -> None:
        """Wybór języka interfejsu (zmiana po restarcie)."""
        from PySide6.QtWidgets import (QDialog, QDialogButtonBox, QFormLayout,
                                       QComboBox)
        from ..core import i18n
        dlg = QDialog(self)
        dlg.setWindowTitle(tr("Język / Language"))
        dlg.resize(460, 160)
        form = QFormLayout(dlg)
        cmb = QComboBox()
        for code, label in i18n.LANGUAGES.items():
            cmb.addItem(label, code)
        cur = i18n.get_language()
        idx = cmb.findData(cur)
        cmb.setCurrentIndex(idx if idx >= 0 else 0)
        form.addRow(tr("Język / Language"), cmb)
        note = QLabel(tr("Wybierz język interfejsu. Zmiana zadziała po "
                         "restarcie programu."))
        note.setWordWrap(True)
        form.addRow(note)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok
                              | QDialogButtonBox.StandardButton.Cancel)
        bb.accepted.connect(dlg.accept)
        bb.rejected.connect(dlg.reject)
        form.addRow(bb)
        if dlg.exec():
            code = cmb.currentData() or "pl"
            if code != self.settings.language:
                self.settings.language = code
                self.settings.save()
                self._log(tr("Język zapisany. Uruchom program ponownie, aby "
                             "zastosować."))
                QMessageBox.information(self, tr("Język / Language"),
                                        tr("Język zapisany. Uruchom program "
                                           "ponownie, aby zastosować."))

    def _open_chd_tool(self) -> None:
        from .main_window import MainWindow
        self._chd_win = MainWindow(self.settings)
        self._chd_win.show()

    # ── zakładka: Kolekcja (DAT) ──────────────────────────────────────────

    def _build_tab_collection(self) -> None:
        w = QWidget()
        lay = QVBoxLayout(w)
        self.row_dats = _PathRow(tr("Katalog DAT-ów:"), self.settings.dat_root,
                                 lambda v: self._save_setting("dat_root", v))
        self.row_roms = _PathRow(
            tr("Katalog ROM-ów:"), self.settings.rom_root,
            lambda v: self._save_setting("rom_root", v),
            on_storage=lambda k: self._set_storage_override(self.row_roms.path, k),
            storage_value=self._storage_override_for(self.settings.rom_root))
        self.row_tosort = _PathRow(
            tr("ToSort (nieznane):"), self.settings.tosort_dir,
            lambda v: self._save_setting("tosort_dir", v),
            on_storage=lambda k: self._set_storage_override(self.row_tosort.path, k),
            storage_value=self._storage_override_for(self.settings.tosort_dir))
        lay.addWidget(self.row_dats)
        lay.addWidget(self.row_roms)
        lay.addWidget(self.row_tosort)

        btns = QHBoxLayout()
        self.btn_load_dats = QPushButton(tr("📋 Wczytaj DAT-y"))
        self.btn_load_dats.setToolTip(tr("Pokaż drzewo DAT-ów i liczby ROM-ów "
                                      "BEZ skanowania kolekcji (szybkie)."))
        self.btn_load_dats.clicked.connect(self._collection_load_dats)
        self.btn_report = QPushButton(tr("🔍 Skanuj i raportuj"))
        self.btn_report.setToolTip(tr("Skanuje kolekcję i pokazuje per DAT: ile "
                                   "plików na miejscu, ile do naprawy, ile "
                                   "brak — statystyki widać wprost przy DAT-cie."))
        self.btn_report.clicked.connect(self._collection_report)
        self.btn_find = QPushButton(tr("🔎 Znajdź naprawy"))
        self.btn_find.setToolTip(tr(
            "Liczy PLAN naprawy z wyników ostatniego skanu — nic nie zmienia "
            "na dysku. Pokazuje dokładnie co i skąd zostanie przeniesione, "
            "przepakowane albo podlinkowane."))
        self.btn_find.clicked.connect(lambda: self._collection_fix(dry=True))
        self.btn_fix = QPushButton(tr("🔧 Napraw (wykonaj)"))
        self.btn_fix.setToolTip(tr("Wykonuje plan z ostatniego skanu — NIE skanuje "
                                "ponownie. Walidacja SHA-1 przy wypakowaniu i "
                                "round-trip przy CHD. Można przerwać w każdej "
                                "chwili; zrobione zostaje zrobione."))
        self.btn_fix.clicked.connect(lambda: self._collection_fix(dry=False))
        self.chk_clean = QCheckBox(tr("nieznane → ToSort"))
        self.chk_incomplete = QCheckBox(tr("buduj też niekompletne gry"))
        self.chk_del_tosort = QCheckBox(tr("usuń z ToSort pliki już na miejscu"))
        self.chk_del_tosort.setToolTip(tr(
            "Plik w ToSort, którego potwierdzona kopia jest już we właściwej "
            "lokalizacji (identyczny SHA-1), jest KASOWANY jako zbędny."))
        self.chk_convert = QCheckBox(tr("konwertuj do formatu docelowego"))
        self.chk_convert.setToolTip(tr(
            "Po naprawie przepakowuje pliki do formatu z reguł (kartridż→ZIP, "
            "płyta→CHD, GameCube/Wii→RVZ). Każda konwersja weryfikowana; "
            "źródło kasowane dopiero po sukcesie. Wymaga chdman/DolphinTool."))
        self.chk_dedup = QCheckBox(tr("kopie potwierdzonych → hardlinki"))
        self.chk_dedup.setToolTip(tr(
            "Po naprawie fizyczne KOPIE potwierdzonych plików (w drzewie "
            "ROM-ów i ToSort) są zamieniane na HARDLINKI (ten sam wolumin, "
            "także NAS Z:) — dane leżą na dysku raz, kopia fizyczna zostaje "
            "w katalogu DAT-a rodzica. Symlink tylko awaryjnie (inny wolumin)."))
        # Opcje naprawy — TRWAŁE: wczytaj z ustawień i zapisuj przy zmianie.
        self._fix_opt_chks = {
            "fix_clean": self.chk_clean,
            "fix_incomplete": self.chk_incomplete,
            "fix_del_tosort": self.chk_del_tosort,
            "fix_convert": self.chk_convert,
            "fix_dedup": self.chk_dedup,
        }
        for _attr, _chk in self._fix_opt_chks.items():
            _chk.setChecked(bool(getattr(self.settings, _attr)))
            _chk.toggled.connect(
                lambda on, a=_attr: self._save_setting(a, on))
        from ..core.levels import FIX_LEVEL_INFO, FixLevel
        # Poziom skanu ZNIKNĄŁ — model jest automatyczny: plik ZNANY z cache
        # (ta sama ścieżka+rozmiar+mtime) jest brany z bazy, a plik NOWY albo
        # zmieniony jest zawsze liczony w pełni i — gdy to CHD — identyfikowany
        # głęboko. Wymuszenie pełnego przeliczenia to osobny przycisk poniżej.
        self.btn_force_scan = QPushButton(tr("🔄 Wymuś pełny skan katalogu…"))
        self.btn_force_scan.setToolTip(tr(
            "Przelicza sumy WSZYSTKICH plików we wskazanym katalogu, także już "
            "znanych z cache. Normalnie niepotrzebne — nowe pliki i tak są "
            "liczone w pełni automatycznie."))
        self.btn_force_scan.clicked.connect(self._force_full_scan)
        self.cmb_fix = QComboBox()
        for lvl in FixLevel:
            label, tip = FIX_LEVEL_INFO[lvl]
            self.cmb_fix.addItem(label, lvl)
            self.cmb_fix.setItemData(self.cmb_fix.count() - 1, tip,
                                     Qt.ItemDataRole.ToolTipRole)
        self.cmb_fix.setCurrentIndex(1)      # NORMAL domyślnie
        self.btn_cue_rebuild = QPushButton(tr("🔧 Odbuduj CHD wg cue"))
        self.btn_cue_rebuild.setToolTip(
            "CHD ze sklejonym układem ścieżek (zrobione ze złym/bez cue) są "
            "przebudowywane na kanoniczne: ścieżki weryfikowane SHA-1 z "
            "DAT-em, cue z biblioteki dat\\cues (paczki Redump Cuesheets — "
            "mogą zostać w zipach). Stary plik podmieniany dopiero po "
            "pełnej weryfikacji (createcd + round-trip).")
        self.btn_cue_rebuild.clicked.connect(self._rebuild_chds_cue)
        self.btn_export = QPushButton(tr("📄 Eksport list…"))
        self.btn_export.setToolTip(tr(
            "Zapisuje trzy pliki (have / do_naprawy / brak) z ostatniego "
            "skanu/raportu do podkatalogu logs — do przejrzenia poza programem."))
        self.btn_export.clicked.connect(self._export_lists)
        for b in (self.btn_load_dats, self.btn_report, self.btn_find,
                  self.btn_fix):
            btns.addWidget(b)
        btns.addWidget(self.btn_cue_rebuild)
        btns.addWidget(self.btn_force_scan)
        btns.addWidget(self.btn_export)
        btns.addWidget(QLabel(tr("naprawa:")))
        btns.addWidget(self.cmb_fix)
        btns.addWidget(self.chk_clean)
        btns.addWidget(self.chk_incomplete)
        btns.addWidget(self.chk_del_tosort)
        btns.addWidget(self.chk_convert)
        # przycisk poziomów kompresji TUŻ przy opcji konwersji (widoczny wprost)
        self.btn_comp = QPushButton(tr("⚙ poziomy…"))
        self.btn_comp.setToolTip(tr("Poziomy kompresji CHD / ZIP / RVZ używane "
                                    "przy konwersji do formatu docelowego."))
        self.btn_comp.clicked.connect(self._edit_compression)
        btns.addWidget(self.btn_comp)
        btns.addWidget(self.chk_dedup)
        btns.addStretch()
        lay.addLayout(btns)

        # --- symlinki: stan uprawnień + jawna opcja + podniesienie (UAC) -----
        from ..core.elevate import symlink_status
        can_link, link_msg = symlink_status()
        srow = QHBoxLayout()
        self.chk_links = QCheckBox(tr("twórz hardlinki dla DAT-ów dzieci"))
        self.chk_links.setChecked(can_link)
        self.chk_links.setEnabled(can_link)
        self.chk_links.setToolTip(tr(
            "DAT-y dzieci dostają HARDLINKI do plików rodzica (ten sam "
            "wolumin, także NAS Z: — dane na dysku raz). Symlink tylko "
            "awaryjnie (inny wolumin). Gdy linku NIE DA SIĘ utworzyć, nic nie "
            "jest kopiowane — te miejsca zostają puste."))
        self.lbl_links = QLabel(link_msg)
        self.lbl_links.setWordWrap(True)
        self.lbl_links.setStyleSheet(
            "color: %s;" % ("green" if can_link else "#b00"))
        self.btn_admin = QPushButton(tr("🛡 Uruchom jako administrator"))
        self.btn_admin.setToolTip(tr(
            "Restart programu z podniesionymi uprawnieniami (UAC), by móc "
            "tworzyć symlinki. Alternatywa: włącz tryb dewelopera Windows."))
        self.btn_admin.clicked.connect(self._relaunch_admin)
        self.btn_admin.setVisible(not can_link)
        # AUTO-ADMIN: przy starcie program prosi o podniesienie (UAC). Trwałe.
        self.chk_admin_auto = QCheckBox(tr("uruchamiaj jako administrator (auto)"))
        self.chk_admin_auto.setChecked(bool(self.settings.auto_elevate))
        self.chk_admin_auto.setToolTip(tr(
            "Przy każdym starcie program prosi o podniesienie uprawnień (UAC) — "
            "potrzebne do tworzenia SYMLINKÓW, gdy tryb dewelopera Windows jest "
            "wyłączony. Odmowa UAC = program działa bez admina (symlinki nie "
            "powstaną; RAM dysk utworzy się osobnym promptem UAC). Zmiana od "
            "następnego startu."))
        self.chk_admin_auto.toggled.connect(
            lambda on: self._save_setting("auto_elevate", on))
        srow.addWidget(self.chk_links)
        srow.addWidget(self.chk_admin_auto)
        srow.addWidget(self.btn_admin)
        srow.addWidget(self.lbl_links, 1)
        lay.addLayout(srow)

        hier = QHBoxLayout()
        self.btn_hier = QPushButton(tr("⚙ Zależności DAT-ów (rodzic/dziecko)…"))
        self.btn_hier.setToolTip(tr("Osobne okno: DAT-y pogrupowane po PLATFORMIE. "
                                 "W obrębie platformy ustalasz, który DAT jest "
                                 "rodzicem (trzyma pliki fizycznie), a które "
                                 "dziećmi (hardlinki). Zapisuje _priorytet.txt."))
        self.btn_hier.clicked.connect(self._open_hierarchy_dialog)
        self.btn_datsettings = QPushButton(tr("⚙ Ustawienia zaznaczonego DAT-a…"))
        self.btn_datsettings.setToolTip(tr("Katalog docelowy, układ (podkatalog/"
                                        "płasko), format przechowywania, reguły."))
        self.btn_datsettings.clicked.connect(self._open_dat_settings)
        hier.addWidget(self.btn_hier)
        hier.addWidget(self.btn_datsettings)
        hier.addStretch()
        lay.addLayout(hier)

        # 3 panele obok siebie (RomVault): DAT-y | gry | pliki
        split = QSplitter(Qt.Orientation.Horizontal)

        self.tree = QTreeWidget()      # panel 1: DAT-y (grupy katalogów)
        self.tree.setHeaderLabels(["DAT / katalog", "gier", "komplet",
                                   "do naprawy", "brak"])
        self.tree.setColumnWidth(0, 340)
        for c in range(1, 5):
            self.tree.setColumnWidth(c, 70)
        self.tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self._tree_menu)
        # zaznaczanie wielu DAT-ów (Ctrl/Shift) do zbiorczej edycji ustawień
        self.tree.setSelectionMode(
            QAbstractItemView.SelectionMode.ExtendedSelection)
        self.tree.itemExpanded.connect(self._tree_expanded)
        # pamiętaj zwinięcie/rozwinięcie grup między sesjami
        self.tree.itemExpanded.connect(self._on_group_toggle)
        self.tree.itemCollapsed.connect(self._on_group_toggle)
        self.tree.currentItemChanged.connect(self._on_dat_selected)
        self.tree.itemChanged.connect(self._on_tree_item_changed)
        self._filling = False
        from PySide6.QtGui import QKeySequence, QShortcut
        for _seq, _d in (("Ctrl+Up", -1), ("Ctrl+Down", +1)):
            _sc = QShortcut(QKeySequence(_seq), self.tree)
            _sc.setContext(Qt.ShortcutContext.WidgetShortcut)
            _sc.activated.connect(lambda _d=_d: self._move_current_folder(_d))

        # panel 2: gry wybranego DAT-a + wybór sortowania
        mid = QWidget()
        mid_lay = QVBoxLayout(mid)
        mid_lay.setContentsMargins(0, 0, 0, 0)
        sort_row = QHBoxLayout()
        sort_row.addWidget(QLabel(tr("Sortuj gry:")))
        self.game_sort = QComboBox()
        self.game_sort.addItem(tr("alfabetycznie"), "alpha")
        self.game_sort.addItem(tr("rozmiar (malejąco)"), "size")
        self.game_sort.currentIndexChanged.connect(
            lambda _i: self._on_dat_selected(self.tree.currentItem(), None))
        sort_row.addWidget(self.game_sort)
        sort_row.addWidget(QLabel(tr("Pokaż:")))
        self.game_filter = QComboBox()
        self.game_filter.addItem(tr("wszystkie"), "all")
        self.game_filter.addItem(tr("✅ tylko komplet"), "complete")
        self.game_filter.addItem(tr("🔧 tylko do naprawy"), "fix")
        self.game_filter.addItem(tr("⛔ tylko brakujące"), "missing")
        self.game_filter.addItem(tr("◐ niekompletne (brak części plików)"), "partial")
        self.game_filter.setToolTip(tr(
            "Filtruje listę gier po stanie z ostatniego skanu."))
        self.game_filter.currentIndexChanged.connect(
            lambda _i: self._on_dat_selected(self.tree.currentItem(), None))
        sort_row.addWidget(self.game_filter)
        # filtr JĘZYKA tłumaczeń (uzupełniany po skanie z indeksu wariantów)
        sort_row.addWidget(QLabel(tr("Język:")))
        self.lang_filter = QComboBox()
        self.lang_filter.addItem(tr("wszystkie języki"), "")
        self.lang_filter.setToolTip(tr(
            "Pokazuje gry mające dostępne tłumaczenie w tym języku "
            "(lub już podmienione na ten język)."))
        self.lang_filter.currentIndexChanged.connect(
            lambda _i: self._on_dat_selected(self.tree.currentItem(), None))
        sort_row.addWidget(self.lang_filter)
        sort_row.addStretch()
        mid_lay.addLayout(sort_row)
        self.game_list = QTreeWidget()
        self.game_list.setHeaderLabels(["Gra", "plików", "status"])
        self.game_list.setColumnWidth(0, 320)
        self.game_list.setRootIsDecorated(False)
        self.game_list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.game_list.customContextMenuRequested.connect(self._game_menu)
        self.game_list.currentItemChanged.connect(self._on_game_selected)
        mid_lay.addWidget(self.game_list, 1)

        self.rom_list = QTreeWidget()   # panel 3: pliki wybranej gry + sumy
        self.rom_list.setHeaderLabels(["Plik", "rozmiar", "CRC / SHA-1",
                                       "status", "naprawa (skąd)"])
        self.rom_list.setColumnWidth(0, 280)
        self.rom_list.setColumnWidth(3, 80)
        self.rom_list.setRootIsDecorated(False)

        split.addWidget(self.tree)
        split.addWidget(mid)
        split.addWidget(self.rom_list)
        split.setSizes([420, 380, 420])
        lay.addWidget(split, 1)
        self.tabs.addTab(w, tr("Kolekcja (DAT)"))

        # pamięć raportu: id(DatEntry) -> DatReport (statusy per ROM)
        self._reports_by_id: dict = {}
        # PRZEPIS: raporty z ostatniego skanu (naprawa z nich korzysta,
        # nie skanuje ponownie) + wynik ostatniego „Znajdź naprawy"
        self._reports: Optional[list] = None
        self._plan = None
        self._cancel_event = None
        # wczytany z cache stan raportu: dat_abspath -> {gra: {rom: RomState}}
        self._saved_states: dict = {}
        self._saved_at: Optional[str] = None
        # liczby NA ŻYWO: pozycja drzewa i liczniki per DAT (budowane w _fill_dats)
        self._dat_items: dict = {}
        self._dat_counts: dict = {}
        self._live = _LiveSignals()
        self._live.game.connect(self._on_live_game)
        self._live.reload.connect(self._on_live_reload)

    def _dat_key(self, entry) -> str:
        return str(Path(os.path.abspath(entry.dat_path)))

    def _game_statuses_for(self, entry):
        """{gra: {rom_lower: status}} — z żywego raportu ALBO z cache.
        status ma pola .state/.source_path/.member/.via_chd (kolory + akcja)."""
        rep = self._reports_by_id.get(id(entry))
        if rep is not None:
            m: dict = {}
            for s in rep.statuses:
                m.setdefault(s.game, {})[s.rom.name.lower()] = s
            return m
        return self._saved_states.get(self._dat_key(entry))

    def _game_states_for(self, entry):
        """Mapa {gra: {rom_lower: RomState}} (same stany — do kolorów/liczb)."""
        statuses = self._game_statuses_for(entry)
        if not statuses:
            return statuses
        return {g: {rn: s.state for rn, s in roms.items()}
                for g, roms in statuses.items()}

    def _rom_statuses_for(self, entry):
        """{gra: {rom_lower: status}} — do pokazania AKCJI naprawy (żywy
        raport lub cache; cache carries source/member od wersji 2)."""
        return self._game_statuses_for(entry)

    @staticmethod
    def _display_order(items, dat_root: Path, key, order=None):
        """Kolejność WYŚWIETLANIA katalogów = ich PRIORYTET (_kolejnosc.json):
        katalog wyżej ma pierwszeństwo nad niższymi, niewymienione alfabetycznie
        — dokładnie tak, jak są przetwarzane. W katalogu DAT-y alfabetycznie.
        `order` — już wczytana kolejność (plik stanu, bez NAS); None = z pliku."""
        from ..core.folder_order import folder_rank, load_order
        if order is None:
            order = load_order(dat_root)

        def sort_key(x):
            entry = key(x)
            return (folder_rank(entry.dat_path, dat_root, order),
                    entry.name.lower())
        return sorted(items, key=sort_key)

    def _group_parent(self, dat_root: Path, dat_path: Path,
                      groups: dict) -> Optional[QTreeWidgetItem]:
        """Węzeł-grupa odzwierciedlający katalog DAT-a względem dat_root
        (tworzony w razie potrzeby). None => DAT leży w korzeniu."""
        try:
            parts = dat_path.parent.relative_to(dat_root).parts
        except ValueError:
            parts = ()
        parent = None
        key: tuple = ()
        for part in parts:
            key = key + (part,)
            node = groups.get(key)
            if node is None:
                node = QTreeWidgetItem([f"📁 {part}", "", "", "", ""])
                f = node.font(0)
                f.setBold(True)
                node.setFont(0, f)
                # checkbox grupy: zaznacza/odznacza WSZYSTKIE DAT-y w środku
                # (AutoTristate: klik na grupie ustawia dzieci, stan dzieci
                # ustawia grupę — pełne/częściowe/puste)
                node.setFlags(node.flags() | Qt.ItemFlag.ItemIsUserCheckable
                              | Qt.ItemFlag.ItemIsAutoTristate)
                node.setCheckState(0, Qt.CheckState.Checked)
                # ścieżka folderu (klucz reguły) jako string na węźle grupy
                node.setData(0, Qt.ItemDataRole.UserRole, "/".join(key))
                if parent is None:
                    self.tree.addTopLevelItem(node)
                else:
                    parent.addChild(node)
                groups[key] = node
            parent = node
        return parent

    def _tree_expanded(self, item: QTreeWidgetItem) -> None:
        """Grupy-katalogi w lewym panelu są rozwinięte od razu; DAT-y są
        liśćmi (gry pokazują się w środkowym panelu po kliknięciu DAT-a)."""
        return

    # ── panel 1 → 2: gry wybranego DAT-a ──────────────────────────────────

    @staticmethod
    def _game_state_maps(report):
        """Z DatReport: {gra: {nazwa_romu: RomState}} oraz {gra: najgorszy}."""
        from ..core.matcher import RomState
        rank = {RomState.MISSING: 3, RomState.NO_HASH: 3,
                RomState.WRONG_NAME: 2, RomState.ELSEWHERE: 2,
                RomState.CREATABLE: 2,
                RomState.HAVE: 1, RomState.HAVE_CHD: 1}
        maps: dict = {}
        worst: dict = {}
        for s in report.statuses:
            maps.setdefault(s.game, {})[s.rom.name.lower()] = s.state
            cur = worst.get(s.game)
            if cur is None or rank[s.state] > rank[cur]:
                worst[s.game] = s.state
        return maps, worst

    def _sorted_games(self, games):
        """Gry posortowane wg wyboru użytkownika, ZAWSZE z grupowaniem
        wielodyskowym: dyski tej samej gry sąsiadują (po numerze dysku)."""
        from ..core.playlists import DISC_RE, strip_disc
        mode = self.game_sort.currentData()

        def disc_no(g):
            m = DISC_RE.search(g.name)
            return int(m.group(1)) if m else 0

        grouped: dict = {}
        for g in games:
            grouped.setdefault(strip_disc(g.name).lower(), []).append(g)
        if mode == "size":
            keys = sorted(grouped, key=lambda k: -sum(
                sum(r.size for r in g.roms) for g in grouped[k]))
        else:
            keys = sorted(grouped)
        out = []
        for k in keys:
            out.extend(sorted(grouped[k], key=disc_no))
        return out

    def _on_dat_selected(self, current, _previous) -> None:
        from ..core.datstore import DatEntry
        self.game_list.clear()
        self.rom_list.clear()
        entry = current.data(0, Qt.ItemDataRole.UserRole) if current else None
        if not isinstance(entry, DatEntry):
            return
        from ..core.matcher import RomState
        maps = self._game_states_for(entry) or {}
        statuses = self._rom_statuses_for(entry)   # pełne RomStatus (akcje)
        rank = {RomState.MISSING: 3, RomState.NO_HASH: 3,
                RomState.WRONG_NAME: 2, RomState.ELSEWHERE: 2,
                RomState.CREATABLE: 2,
                RomState.HAVE: 1, RomState.HAVE_CHD: 1}
        worst = {g: max(roms.values(), key=lambda st: rank[st])
                 for g, roms in maps.items()}
        want = self.game_filter.currentData()
        # kontekst TŁUMACZEŃ: podmienione sloty i dostępne warianty
        from ..core.translations import base_title as _bt
        _store = getattr(self, "_trans_store", None)
        _vindex = getattr(self, "_variant_index", {}) or {}
        _want_lang = (self.lang_filter.currentData()
                      if hasattr(self, "lang_filter") else "") or ""
        self.game_list.setUpdatesEnabled(False)
        LIMIT = 50000
        shown = 0
        for game in self._sorted_games(entry.load().games):
            if shown >= LIMIT:
                self.game_list.addTopLevelItem(QTreeWidgetItem(
                    ["… (dalsze pozycje ukryte — zawęź filtrem)", "", ""]))
                break
            stt = worst.get(game.name)
            roms = maps.get(game.name) or {}
            have_any = any(s in (RomState.HAVE, RomState.HAVE_CHD)
                           for s in roms.values())
            if stt in (RomState.HAVE, RomState.HAVE_CHD):
                col, note, kind = _GREEN, "komplet", "complete"
            elif stt in (RomState.WRONG_NAME, RomState.ELSEWHERE,
                         RomState.CREATABLE):
                col, note, kind = _YELLOW, "do naprawy", "fix"
            elif stt in (RomState.MISSING, RomState.NO_HASH):
                if have_any:      # część plików jest, część brakuje
                    col, note, kind = _YELLOW, "niekompletna", "partial"
                else:
                    col, note, kind = _RED, "brak", "missing"
            else:
                col, note, kind = None, "", "unknown"
            if want != "all" and kind != want:
                continue
            # TŁUMACZENIA: podmieniony slot / dostępne warianty + filtr języka
            _sub = _store.get(entry.name, game.name) if _store else None
            _avail = _vindex.get(_bt(game.name), [])
            _langs_avail = {lg for v in _avail for lg in v.langs}
            if _want_lang:
                _sub_lang = (_want_lang in (_sub.get("lang", "") if _sub else ""))
                if not (_sub_lang or _want_lang in _langs_avail):
                    continue
            disp = game.name
            if _sub:
                disp = f"🌐 {game.name}"
                note = (note + " · " if note else "") + tr("tłumaczenie") \
                    + (f" [{_sub.get('lang')}]" if _sub.get("lang") else "")
            elif _avail:
                disp = f"{game.name}  🌐"
            # ZŁY KONTENER CHD (np. gra DVD zrobiona jako CD) — wyraźna nota,
            # żeby odróżnić od zwykłej „złej nazwy". Naprawia „Odbuduj CHD wg cue".
            _sl = statuses.get(game.name) if statuses else None
            if _sl and any(getattr(s, "bad_container", False) for s in _sl):
                note = (note + " · " if note else "") + tr("zły kontener CHD")
                disp = f"🧩 {disp}"
            # ZŁA METODA ZIP (zstd/lzma — niezgodne z emulatorami): odróżnij od
            # zwykłej „złej nazwy". Naprawa przepakowuje na deflate.
            if _sl and any(getattr(s, "bad_zip_method", False) for s in _sl):
                note = (note + " · " if note else "") + tr("zła metoda ZIP")
                disp = f"🗜 {disp}"
            shown += 1
            it = QTreeWidgetItem([disp, str(len(game.roms)), note])
            it.setData(0, Qt.ItemDataRole.UserRole, game)
            it.setData(0, Qt.ItemDataRole.UserRole + 1, maps.get(game.name))
            it.setData(0, Qt.ItemDataRole.UserRole + 2,
                       statuses.get(game.name) if statuses else None)
            if col is not None:
                for c in range(3):
                    it.setBackground(c, QBrush(col))
            self.game_list.addTopLevelItem(it)
        self.game_list.setUpdatesEnabled(True)

    # ── panel 2 → 3: pliki wybranej gry z sumami kontrolnymi ──────────────

    @staticmethod
    def _fix_action(s) -> str:
        """Opis, NA CZYM polega naprawa danego pliku (skąd trafi na miejsce)."""
        from ..core.matcher import RomState
        if s is None or s.state in (RomState.HAVE, RomState.HAVE_CHD):
            return ""
        if s.state == RomState.CREATABLE:
            return "utwórz pusty plik-znacznik (0 bajtów)"
        if s.state in (RomState.MISSING, RomState.NO_HASH):
            return "brak źródła — nie da się naprawić"
        src = Path(s.source_path)
        if getattr(s, "via_archive", False):
            if not getattr(s, "archive_names_ok", True):
                return (f"przepakuj {src.name} — zła nazwa w archiwum "
                        f"(zawartość OK)")
            return f"przenieś całe archiwum {src.name} (bez wypakowania)"
        if s.member:
            return f"wypakuj z {src.name} :: {s.member}"
        if s.via_chd:
            return f"z CHD {src.name} (przemianuj na kanoniczną nazwę)"
        if s.state == RomState.WRONG_NAME:
            return f"przemianuj / przenieś z {src.name} (ten sam katalog)"
        return f"przenieś z {s.source_path}"

    def _on_game_selected(self, current, _previous) -> None:
        from ..core.datfile import DatGame
        from ..core.matcher import RomState
        self.rom_list.clear()
        game = current.data(0, Qt.ItemDataRole.UserRole) if current else None
        if not isinstance(game, DatGame):
            return
        state_map = current.data(0, Qt.ItemDataRole.UserRole + 1)
        status_map = current.data(0, Qt.ItemDataRole.UserRole + 2)
        for rom in game.roms:
            size = f"{rom.size:,} B".replace(",", " ") if rom.size else ""
            sums = "  ".join(x for x in (
                f"CRC {rom.crc}" if rom.crc else "",
                f"SHA1 {rom.sha1[:16]}…" if rom.sha1 else "") if x)
            it = QTreeWidgetItem([f"📄 {rom.name}", size, sums, "", ""])
            it.setToolTip(0, f"{rom.name}\nrozmiar: {rom.size} B\n"
                             f"CRC32: {rom.crc}\nMD5: {rom.md5}\n"
                             f"SHA-1: {rom.sha1}")
            if state_map is not None:
                st = state_map.get(rom.name.lower())
                if st in (RomState.HAVE, RomState.HAVE_CHD):
                    col, txt = _GREEN, "jest"
                elif st == RomState.CREATABLE:
                    col, txt = _YELLOW, "do utworzenia"
                elif st in (RomState.WRONG_NAME, RomState.ELSEWHERE):
                    col, txt = _YELLOW, "do naprawy"
                else:
                    col, txt = _RED, "brak"
                it.setText(3, txt)
                if status_map is not None:
                    action = self._fix_action(status_map.get(rom.name.lower()))
                    it.setText(4, action)
                    if action:
                        it.setToolTip(4, action)
                for c in range(5):
                    it.setBackground(c, QBrush(col))
            self.rom_list.addTopLevelItem(it)

    def _game_menu(self, pos) -> None:
        from ..core.datfile import DatGame
        it = self.game_list.itemAt(pos)
        if it is None:
            return
        game = it.data(0, Qt.ItemDataRole.UserRole)
        if not isinstance(game, DatGame):
            return
        entry = self._current_entry()
        if entry is None:
            return
        menu = QMenu(self)
        act = menu.addAction(tr("🖼 Stwórz ikonę:") + f" {game.name}…")
        act.triggered.connect(lambda: self._icon_for_game(entry, game.name))
        act_up = menu.addAction(tr("⬆ Aktualizuj z nowszej wersji…"))
        act_up.triggered.connect(lambda: self._update_game_from_newer(entry, game))
        # --- TŁUMACZENIA ---
        menu.addSeparator()
        store = getattr(self, "_trans_store", None)
        vindex = getattr(self, "_variant_index", {}) or {}
        from ..core.translations import base_title as _bt
        has_variants = bool(vindex.get(_bt(game.name)))
        act_sub = menu.addAction(tr("🌐 Podmień na tłumaczenie…"))
        act_sub.setEnabled(has_variants)
        act_sub.triggered.connect(
            lambda: self._substitute_translation(entry, game))
        act_man = menu.addAction(tr("🌐 Podmień plik ręcznie…"))
        act_man.triggered.connect(
            lambda: self._substitute_manual(entry, game))
        if store and store.has(entry.name, game.name):
            act_rst = menu.addAction(tr("↩ Cofnij podmianę tłumaczenia"))
            act_rst.triggered.connect(
                lambda: self._restore_translation(entry, game))
        menu.exec(self.game_list.viewport().mapToGlobal(pos))

    # --- TŁUMACZENIA: filtr języka + podmiany ------------------------------

    def _refresh_lang_filter(self) -> None:
        """Uzupełnia combo języków z indeksu wariantów (zachowuje wybór)."""
        if not hasattr(self, "lang_filter"):
            return
        from ..core.translations import all_languages
        cur = self.lang_filter.currentData()
        self.lang_filter.blockSignals(True)
        self.lang_filter.clear()
        self.lang_filter.addItem(tr("wszystkie języki"), "")
        for lg in all_languages(getattr(self, "_variant_index", {}) or {}):
            self.lang_filter.addItem(lg, lg)
        i = self.lang_filter.findData(cur)
        self.lang_filter.setCurrentIndex(i if i >= 0 else 0)
        self.lang_filter.blockSignals(False)

    def _game_canonical(self, entry, game):
        """Ścieżka kanoniczna slotu gry JEDNOPLIKOWEJ (v1). None gdy wieloplik."""
        data = [r for r in game.roms
                if not r.name.lower().endswith((".cue", ".gdi"))]
        if len(data) != 1:
            return None
        return entry.target_dir / data[0].name

    def _preserve_dir(self, entry):
        from ..core.translations import preserve_dir_for
        tosort = self.row_tosort.path or (self.row_roms.path + "/to sort")
        return preserve_dir_for(tosort, entry.name)

    def _substitute_translation(self, entry, game) -> None:
        from PySide6.QtWidgets import QInputDialog, QMessageBox
        from ..core.translations import (variants_for, apply_substitution)
        store = getattr(self, "_trans_store", None)
        vindex = getattr(self, "_variant_index", {}) or {}
        if store is None:
            QMessageBox.warning(self, tr("Tłumaczenia"),
                                tr("Najpierw wykonaj skan kolekcji."))
            return
        lang = (self.lang_filter.currentData() or "") \
            if hasattr(self, "lang_filter") else ""
        variants = variants_for(vindex, game.name, lang=lang)
        if not variants:
            QMessageBox.information(self, tr("Tłumaczenia"),
                                    tr("Brak dostępnych tłumaczeń dla tej gry."))
            return
        labels = [f"[{v.lang_str}] {v.game}  ({v.dat_name})" for v in variants]
        choice, ok = QInputDialog.getItem(
            self, tr("Podmień na tłumaczenie"),
            tr("Wybierz wariant dla „{}”:").format(game.name),
            labels, 0, False)
        if not ok:
            return
        variant = variants[labels.index(choice)]
        canonical = self._game_canonical(entry, game)
        if canonical is None:
            QMessageBox.warning(self, tr("Tłumaczenia"),
                                tr("V1 obsługuje gry jednoplikowe."))
            return
        preserve = self._preserve_dir(entry)
        from ..core.translations import slot_path
        fmt = getattr(entry, "store_format", "keep")
        slot = slot_path(canonical, Path(variant.canonical), game.name, fmt)
        if QMessageBox.question(
                self, tr("Podmień na tłumaczenie"),
                tr("Gra: {}\nWariant: {}\n\nOryginał → {}\nSlot {} → symlink "
                   "do tłumaczenia.\n\nKontynuować?")
                .format(game.name, variant.game, preserve, slot.name)) \
                != QMessageBox.StandardButton.Yes:
            return
        ok2 = apply_substitution(canonical, Path(variant.canonical), preserve,
                                 game_name=game.name, store_format=fmt,
                                 zip_method=getattr(self.settings, "zip_method", "deflate"),
                                 index=None, make_links=True, dry_run=False,
                                 log=self._log)
        if not ok2:
            QMessageBox.warning(self, tr("Tłumaczenia"),
                                tr("Podmiana nie powiodła się (patrz log)."))
            return
        store.set(entry.name, game.name, variant)
        store.save()
        self._log(f"TŁUMACZENIE zapisane: {game.name} -> {variant.game}")
        self._on_dat_selected(self.tree.currentItem(), None)

    def _substitute_manual(self, entry, game) -> None:
        from PySide6.QtWidgets import QFileDialog, QMessageBox
        from ..core.translations import apply_substitution, parse_langs
        from ..core.fileindex import hash_file
        store = getattr(self, "_trans_store", None)
        if store is None:
            QMessageBox.warning(self, tr("Tłumaczenia"),
                                tr("Najpierw wykonaj skan kolekcji."))
            return
        canonical = self._game_canonical(entry, game)
        if canonical is None:
            QMessageBox.warning(self, tr("Tłumaczenia"),
                                tr("V1 obsługuje gry jednoplikowe."))
            return
        start = self.row_roms.path or ""
        repl, _ = QFileDialog.getOpenFileName(
            self, tr("Plik zastępujący (tłumaczenie) dla: ") + game.name, start)
        if not repl:
            return
        replp = Path(repl)
        preserve = self._preserve_dir(entry)
        from ..core.translations import slot_path
        fmt = getattr(entry, "store_format", "keep")
        if QMessageBox.question(
                self, tr("Podmień plik ręcznie"),
                tr("Slot: {}\nZamiennik: {}\n\nOryginał → {}\n\nKontynuować?")
                .format(slot_path(canonical, replp, game.name, fmt).name, replp.name,
                        preserve)) \
                != QMessageBox.StandardButton.Yes:
            return
        if not apply_substitution(canonical, replp, preserve, game_name=game.name,
                                  store_format=fmt,
                                  zip_method=getattr(self.settings, "zip_method", "deflate"),
                                  index=None, make_links=True, dry_run=False,
                                  log=self._log):
            QMessageBox.warning(self, tr("Tłumaczenia"),
                                tr("Podmiana nie powiodła się (patrz log)."))
            return
        try:
            _c, _m, sha1 = hash_file(replp)
        except OSError:
            sha1 = ""
        langs = parse_langs(replp.name)
        store.set_manual(entry.name, game.name, sha1=sha1, name=replp.name,
                         src=str(replp), lang=",".join(langs))
        store.save()
        self._log(f"TŁUMACZENIE (ręczne) zapisane: {game.name} -> {replp.name}")
        self._on_dat_selected(self.tree.currentItem(), None)

    def _restore_translation(self, entry, game) -> None:
        from PySide6.QtWidgets import QMessageBox
        from ..core.translations import restore_original
        store = getattr(self, "_trans_store", None)
        if store is None:
            return
        canonical = self._game_canonical(entry, game)
        if canonical is None:
            return
        preserve = self._preserve_dir(entry)
        if QMessageBox.question(
                self, tr("Cofnij podmianę"),
                tr("Przywrócić oryginał gry „{}” z {}?")
                .format(game.name, preserve)) \
                != QMessageBox.StandardButton.Yes:
            return
        restore_original(canonical, preserve, game_name=game.name, index=None,
                         dry_run=False, log=self._log)
        store.remove(entry.name, game.name)
        store.save()
        self._log(f"ODTWORZONO oryginał: {game.name}")
        self._on_dat_selected(self.tree.currentItem(), None)

    def _update_game_from_newer(self, entry, game) -> None:
        """Aktualizuje grę do NOWSZEJ wersji: wskaż plik(i), podgląd+korekta,
        stara wersja → ToSort, nowa → docelowy, wpis w DAT zaktualizowany."""
        from PySide6.QtWidgets import QFileDialog, QMessageBox
        from ..core.dirrules import DirRules
        from ..core.update_game import UpdatePlan, apply_update, roms_from_files
        start = self.row_tosort.path or self.row_roms.path or ""
        # nowsza wersja to POJEDYNCZE pliki czy CAŁY katalog (np. pack MSU-1)?
        box = QMessageBox(self)
        box.setWindowTitle(tr("Aktualizuj z nowszej wersji"))
        box.setText(tr("Nowsza wersja „{}” to:").format(game.name))
        b_files = box.addButton(tr("Pliki…"), QMessageBox.ButtonRole.AcceptRole)
        b_dir = box.addButton(tr("Katalog…"), QMessageBox.ButtonRole.AcceptRole)
        box.addButton(QMessageBox.StandardButton.Cancel)
        box.exec()
        clicked = box.clickedButton()
        if clicked is b_dir:
            d = QFileDialog.getExistingDirectory(
                self, tr("Katalog z NOWSZĄ wersją: ") + game.name, start)
            if not d:
                return
            new_files = sorted((p for p in Path(d).rglob("*") if p.is_file()),
                               key=lambda p: p.name.lower())
            if not new_files:
                QMessageBox.warning(self, tr("Aktualizacja gry"),
                                    tr("Katalog jest pusty (brak plików)."))
                return
        elif clicked is b_files:
            files, _ = QFileDialog.getOpenFileNames(
                self, tr("Wskaż plik(i) NOWSZEJ wersji: ") + game.name, start)
            if not files:
                return
            new_files = [Path(f) for f in files]
        else:
            return
        dat_root = Path(self.row_dats.path)
        rules = DirRules(dat_root) if dat_root.is_dir() else None
        eff = rules.for_entry(entry) if rules else {}
        fmt = eff.get("format", getattr(entry, "store_format", "keep"))
        subdir = bool(eff.get("subdir_per_game", True))
        # STARE pliki tej gry w docelowym (z ostatniego raportu — HAVE/WRONG)
        old_files: list = []
        st_map = (self._rom_statuses_for(entry) or {}).get(game.name, {})
        from ..core.paths import dir_prefix
        tprefix = dir_prefix(entry.target_dir)
        for s in st_map.values():
            sp = getattr(s, "source_path", "") or ""
            if sp and os.path.normcase(sp).startswith(tprefix) and Path(sp).is_file():
                old_files.append(Path(sp))
        old_files = list({os.path.normcase(str(p)): p for p in old_files}.values())
        same_format = (fmt in ("keep", "", "extract")
                       or all(f.suffix.lower().lstrip(".") == fmt
                              for f in new_files))

        def job(log, progress):
            roms = roms_from_files(
                new_files, on_progress=lambda i, n, nm:
                    progress(i, n, f"licz sumy: {nm}"))
            return roms

        def done(roms):
            plan = UpdatePlan(
                game_name=game.name, dat_path=Path(entry.dat_path),
                target_dir=entry.target_dir, store_format=fmt, subdir=subdir,
                old_files=old_files, new_files=new_files, new_roms=roms,
                same_format=same_format)
            if not self._confirm_update(plan):
                return
            db = self.settings.index_db_path or None
            tosort = self.row_tosort.path

            def apply_job(log, progress):
                from ..core.fileindex import FileIndex
                with FileIndex(Path(db) if db else None) as idx:
                    ok = apply_update(
                        plan, index=idx, tosort=Path(tosort) if tosort else None,
                        dry_run=False, log=log)
                return ok

            self._run(apply_job, lambda ok: self._after_update(plan, ok),
                      title=tr("Aktualizacja gry"))

        self._run(job, done, title=tr("Liczę sumy nowej wersji"))

    def _confirm_update(self, plan) -> bool:
        """Podgląd aktualizacji z możliwością KOREKTY nazwy gry (gdy źle
        wykryta). Zwraca True gdy user zatwierdzi."""
        from PySide6.QtWidgets import (QDialog, QDialogButtonBox, QLabel,
                                       QLineEdit, QPlainTextEdit, QVBoxLayout)
        dlg = QDialog(self)
        dlg.setWindowTitle(tr("Aktualizuj grę z nowszej wersji"))
        dlg.resize(680, 460)
        lay = QVBoxLayout(dlg)
        lay.addWidget(QLabel(tr("Gra w DAT do zaktualizowania (popraw, jeśli "
                                "źle wykryta):")))
        edit = QLineEdit(plan.game_name)
        lay.addWidget(edit)
        info = QPlainTextEdit(); info.setReadOnly(True)
        lines = [tr("DAT: ") + Path(plan.dat_path).name,
                 tr("Katalog docelowy: ") + str(plan.target_dir),
                 tr("Format: ") + str(plan.store_format)
                 + ("" if plan.same_format else tr("  (inny format — nowe pliki "
                    "zostaną w źródle; uruchom Napraw, by skonwertować)")),
                 "", tr("STARA wersja → ToSort:")]
        lines += [f"   {p}" for p in plan.old_files] or ["   (brak/na miejscu)"]
        lines += ["", tr("NOWA wersja ({} plik.):").format(len(plan.new_roms))]
        for r in plan.new_roms:
            lines.append(f"   {r.name}  ({r.size} B, crc {r.crc}, "
                         f"sha1 {r.sha1[:12]}…)")
        lines += ["", tr("→ wpis w DAT zostanie NADPISANY tymi ROM-ami "
                         "(kopia .bak).")]
        info.setPlainText("\n".join(lines))
        lay.addWidget(info, 1)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok
                              | QDialogButtonBox.StandardButton.Cancel)
        bb.accepted.connect(dlg.accept); bb.rejected.connect(dlg.reject)
        lay.addWidget(bb)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return False
        plan.game_name = edit.text().strip() or plan.game_name
        return True

    def _after_update(self, plan, ok) -> None:
        if ok:
            self._log(f"[AKTUALIZACJA] '{plan.game_name}': zaktualizowano DAT "
                      f"i podmieniono plik(i); indeks już zaktualizowany — „Znajdź "
                      f"naprawy” odświeży stan (bez skanu plików).")
            extra = ("." if plan.same_format else tr(
                " — a potem „Napraw”, by skonwertować nowe pliki do formatu "
                "docelowego."))
            QMessageBox.information(
                self, tr("Aktualizacja gry"),
                tr("Zaktualizowano grę i DAT. Uruchom „Skanuj i raportuj”, "
                   "by odświeżyć stan") + extra)
        else:
            QMessageBox.warning(self, tr("Aktualizacja gry"),
                                tr("Aktualizacja nie powiodła się (szczegóły "
                                   "w logu)."))

    def _current_entry(self):
        from ..core.datstore import DatEntry
        it = self.tree.currentItem()
        d = it.data(0, Qt.ItemDataRole.UserRole) if it else None
        return d if isinstance(d, DatEntry) else None

    def _collection_load_dats(self) -> None:
        """Szybkie wczytanie samego drzewa DAT-ów (bez skanowania ROM-ów)."""
        dats = self.row_dats.path
        if not dats or not Path(dats).is_dir():
            QMessageBox.warning(self, tr("Kombajn"),
                                tr("Wskaż istniejący katalog DAT-ów."))
            return
        roms = self.row_roms.path or dats
        _tosorts = list(self.settings.tosort_dirs)

        def job(log: Callable[[str], None], progress, cancel):
            from ..core.datstore import DatStore
            from ..core.dirrules import DirRules, apply_rule_targets
            # cancel wpięty → zamknięcie programu przerywa wczytywanie z NAS
            # (inaczej proces wisiał do końca parsowania — minuty).
            entries = DatStore(dats, roms).discover(
                log=log, cancel=cancel, on_progress=lambda i, n, t:
                    progress(i, n, f"wczytuję DAT: {t}"))
            if cancel.is_set():
                return entries
            rules = DirRules(dats)
            if rules.error:
                log(("BŁĄD: " if rules.fatal else "UWAGA: ") + rules.error)
            from ..core.dirrules import pop_notices
            for _m in pop_notices():
                log(_m)
            # skip NIE usuwa DAT-a z drzewa — zostaje SZARY z odznaczonym
            # checkboxem (inaczej nie da się go z powrotem włączyć!);
            # ze skanowania wyklucza go dopiero raport.
            skipped = {e.name for e in entries if rules.for_entry(e)["skip"]}
            apply_rule_targets(entries, rules, roms, log=log)
            log(f"Wczytano {len(entries)} DAT-ów"
                + (f" (wyłączonych skip: {len(skipped)} — szare, "
                   f"zaznacz checkbox by włączyć)" if skipped else ""))
            # liczby/reguły/ToSort dla drzewa — w wątku (0.6.96); liczby z
            # indeksu liczb, stan gier leniwie per DAT, zapis pliku stanu
            # (kolejny start bez liczenia, 0.6.99)
            from ..core.viewdata import prepare_view
            log("Wczytuję wynik ostatniego skanu…")
            view = prepare_view(entries, dat_root=dats, tosort_dirs=_tosorts,
                                log=log, progress=progress,
                                snapshot_roots=(dats, roms))
            return entries, (view["saved_at"], view["states"]), view

        self._run(job, self._fill_dats_loaded)

    def _fill_dats_loaded(self, result) -> None:
        """Wczytanie bez skanu: lewy panel DAT-ów; kliknij DAT → gry → pliki.
        Jeśli jest zapamiętany raport — pokaż ostatni znany stan (kolory).
        `result` = (entries, (saved_at, states)) z wątku tła; lista entries
        (np. przerwane wczytywanie) → stany doczytujemy tu (bez NAS)."""
        view = None
        if isinstance(result, tuple):
            entries, (self._saved_at, self._saved_states) = result[0], result[1]
            view = result[2] if len(result) > 2 else None
        else:
            entries = result or []
            # przerwane wczytywanie: stan leniwie per DAT (0.6.99), bez
            # wczytywania wszystkich DAT-ów w wątku okna
            from ..core.datcache import LazyStates
            self._saved_states = LazyStates()
        self._reports_by_id = {}
        self._entries = entries
        has_saved = bool(self._saved_states)
        self._fill_dats(entries, with_stats=has_saved, view=view)
        extra = (f" Pokazuję ostatni skan z {self._saved_at} — Skanuj i "
                 f"raportuj odświeży." if has_saved else
                 " Przycisk Skanuj i raportuj doda statusy jest/brak.")
        self._log(f"Wczytano {len(entries)} DAT-ów.{extra}")
        # START NATYCHMIASTOWY, BEZ PRZELICZANIA: naprawa zapisuje podsumowanie
        # NA BIEŻĄCO (po etapie 1 i po każdym DAT-cie etapu 2), więc zapisany
        # stan odpowiada indeksowi także po zamknięciu programu w trakcie
        # naprawy (user 29.09: „wszystko mamy zapisane — start ma być
        # natychmiastowy"). „Napraw" i tak planuje z indeksu.

    # ── osobne okno: zależności rodzic → dzieci PER PLATFORMA ─────────────

    def _open_hierarchy_dialog(self) -> None:
        entries = getattr(self, "_entries", None)
        if not entries:
            QMessageBox.information(self, tr("Zależności"),
                                   tr("Najpierw wczytaj DAT-y (przycisk Wczytaj "
                                   "DAT-y albo Skanuj i raportuj)."))
            return
        from .hierarchy_dialog import HierarchyDialog
        dlg = HierarchyDialog(self, entries, Path(self.row_dats.path),
                              Path(self.row_roms.path))
        if dlg.exec():
            self._log(f"Zależności/katalogi zapisane. Kolejny raport/naprawa "
                      f"użyje nowych ustawień.")

    def _open_dat_settings(self) -> None:
        entry = self._current_entry()
        if entry is None:
            QMessageBox.information(self, tr("Ustawienia DAT-a"),
                                   tr("Zaznacz DAT w lewym panelu."))
            return
        from .dat_settings_dialog import DatSettingsDialog
        dlg = DatSettingsDialog(self, entry, Path(self.row_dats.path),
                                Path(self.row_roms.path))
        if dlg.exec():
            self._log(f"Ustawienia DAT-a {entry.name} zapisane w _reguly.json.")

    # ── menu kontekstowe: ikony per gra / per DAT ─────────────────────────

    def _tree_menu(self, pos) -> None:
        from ..core.datfile import DatGame
        from ..core.datstore import DatEntry
        if self._busy:
            # G: w trakcie skanu/naprawy NIE wolno zmieniać ustawień DAT-ów —
            # plan i wyniki dotyczą stanu sprzed zmiany.
            QMessageBox.information(
                self, tr("Trwa operacja"),
                tr("W trakcie skanowania/naprawy nie można zmieniać ustawień "
                   "DAT-ów.\nPo zmianie ustawień zrób ponownie skan (szybki) "
                   "i Znajdź naprawy."))
            return
        it = self.tree.itemAt(pos)
        if it is None:
            return
        data = it.data(0, Qt.ItemDataRole.UserRole)
        # węzeł ToSort => własne menu (skan / dodanie / usunięcie katalogu)
        if isinstance(data, tuple) and data and data[0] == "tosort":
            _tag, ts_path, ts_idx = data
            menu = QMenu(self)
            a_scan = menu.addAction(tr("🔄 Wymuś pełny skan tego katalogu"))
            a_scan.triggered.connect(
                lambda: self._force_full_scan_path(ts_path))
            a_add = menu.addAction(tr("➕ Dodaj kolejny katalog ToSort…"))
            a_add.triggered.connect(self._add_tosort_extra)
            if ts_idx == 0:
                a_move = menu.addAction(tr("📁 Zmień lokalizację głównego ToSort…"))
                a_move.triggered.connect(self._change_primary_tosort)
            else:
                a_del = menu.addAction(tr("➖ Usuń ten katalog z listy ToSort"))
                a_del.triggered.connect(
                    lambda: self._remove_tosort_extra(ts_path))
            menu.exec(self.tree.viewport().mapToGlobal(pos))
            return
        # zaznaczono kilka DAT-ów? => zbiorcza edycja ustawień
        sel = [d for d in (i.data(0, Qt.ItemDataRole.UserRole)
                           for i in self.tree.selectedItems())
               if isinstance(d, DatEntry)]
        if len(sel) > 1:
            menu = QMenu(self)
            a = menu.addAction(tr("⚙ Ustawienia") + f" {len(sel)} " + tr("zaznaczonych DAT-ów…"))
            a.triggered.connect(lambda: self._multi_dat_settings(sel))
            menu.exec(self.tree.viewport().mapToGlobal(pos))
            return
        menu = QMenu(self)
        if isinstance(data, str):                 # węzeł-katalog (grupa)
            a_folder = menu.addAction(tr("⚙ Ustawienia katalogu") + f" {data} "
                                      + tr("(wszystkie DAT-y)…"))
            a_folder.triggered.connect(lambda: self._folder_settings(data))
            menu.addSeparator()
            a_up = menu.addAction(tr("⬆ Wyżej — wyższy priorytet (Ctrl+↑)"))
            a_up.triggered.connect(lambda: self._move_folder(data, -1))
            a_down = menu.addAction(tr("⬇ Niżej — niższy priorytet (Ctrl+↓)"))
            a_down.triggered.connect(lambda: self._move_folder(data, +1))
            menu.exec(self.tree.viewport().mapToGlobal(pos))
            return
        if not isinstance(data, DatEntry):
            return
        menu = QMenu(self)
        a_set = menu.addAction(tr("⚙ Ustawienia DAT-a…"))
        a_set.triggered.connect(lambda: self._dat_settings_for(data))
        a_hier = menu.addAction(tr("⚙ Zależności (rodzic/dziecko)…"))
        a_hier.triggered.connect(self._open_hierarchy_dialog)
        menu.addSeparator()
        a_scan = menu.addAction(tr("🔄 Wymuś pełny skan katalogu tego DAT-a"))
        a_scan.triggered.connect(
            lambda: self._force_full_scan_path(str(data.target_dir)))
        a_ico = menu.addAction(tr("🖼 Generuj ikony dla całego DAT-a"))
        a_ico.triggered.connect(lambda: self._icons_for_dat(data))
        menu.exec(self.tree.viewport().mapToGlobal(pos))

    def _move_current_folder(self, delta: int) -> None:
        it = self.tree.currentItem()
        data = it.data(0, Qt.ItemDataRole.UserRole) if it is not None else None
        if isinstance(data, str):
            self._move_folder(data, delta)

    def _move_folder(self, folder_key: str, delta: int) -> None:
        """Przesuwa katalog DAT-ów wyżej/niżej = zmienia priorytet rodzic→dzieci.

        Kolejność trafia do _kolejnosc.json. DAT-y i przepis naprawy są od razu
        przestawiane (bez ponownego skanu) — naprawa idzie katalog po katalogu
        w tej kolejności, więc wyższy katalog trzyma pliki fizycznie."""
        if self._busy:
            QMessageBox.information(
                self, tr("Trwa operacja"),
                tr("W trakcie skanowania/naprawy nie można zmieniać kolejności."))
            return
        from ..core.datstore import DatStore
        from ..core.dirrules import DirRules
        from ..core.folder_order import move_folder
        dat_root = Path(self.row_dats.path)
        entries = list(getattr(self, "_entries", None) or [])
        parts = [p for p in folder_key.split("/") if p]
        parent = [p.lower() for p in parts[:-1]]
        siblings: dict = {}
        for e in entries:
            try:
                rel = e.dat_path.parent.relative_to(dat_root).parts
            except ValueError:
                continue
            if (len(rel) > len(parent)
                    and [p.lower() for p in rel[:len(parent)]] == parent):
                siblings.setdefault(rel[len(parent)].lower(), rel[len(parent)])
        try:
            changed = move_folder(
                dat_root, folder_key, delta, list(siblings.values()))
        except OSError as e:
            self._log(f"BŁĄD zapisu kolejności: {e}")
            return
        if not changed:
            return
        self._folder_order = None           # nowa kolejność z _kolejnosc.json
        if entries:
            DatStore(dat_root, Path(self.row_roms.path),
                     use_cache=False).sort_entries(entries)
            self._entries = entries
            self._resave_snapshot()
            if self._reports:
                pos = {id(e): i for i, e in enumerate(entries)}
                self._reports.sort(key=lambda r: pos.get(id(r.entry), len(pos)))
            self._plan = None           # plan podglądu zakładał starą kolejność
            self._fill_dats(entries, with_stats=bool(self._reports_by_id
                                                     or self._saved_states))
        # zaznacz przesunięty katalog, żeby można było przesuwać dalej
        target = "/".join(parts)
        for i in range(self.tree.topLevelItemCount()):
            found = self._find_group_item(self.tree.topLevelItem(i), target)
            if found is not None:
                self.tree.setCurrentItem(found)
                break
        order = [str(e.dat_path.parent.relative_to(dat_root)).split(os.sep)[0]
                 for e in entries if e.dat_path.parent != dat_root]
        seen: list = []
        for o in order:
            if o not in seen:
                seen.append(o)
        self._log(f"Kolejność katalogów (priorytet): {' → '.join(seen)}")

    def _find_group_item(self, node, key: str):
        if node.data(0, Qt.ItemDataRole.UserRole) == key:
            return node
        for i in range(node.childCount()):
            hit = self._find_group_item(node.child(i), key)
            if hit is not None:
                return hit
        return None

    def _folder_settings(self, folder_key: str) -> None:
        from .folder_settings_dialog import FolderSettingsDialog
        dlg = FolderSettingsDialog(self, folder_key, Path(self.row_dats.path),
                                   Path(self.row_roms.path))
        if dlg.exec():
            self._log(f"Ustawienia katalogu {folder_key} zapisane "
                      f"(_reguly.json). „Znajdź naprawy” zastosuje je od razu (dopasowanie z indeksu, bez skanu plików).")

    def _dat_settings_for(self, entry) -> None:
        from .dat_settings_dialog import DatSettingsDialog
        from ..core.datstore import effective_platform_key
        from ..core.dirrules import DirRules
        # rodzic platformy = pierwszy wpis tej platformy w kolejności discover
        # (self._entries posortowane rodzic→dzieci). Format blokujemy dziecku
        # TYLKO gdy RODZIC ma jawną regułę formatu (wtedy dziecko = symlink,
        # ten sam kontener). Gdy rodzic nie ma reguły, dziecko może format ustalić.
        rules = DirRules(Path(self.row_dats.path))
        pk = effective_platform_key(entry, rules)
        same = [e for e in getattr(self, "_entries", [])
                if effective_platform_key(e, rules) == pk]
        is_child = bool(same) and same[0] is not entry
        parent = same[0] if same else entry
        parent_has_fmt = rules.explicit_rule(parent, "format") is not None
        lock_format = is_child and parent_has_fmt
        dlg = DatSettingsDialog(self, entry, Path(self.row_dats.path),
                                Path(self.row_roms.path),
                                is_child=lock_format,
                                inherited_format=parent.store_format)
        if dlg.exec():
            self._log(f"Ustawienia DAT-a {entry.name} zapisane. "
                      f"„Znajdź naprawy” zastosuje je od razu (dopasowanie z indeksu, bez skanu plików).")

    def _rebuild_chds_cue(self) -> None:
        """Odbudowa CHD ze sklejonym układem ścieżek wg cue z dat\\cues."""
        paths = self._collection_paths()
        if paths is None:
            return
        dats, roms = paths
        entries = [e for e in (self._entries or [])
                   if getattr(e, "store_format", "") == "chd"]
        if not entries:
            QMessageBox.information(
                self, tr("Odbudowa CHD"),
                tr("Najpierw Wczytaj DAT-y / Skanuj — potrzebna lista DAT-ów "
                "z formatem CHD."))
            return
        cues_dir = Path(dats) / "cues"
        if not cues_dir.is_dir():
            QMessageBox.warning(
                self, tr("Odbudowa CHD"),
                tr("Brak biblioteki cue:") + f" {cues_dir}\n"
                + tr("Wrzuć tam paczki Redump Cuesheets (mogą zostać w zipach)."))
            return
        ok = QMessageBox.question(
            self, tr("Odbudowa CHD wg cue"),
            tr("Dla każdej gry z formatem CHD: jeśli plik <gra>.chd ma INNĄ "
            "liczbę ścieżek niż DAT (sklejony — zrobiony ze złym/bez cue), "
            "zostanie PRZEBUDOWANY: ścieżki zweryfikowane SHA-1 z DAT-em, "
            "cue z biblioteki, createcd + round-trip. Stary plik podmieniany "
            "dopiero po pełnej weryfikacji. Można przerwać w każdej chwili.")
            + "\n\n" + tr("Wykonać?"))
        if ok != QMessageBox.StandardButton.Yes:
            return
        db = self.settings.index_db_path or None
        settings = self.settings

        def job(log: Callable[[str], None], progress, cancel, detail, slot):
            from ..core.chdman import CHDMan, CHDManNotFound
            from ..core.chdrebuild import rebuild_bad_chds
            from ..core.cuelib import CueLibrary
            from ..core.fileindex import FileIndex
            try:
                chd = CHDMan(settings.chdman_path or None)
            except CHDManNotFound as e:
                log(f"BŁĄD: {e}")
                return None
            lib = CueLibrary(cues_dir, log=log)
            if not len(lib):
                log("Biblioteka cue jest pusta — nic do zrobienia.")
                return None
            with FileIndex(Path(db) if db else None) as idx:
                # także ZIDENTYFIKOWANE CHD leżące jeszcze w ToSort —
                # kontener naprawiany w miejscu, przenosiny robi naprawa
                extra = [t for t in settings.tosort_dirs
                         if t and Path(t).is_dir()]
                return rebuild_bad_chds(entries, lib, chd, settings, idx,
                                        extra_roots=extra, log=log,
                                        on_progress=progress, detail=detail,
                                        cancel=cancel, slot=slot)

        def done(st) -> None:
            if st is not None:
                self._log(f"[ODBUDOWA CHD] {st.summary()}")
                if getattr(st, "rebuilt", 0):
                    self._log("[ODBUDOWA CHD] Indeks zaktualizowany (kontenery "
                              "DVD, bad_container=0). Uruchom Skanuj/dopasuj, aby "
                              "odswiezyc liczby 'do naprawy' - biezacy raport "
                              "jest sprzed odbudowy.")

        self._run(job, done, title=tr("Odbudowa CHD wg cue"))

    def _force_full_scan(self) -> None:
        """Wymuszone PEŁNE przeliczenie sum we wskazanym katalogu (także dla
        plików już znanych z cache). Normalny skan tego nie robi — nowe pliki
        i tak liczy w pełni, a znanym ufa."""
        start = self.row_roms.path or self.row_tosort.path or ""
        d = QFileDialog.getExistingDirectory(
            self, tr("Katalog do pełnego przeliczenia"), start)
        if d:
            self._force_full_scan_path(d)

    def _force_full_scan_path(self, d: str) -> None:
        """Pełny skan KONKRETNEGO katalogu (prawy klik na ToSort/DAT-cie)."""
        if not d or not Path(d).is_dir():
            QMessageBox.warning(self, tr("Pełny skan"),
                                tr("Katalog nie istnieje:") + f"\n{d}")
            return
        ok = QMessageBox.question(
            self, tr("Pełny skan"),
            tr("Przeliczyć sumy WSZYSTKICH plików w:") + f"\n{d}\n\n"
            + tr("Może to potrwać długo (czyta każdy plik). Pliki nie są "
                 "zmieniane — aktualizowany jest tylko indeks. Można przerwać "
                 "w każdej chwili (postęp zapisany)."))
        if ok != QMessageBox.StandardButton.Yes:
            return
        db = self.settings.index_db_path or None
        settings = self.settings

        def job(log: Callable[[str], None], progress, cancel, detail, slot):
            from ..core.fileindex import FileIndex
            with FileIndex(Path(db) if db else None) as idx:
                prober = _chd_prober(settings, log)
                # mianownik z indeksu — bez osobnego obchodu NAS
                grand = idx.count_under(d)
                log(f"Do przeliczenia: ~{grand} plików (wg indeksu)")
                # „skan to skan" — ten sam wspólny rdzeń co raport kolekcji:
                # równoległe hashowanie wg nośnika, sloty. full=True (przelicz
                # WSZYSTKO), bez size-capa (wymuszamy pełne czytanie).
                scan_paths(idx, [d], settings=settings, full=True, prober=prober,
                           grand=grand or 1, log=log, progress=progress,
                           detail=detail, slot=slot, cancel=cancel)
                st = idx.stats()
                summary = (f"wpisów {st['total']}, linki {st['links']}, "
                           f"brakujące {st['missing']}")
                log(f"PEŁNY skan {d}: {summary}")
                return summary

        self._run(job, lambda s: self._log(f"[PEŁNY SKAN] {s}"),
                  title=f"Pełny skan: {d}")

    # ── zarządzanie katalogami ToSort (jak w RomVaulcie) ──────────────────

    def _add_tosort_extra(self) -> None:
        d = QFileDialog.getExistingDirectory(
            self, tr("Dodatkowy katalog ToSort"), self.row_tosort.path or "")
        if not d:
            return
        if d in self.settings.tosort_dirs:
            QMessageBox.information(self, tr("ToSort"),
                                    tr("Ten katalog już jest na liście."))
            return
        self.settings.tosort_extra = list(self.settings.tosort_extra or [])
        self.settings.tosort_extra.append(d)
        self.settings.save()
        self._log(f"Dodano katalog ToSort: {d}")
        self._refresh_tree_only()

    def _remove_tosort_extra(self, path: str) -> None:
        # usuwamy TYLKO z listy — katalog i pliki zostają nietknięte
        self.settings.tosort_extra = [
            t for t in (self.settings.tosort_extra or []) if t != path]
        self.settings.save()
        self._log(f"Usunięto z listy ToSort (pliki nietknięte): {path}")
        self._refresh_tree_only()

    def _change_primary_tosort(self) -> None:
        d = QFileDialog.getExistingDirectory(
            self, tr("Główny katalog ToSort (tam trafiają nieznane)"),
            self.row_tosort.path or "")
        if not d:
            return
        self.row_tosort.edit.setText(d)
        self._save_setting("tosort_dir", d)
        self._log(f"Główny ToSort: {d}")
        self._refresh_tree_only()

    def _refresh_tree_only(self) -> None:
        """Przerysowuje drzewo z bieżących danych (bez skanowania)."""
        if getattr(self, "_entries", None):
            self._fill_dats(self._entries,
                            with_stats=bool(self._reports_by_id
                                            or self._saved_states))

    def _relaunch_admin(self) -> None:
        """Restart programu z podniesionymi uprawnieniami (UAC), by tworzyć
        symlinki. Bez tego miejsca DAT-ów dzieci zostają puste (nic nie
        kopiujemy)."""
        from ..core.elevate import relaunch_as_admin
        ok = QMessageBox.question(
            self, tr("Administrator"),
            tr("Program zostanie uruchomiony ponownie z uprawnieniami "
            "administratora (pojawi się monit UAC), aby móc tworzyć symlinki.\n"
            "Bieżące okno zostanie zamknięte. Kontynuować?"))
        if ok != QMessageBox.StandardButton.Yes:
            return
        if relaunch_as_admin():
            self.close()
        else:
            QMessageBox.warning(
                self, tr("Administrator"),
                tr("Nie udało się uruchomić z podniesionymi uprawnieniami "
                "(odmowa UAC?).\n\nAlternatywa bez admina: włącz TRYB "
                "DEWELOPERA w Windows — Ustawienia → System → Dla deweloperów "
                "→ Tryb dewelopera. Wtedy symlinki działają na zwykłym koncie."))

    def _multi_dat_settings(self, entries: list) -> None:
        from .multi_dat_settings_dialog import MultiDatSettingsDialog
        dlg = MultiDatSettingsDialog(self, entries, Path(self.row_dats.path))
        if dlg.exec():
            self._log(f"Zapisano ustawienia dla {len(entries)} DAT-ów. "
                      f"„Znajdź naprawy” zastosuje je od razu (dopasowanie z indeksu, bez skanu plików).")

    def _art_keys(self) -> dict:
        """Klucze API wszystkich źródeł grafik (z ustawień)."""
        s = self.settings
        return {"sgdb": s.sgdb_api_key,
                "igdb_id": s.igdb_client_id,
                "igdb_secret": s.igdb_client_secret,
                "tgdb": s.tgdb_api_key}

    def _icon_for_game(self, entry, game: str) -> None:
        from ..core.icons import clean_system_name, strip_disc_tag
        from .icon_picker import IconPickDialog
        base = strip_disc_tag(game) or game
        out_base = self.row_icons_out.path if hasattr(self, "row_icons_out") \
            else ""
        icons_dir = (Path(out_base) / entry.name if out_base
                     else Path(entry.target_dir) / "icons")
        ico = icons_dir / f"{base}.ico"
        # czysta nazwa platformy → Libretro/TGDB rozpoznają system (nie tylko SGDB)
        system = clean_system_name(entry.name)
        dlg = IconPickDialog(self, system, game, self._art_keys(), ico)
        if dlg.exec():
            self._log(f"Ikona zapisana: {ico}")

    def _icons_for_dat(self, entry) -> None:
        target = Path(entry.target_dir)
        if not target.is_dir():
            QMessageBox.information(
                self, tr("Ikony"), tr("Katalog") + f" {target} " + tr("jeszcze nie istnieje — "
                               "najpierw Napraw kolekcję."))
            return
        sgdb_key = self.settings.sgdb_api_key
        system = entry.name

        def job(log: Callable[[str], None], progress):
            from ..core.icons import SgdbClient, make_icons_for_dir
            progress(0, 0, f"ikony: {system}")
            sgdb = SgdbClient(sgdb_key) if sgdb_key else None
            return make_icons_for_dir(target, system, sgdb=sgdb, log=log)

        self._run(job, lambda st: self._log(f"Ikony ({system}): {st.summary()}"))

    def _collection_paths(self) -> Optional[tuple[Path, Path]]:
        dats, roms = self.row_dats.path, self.row_roms.path
        if not dats or not Path(dats).is_dir():
            QMessageBox.warning(self, tr("Kombajn"), tr("Wskaż istniejący katalog DAT-ów."))
            return None
        if not roms:
            QMessageBox.warning(self, tr("Kombajn"), tr("Wskaż katalog główny ROM-ów."))
            return None
        return Path(dats), Path(roms)

    def _selected_platform_keys(self) -> set[str]:
        """Klucze platform z AKTUALNEGO zaznaczenia w drzewie (DAT-y wprost albo
        wszystkie DAT-y pod zaznaczoną grupą-katalogiem). Puste = brak wyboru →
        skan całości bez priorytetów. Służy do priorytetowego skanu wybranej
        platformy (jej katalogi skanowane pierwsze)."""
        from ..core.datstore import DatEntry, effective_platform_key
        from ..core.dirrules import DirRules
        dats = self.row_dats.path
        if not dats or not Path(dats).is_dir():
            return set()
        rules = DirRules(Path(dats))
        keys: set[str] = set()

        def collect(item) -> None:
            data = item.data(0, Qt.ItemDataRole.UserRole)
            if isinstance(data, DatEntry):
                keys.add(effective_platform_key(data, rules))
            for i in range(item.childCount()):   # grupa-katalog → zejdź do DAT-ów
                collect(item.child(i))

        for it in self.tree.selectedItems():
            collect(it)
        return keys

    def _collection_report(self) -> None:
        paths = self._collection_paths()
        if paths is None:
            return
        dats, roms = paths
        tosorts = self.settings.tosort_dirs      # główny + dodatkowe
        # PRIORYTET SKANU: platformy zaznaczone w drzewie idą pierwsze (ich
        # katalogi w obu konwencjach). Odczyt zaznaczenia MUSI być w wątku GUI.
        sel_keys = self._selected_platform_keys()
        # Model automatyczny: znane pliki z cache (szybko), nowe/zmienione
        # liczone w pełni + głęboka identyfikacja CHD bez data_sha1.
        full, chd_mode = False, "deep"
        db = self.settings.index_db_path or None
        settings = self.settings

        def job(log: Callable[[str], None], progress, cancel, detail, slot):
            from ..core.datstore import DatStore
            from ..core.fileindex import FileIndex
            from ..core.matcher import DatReport, match_game
            with FileIndex(Path(db) if db else None) as idx:
                prober = (_chd_prober(settings, log)
                          if chd_mode in ("header", "deep") else None)
                progress(0, 0, "wczytywanie DAT-ów…")
                all_entries = DatStore(dats, roms).discover(log=log,
                                                            cancel=cancel)
                from ..core.dirrules import DirRules, apply_rule_targets
                rules = DirRules(dats)
                if rules.fatal:
                    # skan przenosi obce pliki do ToSort wg katalogów z reguł —
                    # na domyślnych regułach to byłyby złe katalogi
                    log(f"BŁĄD: {rules.error}")
                    return all_entries, None
                apply_rule_targets(all_entries, rules, roms, log=log)
                # WŁĄCZONE DAT-y (skip=false); wyłączone zostają w drzewie,
                # ale nie są skanowane ani dopasowywane
                enabled = [e for e in all_entries
                           if not rules.for_entry(e)["skip"]]
                disabled = len(all_entries) - len(enabled)
                if disabled:
                    log(f"Wyłączonych DAT-ów (nie skanuję): {disabled}")
                # SKANUJ katalogi WŁĄCZONYCH platform (obie konwencje nazw:
                # Redump „Sony - PlayStation 2" i ES-style „ps2"/„psx" — realny
                # katalog rozwiązuje platform_scan_dirs) + ToSort + rom_root-y
                # dzieci. NIE cały rom_root: skan tylko tego, co włączone, więc
                # pliki innych platform (np. RVZ GameCube/Wii przy wybranym
                # PS1/PS2) nie są ruszane. Dopasowanie i tak jest po TREŚCI, a
                # pozostałe platformy mają raport z indeksu (trwały) — skanujemy
                # je, gdy je włączysz.
                from ..core.dirrules import (DirExists, platform_scan_roots,
                                             stray_dirs)
                # istnienie katalogów z LISTINGU rodziców (cache na całe
                # zadanie) — nie `is_dir` na NAS per kandydat per DAT
                _dirs = DirExists()
                from ..core.datstore import effective_platform_key
                # Te fazy robią sprawdzenia katalogów na NAS (is_dir/scandir per
                # DAT) — na SMB to setki cichych rund. Logujemy, żeby nie
                # wyglądało na zawieszenie („nic nie widać w log").
                log("Ustalam katalogi platform do skanu (sprawdzam na NAS)…")
                progress(0, 0, tr("ustalam katalogi platform…"))
                roots = platform_scan_roots(enabled, rules, roms, tosorts,
                                            dirs=_dirs)
                # FOLDERY-SIEROTY (np. stary output `commodore64` gdy DAT celuje w
                # `c64`): SKANUJEMY ich treść, żeby DAT ją dopasował po sumach, a
                # naprawa przeniosła pliki do skonfigurowanego targetu (folder
                # output DAT-u jest edytowalny). Sieroty liczymy z WSZYSTKICH DAT-ów
                # (też wyłączonych), by nie wciągać folderu tylko odznaczonej
                # platformy. Skan z limitem globalnym (mogą trzymać cokolwiek).
                log("Szukam folderów-sierot pod rom_root (skan NAS)…")
                progress(0, 0, tr("szukam folderów-sierot…"))
                _seen_roots = {os.path.normcase(r) for r in roots}
                for _sd in stray_dirs(all_entries, rules, roms, dirs=_dirs):
                    if os.path.normcase(_sd) not in _seen_roots:
                        roots.append(_sd)
                        _seen_roots.add(os.path.normcase(_sd))
                def _count(paths, skip_nc=None) -> int:
                    # MIANOWNIK paska z INDEKSU (poprzedni skan) — jedno
                    # zapytanie SQL. Dawniej osobny obchód całej kolekcji na
                    # NAS tylko po to, żeby policzyć pliki, które skan i tak
                    # zaraz obejdzie (podwójna praca, minuty ciszy).
                    return sum(idx.count_under(r, skip=skip_nc or ())
                               for r in paths)

                base = [0]

                # SIZE CAP PER KATALOG: dla każdego katalogu platformy limit =
                # największy ROM DAT-ów, które w NIEGO celują (+margines). Skan
                # katalogu kartridżowego (np. Atari 2600) odrzuca pliki surowe
                # większe od jego ROM-ów — NAWET gdy włączona jest też platforma
                # płytowa (PS2); globalny limit = rozmiar płyty i nic by nie
                # odcinał. ToSort i katalogi wspólne dostają limit GLOBALNY
                # (największy ROM w ogóle), bo mogą trzymać pliki każdej platformy.
                # Limit dotyczy tylko NOWYCH plików surowych (archiwa i już znane
                # zostają). Wymaga wczytania DAT-ów; i tak są potrzebne do
                # dopasowania (cache w e).
                from ..core.dirrules import platform_scan_dirs as _psd
                log(f"Analizuję rozmiary i katalogi {len(enabled)} DAT-ów "
                    f"(limity per katalog; sprawdzenia na NAS)…")
                progress(0, len(enabled), tr("analiza rozmiarów DAT-ów…"))

                def _entry_max(e) -> int:
                    m = 0
                    for g in e.games:
                        for r in g.roms:
                            if r.size and r.size > m:
                                m = r.size
                    return m

                root_caps: dict[str, int] = {}
                global_max = 0
                for _i, e in enumerate(enabled):
                    if cancel.is_set():
                        break
                    if _i % 25 == 0:
                        progress(_i, len(enabled),
                                 f"analiza DAT-ów {_i}/{len(enabled)}")
                    try:
                        e.load()
                    except Exception:
                        continue
                    m = _entry_max(e)
                    if m > global_max:
                        global_max = m
                    cap = (int(m * 1.02) + (1 << 16)) if m else 0
                    if cap:
                        for d in _psd([e], rules, roms, _dirs):
                            k = os.path.normcase(d)
                            root_caps[k] = max(root_caps.get(k, 0), cap)
                global_cap = (int(global_max * 1.02) + (1 << 16)) if global_max else None
                # ToSort = worek na wszystko (nie wiadomo do jakiego DAT-u trafią)
                # → skanujemy BEZ capa, dokładnie. Reszta nie-platformowych korzeni
                # (nadpisania rom_root) → limit globalny (bezpieczny).
                tosort_nc = {os.path.normcase(str(Path(t)))
                             for t in (tosorts if isinstance(tosorts, (list, tuple, set))
                                       else [tosorts]) if t}

                # nośnik per katalog → liczba wątków hashujących (NAS/SSD wiele,
                # HDD 1). Auto-wykrywanie (dysk sieciowy) + ręczne nadpisania.
                from ..core.storage import storage_kind, workers_for_kind
                _ov = settings.storage_overrides
                # ToSort docelowy dla obcych (za dużych) plików: przenosimy je
                # OD RAZU tylko gdy leżą na TYM SAMYM woluminie (rename = darmowy);
                # inny wolumin → zostają (kopiowanie byłoby wolne). Decyduje scan().
                _primary_tosort = settings.tosort_dir or None

                def _cap_for(r):
                    # size-cap per katalog: platformowy limit, ToSort bez limitu,
                    # reszta = limit globalny. `base` reset i licznik → scan_paths.
                    k = os.path.normcase(str(Path(r)))
                    return None if k in tosort_nc else root_caps.get(k, global_cap)

                def _scan_list(paths, grand, skip=None) -> None:
                    # „skan to skan" — jeden wspólny rdzeń (scan_paths). `grand`
                    # jest OSOBNY per faza; base zerowany w scan_paths (bez tego
                    # numerator Fazy 2 startował od liczby plików Fazy 1).
                    scan_paths(idx, paths, settings=settings, full=full,
                               prober=prober, grand=grand, log=log,
                               progress=progress, detail=detail, slot=slot,
                               cancel=cancel, cap_for=_cap_for,
                               oversize_to=_primary_tosort, base=base, skip=skip)

                # PODMIANY na tłumaczenia (translations.json) = źródło prawdy:
                # gry z zapisanym wyborem są SPEŁNIONE tłumaczeniem (nie „brak").
                try:
                    from ..core.translations import TranslationStore
                    _tsub = TranslationStore(
                        Path(settings.rom_root) / TranslationStore.FILENAME).subs
                except Exception:
                    _tsub = {}

                # WYBRANA PLATFORMA: jej katalogi (obie konwencje) skanujemy
                # PIERWSZE. Gdy platforma wyjdzie kompletna w swoich katalogach —
                # reszty rom_root nie doskanowujemy (indeks TRWAŁY ma pozostałe
                # platformy z wcześniejszych skanów, więc raport i tak jest pełny).
                from ..core.dirrules import platform_scan_dirs
                sel_entries = ([e for e in enabled
                                if effective_platform_key(e, rules) in sel_keys]
                               if sel_keys else [])
                prio = (platform_scan_dirs(sel_entries, rules, roms, _dirs)
                        if sel_entries else [])

                def _platform_complete(sel) -> bool:
                    """Wszystkie gry wybranej platformy = HAVE/HAVE_CHD (znalezione
                    w swoich katalogach)? Wtedy nie ma po co skanować reszty."""
                    from ..core.matcher import game_category, match_game
                    if not sel:
                        return False
                    for e in sel:
                        e.load()
                        for g in e.games:
                            if game_category(s.state for s in match_game(
                                    e, g, idx, _tsub)) != "c":
                                return False
                    return True

                early = False
                cache_ready = False
                if prio:
                    log(f"Priorytet skanu (wybrana platforma): "
                        f"{len(prio)} katalog(ów)")
                    for p in prio:
                        log(f"  • {p}")
                    g1 = _count(prio)
                    log(f"Faza 1 (wybrana platforma): ~{g1} plików (wg indeksu)")
                    _scan_list(prio, g1 or 1)
                    if not cancel.is_set():
                        _deep_probe_gui(idx, sel_entries, settings, chd_mode,
                                        prio, log, cancel=cancel,
                                        on_progress=progress, detail=detail,
                                        slot=slot)
                        progress(0, 0, tr("sprawdzam kompletność platformy…"))
                        idx.build_match_cache()
                        cache_ready = True
                        if _platform_complete(sel_entries):
                            early = True
                            # kończymy TU (bez pełnego skanu) → dopiero teraz
                            # sprzątamy duchy SPOZA wybranej platformy i ODŚWIEŻAMY
                            # cache. Przy platformie NIEKOMPLETNEJ pełny skan
                            # poniżej robi własny prune — tam ten byłby zbędny
                            # (na NAS to tysiące lexists w fazie priorytetowej,
                            # kompletność wybranej platformy zależy tylko od jej
                            # katalogów, oznaczonych już przez skan per-katalog).
                            idx.prune_ghosts(log, skip_roots=prio)
                            idx.drop_match_cache()
                            idx.build_match_cache()
                            log("Wybrana platforma KOMPLETNA w swoich katalogach "
                                "— pomijam skan reszty (indeks ma pozostałe).")
                        else:
                            log("Wybrana platforma niekompletna — doskanowuję "
                                "resztę kolekcji.")

                if not early and not cancel.is_set():
                    if cache_ready:
                        idx.drop_match_cache()
                        cache_ready = False
                    # Faza 2 POMIJA katalogi JUŻ przeskanowane w Fazie 1 (prio):
                    # od Fazy 1 minęły sekundy, nic się nie zmieniło, więc ponowny
                    # OBCHÓD + skan tych samych katalogów to czysta strata. Na NAS
                    # ciche `_count` całej kolekcji (dziesiątki tysięcy plików)
                    # wyglądało jak ZAWIESZENIE. Doskanowujemy TYLKO to, czego
                    # priorytet nie objął (zwykle ToSort / nadpisania rom_root).
                    _prio_nc = {os.path.normcase(str(Path(p))) for p in prio}
                    remaining = [r for r in roots
                                 if os.path.normcase(str(Path(r))) not in _prio_nc]
                    # Poza katalogami POKRYWAJĄCYMI SIĘ 1:1 z Fazą 1 (wyżej), w
                    # `remaining` bywa też KORZEŃ-RODZIC zawierający katalogi
                    # Fazy 1 jako PODkatalogi (np. `Z:\No-Intro` = rom_root reguły
                    # No-Intro, a Faza 1 skanowała już `Z:\No-Intro\<platforma>`).
                    # Bez pomijania skan gołego rodzica przemiatałby całe No-Intro
                    # DRUGI raz (dziesiątki tys. plików po NAS). Pomijamy zejście w
                    # poddrzewa Fazy 1 (pełne pokrycie zostaje — reszta rodzica i
                    # tak jest skanowana; linkowanie ROMS/1G1R→No-Intro nienaruszone,
                    # bo pliki Fazy 1 już SĄ w indeksie i NIE są oznaczane jako brak).
                    _prio_skip = {os.path.normcase(os.path.abspath(str(p)))
                                  for p in prio}
                    # mianownik „plik X z ~Y" z indeksu (bez obchodu NAS)
                    grand = _count(remaining, _prio_skip)
                    log(f"Do przeskanowania (reszta poza priorytetem): ~{grand} "
                        f"plików (wg indeksu) w {len(remaining)} katalogach")
                    _scan_list(remaining, grand or 1, skip=prio)
                    # DUCHY: wpisy pod korzeniami, które ZNIKNĘŁY (np. skasowane
                    # stare roms) — bez tego matcher planuje przenosiny z
                    # nieistniejących ścieżek. Wpisy pod ŚWIEŻO przeskanowanymi
                    # katalogami są już obsłużone (skan per-katalog) → pomijamy je
                    # (na NAS 100k+ lexists w ciszy potrafiło „zawiesić" skan).
                    idx.prune_ghosts(log, skip_roots=roots)
                    if not cancel.is_set():
                        # Faza 2 sonduje CHD pod PEŁNYM zestawem włączonych DAT-ów
                        # (NIE tylko zaznaczonej platformy). To KLUCZOWE: identyfikacja
                        # pomija pliki, których `data_sha1` jest już w DAT (linia
                        # „data_sha1 in known") — więc gotowe CHD innych platform (np.
                        # 3DO zrobione wcześniej) są POMIJANE, bez ekstrakcji. Gdy
                        # zawężaliśmy do `sel_entries`, ich odcisk NIE był w wąskim
                        # `known` → sondowane przeciw obcemu DAT-owi → „brak
                        # dopasowania" i fałszywy `deep_fail` (regresja: zaznaczasz
                        # PS2, a 3DO/SAT/PSX lecą w ekstrakcję i są znaczone jako
                        # nierozpoznane). Pełny `enabled` naprawia to i przy okazji
                        # usuwa dawne mielenie [T-En]→PS1/PS2 (też skutek zawężenia).
                        _deep_probe_gui(idx, enabled, settings,
                                        chd_mode, roots,
                                        log, cancel=cancel, on_progress=progress,
                                        detail=detail, slot=slot)
                log(f"DAT-ów: {len(enabled)} włączonych z {len(all_entries)}")
                # PRZERWANIE = STOP. Dawniej po przerwaniu skanu czyściliśmy flagę
                # i MIMO TO odpalaliśmy pełne dopasowanie po WSZYSTKICH DAT-ach
                # (z trwałego indeksu) — a to potrafiło mielić minuty w czystym
                # Pythonie NAWET gdy nic nie przeskanowano (użytkownik: „nie ma
                # czego dopasowywać"), i blokowało zamknięcie programu. Teraz
                # przerwanie kończy pracę od razu; poprzedni wynik zostaje, a
                # odświeżenie dopasowania z indeksu (bez skanu plików) robi
                # szybki przycisk „Znajdź naprawy".
                if cancel.is_set():
                    log("⏹ PRZERWANO — zatrzymuję (nie przeliczam dopasowania po "
                        "wszystkich DAT-ach). Poprzedni wynik zostaje; „Znajdź "
                        "naprawy” odświeży dopasowanie z indeksu, gdy zechcesz.")
                    return all_entries, None
                # SKAN DOKOŃCZONY → dopasowanie z indeksu (RAM-cache po sumach —
                # inaczej matching całej kolekcji to dziesiątki tysięcy SELECT-ów).
                if not cache_ready:
                    progress(0, 0, tr("wczytywanie indeksu do pamięci…"))
                from ..core.matcher import match_reports
                progress(0, len(enabled), "dopasowanie")
                reports = match_reports(
                    enabled, idx, subs=_tsub, log=log,
                    on_progress=lambda i, n, t: progress(i, n, t),
                    detail=detail, cancel=cancel, label="dopasowanie",
                    build_cache=not cache_ready, drop_cache=True)
                if cancel.is_set():        # przerwano W TRAKCIE dopasowania → stop
                    log("⏹ PRZERWANO dopasowanie — poprzedni wynik zostaje.")
                    return all_entries, None
                progress(len(reports), len(enabled), "dopasowanie")
                # widok drzewa (zapis/odczyt stanu, liczby, NAS) — w wątku
                from ..core.viewdata import prepare_view
                view = prepare_view(
                    all_entries, reports=reports, save=True, dat_root=dats,
                    tosort_dirs=list(settings.tosort_dirs),
                    rom_root=settings.rom_root, log=log, progress=progress,
                    snapshot_roots=(dats, roms))
                return all_entries, reports, view

        self._run(job, self._fill_reports, title="Skanowanie kolekcji")

    def _fill_reports(self, result) -> None:
        """Wypełnia lewy panel DAT-ami ZE STATYSTYKAMI. Wyłączone DAT-y są
        widoczne (bez statystyk), włączone — z liczbami komplet/naprawa/brak."""
        all_entries, reports = result[0], result[1]
        view = result[2] if len(result) > 2 else None
        self._entries = all_entries
        # PRZERWANY SKAN (reports is None): NIE nadpisujemy wyniku. Odświeżamy
        # tylko drzewo DAT-ów (mogły się zmienić) z kolorami z OSTATNIEGO
        # zapisanego skanu; poprzedni przepis w pamięci zostaje. „Znajdź naprawy"
        # przeliczy dopasowanie z indeksu, gdy użytkownik zechce.
        if reports is None:
            # stany z ostatniego skanu są JUŻ w pamięci (wczytane przy starcie) —
            # nie przeładowujemy (ponowny odczyt = zbędna praca na wątku GUI).
            if not self._saved_states:
                from ..core.datcache import LazyStates
                self._saved_states = LazyStates()       # leniwie per DAT (0.6.99)
            self._fill_dats(all_entries, with_stats=bool(self._reports_by_id
                                                         or self._saved_states))
            self._log("Skan przerwany — zachowano poprzedni wynik. „Znajdź "
                      "naprawy” odświeży dopasowanie z indeksu (bez skanu plików).")
            return
        self._reports_by_id = {id(r.entry): r for r in reports}
        # PRZEPIS dla naprawy: pełne raporty zostają w pamięci, więc „Napraw"
        # NIE skanuje niczego ponownie — parsuje tylko to, co tu policzone.
        self._reports = reports
        # TŁUMACZENIA: trwały wybór podmian + indeks dostępnych wariantów
        # (z DAT-ów o roli „translations") do dropdownu i filtra języka.
        try:
            if view is not None and "variant_error" in view:
                raise RuntimeError(view["variant_error"])
            if view is not None and view.get("variant_index") is not None:
                self._trans_store = view["trans_store"]       # z wątku
                self._variant_index = view["variant_index"]
            else:
                from ..core.translations import (TranslationStore,
                                                 build_variant_index)
                from ..core.dirrules import DirRules
                self._trans_store = TranslationStore(
                    Path(self.settings.rom_root) / TranslationStore.FILENAME)
                _dr = DirRules(Path(self.row_dats.path))
                self._variant_index = build_variant_index(
                    reports, lambda e: _dr.for_entry(e))
            self._refresh_lang_filter()
        except Exception as e:                    # tłumaczenia nie mogą ubić skanu
            self._trans_store = None
            self._variant_index = {}
            self._log(f"UWAGA: tłumaczenia niedostępne: {e}")
        self._plan = None            # plan (dry-run) unieważniony nowym skanem
        # zapisz stan raportu (trwale, DOKŁADAJĄC do zapamiętanego) — po ponownym
        # otwarciu widać ostatni skan, a DAT-y wyłączone w tym skanie zachowują
        # swój ostatni stan. Świeży raport i tak ma pierwszeństwo w widoku
        # (`_game_statuses_for` bierze najpierw `_reports_by_id`).
        if view is not None:        # zapis + odczyt stanu zrobione w wątku
            self._saved_at, self._saved_states = view["saved_at"], view["states"]
            if view.get("error"):
                self._log(f"UWAGA: {view['error']}")
        else:
            try:
                from ..core.datcache import LazyStates, save_report_states
                save_report_states(reports)
                self._saved_states = LazyStates(any_saved=True)
            except Exception as e:      # zapis cache nie może ubić raportu
                self._saved_states = {}
                self._log(f"UWAGA: nie zapisano cache raportu: {e}")
        self._fill_dats(all_entries, with_stats=True, view=view)
        # łączne podsumowanie na poziomie GRY (spójne z listą i kolumnami)
        if view is not None and view.get("summary"):
            _n, complete, fix, miss = view["summary"]
        else:
            stats = [r.game_stats() for r in reports]
            complete = sum(s[1] for s in stats)
            fix = sum(s[2] for s in stats)
            miss = sum(s[3] for s in stats)
        self._log(f"Raport: {len(reports)} DAT-ów — gry: komplet {complete}, "
                  f"do naprawy {fix}, brak {miss} (zapamiętane). Kliknij DAT, "
                  f"by zobaczyć gry; kliknij grę, by zobaczyć pliki i sumy.")

    @staticmethod
    def _paint_dat_item(item, complete: int, fix: int, miss: int,
                        skip: bool) -> None:
        color = _GREEN if miss == 0 and fix == 0 else (
            _YELLOW if complete or fix else _RED)
        if not skip:
            for c in range(5):
                item.setBackground(c, QBrush(color))

    def _on_live_game(self, dat_key: str, game: str, roms: dict) -> None:
        """Gra naprawiona W TRAKCIE naprawy → stan ROM-ów w pamięci + liczby i
        kolor TEGO DAT-u w drzewie od razu (bez dopasowania, jak RomVault)."""
        from types import SimpleNamespace
        dat = self._saved_states.setdefault(dat_key, {})
        cur = dat.get(game)
        old_cat = _game_cat([s.state for s in cur.values()]) if cur else None
        if cur is None:
            cur = dat[game] = {}
        for rn, state in roms.items():
            o = cur.get(rn)
            if o is not None:
                o.state = state
            else:
                cur[rn] = SimpleNamespace(state=state, source_path="", member="",
                                          via_chd=False, via_archive=False,
                                          archive_names_ok=True)
        new_cat = _game_cat([s.state for s in cur.values()])
        cnt = self._dat_counts.get(dat_key)
        ent = self._dat_items.get(dat_key)
        if cnt is None or ent is None or old_cat == new_cat:
            return
        col = {"c": 1, "f": 2, "m": 3}
        if old_cat is not None:
            cnt[col[old_cat]] -= 1
        else:
            cnt[0] += 1
        cnt[col[new_cat]] += 1
        item, skip = ent
        # programowa zmiana wiersza — NIE kliknięcie pola (itemChanged)
        _prev, self._filling = getattr(self, "_filling", False), True
        try:
            for i in range(4):
                item.setText(i + 1, str(cnt[i]))
            self._paint_dat_item(item, cnt[1], cnt[2], cnt[3], skip)
        except RuntimeError:
            pass                           # pozycja drzewa już usunięta
        finally:
            self._filling = _prev

    def _on_live_reload(self, view) -> None:
        """Stan WSZYSTKICH DAT-ów po etapie 1 — policzony w wątku naprawy
        (`states_from_reports` + `viewdata.live_view`: liczby, reguły, ToSort);
        tu tylko podstawienie i przerysowanie drzewa, BEZ czytania dysku ani
        liczenia gier w wątku okna (3,8 s = „nie odpowiada")."""
        try:
            from datetime import datetime
            if not (isinstance(view, dict) and "counts" in view):
                view = {"states": view}           # sam stan (stary format)
            self._reports_by_id = {}
            self._saved_states.update(view.get("states") or {})
            self._saved_at = datetime.now().isoformat(timespec="seconds")
            self._fill_dats(self._entries or [], with_stats=True,
                            view=view if "counts" in view else None)
        except Exception as e:
            self._log(f"UWAGA: nie odświeżono liczb: {e}")

    def _fill_dats(self, entries, with_stats: bool, view=None) -> None:
        """Lewy panel: grupy-katalogi → DAT-y (liście) z CHECKBOXEM (odznacz =
        nie skanuj tego DAT-a). Statystyki per DAT z raportu; wyłączone szare.

        `view` (core/viewdata, 0.6.96) — liczby per DAT, reguły skip i liczniki
        ToSort policzone w WĄTKU ROBOCZYM; tu tylko rysowanie (bez NAS i bez
        przeliczania ~1 mln gier na wątku okna = „Brak odpowiedzi")."""
        from ..core.dirrules import DirRules
        from ..core.viewdata import tree_extras
        self._filling = True
        self.tree.clear()
        self.game_list.clear()
        self.rom_list.clear()
        dat_root = Path(self.row_dats.path)
        if view is None:
            # przerysowanie bez nowej operacji (przesunięcie katalogu, start
            # naprawy…): reguły/ToSort/liczby z PAMIĘCI okna (0.6.99) — bez NAS
            # i bez doczytywania stanu wszystkich DAT-ów (LazyStates)
            cached = getattr(self, "_tree_view", None)
            if cached:
                view = {"skip": dict(cached.get("skip") or {}),
                        "tosort": list(cached.get("tosort") or [])}
            else:
                view = tree_extras(entries, dat_root, self.settings.tosort_dirs)
            prev = getattr(self, "_dat_counts", None)
            v_counts = ({k: tuple(v) for k, v in prev.items()}
                        if prev else None)
        else:
            v_counts = view.get("counts")
            if view.get("order") is not None:
                self._folder_order = view["order"]
        self._tree_view = {"skip": dict(view.get("skip") or {}),
                           "tosort": list(view.get("tosort") or [])}
        v_skip = view.get("skip") or {}
        rules = None
        if any(self._dat_key(e) not in v_skip for e in entries):
            rules = DirRules(dat_root) if dat_root.is_dir() else None
        # ToSort-y jako pozycje drzewa (jak w RomVaulcie): główny + dodatkowe.
        # Prawy klik: wymuś pełny skan / dodaj kolejny katalog / usuń z listy.
        for i, (ts, exists, n_files) in enumerate(view.get("tosort") or ()):
            label = ("🗃 ToSort" if i == 0 else "🗃 ToSort (dodatkowy)")
            it = QTreeWidgetItem(
                [f"{label}: {ts}" + ("" if exists else "  [BRAK KATALOGU]"),
                 n_files, "", "", ""])
            f = it.font(0)
            f.setBold(True)
            it.setFont(0, f)
            it.setData(0, Qt.ItemDataRole.UserRole, ("tosort", ts, i))
            if not exists:
                it.setForeground(0, QBrush(QColor(190, 60, 60)))
            self.tree.addTopLevelItem(it)
        groups: dict = {}
        self._dat_items = {}
        self._dat_counts = {}
        # stan pola zaznaczenia per DAT — `_on_tree_item_changed` zapisuje regułę
        # tylko przy jego ZMIANIE (nie przy zmianie tekstu/koloru wiersza)
        self._dat_checked = {}
        if getattr(self, "_folder_order", None) is None:
            from ..core.folder_order import load_order
            self._folder_order = load_order(dat_root)
        for e in self._display_order(entries, dat_root, lambda x: x,
                                     order=self._folder_order):
            k = self._dat_key(e)
            skip = (v_skip[k] if k in v_skip
                    else (rules.for_entry(e)["skip"] if rules else False))
            cnt = None
            if with_stats:
                if v_counts is not None and k in v_counts:
                    cnt = v_counts[k]          # policzone w wątku roboczym
                else:
                    # bez widoku albo DAT spoza widoku (np. odświeżenie na
                    # żywo dało stan tylko części DAT-ów) — z pamięci okna
                    states = self._game_states_for(e)
                    if states:
                        from ..core.matcher import game_stats_from_states
                        cnt = game_stats_from_states(states)
            if cnt:
                total, complete, fix, miss = cnt
                item = QTreeWidgetItem([e.name, str(total), str(complete),
                                        str(fix), str(miss)])
                self._paint_dat_item(item, complete, fix, miss, skip)
                self._dat_items[self._dat_key(e)] = (item, skip)
                self._dat_counts[self._dat_key(e)] = [total, complete, fix, miss]
            else:
                item = QTreeWidgetItem([e.name, str(e.game_count), "", "", ""])
            item.setData(0, Qt.ItemDataRole.UserRole, e)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(0, Qt.CheckState.Unchecked if skip
                               else Qt.CheckState.Checked)
            self._dat_checked[self._dat_key(e)] = not skip
            if skip:
                item.setForeground(0, QBrush(QColor(150, 150, 150)))
            parent = self._group_parent(dat_root, e.dat_path, groups)
            if parent is None:
                self.tree.addTopLevelItem(item)
            else:
                parent.addChild(item)
        # NUMER POZYCJI katalogu wśród rodzeństwa (= priorytet): „📁 1. ROMS".
        # Kolejność węzłów wynika z _display_order, więc wystarczy policzyć.
        _counters: dict = {}
        for key, node in groups.items():
            parent_key = key[:-1]
            _counters[parent_key] = _counters.get(parent_key, 0) + 1
            node.setText(0, f"📁 {_counters[parent_key]}. {key[-1]}")
            node.setToolTip(0, tr("Priorytet katalogu: wyżej = trzyma pliki "
                                  "fizycznie, niżej = hardlinki. Przesuwanie: "
                                  "prawy klik albo Ctrl+↑ / Ctrl+↓."))
        # rozwinięte domyślnie, ZWINIĘTE gdy zapamiętane z poprzedniej sesji
        collapsed = set(getattr(self.settings, "ui_collapsed_groups", []) or [])
        for key, node in groups.items():
            node.setExpanded("/".join(key) not in collapsed)
        # początkowy stan checkboxów GRUP z dzieci (pełne/częściowe/puste);
        # od tej chwili AutoTristate utrzymuje to samo przy klikaniu
        def _agg(node) -> Qt.CheckState:
            states = set()
            for i in range(node.childCount()):
                ch = node.child(i)
                st = (_agg(ch) if ch.childCount()
                      else ch.checkState(0))
                states.add(st)
            if states == {Qt.CheckState.Checked}:
                out = Qt.CheckState.Checked
            elif states == {Qt.CheckState.Unchecked}:
                out = Qt.CheckState.Unchecked
            else:
                out = Qt.CheckState.PartiallyChecked
            node.setCheckState(0, out)
            return out
        for key, node in groups.items():
            if len(key) == 1:              # tylko korzenie grup (rekurencja zejdzie)
                _agg(node)
        self._filling = False

    def _on_tree_item_changed(self, item, column) -> None:
        """Zmiana checkboxa DAT-a → zapis reguły skip (odznaczony = pomijany)."""
        if getattr(self, "_filling", False):
            return
        from ..core.datstore import DatEntry
        from ..core.dirrules import save_rule
        entry = item.data(0, Qt.ItemDataRole.UserRole)
        if not isinstance(entry, DatEntry):
            return
        skip = item.checkState(0) == Qt.CheckState.Unchecked
        # itemChanged przychodzi też przy zmianie TEKSTU/KOLORU wiersza (liczby
        # na żywo w naprawie) — reguła tylko przy realnej zmianie pola
        k = self._dat_key(entry)
        checked = getattr(self, "_dat_checked", {})
        if checked.get(k) == (not skip):
            return
        try:
            save_rule(Path(self.row_dats.path), entry.name, {"skip": skip})
        except OSError as e:
            self._log(f"BŁĄD zapisu reguły: {e}")
            return
        checked[k] = not skip
        # plik stanu i pamięć drzewa znają nowy skip (start bez NAS, 0.6.99)
        tv = getattr(self, "_tree_view", None)
        if tv is not None:
            tv.setdefault("skip", {})[k] = skip
        try:
            from ..core.snapshot import update_snapshot
            update_snapshot(skip={k: skip})
        except Exception:
            pass
        col = QColor(150, 150, 150) if skip else QColor()
        _prev, self._filling = self._filling, True     # kolor ≠ kliknięcie
        try:
            item.setForeground(0, QBrush(col))
        finally:
            self._filling = _prev
        # włączenie: pliki tej platformy mogą nie być w indeksie (wyłączonych
        # nie skanujemy) — wtedy skan; wyłączenie: nic do skanowania
        self._log(f"DAT {entry.name}: {'WYŁĄCZONY (nie skanuję)' if skip else 'włączony'}"
                  + (" — „Znajdź naprawy” zastosuje od razu." if skip else
                     " — „Znajdź naprawy” zastosuje od razu; jeśli tej platformy "
                     "jeszcze nigdy nie skanowano, najpierw „Skanuj i raportuj”."))

    def _collection_fix(self, dry: bool = False) -> None:
        paths = self._collection_paths()
        if paths is None:
            return
        dats, roms = paths
        tosort = self.row_tosort.path            # główny (tam trafiają nieznane)
        tosorts = self.settings.tosort_dirs      # wszystkie (skan/dedup/kasowanie)
        clean = self.chk_clean.isChecked()
        only_complete = not self.chk_incomplete.isChecked()
        dedup = self.chk_dedup.isChecked()
        del_tosort = self.chk_del_tosort.isChecked()
        convert = self.chk_convert.isChecked()
        make_links = self.chk_links.isChecked()
        # jak wyżej — model automatyczny, bez globalnego poziomu skanu
        full, chd_mode = False, "deep"
        settings = self.settings
        if clean and not tosort:
            QMessageBox.warning(self, tr("Kombajn"),
                                tr("Sprzątanie nieznanych wymaga katalogu ToSort."))
            return
        # Naprawa NIE skanuje plików — odtwarza PRZEPIS z INDEKSU (dopasowanie
        # w locie, sekundy). Dzięki temu: (1) po restarcie wystarczy kliknąć
        # Napraw (indeks jest trwały), (2) ponowne dopasowanie widzi to, co już
        # naprawiono (indeks zapisywany per operacja) → WZNAWIA od miejsca, gdzie
        # stanęło, (3) łapie zmieniony DAT. Skan plików potrzebny tylko gdy
        # zmieniły się PLIKI (osobny przycisk). Przepis budujemy w wątku (ma idx).
        entries = self._entries or []
        # Nieistniejące katalogi bazowe: literówka ALBO celowo wyczyszczony
        # układ (user przenosi wszystko do ToSort i każe programowi odtworzyć
        # strukturę). Pokazujemy listę i PYTAMY zamiast ślepo blokować.
        from ..core.dirrules import DirRules as _DR, missing_roots as _mr
        bad = _mr(entries, _DR(dats), roms)
        if bad:
            listing = "\n".join(f"   {p}" for _n, p in bad)
            ok = QMessageBox.question(
                self, tr("Katalogi bazowe nie istnieją"),
                tr("Te katalogi bazowe (rom_root) nie istnieją:") + "\n\n" + listing +
                "\n\n" + tr("Jeśli to LITERÓWKA w regule — wybierz Nie i popraw "
                "ustawienia.\nJeśli celowo je wyczyściłeś (pliki są w ToSort) "
                "— wybierz Tak: katalogi zostaną UTWORZONE, a naprawa "
                "odtworzy strukturę i przeniesie pliki z ToSort."))
            if ok != QMessageBox.StandardButton.Yes:
                return
            for _n, p in bad:
                try:
                    Path(p).mkdir(parents=True, exist_ok=True)
                except OSError as e:
                    QMessageBox.warning(self, tr("Kombajn"),
                                        tr("Nie utworzono") + f" {p}:\n{e}")
                    return
            self._log("Utworzono katalogi bazowe: "
                      + ", ".join(p for _n, p in bad))
        if not dry:
            links_note = (tr("wspólne pliki dostaną symlinki")
                          if make_links else
                          tr("symlinki WYŁĄCZONE — miejsca DAT-ów dzieci zostaną "
                          "PUSTE (nic nie jest kopiowane)"))
            ok = QMessageBox.question(
                self, tr("Napraw kolekcję"),
                tr("Pliki zostaną przeniesione/przemianowane wg DAT-ów "
                   "(z walidacją sum kontrolnych), ") + links_note +
                (tr(", nieznane trafią do ToSort") if clean else "") +
                tr(".\nOperację można PRZERWAĆ w każdej chwili — zrobione "
                   "zostaje zrobione.\n\nWykonać?"))
            if ok != QMessageBox.StandardButton.Yes:
                return
        db = self.settings.index_db_path or None

        # CAŁA FORMUŁA NAPRAWY żyje w core/repair.py (jedno miejsce, bez GUI —
        # da się ją puścić headless na całej kolekcji); okno tylko ją woła.
        from ..core.repair import RepairOptions
        opts = RepairOptions(
            dats=dats, roms=roms, tosort=tosort, tosorts=list(tosorts),
            clean=clean, only_complete=only_complete, dedup=dedup,
            del_tosort=del_tosort, convert=convert, make_links=make_links,
            dry=dry)

        live = None
        if not dry:
            # LICZBY NA ŻYWO: drzewo liczone z zapisanego stanu (jedno źródło),
            # dalej przestawiane zdarzeniami z naprawy — gra po grze
            self._reports_by_id = {}
            self._fill_dats(self._entries or [], with_stats=True)
            live = self._live

        _tosorts = list(settings.tosort_dirs)
        _rom_root = settings.rom_root

        def job(log: Callable[[str], None], progress, cancel, detail, slot):
            from ..core.fileindex import FileIndex
            from ..core.repair import repair_collection
            from ..core.viewdata import live_view, prepare_view

            def _reload(states):
                # liczby/reguły/ToSort dla drzewa liczone TU (wątek naprawy)
                live.reload.emit(live_view(entries, states, dats, _tosorts))
            with FileIndex(Path(db) if db else None) as idx:
                stats = repair_collection(
                    opts, settings, entries, idx, log=log, progress=progress,
                    cancel=cancel, detail=detail, slot=slot,
                    on_game=(live.game.emit if live else None),
                    on_reload=(_reload if live else None))
            # KONIEC: wszystko, czego drzewo potrzebuje, liczone jeszcze w
            # wątku (0.6.96) — okno po zamknięciu postępu tylko rysuje
            if stats is not None:
                stats.view = None
                reps = getattr(stats, "reports", None) if dry else None
                if not dry or reps is not None:
                    try:
                        stats.view = prepare_view(
                            entries, reports=reps, save=dry, dat_root=dats,
                            tosort_dirs=_tosorts, rom_root=_rom_root, log=log,
                            progress=progress, snapshot_roots=(dats, roms))
                    except Exception as e:
                        log(f"UWAGA: nie przygotowano widoku: {e}")
            return stats

        def done(stats) -> None:
            if stats is None:           # bezpiecznik przerwał — nic nie ruszono
                QMessageBox.warning(
                    self, tr("Naprawa przerwana"),
                    tr("Naprawa NIE została wykonana: reguła rom_root wskazuje "
                    "nieistniejący katalog (szczegóły w logu).\nNic nie "
                    "zostało zmienione."))
                return
            tag = "PODGLĄD" if dry else "WYKONANO"
            self._log(f"[{tag}] {stats.summary()}")
            if getattr(stats, "links_skipped", 0):
                self._log(
                    f"UWAGA: pominięto {stats.links_skipped} symlinków (brak "
                    f"uprawnień lub opcja wyłączona) — NIC nie skopiowano, te "
                    f"miejsca są puste. Uruchom jako administrator i powtórz.")
            if dry:
                # podgląd = aktualny stan z indeksu → odśwież liczby na ekranie
                if getattr(stats, "reports", None) is not None:
                    self._fill_reports((entries, stats.reports,
                                        getattr(stats, "view", None)))
                self._plan = stats
                QMessageBox.information(
                    self, tr("Znajdź naprawy"),
                    tr("Plan naprawy (nic nie zmieniono):") + f"\n\n{stats.summary()}\n\n"
                    + tr("Szczegóły w logu i w oknie postępu. Jeśli plan wygląda "
                    "dobrze — kliknij: Napraw (wykonaj)."))
                return
            if getattr(stats, "cancelled", False):
                self._log("Naprawa PRZERWANA — zrobione operacje zostają i są "
                          "zapisane w indeksie; kolejne „Napraw” dokończy resztę.")
            # Liczby: naprawa zapisała je NA BIEŻĄCO (per DAT) — tylko wczytaj
            # (sekundy), bez przeliczania całej kolekcji
            try:
                self._reports_by_id = {}      # stan sprzed naprawy — nieaktualny
                view = getattr(stats, "view", None)
                if view is not None:          # policzone w wątku naprawy
                    self._saved_at, self._saved_states = (view["saved_at"],
                                                          view["states"])
                else:
                    from ..core.datcache import LazyStates
                    self._saved_states = LazyStates(any_saved=True)
                self._fill_dats(self._entries or [], with_stats=True, view=view)
            except Exception as e:
                self._log(f"UWAGA: nie odświeżono liczb: {e}")

        self._run(job, done,
                  title=(tr("Znajdź naprawy (podgląd)") if dry
                         else tr("Naprawa kolekcji")))

    # ── zakładka: Indeks ──────────────────────────────────────────────────

    def _build_tab_index(self) -> None:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.addWidget(QLabel(tr(
            "Zakładka ZAAWANSOWANA — indeks to wewnętrzna baza sum kontrolnych "
            "(zwykle nie musisz jej ustawiać ręcznie; przycisk Skanuj i "
            "raportuj na zakładce Kolekcja robi to sam).\n"
            "Katalogi poniżej służą do skanu na żądanie (deduplikację robi "
            "Naprawa wg hierarchii DAT-ów):")))
        self.roots_list = QListWidget()
        for r in self.settings.index_roots:
            self.roots_list.addItem(r)
        lay.addWidget(self.roots_list, 1)

        row = QHBoxLayout()
        btn_add = QPushButton(tr("➕ Dodaj katalog"))
        btn_add.clicked.connect(self._index_add_root)
        btn_del = QPushButton(tr("➖ Usuń zaznaczony"))
        btn_del.clicked.connect(self._index_del_root)
        row.addWidget(btn_add)
        row.addWidget(btn_del)
        row.addStretch()
        lay.addLayout(row)

        row2 = QHBoxLayout()
        self.btn_scan = QPushButton(tr("🔍 Skanuj przyrostowo"))
        self.btn_scan.clicked.connect(self._index_scan)
        self.chk_full = QCheckBox(tr("pełny re-skan (licz sumy od nowa)"))
        self.chk_chd = QCheckBox(tr("SHA-1 zawartości CHD (chdman)"))
        row2.addWidget(self.btn_scan)
        row2.addWidget(self.chk_full)
        row2.addWidget(self.chk_chd)
        row2.addStretch()
        lay.addLayout(row2)

        row3 = QHBoxLayout()
        self.btn_dupes = QPushButton(tr("👥 Pokaż duplikaty"))
        self.btn_dupes.clicked.connect(self._index_dupes)
        row3.addWidget(self.btn_dupes)
        row3.addStretch()
        lay.addLayout(row3)

        self.lbl_index_stats = QLabel("—")
        lay.addWidget(self.lbl_index_stats)
        self.tabs.addTab(w, tr("Indeks"))

    def _index_roots(self) -> list[str]:
        return [self.roots_list.item(i).text()
                for i in range(self.roots_list.count())]

    def _index_save_roots(self) -> None:
        self.settings.index_roots = self._index_roots()
        self.settings.save()

    def _index_add_root(self) -> None:
        d = QFileDialog.getExistingDirectory(self, tr("Katalog do indeksu"))
        if d:
            self.roots_list.addItem(os.path.normpath(d))
            self._index_save_roots()

    def _index_del_root(self) -> None:
        for it in self.roots_list.selectedItems():
            self.roots_list.takeItem(self.roots_list.row(it))
        self._index_save_roots()

    def _index_scan(self) -> None:
        roots = self._index_roots()
        if not roots:
            QMessageBox.warning(self, tr("Kombajn"), tr("Dodaj przynajmniej jeden katalog."))
            return
        full = self.chk_full.isChecked()
        with_chd = self.chk_chd.isChecked()
        db = self.settings.index_db_path or None
        chdman_path = self.settings.chdman_path or None

        def job(log: Callable[[str], None], progress, cancel, detail, slot):
            from ..core.fileindex import FileIndex
            settings = self.settings
            prober = None
            if with_chd:
                from ..core.chdman import CHDMan
                chd = CHDMan(chdman_path)

                def prober(p: Path) -> str:
                    i = chd.info(p)
                    return i.data_sha1 or i.sha1 or ""
            with FileIndex(Path(db) if db else None) as idx:
                # mianownik z indeksu — bez osobnego obchodu NAS
                grand = sum(idx.count_under(r) for r in roots)
                log(f"Do przeskanowania: ~{grand} plików (wg indeksu)")
                # „skan to skan" — wspólny rdzeń (równoległe hashowanie wg nośnika,
                # sloty). Jeden `grand` na wszystkie korzenie, base akumuluje.
                scan_paths(idx, roots, settings=settings, full=full,
                           prober=prober, grand=grand or 1, log=log,
                           progress=progress, detail=detail, slot=slot,
                           cancel=cancel, base=[0])
                return idx.stats()

        def done(stats: dict) -> None:
            self.lbl_index_stats.setText(
                f"Wpisów: {stats['total']}  |  linki: {stats['links']}  |  "
                f"brakujące: {stats['missing']}  |  "
                f"dane: {stats['bytes'] / 2**30:.2f} GiB")

        self._run(job, done)

    def _index_dupes(self) -> None:
        db = self.settings.index_db_path or None

        def job(log: Callable[[str], None], progress):
            from ..core.fileindex import FileIndex
            with FileIndex(Path(db) if db else None) as idx:
                groups = idx.duplicate_groups()
                for g in groups[:200]:
                    log(f"[{g.size / 2**20:8.1f} MB] ×{len(g.paths)}")
                    for p in g.paths:
                        log(f"    {p}")
                wasted = sum(g.size * (len(g.paths) - 1) for g in groups)
                return len(groups), wasted

        def done(res) -> None:
            n, wasted = res
            self._log(f"Duplikatów: {n} grup, do odzyskania "
                      f"{wasted / 2**30:.2f} GiB (Dedup zastąpi je symlinkami).")

        self._run(job, done)

    # ── zakładka: Ikony i skróty ──────────────────────────────────────────

    def _build_tab_art(self) -> None:
        w = QWidget()
        lay = QVBoxLayout(w)
        self.row_art = _PathRow(tr("Katalog gier:"), self.settings.rom_root)
        lay.addWidget(self.row_art)
        self.row_emus = _PathRow(tr("Katalog emulatorów:"), self.settings.emulators_dir,
                                 lambda v: self._save_setting("emulators_dir", v))
        lay.addWidget(self.row_emus)
        self.row_icons_out = _PathRow(
            tr("Ikony → (puste = obok gier, w \\icons):"),
            self.settings.icons_out_dir,
            lambda v: self._save_setting("icons_out_dir", v))
        lay.addWidget(self.row_icons_out)
        self.row_lnk_out = _PathRow(
            tr("Skróty → (puste = obok gier, w \\shortcuts):"),
            self.settings.shortcuts_out_dir,
            lambda v: self._save_setting("shortcuts_out_dir", v))
        lay.addWidget(self.row_lnk_out)

        row = QHBoxLayout()
        self.chk_tree = QCheckBox(tr("podkatalogi = systemy (RomRoot)"))
        self.chk_tree.setChecked(True)
        self.chk_over = QCheckBox(tr("nadpisuj istniejące"))
        row.addWidget(self.chk_tree)
        row.addWidget(self.chk_over)
        row.addStretch()
        lay.addLayout(row)

        row2 = QHBoxLayout()
        self.btn_icons = QPushButton(tr("🖼 Twórz ikony"))
        self.btn_icons.clicked.connect(self._art_icons)
        # Etykieta zostaje kluczem tłumaczenia; na Linuksie podmieniamy tylko
        # rozszerzenie, żeby przycisk nie obiecywał .lnk zamiast .desktop.
        from ..core.shortcuts import SHORTCUT_EXT
        self.btn_lnk = QPushButton(
            tr("🔗 Twórz skróty .lnk").replace(".lnk", SHORTCUT_EXT))
        self.btn_lnk.clicked.connect(self._art_shortcuts)
        self.btn_m3u = QPushButton(tr("🎵 Generuj playlisty .m3u"))
        self.btn_m3u.clicked.connect(self._art_m3u)
        self.btn_emu_detect = QPushButton(tr("🎮 Wykryj systemy i emulatory"))
        self.btn_emu_detect.clicked.connect(self._emu_table_fill)
        row2.addWidget(self.btn_icons)
        row2.addWidget(self.btn_lnk)
        row2.addWidget(self.btn_m3u)
        row2.addWidget(self.btn_emu_detect)
        row2.addStretch()
        lay.addLayout(row2)

        lay.addWidget(QLabel(tr("Emulator per system (standalone albo rdzeń "
                             "RetroArch); wybór zapisuje się w ustawieniach:")))
        self.tbl_emus = QTableWidget(0, 2)
        self.tbl_emus.setHorizontalHeaderLabels([tr("System (katalog)"), tr("Emulator")])
        self.tbl_emus.horizontalHeader().setStretchLastSection(True)
        self.tbl_emus.setColumnWidth(0, 320)
        self.tbl_emus.verticalHeader().setVisible(False)
        lay.addWidget(self.tbl_emus, 1)
        self.tabs.addTab(w, tr("Ikony i skróty"))

    def _art_m3u(self) -> None:
        base = self.row_art.path
        if not base or not Path(base).is_dir():
            QMessageBox.warning(self, tr("Kombajn"), tr("Wskaż istniejący katalog gier."))
            return
        overwrite = self.chk_over.isChecked()

        def job(log: Callable[[str], None], progress):
            from ..core.playlists import generate_m3u
            progress(0, 0, "playlisty .m3u…")
            return generate_m3u(Path(base), overwrite=overwrite, log=log)

        self._run(job, lambda st: self._log(f"Playlisty .m3u: {st.summary()}"))

    def _emu_table_fill(self) -> None:
        from ..core.shortcuts import detect_system, emulator_options, find_emulators
        base = self.row_art.path
        emu_root = self.row_emus.path
        if not base or not Path(base).is_dir() or not emu_root \
                or not Path(emu_root).is_dir():
            QMessageBox.warning(self, tr("Kombajn"),
                                tr("Wskaż katalog gier i katalog emulatorów."))
            return
        installed = find_emulators(Path(emu_root))
        self._log(f"Emulatory: {', '.join(sorted(installed)) or 'brak'}")
        rows: list[tuple[str, str]] = []      # (system, nazwa katalogu)
        seen: set[str] = set()
        for d in sorted(p for p in Path(base).iterdir() if p.is_dir()):
            system = detect_system(d.name)
            if system and system not in seen:
                seen.add(system)
                rows.append((system, d.name))
        self.tbl_emus.setRowCount(0)
        for system, dirname in rows:
            options = emulator_options(system, installed)
            if not options:
                continue
            r = self.tbl_emus.rowCount()
            self.tbl_emus.insertRow(r)
            it = QTableWidgetItem(f"{system}   ({dirname})")
            it.setFlags(it.flags() & ~Qt.ItemFlag.ItemIsEditable)
            self.tbl_emus.setItem(r, 0, it)
            combo = QComboBox()
            combo.addItem(tr("(domyślny:") + f" {options[0].label})", "")
            for o in options:
                combo.addItem(o.label, o.id)
            saved = self.settings.system_emulators.get(system, "")
            if saved:
                i = combo.findData(saved)
                if i > 0:
                    combo.setCurrentIndex(i)
            combo.currentIndexChanged.connect(
                lambda _i, s=system, c=combo: self._emu_choice_changed(s, c))
            self.tbl_emus.setCellWidget(r, 1, combo)
        if self.tbl_emus.rowCount() == 0:
            self._log("Nie wykryto systemów (nazwy katalogów nie mapują się).")

    def _emu_choice_changed(self, system: str, combo) -> None:
        choice = combo.currentData()
        if choice:
            self.settings.system_emulators[system] = choice
        else:
            self.settings.system_emulators.pop(system, None)
        self.settings.save()
        self._log(f"{system}: emulator = "
                  f"{combo.currentText() if choice else 'domyślny'}")

    def _art_dirs(self) -> Optional[list[Path]]:
        base = self.row_art.path
        if not base or not Path(base).is_dir():
            QMessageBox.warning(self, tr("Kombajn"), tr("Wskaż istniejący katalog gier."))
            return None
        if self.chk_tree.isChecked():
            return sorted(d for d in Path(base).iterdir() if d.is_dir())
        return [Path(base)]

    def _art_icons(self) -> None:
        dirs = self._art_dirs()
        if dirs is None:
            return
        overwrite = self.chk_over.isChecked()
        sgdb_key = self.settings.sgdb_api_key
        out_base = self.row_icons_out.path

        def job(log: Callable[[str], None], progress):
            from ..core.icons import SgdbClient, make_icons_for_dir
            sgdb = SgdbClient(sgdb_key) if sgdb_key else None
            total = 0
            for i, d in enumerate(dirs):
                progress(i, len(dirs), f"ikony: {d.name}")
                log(f"── {d.name}")
                # katalog wyjściowy: wskazany (per system) albo obok gier
                out = (Path(out_base) / d.name if out_base else None)
                st = make_icons_for_dir(d, d.name, out_dir=out, sgdb=sgdb,
                                        overwrite=overwrite, log=log)
                log(f"  {st.summary()}"
                    + (f"  → {out}" if out else ""))
                total += st.done
            return total

        self._run(job, lambda n: self._log(f"Ikony gotowe: {n} nowych."))

    def _art_shortcuts(self) -> None:
        dirs = self._art_dirs()
        if dirs is None:
            return
        emu_root = self.row_emus.path
        if not emu_root or not Path(emu_root).is_dir():
            QMessageBox.warning(self, tr("Kombajn"), tr("Wskaż katalog emulatorów."))
            return
        overwrite = self.chk_over.isChecked()
        overrides = dict(self.settings.system_emulators)
        out_base = self.row_lnk_out.path
        icons_base = self.row_icons_out.path

        def job(log: Callable[[str], None], progress):
            from ..core.shortcuts import (build_plan, create_shortcuts,
                                          detect_system, find_emulators)
            installed = find_emulators(Path(emu_root))
            log(f"Emulatory: {', '.join(sorted(installed)) or 'brak'}")
            total = 0
            for i, d in enumerate(dirs):
                progress(i, len(dirs), f"skróty: {d.name}")
                system = detect_system(d.name) or d.name
                out = Path(out_base) / d.name if out_base else None
                icons = Path(icons_base) / d.name if icons_base else None
                plan, why = build_plan(d, system, installed,
                                       override=overrides.get(system, ""),
                                       out_dir=out, icons_dir=icons)
                if why:
                    log(f"── {d.name}: POMIŃ ({why})")
                    continue
                log(f"── {d.name} [{system}]: gier {len(plan)}"
                    + (f"  → {out}" if out else ""))
                st = create_shortcuts(plan, overwrite=overwrite, log=log)
                log(f"  {st.summary()}")
                total += st.created
            return total

        self._run(job, lambda n: self._log(f"Skróty gotowe: {n} nowych."))

    # ── zakładka: BIOS ─────────────────────────────────────────────────────

    def _build_tab_bios(self) -> None:
        w = QWidget()
        lay = QVBoxLayout(w)
        self.row_bios = _PathRow(tr("Katalog BIOS-ów (skan po MD5):"),
                                 self.settings.bios_dir,
                                 lambda v: self._save_setting("bios_dir", v))
        lay.addWidget(self.row_bios)
        lay.addWidget(QLabel(tr("Emulatory (zaznaczone dostaną BIOS-y wg "
                             "manifestu bios_manifest.json):")))
        self.bios_list = QListWidget()
        from ..core.bios import load_manifest
        for emu in sorted(load_manifest()["emulators"]):
            it = QListWidgetItem(emu)
            it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            it.setCheckState(Qt.CheckState.Checked)
            self.bios_list.addItem(it)
        lay.addWidget(self.bios_list, 1)

        row = QHBoxLayout()
        self.btn_bios_install = QPushButton(tr("📦 Skanuj i instaluj do emulatorów"))
        self.btn_bios_install.clicked.connect(self._bios_install)
        self.btn_bios_import = QPushButton(tr("📥 Import System.dat"))
        self.btn_bios_import.clicked.connect(self._bios_import)
        row.addWidget(self.btn_bios_install)
        row.addWidget(self.btn_bios_import)
        row.addStretch()
        lay.addLayout(row)
        self.tabs.addTab(w, tr("BIOS"))

    def _bios_selected(self) -> list[str]:
        return [self.bios_list.item(i).text()
                for i in range(self.bios_list.count())
                if self.bios_list.item(i).checkState() == Qt.CheckState.Checked]

    def _bios_install(self) -> None:
        src = self.row_bios.path
        emu_root = self.row_emus.path or self.settings.emulators_dir
        if not src or not Path(src).is_dir():
            QMessageBox.warning(self, tr("BIOS"), tr("Wskaż istniejący katalog BIOS-ów."))
            return
        if not emu_root or not Path(emu_root).is_dir():
            QMessageBox.warning(self, tr("BIOS"), tr("Wskaż katalog emulatorów "
                                              "(zakładka Ikony i skróty)."))
            return
        only = self._bios_selected()
        if not only:
            QMessageBox.warning(self, tr("BIOS"), tr("Zaznacz przynajmniej jeden emulator."))
            return

        def job(log: Callable[[str], None], progress):
            from ..core.bios import bios_run
            progress(0, 0, "BIOS: skan + instalacja…")
            return bios_run(Path(src), emu_root=Path(emu_root), only=only,
                            log=log)

        self._run(job, lambda st: self._log(f"BIOS: {st.summary()}"))

    def _bios_import(self) -> None:
        p, _f = QFileDialog.getOpenFileName(
            self, tr("Wybierz libretro System.dat"), "",
            tr("DAT (*.dat);;Wszystkie pliki (*.*)"))
        if not p:
            return
        from ..core.bios import import_system_dat, load_manifest, save_manifest
        m = load_manifest()
        added = import_system_dat(Path(p), m)
        save_manifest(m)
        self._log(f"Import System.dat: dodano {added} definicji plików "
                  f"do manifestu.")

    # ── zakładka: Aktualizacje ─────────────────────────────────────────────

    def _build_tab_update(self) -> None:
        from ..core.updater import EMULATORS_UPDATE, load_versions
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.addWidget(QLabel(tr(
            "Aktualizacja aplikacji emulatorów. Rdzenie RetroArch aktualizuj "
            "w samym RetroArch (Online Updater) — tu tylko aplikacja. "
            "Sprawdź wersje wypełnia kolumnę Dostępna i zaznacza te z "
            "aktualizacją; potem Aktualizuj zaznaczone.")))
        self.tbl_upd = QTableWidget(0, 4)
        self.tbl_upd.setHorizontalHeaderLabels(
            [tr("✓ / Emulator"), tr("Zainstalowana"), tr("Dostępna"), tr("Źródło")])
        self.tbl_upd.horizontalHeader().setStretchLastSection(True)
        self.tbl_upd.setColumnWidth(0, 170)
        self.tbl_upd.setColumnWidth(1, 200)
        self.tbl_upd.setColumnWidth(2, 200)
        self.tbl_upd.verticalHeader().setVisible(False)
        versions = load_versions()
        for key, cfg in EMULATORS_UPDATE.items():
            r = self.tbl_upd.rowCount()
            self.tbl_upd.insertRow(r)
            name = QTableWidgetItem(key)
            name.setFlags((name.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                          & ~Qt.ItemFlag.ItemIsEditable)
            name.setCheckState(Qt.CheckState.Unchecked)
            self.tbl_upd.setItem(r, 0, name)
            for c, text in ((1, versions.get(key, "—")), (2, "?"),
                            (3, cfg.get("repo", cfg["type"]))):
                it = QTableWidgetItem(text)
                it.setFlags(it.flags() & ~Qt.ItemFlag.ItemIsEditable)
                self.tbl_upd.setItem(r, c, it)
        lay.addWidget(self.tbl_upd, 1)

        row = QHBoxLayout()
        self.btn_upd_check = QPushButton(tr("🔎 Sprawdź wersje"))
        self.btn_upd_check.clicked.connect(lambda: self._update_run(check=True))
        self.btn_upd_go = QPushButton(tr("⬆ Aktualizuj zaznaczone"))
        self.btn_upd_go.clicked.connect(lambda: self._update_run(check=False))
        self.btn_upd_force = QPushButton(tr("⟳ Wymuś (zaznaczone)"))
        self.btn_upd_force.clicked.connect(
            lambda: self._update_run(check=False, force=True))
        row.addWidget(self.btn_upd_check)
        row.addWidget(self.btn_upd_go)
        row.addWidget(self.btn_upd_force)
        row.addStretch()
        lay.addLayout(row)
        self.tabs.addTab(w, tr("Aktualizacje"))

    def _upd_checked_keys(self) -> list[str]:
        return [self.tbl_upd.item(r, 0).text()
                for r in range(self.tbl_upd.rowCount())
                if self.tbl_upd.item(r, 0).checkState() == Qt.CheckState.Checked]

    def _update_run(self, check: bool, force: bool = False) -> None:
        emu_root = self.row_emus.path or self.settings.emulators_dir
        if not emu_root or not Path(emu_root).is_dir():
            QMessageBox.warning(self, tr("Aktualizacje"),
                                tr("Wskaż katalog emulatorów."))
            return
        keys = None if check else (self._upd_checked_keys() or None)
        if not check:
            if keys is None:
                QMessageBox.information(self, tr("Aktualizacje"),
                    tr("Zaznacz (checkbox) emulatory do aktualizacji. "
                    "Najpierw Sprawdź wersje pokaże, które mają nowsze."))
                return
            ok = QMessageBox.question(
                self, tr("Aktualizacje"),
                tr("Zaktualizować:") + f" {', '.join(keys)}?\n"
                + tr("Configi i save'y są chronione (preserve), ale warto "
                     "mieć kopię."))
            if ok != QMessageBox.StandardButton.Yes:
                return

        def job(log: Callable[[str], None], progress):
            from ..core.updater import run_updates
            return run_updates(Path(emu_root), keys, check_only=check,
                               force=force, log=log,
                               on_progress=lambda i, n, t:
                                   progress(i, n, f"aktualizacja: {t}"))

        def done(result) -> None:
            _n, available = result
            from ..core.updater import load_versions as _lv
            versions = _lv()
            n_upd = 0
            for r in range(self.tbl_upd.rowCount()):
                key = self.tbl_upd.item(r, 0).text()
                self.tbl_upd.item(r, 1).setText(versions.get(key, "—"))
                if key in available:
                    avail, has = available[key]
                    self.tbl_upd.item(r, 2).setText(avail)
                    if check and has:
                        n_upd += 1
                        self.tbl_upd.item(r, 0).setCheckState(
                            Qt.CheckState.Checked)   # auto-zaznacz do aktualizacji
                        for c in range(4):
                            self.tbl_upd.item(r, c).setBackground(QBrush(_YELLOW))
                    elif check:
                        for c in range(4):
                            self.tbl_upd.item(r, c).setBackground(QBrush(_GREEN))
            if check:
                self._log(f"Sprawdzono: {n_upd} emulatorów ma nowszą wersję "
                          f"(zaznaczone na żółto). Kliknij Aktualizuj zaznaczone.")
            else:
                self._log("Aktualizacja zakończona.")

        self._run(job, done)

    # ── właściwości pomocnicze ────────────────────────────────────────────

    @property
    def _action_buttons(self) -> list[QPushButton]:
        return [self.btn_load_dats, self.btn_report, self.btn_find,
                self.btn_force_scan, self.btn_cue_rebuild, self.btn_export,
                self.btn_fix, self.btn_scan, self.btn_dupes,
                self.btn_icons, self.btn_lnk, self.btn_m3u,
                self.btn_bios_install, self.btn_upd_check, self.btn_upd_go,
                self.btn_upd_force]
