"""FBNeo/MAME (split): scenariusze z realnej naprawy fbneo.

Błędy, które te testy pilnują:
- `KOPIA pgm.zip <- ddp2.zip` — dwie RÓŻNE gry w jednym źródłowym zipie
  traktowane jak duplikat (klucz roszczeń = sama ścieżka zipa),
- gra na BIOS-ie (romof=pgm, bez cloneof) „potrzebowała" ROM-ów BIOS-u w split,
- przepakowanie nadzbioru W MIEJSCU wycinało ROM-y innych gier (16.09: 4095x).
"""
from __future__ import annotations

import hashlib
import zipfile
import zlib
from pathlib import Path

from chd_buddy.core import mamesets
from chd_buddy.core.datstore import DatStore
from chd_buddy.core.dirrules import DirRules, apply_rule_targets
from chd_buddy.core.fileindex import FileIndex
from chd_buddy.core.matcher import RomState, match_entry
from chd_buddy.core.rebuilder import Rebuilder

BIOS = b"PGM-BIOS-ROM" * 64
DDP2_A = b"DDP2-PROGRAM" * 64
DDP2_B = b"DDP2-GRAPHICS" * 64
PARENT_ONLY = b"MARIO-PARENT-ONLY" * 40
SHARED = b"MARIO-SHARED" * 40
CLONE_UNIQ = b"MARIOG-UNIQUE" * 40


def _a(b: bytes) -> str:
    return (f'size="{len(b)}" crc="{zlib.crc32(b) & 0xFFFFFFFF:08x}" '
            f'sha1="{hashlib.sha1(b).hexdigest()}"')


def _setup(tmp_path: Path):
    dat_root = tmp_path / "dats"; rom_root = tmp_path / "roms"
    dat_root.mkdir(parents=True)
    (dat_root / "fbneo.dat").write_text(
        '<?xml version="1.0"?><datafile>'
        "<header><name>FinalBurn Neo - Arcade Games</name></header>"
        # kolejność jak w realnym DAT-cie FBNeo (alfabetycznie): ddp2 PRZED pgm
        '<game name="ddp2" romof="pgm">'
        f'<rom name="ddp2_a.u8" {_a(DDP2_A)}/>'
        f'<rom name="ddp2_b.u9" {_a(DDP2_B)}/>'
        f'<rom name="pgm_bios.rom" merge="pgm_bios.rom" {_a(BIOS)}/></game>'
        '<game name="pgm" isbios="yes">'
        f'<rom name="pgm_bios.rom" {_a(BIOS)}/></game>'
        '<game name="mario">'
        f'<rom name="p_only" {_a(PARENT_ONLY)}/>'
        f'<rom name="p_shared" {_a(SHARED)}/></game>'
        '<game name="mariog" cloneof="mario" romof="mario">'
        f'<rom name="g_shared" merge="p_shared" {_a(SHARED)}/>'
        f'<rom name="g_uniq" {_a(CLONE_UNIQ)}/></game>'
        "</datafile>", encoding="utf-8")
    entries = DatStore(dat_root, rom_root).discover()
    apply_rule_targets(entries, DirRules(dat_root), rom_root)   # split
    e = entries[0]
    e.store_format = "zip"
    e.target_dir.mkdir(parents=True, exist_ok=True)
    return e


def _zip(path: Path, members: dict) -> None:
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for n, b in members.items():
            z.writestr(n, b)


def _names(path: Path) -> set:
    with zipfile.ZipFile(path) as z:
        return set(z.namelist())


def _states(rep) -> dict:
    out: dict = {}
    for s in rep.statuses:
        out.setdefault(s.game, set()).add(s.state)
    return out


def test_effective_roms_bios_game_split_and_nonmerged(tmp_path: Path):
    e = _setup(tmp_path)
    by = {g.name: g for g in e.games}
    # split: gra na BIOS-ie = tylko własne ROM-y (BIOS osobnym zipem)
    assert {r.name for r in mamesets.effective_roms(e, by["ddp2"])} == \
        {"ddp2_a.u8", "ddp2_b.u9"}
    assert {r.name for r in mamesets.effective_roms(e, by["mariog"])} == {"g_uniq"}
    assert len(mamesets.effective_roms(e, by["pgm"])) == 1          # BIOS pełny
    # non-merged: klon pełny, ale BIOS i tak NIE wtopiony w grę
    e.arcade_format = "non-merged"
    for attr in ("_game_by_name",):
        if hasattr(e, attr):
            delattr(e, attr)
    assert {r.name for r in mamesets.effective_roms(e, by["ddp2"])} == \
        {"ddp2_a.u8", "ddp2_b.u9"}
    assert {r.name for r in mamesets.effective_roms(e, by["mariog"])} == \
        {"g_shared", "g_uniq"}


