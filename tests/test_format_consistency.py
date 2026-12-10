"""JEDEN format DAT-u dla matchera, rebuildera i konwersji (0.6.81).

Regresja: format „per platforma" (dziecko dziedziczy jawny format rodzica) był
ustawiany w `entry.store_format`, a konwersja liczyła format OD NOWA z reguły
samego DAT-u. PSP PSN (Decrypted) z „auto" → zip, platforma PSP (ROMS\\psp) →
CHD: matcher planował wypakowanie, konwersja przepakowanie zipa (130 gier:
pobranie + kompresja + wysyłka zamiast przeniesienia na tym samym dysku)."""
from __future__ import annotations

import json
import zipfile
from pathlib import Path

from chd_buddy.core.datstore import DatStore
from chd_buddy.core.dirrules import DirRules, apply_rule_targets, effective_format
from chd_buddy.core.fileindex import FileIndex
from chd_buddy.core.repair import RepairOptions, repair_collection
from chd_buddy.core.settings import Settings
from tests.test_rebuilder import _write_dat


def test_child_dat_inherits_platform_format_everywhere(tmp_path: Path):
    dats = tmp_path / "dats"; roms = tmp_path / "roms"
    _write_dat(dats / "ROMS" / "psp.dat", "Sony - PlayStation Portable",
               {"Gra (USA)": {"Gra (USA).iso": b"ISO" * 100}})
    # DAT-dziecko bez plików płytowych na początku (pbp) → „auto" samo dałoby zip
    _write_dat(dats / "No-intro" / "psn.dat",
               "Sony - PlayStation Portable (PSN) (Decrypted)",
               {f"Mini {i} (USA)": {f"Mini {i} (USA).pbp": b"P%d" % i * 50}
                for i in range(5)})
    (dats / "_reguly.json").write_text(json.dumps({"ROMS": {"format": "chd"}}),
                                      encoding="utf-8")
    ents = DatStore(dats, roms, use_cache=False).discover()
    rules = DirRules(dats)
    apply_rule_targets(ents, rules, roms)
    child = next(e for e in ents if "PSN" in e.name)
    assert child.store_format == "chd"                     # format platformy
    for e in ents:                                         # konwersja = to samo
        assert effective_format(e, rules.for_entry(e)) == e.store_format


def test_exact_zip_in_tosort_is_moved_not_repacked(tmp_path: Path):
    """Zip w ToSort z DOKŁADNIE właściwą zawartością i nazwą (format zip) →
    naprawa PRZENOSI ten sam plik (ten sam dysk = zmiana nazwy), bez konwersji."""
    dats = tmp_path / "dats"; roms = tmp_path / "roms"; tosort = tmp_path / "ToSort"
    tosort.mkdir(); roms.mkdir()           # bezpiecznik: rom_root musi istnieć
    data = b"KARTRIDZ-DANE-" * 4000
    _write_dat(dats / "ROMS" / "nes.dat", "Nintendo - Nintendo Entertainment System",
               {"Gra (USA)": {"Gra (USA).nes": data}})
    (dats / "_reguly.json").write_text(json.dumps({"ROMS": {"format": "zip"}}),
                                      encoding="utf-8")
    src = tosort / "Gra (USA).zip"
    with zipfile.ZipFile(src, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("Gra (USA).nes", data)
    raw = src.read_bytes()
    st = Settings(dat_root=str(dats), rom_root=str(roms), tosort_dir=str(tosort),
                  ramdisk_enabled=False)
    logs: list = []
    with FileIndex(tmp_path / "idx.sqlite3") as idx:
        idx.scan(tosort, full=True)
        stats = repair_collection(
            RepairOptions(dats=str(dats), roms=str(roms), tosort=str(tosort),
                          tosorts=[str(tosort)], dry=False),
            st, None, idx, log=logs.append)
    ents = DatStore(dats, roms, use_cache=False).discover()
    apply_rule_targets(ents, DirRules(dats), roms)
    dst = ents[0].target_dir / "Gra (USA).zip"
    assert stats.errors == 0, logs
    assert not any("KONWERSJA" in m for m in logs), logs
    assert dst.read_bytes() == raw, logs           # TEN SAM plik (przeniesiony)
    assert not src.exists()


def test_auto_format_keeps_iso_for_systems_without_chd():
    """X360/Xbox/PS3: emulatory (Xenia/Xemu/RPCS3) nie czytają CHD ani zipa →
    „auto" = keep (ISO). Zip tylko z jawnej reguły; PS2/PSP dalej CHD."""
    from types import SimpleNamespace
    from chd_buddy.core.dirrules import resolve_format, suggest_format
    for name in ("Microsoft - Xbox 360 (Retool)", "Microsoft - Xbox",
                 "Sony - PlayStation 3"):
        e = SimpleNamespace(name=name)
        assert resolve_format("auto", e) == "keep", name
        assert resolve_format("zip", e) == "zip", name     # jawne archiwum
    for short in ("X360", "XBOX", "PS3"):
        assert suggest_format(short) == "keep"
    assert resolve_format("auto", SimpleNamespace(name="Sony - PlayStation 2")) == "chd"
    assert suggest_format("PSP") == "chd"
