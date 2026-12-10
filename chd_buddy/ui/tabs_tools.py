"""Zakładki narzędziowe głównego okna (Indeks, Ikony i skróty, BIOS, Aktualizacje)."""
from __future__ import annotations

import os
from pathlib import Path
from typing import Callable, Optional

from PySide6.QtCore import Qt
from PySide6.QtGui import QBrush
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..core.i18n import tr
from .suite_workers import _GREEN, _YELLOW, _PathRow, scan_paths


class ToolsTabsMixin:
    """Mixin z zakładkami: Indeks, Ikony i skróty, BIOS oraz Aktualizacje emulatorów."""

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
                      f"{wasted / 2**30:.2f} GiB (Naprawa na zakładce Kolekcja "
                      f"zastąpi je hardlinkami wg hierarchii DAT-ów).")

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
