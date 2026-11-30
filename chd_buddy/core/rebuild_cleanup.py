"""Mixin metod sprzątających katalogi docelowe i pakujących nieznane pliki."""
from __future__ import annotations
from .diag import log_suppressed

import os
from pathlib import Path
from typing import Optional

from .fileindex import unlink_tracked
from .fileops import replace_rw, unlink_rw
from .frontend import is_frontend_under
from .linker import is_link, remove_link
from .rebuild_helpers import _retry_locked


class CleanupMixin:
    """Metody sprzątania nie-kanonicznych plików dla `Rebuilder`."""

    def _repack_unknown_only(self, src: Path, dst: Path, members,
                             known) -> bool:
        """Zip mieszany: TorrentZip z członkami NIEZNANYMI (spoza katalogów
        DAT-ów) pod `dst`, oryginał kasowany. Podgląd tylko loguje."""
        kn = {m["name"] for m in known}
        keep = [m for m in members if m["name"] not in kn]
        self._log(("(podgląd) " if self.dry_run else "")
                  + f"PRZEPAKUJ (tylko nieznane, {len(keep)} z {len(members)} "
                  f"plików; znane są w kolekcji): {src}  ⟶  {dst}")
        if self.dry_run:
            self._dry_gone.add(os.path.normcase(os.path.abspath(str(src))))
            return True
        import zipfile
        from .torrentzip import write_torrentzip
        self._ensure_dir(dst.parent)
        tmp = dst.with_name(dst.name + ".chdbuddy_rebuild_tmp")
        try:
            with zipfile.ZipFile(src) as zin:
                names = set(zin.namelist())
                entries = [(m["name"], (lambda n=m["name"]: zin.open(n)))
                           for m in keep if m["name"] in names]
                if len(entries) != len(keep):
                    raise ValueError("skład zipa niezgodny z indeksem")

                def _prog(d, t, lab):
                    self._detail(d, t, f"przepakowuję {lab}")
                write_torrentzip(tmp, entries, on_progress=_prog,
                                 label=dst.name)
            with zipfile.ZipFile(tmp) as zchk:
                if zchk.testzip() is not None:
                    raise ValueError("błąd CRC po przepakowaniu")
            replace_rw(tmp, dst)
            _retry_locked(lambda: unlink_rw(src))
            self.index.remove_path(src)
            try:
                self.index.reindex_archive(dst)
            except Exception as _exc:
                log_suppressed('core.rebuild_cleanup.CleanupMixin._repack_unknown_only', _exc)
            self.stats.repacked += 1
            self._moved_to_tosort.add(os.path.normcase(str(dst)))
            return True
        except Exception as e:
            self.stats.errors += 1
            self._log(f"BŁĄD przepakowania {src}: {e}")
            try:
                tmp.unlink(missing_ok=True)
            except OSError as _exc:
                log_suppressed('core.rebuild_cleanup.CleanupMixin._repack_unknown_only', _exc)
            return False
        finally:
            self._detail_clear()

    def _redundant_copy(self, row) -> Optional[str]:
        """Kanoniczna ścieżka (plik albo ARCHIWUM), w której treść wiersza
        `row` już leży w kolekcji — albo None. Liczą się tylko ścieżki
        kanoniczne tego przebiegu (nie inna sierota obok), fizyczne (nie link,
        który mógłby wskazywać właśnie na ten plik) i poza ToSort. Członkowie
        archiwów też: luźne .pcm/.sfc gry MSU-1 spakowanej w <gra>.zip."""
        size = row["size"] or 0
        if not size:
            return None
        own = os.path.normcase(row["path"])
        keeper = self._keeper_of(row["sha1"], row["crc32"], size, own)
        if keeper is not None:
            return keeper
        # ARCHIWUM: treść = pliki w środku, nie bajty zipa (inna nazwa
        # wewnętrzna / starszy zip = inne bajty, ta sama gra). Zbędne, gdy
        # KAŻDY niepusty członek leży już w kolekcji (0.6.98: 1484 duplikaty
        # pod starymi nazwami szły do ToSort i wracały do kasowania)
        try:
            mem = self.index.members_of(row["path"])
        except Exception:
            mem = []
        first = None
        for m in mem:
            if not (m["size"] or 0):
                continue
            k = self._keeper_of(m["sha1"], m["crc32"], m["size"], own)
            if k is None:
                return None
            first = first or k
        return first

    def _keeper_of(self, sha1, crc, size: int, own: str) -> Optional[str]:
        """Kanoniczna, fizyczna ścieżka tego przebiegu (poza ToSort i poza
        `own`) z treścią o tej sumie — plik luzem albo archiwum z takim
        członkiem; None, gdy nie ma."""
        if sha1:
            cands = [(r["path"], r["is_link"])
                     for r in self.index.find_sha1(sha1, include_chd_content=False)]
            cands += [(r["archive"], 0) for r in self.index.find_member_sha1(sha1)]
        elif crc:
            cands = [(r["path"], r["is_link"])
                     for r in self.index.find_crc(crc, size)]
            cands += [(r["archive"], 0)
                      for r in self.index.find_member_crc(crc, size)]
        else:
            return None
        for path, link in cands:
            np = os.path.normcase(path)
            if link or np == own or np not in self._canonical:
                continue
            if any(np.startswith(dp) for dp in self._del_prefixes):
                continue
            # realna naprawa: potwierdź FIZYCZNIE (indeks bywa nieaktualny)
            if self.dry_run or (os.path.lexists(path)
                                and not is_link(Path(path))):
                return path
        return None

    def _clean_dir(self, target_dir: Path) -> None:
        """Nie-kanoniczne pliki katalogu docelowego: zły link → usuń; treść już
        ułożona w kolekcji (przy włączonym kasowaniu z ToSort) → usuń; reszta →
        ToSort. PODGLĄD opiera się wyłącznie na indeksie (zero rund SMB na plik
        — na NAS to były minuty ciszy); realna naprawa sprawdza system plików."""
        assert self.tosort is not None
        _cancel = getattr(self, "_cancel", None)
        for row in self.index.all_under(target_dir, physical_only=False):
            if os.path.normcase(row["path"]) in self._canonical:
                continue
            if os.path.normcase(row["path"]) in self._pending_purge:
                continue            # źródło skonwertowanej gry — zostanie SKASOWANE
            if _cancel is not None and _cancel.is_set():
                self.cancelled = True
                return
            src = Path(row["path"])
            self._clean_done = getattr(self, "_clean_done", 0) + 1
            self._phase(self._clean_done, getattr(self, "_clean_total", 1),
                        f"sprzątanie: {src.name}")
            # LINK, który nie jest kanoniczną ścieżką żadnej dopasowanej gry
            # (np. błędny link 5S→1S sprzed poprawki odcisków) — USUŃ; linki
            # tworzy wyłącznie program, więc nieuzasadniony = śmieć.
            if row["is_link"] if self.dry_run else is_link(src):
                self._log(f"USUŃ zły link: {src}")
                if not self.dry_run:
                    try:
                        remove_link(src)
                        self.index.remove_path(src)
                    except OSError as e:
                        self._log(f"  nie usunięto: {e}")
                continue
            if not self.dry_run and not src.is_file():
                continue
            # PLAYLISTY .m3u (multi-disc) NIE są w DAT-cie, ale są potrzebne i
            # program sam je generuje — NIE ruszamy ich do ToSort.
            if src.suffix.lower() == ".m3u":
                continue
            # pliki FRONTENDU (images\, videos\, gamelist.xml… — RetroBat):
            # nie są grami, sprzątanie ich nie rusza (0.6.94)
            if is_frontend_under(src, target_dir):
                continue
            # treść JUŻ jest w kolekcji (np. luźne pliki MSU-1 obok <gra>.zip):
            # w ToSort byłaby tylko zbędną kopią — kasujemy, gdy włączone jest
            # kasowanie ułożonych kopii z ToSort
            if self._del_prefixes:
                keeper = self._redundant_copy(row)
                if keeper is not None:
                    if not self._plan_delete(src):
                        continue                # podgląd: już zaplanowane
                    self._log(("(podgląd) " if self.dry_run else "")
                              + f"KASUJ zbędną kopię: {src} (jest w {keeper})")
                    if self.dry_run:
                        self.stats.tosort_deleted += 1
                        continue
                    try:
                        if _retry_locked(lambda pp=src: unlink_tracked(
                                pp, self.index)):
                            self.stats.tosort_deleted += 1
                    except OSError as e:
                        self._log(f"  nie skasowano: {e}")
                    continue
            rel = src.relative_to(target_dir)
            # 0.7.02: treść nieznana żadnemu DAT-owi → ToSort\nieznane; źródło
            # dopasowane do DAT-u (np. gra niekompletna) → ToSort, jak dotąd
            if self._wholly_unknown(row):
                dst = self._unknown_dst(Path(target_dir.name) / rel)
            else:
                dst = self.tosort / target_dir.name / rel
            # nie nadpisuj niczego w ToSort — dołóż licznik (podgląd bez
            # sprawdzania NAS: nazwa celu jest tam tylko informacyjna)
            orig_stem = dst.stem
            orig_suffix = dst.suffix
            n = 1
            while not self.dry_run and os.path.lexists(dst):
                dst = dst.with_name(f"{orig_stem}_{n}{orig_suffix}")
                n += 1
            self._log(f"TOSORT {src} -> {dst}")
            if self._move(src, dst):
                self.stats.tosorted += 1
                # oznacz jako przeniesione w tym przebiegu — dedup go NIE skasuje
                self._moved_to_tosort.add(os.path.normcase(str(dst)))
