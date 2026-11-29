"""RAM dysk (ImDisk) na operacje tymczasowe: wypakowanie/przepakowanie CHD.

Wszystkie ciężkie ekstrakcje (identyfikacja CD-CHD, przepakowanie kontenera,
round-trip) lądują na ulotnym dysku w RAM zamiast na fizycznym NTFS. Dzięki
temu: nie zapychają dysku kolekcji, nic nie zostaje po przerwaniu (brak
utraconych klastrów), i jest szybciej.

Cykl życia: tworzymy przy starcie programu (inicjalizacja chwilę trwa),
usuwamy przy zamknięciu. Gdy plik nie mieści się w RAM albo ImDisk nie ma —
scratch spada na fizyczny dysk z wolnym miejscem (patrz scratch.py).
"""
from __future__ import annotations
from .diag import log_suppressed

import os
import shutil
import subprocess
import time
from pathlib import Path
from typing import Callable, Optional

LogCB = Callable[[str], None]
_FLAGS = getattr(subprocess, "CREATE_NO_WINDOW", 0)

# Aktywny RAM dysk (ścieżka korzenia) — ustawiany po utworzeniu, czyszczony
# po usunięciu. scratch.py preferuje go, gdy plik się mieści.
_ACTIVE: Optional[Path] = None
# Zapamiętane parametry ostatniego RAM dysku — do ODTWORZENIA, gdy zniknie nagle
# w trakcie (np. odmontowany przez inną instancję/AV). Patrz remount().
_SIZE_GB: int = 40
_LETTER: str = "R"


def _imdisk_exe() -> Optional[str]:
    exe = shutil.which("imdisk")
    if exe:
        return exe
    cand = Path(os.environ.get("WINDIR", r"C:\Windows")) / "System32" / "imdisk.exe"
    return str(cand) if cand.is_file() else None


_POSIX_PREFIX = "chdbuddy_ram_"


def _sanitize_letter(letter: str) -> str:
    s = "".join(ch for ch in str(letter or "R").upper() if "A" <= ch <= "Z")
    return s[0] if s else "R"


def _sanitize_label(label: str) -> str:
    s = "".join(ch for ch in str(label or "CHDBuddy") if ch.isalnum() or ch in ("_", "-"))
    return (s or "CHDBuddy")[:32]


def _posix_base_dir() -> Optional[Path]:
    if os.name == "nt":
        return None
    override = os.environ.get("ROMHELPER_RAMDISK_DIR", "").strip()
    if override:
        p = Path(override)
        return p if p.is_dir() else None
    shm = Path("/dev/shm")
    return shm if shm.is_dir() else None


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def _sweep_dead_posix_sessions(base: Path) -> None:
    try:
        for child in base.iterdir():
            if not child.is_dir() or not child.name.startswith(_POSIX_PREFIX):
                continue
            tail = child.name[len(_POSIX_PREFIX):]
            if not tail.isdigit():
                continue
            pid = int(tail)
            if pid != os.getpid() and not _pid_alive(pid):
                shutil.rmtree(child, ignore_errors=True)
    except OSError as _exc:
        log_suppressed('core.ramdisk._sweep_dead_posix_sessions', _exc)


def _posix_session_dir(base: Path) -> Path:
    return base / f"{_POSIX_PREFIX}{os.getpid()}"


def available() -> bool:
    if os.name != "nt":
        base = _posix_base_dir()
        return base is not None and _writable(base)
    return _imdisk_exe() is not None


def _is_admin() -> bool:
    try:
        from .elevate import is_admin
        return is_admin()
    except Exception:
        return False