def test_nonmerged_style_zips_are_have_nothing_touched(tmp_path: Path):
    """Zipy w stylu non-merged (gra z ROM-em BIOS-u, klon z ROM-ami rodzica)
    pod WŁASNYMI nazwami = HAVE w split; naprawa niczego nie rusza."""
    e = _setup(tmp_path)
    t = e.target_dir
    _zip(t / "pgm.zip", {"pgm_bios.rom": BIOS})
    _zip(t / "ddp2.zip", {"ddp2_a.u8": DDP2_A, "ddp2_b.u9": DDP2_B,
                          "pgm_bios.rom": BIOS})
    _zip(t / "mario.zip", {"p_only": PARENT_ONLY, "p_shared": SHARED})
    _zip(t / "mariog.zip", {"g_shared": SHARED, "g_uniq": CLONE_UNIQ})
    idx = FileIndex(tmp_path / "idx.sqlite3"); idx.scan(t, full=True)
    rep = match_entry(e, idx)
    assert all(st == {RomState.HAVE} for st in _states(rep).values()), _states(rep)
    logs: list = []
    rb = Rebuilder(idx, tosort=None, dry_run=False, log=logs.append)
    rb.run([rep])
    assert not any("KOPIA" in m or "PRZEPAKUJ" in m for m in logs), logs
    assert _names(t / "ddp2.zip") == {"ddp2_a.u8", "ddp2_b.u9", "pgm_bios.rom"}


def test_missing_bios_zip_extracted_not_copied(tmp_path: Path):
    """Brak pgm.zip, a ROM BIOS-u leży w ddp2.zip → pgm.zip powstaje z SAMYM
    ROM-em BIOS-u (wypakowanym), ddp2.zip nietknięty. Nigdy „KOPIA pgm.zip <-
    ddp2.zip" (cały cudzy zip pod nazwą BIOS-u)."""
    e = _setup(tmp_path)
    t = e.target_dir
    _zip(t / "ddp2.zip", {"ddp2_a.u8": DDP2_A, "ddp2_b.u9": DDP2_B,
                          "pgm_bios.rom": BIOS})
    _zip(t / "mario.zip", {"p_only": PARENT_ONLY, "p_shared": SHARED})
    _zip(t / "mariog.zip", {"g_uniq": CLONE_UNIQ})
    idx = FileIndex(tmp_path / "idx.sqlite3"); idx.scan(t, full=True)
    logs: list = []
    rb = Rebuilder(idx, tosort=None, dry_run=False, log=logs.append)
    rb.run([match_entry(e, idx)])
    assert not any(m.startswith("KOPIA") for m in logs), logs
    assert _names(t / "pgm.zip") == {"pgm_bios.rom"}
    assert _names(t / "ddp2.zip") == {"ddp2_a.u8", "ddp2_b.u9", "pgm_bios.rom"}
    # po naprawie wszystko HAVE (bez pętli przepakuj)
    idx.scan(t, full=True)
    assert all(st == {RomState.HAVE}
               for st in _states(match_entry(e, idx)).values())


def test_merged_parent_zip_kept_clone_extracted(tmp_path: Path):
    """Zip rodzica w stylu merged (zawiera unikalny ROM klona) pod własną nazwą
    = HAVE i NIE jest przepakowywany w miejscu (wycięłoby ROM klona). Brakujący
    zip klona powstaje z jego unikalnym ROM-em, rodzic zostaje nienaruszony."""
    e = _setup(tmp_path)
    t = e.target_dir
    _zip(t / "pgm.zip", {"pgm_bios.rom": BIOS})
    _zip(t / "ddp2.zip", {"ddp2_a.u8": DDP2_A, "ddp2_b.u9": DDP2_B})
    _zip(t / "mario.zip", {"p_only": PARENT_ONLY, "p_shared": SHARED,
                           "g_uniq": CLONE_UNIQ})
    idx = FileIndex(tmp_path / "idx.sqlite3"); idx.scan(t, full=True)
    rep = match_entry(e, idx)
    assert _states(rep)["mario"] == {RomState.HAVE}
    rb = Rebuilder(idx, tosort=None, dry_run=False, log=lambda m: None)
    rb.run([rep])
    assert _names(t / "mario.zip") == {"p_only", "p_shared", "g_uniq"}
    assert _names(t / "mariog.zip") == {"g_uniq"}


def test_inplace_arcade_superset_rename_keeps_extras(tmp_path: Path):
    """Własny zip arcade ze ZŁĄ nazwą ROM-u gry i dodatkowym ROM-em innej gry:
    przepakowanie w miejscu poprawia nazwę, a dodatkowy ROM ZOSTAJE."""
    e = _setup(tmp_path)
    t = e.target_dir
    _zip(t / "pgm.zip", {"pgm_bios.rom": BIOS})
    _zip(t / "ddp2.zip", {"ddp2_a.u8": DDP2_A, "ddp2_b.u9": DDP2_B})
    _zip(t / "mariog.zip", {"g_uniq": CLONE_UNIQ})
    _zip(t / "mario.zip", {"P_ONLY_ZLA_NAZWA": PARENT_ONLY, "p_shared": SHARED,
                           "g_uniq": CLONE_UNIQ})
    idx = FileIndex(tmp_path / "idx.sqlite3"); idx.scan(t, full=True)
    rb = Rebuilder(idx, tosort=None, dry_run=False, log=lambda m: None)
    rb.run([match_entry(e, idx)])
    assert _names(t / "mario.zip") == {"p_only", "p_shared", "g_uniq"}
