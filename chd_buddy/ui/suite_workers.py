"""Wątki robocze, sygnały, kolory statusów i wspólne widżety dla `suite_window.py`."""
from __future__ import annotations

import os
import traceback
from pathlib import Path
from typing import Callable, Optional

from PySide6.QtCore import QObject, QRunnable, Signal, Slot
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QComboBox,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QWidget,
)

from ..core.i18n import tr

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