def _run_elevated_ps(ps_command: str, timeout: float = 180.0) -> bool:
    """Uruchamia polecenie PowerShell JAKO ADMINISTRATOR (UAC), CZEKA i zwraca
    True gdy proces zakończył się kodem 0. Używane, gdy główny program NIE jest
    podniesiony — imdisk `-a`/`-D` i Format-Volume wymagają admina. Jeden prompt
    UAC na wywołanie. Poza Windows / przy błędzie ShellExecute zwraca False."""
    if os.name != "nt":
        return False
    try:
        import ctypes
        from ctypes import wintypes
    except Exception:
        return False

    class _SHELLEXECUTEINFO(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD),
                    ("fMask", ctypes.c_ulong),
                    ("hwnd", wintypes.HWND),
                    ("lpVerb", wintypes.LPCWSTR),
                    ("lpFile", wintypes.LPCWSTR),
                    ("lpParameters", wintypes.LPCWSTR),
                    ("lpDirectory", wintypes.LPCWSTR),
                    ("nShow", ctypes.c_int),
                    ("hInstApp", wintypes.HINSTANCE),
                    ("lpIDList", ctypes.c_void_p),
                    ("lpClass", wintypes.LPCWSTR),
                    ("hkeyClass", wintypes.HKEY),
                    ("dwHotKey", wintypes.DWORD),
                    ("hIconOrMonitor", wintypes.HANDLE),
                    ("hProcess", wintypes.HANDLE)]

    SEE_MASK_NOCLOSEPROCESS = 0x00000040
    SEE_MASK_NO_CONSOLE = 0x00008000
    info = _SHELLEXECUTEINFO()
    info.cbSize = ctypes.sizeof(info)
    info.fMask = SEE_MASK_NOCLOSEPROCESS | SEE_MASK_NO_CONSOLE
    info.lpVerb = "runas"
    info.lpFile = "powershell.exe"
    info.lpParameters = (f'-NoProfile -NonInteractive -WindowStyle Hidden '
                         f'-Command "{ps_command}"')
    info.nShow = 0                                # SW_HIDE
    try:
        if not ctypes.windll.shell32.ShellExecuteExW(ctypes.byref(info)):
            return False
        if not info.hProcess:
            return False
        ctypes.windll.kernel32.WaitForSingleObject(
            info.hProcess, int(max(1.0, timeout) * 1000))
        code = wintypes.DWORD()
        ctypes.windll.kernel32.GetExitCodeProcess(
            info.hProcess, ctypes.byref(code))
        ctypes.windll.kernel32.CloseHandle(info.hProcess)
        return code.value == 0
    except Exception:
        return False


def _create_elevated(size_gb: int, letter: str, label: str,
                     log: Optional[LogCB]) -> Optional[Path]:
    """Tworzy RAM dysk, gdy główny program NIE jest adminem: JEDEN elewowany
    PowerShell robi attach + format (jeden prompt UAC). Istniejący, zapisywalny
    R: przejmujemy BEZ promptu. Przy niepowodzeniu (odmowa UAC/błąd) → None,
    scratch spadnie na dysk fizyczny (jak dotąd)."""
    global _ACTIVE, _SIZE_GB, _LETTER
    _LETTER = letter
    root = Path(f"{letter}:\\")
    if _ready(root):                              # reuse z poprzedniej sesji — 0 UAC
        _ACTIVE = root
        _SIZE_GB = size_gb
        if log:
            log(f"RAM dysk: używam istniejącego {letter}: (bez UAC).")
        return root
    exe = _imdisk_exe()
    if exe is None:
        return None
    if log:
        log(f"RAM dysk: tworzę {letter}: jako administrator — pojawi się "
            f"JEDNORAZOWY prompt UAC (potem starty są bez pytania).")
    # jeden skrypt: (odłącz zalegŁe RAW) attach + format. `2>$null` — cichy
    # detach gdy nic nie ma. Kod wyjścia liczy Format-Volume.
    letter = _sanitize_letter(letter)
    label = _sanitize_label(label)
    ps = ("$ErrorActionPreference='Continue'; "
          f"& '{exe}' -D -m {letter}: 2>$null | Out-Null; Start-Sleep -Milliseconds 300; "
          f"& '{exe}' -a -s {size_gb}G -m {letter}: "
          f"-p '/fs:ntfs /q /y /v:{label}' | Out-Null; "
          "if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }; "
          "Start-Sleep -Milliseconds 600; "
          "$ErrorActionPreference='Stop'; "
          f"Format-Volume -DriveLetter {letter} -FileSystem NTFS "
          f"-NewFileSystemLabel {label} -Confirm:$false -Force | Out-Null")
    _run_elevated_ps(ps)                          # kod wyjścia bywa zwodniczy →
    for _ in range(20):                           # weryfikujemy realną gotowość
        if _ready(root):
            _ACTIVE = root
            _SIZE_GB = size_gb
            if log:
                log(f"RAM dysk: gotowy {letter}: ({size_gb} GB, sformatowany).")
            return root
        time.sleep(0.4)
    if log:
        log(f"RAM dysk: nie utworzono {letter}: (odmowa UAC lub błąd) — "
            f"operacje tymczasowe pójdą na dysk fizyczny.")
    return None


