"""0.6.98: zbędna kopia ARCHIWUM rozpoznawana po członkach (treści), nie po
bajtach zipa — zip pod starą nazwą z ROM-em, który już leży w kolekcji pod
właściwą nazwą, jest kasowany od razu (nie wędruje do ToSort)."""
from __future__ import annotations

import json
import zipfile
from pathlib import Path

from chd_buddy.core import folder_order as fo
from chd_buddy.core.datstore import DatStore
from chd_buddy.core.dirrules import DirRules, apply_rule_targets
from chd_buddy.core.fileindex import FileIndex
from chd_buddy.core.repair import RepairOptions, repair_collection
from chd_buddy.core.settings import Settings
from tests.test_rebuilder import _write_dat

NES = "Nintendo - Nintendo Entertainment System"


def _zip(path: Path, members: dict, comment: bytes = b"") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for n, d in members.items():
            z.writestr(n, d)
        z.comment = comment


def test_old_named_zip_with_known_content_is_deleted_not_tosorted(tmp_path):
    dats = tmp_path / "dats"; roms = tmp_path / "roms"; tosort = tmp_path / "ToSort"
    tosort.mkdir(); roms.mkdir()
    g = b"ASTEROIDS-" * 300
    _write_dat(dats / "No-intro" / "nes.dat", NES, {"Asteroids (USA)": {"Asteroids (USA).nes": g}})
    fo.save_order(dats, {"": ["No-intro"]})
    (dats / "_reguly.json").write_text(json.dumps({"No-intro": {"format": "zip"}}),
                                       encoding="utf-8")
    ents = DatStore(dats, roms, use_cache=False).discover()
    apply_rule_targets(ents, DirRules(dats), roms)
    tdir = ents[0].target_dir
    _zip(tdir / "Asteroids (USA).zip", {"Asteroids (USA).nes": g})
    # stara nazwa z poprzedniej wersji DAT-u — ten sam ROM, inne bajty zipa
    old = tdir / "Asteroids (USA) (Atari Anthology).zip"
    _zip(old, {"Asteroids (USA) (Atari Anthology).nes": g}, comment=b"old")
    # zip z ROM-em z kolekcji ORAZ plikiem, którego nigdzie nie ma → ToSort
    mixed = tdir / "Asteroids + Extra.zip"
    _zip(mixed, {"a.nes": g, "extra.bin": b"NIEZNANE" * 40})
    st = Settings(dat_root=str(dats), rom_root=str(roms), tosort_dir=str(tosort),
                  ramdisk_enabled=False)
    logs: list = []
    with FileIndex(tmp_path / "idx.sqlite3") as idx:
        idx.scan(roms, full=True)
        repair_collection(
            RepairOptions(dats=str(dats), roms=str(roms), tosort=str(tosort),
                          tosorts=[str(tosort)], dry=True),
            st, None, idx, log=logs.append)
    kas = [m for m in logs if "KASUJ zbędną kopię:" in m]
    tos = [m for m in logs if m.startswith("TOSORT ")]
    assert any(str(old) in m and "Asteroids (USA).zip" in m for m in kas), logs
    assert not any(str(old) in m for m in tos), tos
    assert any(str(mixed) in m for m in tos), logs
    assert not any(str(mixed) in m for m in kas), kas


def test_content_ok_by_sums_not_name_and_size(tmp_path):
    """„Kopia fizyczna już jest" — po SUMACH. Inna rewizja o tym samym
    rozmiarze pod nazwą gry NIE jest tą grą (dawniej: nazwa+rozmiar = OK)."""
    import hashlib
    import zlib

    from chd_buddy.core.datfile import DatRom
    from chd_buddy.core.rebuilder import Rebuilder

    good, other = b"REV-1-" * 100, b"REV-0-" * 100          # ten sam rozmiar
    p = tmp_path / "roms" / "Gra (USA).nes"
    p.parent.mkdir(parents=True)
    p.write_bytes(other)

    def rom(data, sha=True):
        return DatRom(name="Gra (USA).nes", size=len(data),
                      crc=f"{zlib.crc32(data) & 0xFFFFFFFF:08x}",
                      sha1=hashlib.sha1(data).hexdigest() if sha else "")
    with FileIndex(tmp_path / "idx.sqlite3") as idx:
        idx.scan(tmp_path / "roms", full=True)
        for dry in (True, False):
            rb = Rebuilder(idx, tosort=None, dry_run=dry)
            assert rb._content_ok(p, rom(good)) is False          # zła rewizja
            assert rb._content_ok(p, rom(other)) is True          # te same sumy
            assert rb._content_ok(p, rom(other, sha=False)) is True   # tylko CRC
            assert rb._content_ok(tmp_path / "brak.nes", rom(other)) is False