def active_root() -> Optional[Path]:
    """Korzeń aktywnego RAM dysku albo None.

    Gdy `_ACTIVE` nie jest ustawione W TYM procesie (create() szło w tle i skan
    ruszył zanim skończyło; albo relaunch elewacji zaczął od nowa) — RAM-dysk i
    tak MOŻE być już zamontowany. Bez tej detekcji `pick_scratch_root` pomijał
    ramdysk i chdman pisał temp na NVMe (user: „nic nie ląduje na R:, wielki plik
    w temp"). Więc: gdy `_ACTIVE` puste, sprawdź zapamiętaną literę — jeśli <L>:
    istnieje i jest ZAPISYWALNY, uznaj za aktywny i zapamiętaj (dalsze wywołania
    idą już szybką ścieżką)."""
    global _ACTIVE
    if _ACTIVE is not None and _ACTIVE.is_dir():
        return _ACTIVE
    if os.name != "nt":
        base = _posix_base_dir()
        if base is not None:
            sess = _posix_session_dir(base)
            if _ready(sess):
                _ACTIVE = sess
                return sess
        return None
    root = Path(f"{_sanitize_letter(_LETTER)}:\\")
    if _ready(root):
        _ACTIVE = root
        return root
    return None


def reuse_if_exists(letter: str = "R") -> Optional[Path]:
    """Szybko (bez subprocess) rejestruje ISTNIEJĄCY, zapisywalny wolumin
    <letter>: jako aktywny RAM dysk. Do wywołania SYNCHRONICZNIE na starcie —
    dzięki temu scratch widzi RAM dysk z poprzedniej sesji od razu, nawet zanim
    dokończy się pełne create() w tle."""
    global _ACTIVE, _LETTER
    _LETTER = _sanitize_letter(letter)
    if os.name != "nt":
        base = _posix_base_dir()
        if base is None:
            return None
        sess = _posix_session_dir(base)
        if _ready(sess):
            _ACTIVE = sess
            return sess
        return None
    root = Path(f"{_LETTER}:\\")
    if _ready(root):
        _ACTIVE = root
        return root
    return None


def _writable(root: Path) -> bool:
    try:
        probe = root / ".chdbuddy_probe"
        probe.write_bytes(b"x")
        probe.unlink()
        return True
    except OSError:
        return False


def _fs_name(root: Path) -> str:
    """Nazwa systemu plików woluminu (np. 'NTFS') przez WinAPI, albo '' gdy
    wolumin jest RAW/niesformatowany lub niedostępny.

    KLUCZOWE: sam write-probe potrafi mylnie „przejść" na świeżym woluminie RAW
    (goły imdisk.exe ignoruje `-p /fs`), który Explorer i tak pokazuje jako
    RAW/bez pojemności (patrz komentarz w create()). Dlatego GOTOWOŚĆ dysku
    weryfikujemy też realną nazwą FS — inaczej active_root()/reuse_if_exists()
    mogłyby oddać RAW-dysk jako scratch. Poza Windows zwraca '' (nie używane)."""
    if os.name != "nt":
        return ""
    try:
        import ctypes
        fsbuf = ctypes.create_unicode_buffer(261)
        ok = ctypes.windll.kernel32.GetVolumeInformationW(
            ctypes.c_wchar_p(str(root)), None, 0, None, None, None,
            fsbuf, len(fsbuf))
        return fsbuf.value if ok else ""
    except Exception:
        return ""


def _ready(root: Path) -> bool:
    """Wolumin zamontowany, ZE ZNANYM systemem plików i zapisywalny.

    Na Windows wymagamy realnej nazwy FS (nie RAW) — write-probe sam w sobie
    bywa zwodniczy na świeżym RAW. Poza Windows: is_dir + zapis (jak dotąd)."""
    if not root.is_dir():
        return False
    if os.name == "nt" and not _fs_name(root):
        return False
    return _writable(root)


def _detach(exe: str, drive: str) -> None:
    """Zdejmuje urządzenie ImDisk z litery `drive` (np. gdy RAW nie da się
    sformatować) — żeby móc utworzyć od nowa."""
    try:
        subprocess.run([exe, "-D", "-m", drive], capture_output=True, text=True,
                       encoding="oem", errors="replace", creationflags=_FLAGS)
        time.sleep(1.0)
    except OSError as _exc:
        log_suppressed('core.ramdisk._detach', _exc)


def _imdisk_has_device(exe: str, drive: str) -> bool:
    """Czy ImDisk MA urządzenie zamontowane na literze `drive` (nawet RAW)."""
    try:
        r = subprocess.run([exe, "-l", "-m", drive], capture_output=True,
                           text=True, encoding="oem", errors="replace",
                           creationflags=_FLAGS)
        return r.returncode == 0
    except OSError:
        return False


def _format_volume(letter: str, label: str, log: Optional[LogCB] = None) -> bool:
    """Formatuje wolumin `letter:` na NTFS BEZ promptów (Format-Volume). ImDisk
    bez Toolkitu tworzy dysk RAW — musimy sformatować sami. Zwraca True gdy
    wolumin jest po tym zapisywalny."""
    root = Path(f"{letter}:\\")
    ps = ("powershell", "-NoProfile", "-NonInteractive", "-Command",
          f"Format-Volume -DriveLetter {letter} -FileSystem NTFS "
          f"-NewFileSystemLabel {label} -Confirm:$false -Force")
    try:
        subprocess.run(ps, capture_output=True, text=True, encoding="oem",
                       errors="replace", creationflags=_FLAGS, timeout=90)
    except (OSError, subprocess.TimeoutExpired) as e:
        if log:
            log(f"RAM dysk: formatowanie {letter}: nieudane ({e}).")
        return False
    for _ in range(15):                           # daj chwilę na „przyswojenie" FS
        if _ready(root):
            return True
        time.sleep(0.4)
    return _ready(root)


def create(size_gb: int = 40, letter: str = "R", label: str = "RAMTEMP",
           timeout: float = 20.0, log: Optional[LogCB] = None,
           attempts: int = 4, retry_wait: float = 3.0) -> Optional[Path]:
    """Tworzy RAM dysk ImDisk i zwraca jego korzeń (albo None).

    imdisk -a -s <N>G -m <L>: -p "/fs:ntfs /q /y /v:<label>"
    Czeka aż wolumin będzie zamontowany i ZAPISYWALNY.

    Odporne na dwa realne stany:
    - litera zajęta przez ZALEGŁY wolumin RAW (po crashu/nieudanym formacie) —
      ImDisk zwraca wtedy mylący błąd 3 „Za mało zasobów pamięci". Zamiast
      tworzyć na zajętej literze — FORMATUJEMY istniejące urządzenie.
    - goły `imdisk.exe` (bez ImDisk Toolkit) IGNORUJE `-p /fs` i zostawia dysk
      RAW — po `imdisk -a` formatujemy sami (`Format-Volume`, bez promptów).
    """
    global _ACTIVE, _SIZE_GB, _LETTER
    letter = _sanitize_letter(letter)
    label = _sanitize_label(label)
    _LETTER = letter
    _SIZE_GB = size_gb
    if os.name != "nt":
        base = _posix_base_dir()
        if base is None or not _writable(base):
            return None
        _sweep_dead_posix_sessions(base)
        sess = _posix_session_dir(base)
        try:
            sess.mkdir(parents=True, exist_ok=True)
        except OSError:
            return None
        if _ready(sess):
            _ACTIVE = sess
            if log:
                log(f"RAM dysk (tmpfs): gotowy {sess}.")
            return sess
        return None
    _LETTER = letter                              # zapamiętaj do remount()
    exe = _imdisk_exe()
    if exe is None:
        if log:
            log("RAM dysk: brak ImDisk — operacje tymczasowe na dysku "
                "fizycznym z wolnym miejscem.")
        return None
    # Główny program działa BEZ admina (0.6.59): imdisk `-a`/format wymagają
    # admina → podnosimy TYLKO tę operację (jeden prompt UAC). Gdy już admin —
    # lecimy dawną, bezpośrednią ścieżką (bez promptu).
    if os.name == "nt" and not _is_admin():
        return _create_elevated(size_gb, letter, label, log)
    drive = f"{letter}:"
    root = Path(drive + "\\")
    last_err = ""
    for attempt in range(1, attempts + 1):
        # 1) już zamontowany i ZAPISYWALNY (poprzednia sesja/próba) → używamy
        if _ready(root):
            _ACTIVE = root
            _SIZE_GB = size_gb
            if log:
                log(f"RAM dysk: używam istniejącego {drive}")
            return root
        # 2) urządzenie ImDisk JEST, ale wolumin RAW (niesformatowany — częste,
        #    gdy poprzednie tworzenie/format nie dokończyło albo zostało po
        #    crashu). Formatujemy — NIE próbujemy tworzyć na ZAJĘTEJ literze
        #    (to daje mylący błąd 3 „Za mało zasobów pamięci").
        if _imdisk_has_device(exe, drive):
            # BEZPIECZEŃSTWO: formatuj TYLKO gdy wolumin naprawdę RAW (brak FS).
            # Gdy `_ready` padło, ale FS ISTNIEJE, to write-probe zawiódł tylko
            # PRZEJŚCIOWO — wolumin chwilowo zajęty (np. równoległe ekstrakcje
            # chdman piszą na R:). Reformatowanie zniszczyłoby te trwające
            # operacje innych wątków (remount po nieudanym mkdir mógł tu trafić).
            # Więc: sformatowany-ale-zajęty → uznaj za gotowy, NIE formatuj.
            if _fs_name(root):
                _ACTIVE = root
                _SIZE_GB = size_gb
                if log:
                    log(f"RAM dysk: {drive} zajęty, ale sformatowany "
                        f"({_fs_name(root)}) — używam bez formatowania.")
                return root
            if log:
                log(f"RAM dysk: {drive} istnieje, ale niesformatowany (RAW) — "
                    f"formatuję.")
            if _format_volume(letter, label, log=log):
                _ACTIVE = root
                _SIZE_GB = size_gb
                if log:
                    log(f"RAM dysk: gotowy {drive} (sformatowany).")
                return root
            _detach(exe, drive)                   # nie da się → zdejmij, od nowa
        # 3) utwórz ŚWIEŻY (z formatem przez -p, gdy ImDisk Toolkit to obsługuje)
        try:
            r = subprocess.run(
                [exe, "-a", "-s", f"{size_gb}G", "-m", drive,
                 "-p", f"/fs:ntfs /q /y /v:{label}"],
                capture_output=True, text=True, encoding="oem",
                errors="replace", creationflags=_FLAGS)
        except OSError as e:
            last_err = str(e)
            r = None
        if r is not None and r.returncode == 0:
            # `-a` zamontował URZĄDZENIE, ale NIE ufamy, że jest sformatowane:
            # goły imdisk.exe (bez ImDisk Toolkit) IGNORUJE `-p /fs` i zostawia
            # dysk RAW, a write-probe potrafi „przejść" na świeżym woluminie,
            # który Explorer i tak pokazuje jako RAW/bez pojemności (user MUSIAŁ
            # formatować RĘCZNIE). Dlatego czekamy tylko aż urządzenie SIĘ
            # POJAWI, po czym ZAWSZE formatujemy jawnie (Format-Volume; na pustym
            # ulotnym dysku szybki i nieszkodliwy) i dopiero wtedy uznajemy R:
            # za gotowy — „twórz od razu z formatowaniem", jak wymagał user.
            deadline = time.time() + timeout
            while time.time() < deadline:
                if _ready(root) or _imdisk_has_device(exe, drive):
                    break
                time.sleep(0.4)
            if _ready(root) or _imdisk_has_device(exe, drive):
                if _format_volume(letter, label, log=log):
                    _ACTIVE = root
                    _SIZE_GB = size_gb
                    if log:
                        log(f"RAM dysk: gotowy {drive} "
                            f"({size_gb} GB, sformatowany).")
                    return root
                last_err = "utworzony, ale formatowanie nie powiodło się"
            else:
                last_err = f"urządzenie nie pojawiło się w {timeout:.0f}s"
        elif r is not None:
            last_err = (f"ImDisk zwrócił {r.returncode}: "
                        f"{(r.stderr or r.stdout).strip()[:200]}")
        if attempt < attempts:
            if log:
                log(f"RAM dysk: próba {attempt}/{attempts} nieudana "
                    f"({last_err}) — czekam {retry_wait:.0f}s i ponawiam.")
            time.sleep(retry_wait)
    if log:
        log(f"RAM dysk: nie utworzono {drive} po {attempts} próbach "
            f"({last_err}). Operacje tymczasowe pójdą na dysk fizyczny.")
    return None


def remount(log: Optional[LogCB] = None) -> Optional[Path]:
    """Odtwarza RAM dysk z ZAPAMIĘTANYCH parametrów (rozmiar+litera) po jego
    nagłym zniknięciu w trakcie pracy. Jedna szybka próba (bez długich retry),
    żeby nie blokować operacji. Zwraca korzeń albo None."""
    if active_root() is not None:                # już jest — nic nie rób
        return _ACTIVE
    if not available():
        return None
    if log:
        log(f"RAM dysk: {_LETTER}: zniknął w trakcie — próbuję odtworzyć.")
    return create(size_gb=_SIZE_GB, letter=_LETTER, log=log,
                  attempts=1, retry_wait=0.0)


def remove(letter: str = "R", log: Optional[LogCB] = None,
           attempts: int = 3) -> None:
    """Usuwa RAM dysk (imdisk -D -m <L>:) — wywołać przy zamknięciu programu.

    ODPORNIE: `-D` (wymuszony detach) potrafi „odbić się", gdy wolumin jest
    jeszcze ZAJĘTY (uchwyty po świeżo zakończonych ekstrakcjach chdman na R:,
    procesy potomne nie do końca zwolnione). Dawniej błąd był POŁYKANY i R:
    zostawał. Teraz sprawdzamy kod wyniku i istnienie woluminu, ponawiamy z
    krótką przerwą i logujemy wynik (widać, jeśli naprawdę się nie da)."""
    global _ACTIVE
    prev = _ACTIVE
    _ACTIVE = None
    if os.name != "nt":
        target = prev
        if target is None:
            base = _posix_base_dir()
            if base is not None:
                target = _posix_session_dir(base)
        if target is not None and target.is_dir() and target.name.startswith(_POSIX_PREFIX):
            shutil.rmtree(target, ignore_errors=True)
            if log:
                log(f"RAM dysk (tmpfs): usunięty {target}.")
        return
    letter = _sanitize_letter(letter)
    exe = _imdisk_exe()
    if exe is None:
        return
    drive = f"{letter}:"
    root = Path(drive + "\\")
    if not root.exists():
        return
    # BEZ admina (0.6.59): `-D` też wymaga admina. NIE prosimy o UAC przy KAŻDYM
    # zamknięciu — zostawiamy R: zamontowany; następny start przejmie go bez
    # promptu (reuse_if_exists/_ready). RAM zwolni reboot albo ręczny detach.
    if os.name == "nt" and not _is_admin():
        if log:
            log(f"RAM dysk: {drive} zostaje zamontowany (program bez admina — "
                f"nie proszę o UAC przy zamknięciu; następny start go przejmie).")
        return
    last = ""
    for i in range(1, max(1, attempts) + 1):
        try:
            # timeout: wołane z closeEvent na WĄTKU GUI — zawieszony detach
            # (zajęty wolumin) nie może zamrozić zamykania programu
            r = subprocess.run([exe, "-D", "-m", drive],
                               capture_output=True, text=True, encoding="oem",
                               errors="replace", creationflags=_FLAGS,
                               timeout=6)
            last = (r.stderr or r.stdout or "").strip()
        except subprocess.TimeoutExpired:
            last = "timeout detach"
        except OSError as e:
            last = str(e)
        time.sleep(0.6)
        if not root.exists():
            if log:
                log(f"RAM dysk: usunięty {drive}"
                    + (f" (próba {i})" if i > 1 else "") + ".")
            return
    # wciąż jest — zwykle uchwyty trzymane przez WŁASNY, jeszcze niezakończony
    # proces; zwolnią się przy wyjściu, a następny start i tak go przejmie/
    # sformatuje (create() obsługuje reuse/RAW). Logujemy, nie wisimy.
    if log:
        log(f"RAM dysk: {drive} nadal zajęty, nie odmontowano teraz"
            + (f" ({last})" if last else "")
            + " — zwolni się przy wyjściu / następny start go przejmie.")
