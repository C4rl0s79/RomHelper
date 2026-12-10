"""RAM dysk: retry z odczekaniem; trwałość opcji naprawy w ustawieniach."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

import chd_buddy.core.ramdisk as rd
from chd_buddy.core.settings import Settings


@pytest.fixture(autouse=True)
def _force_admin(monkeypatch):
    """Testy create() sprawdzają BEZPOŚREDNIĄ ścieżkę (imdisk -a/format). Od 0.6.59
    create() przy braku admina idzie przez elewowany PowerShell (UAC) — bez tego
    fixture'a testy na nie-admin maszynie popsułyby się i pokazywały realny UAC.
    Ścieżkę elewowaną testujemy osobno (test_create_elevated_*)."""
    monkeypatch.setattr(rd, "_is_admin", lambda: True)


def _fake_run(returncodes):
    """Kolejne wywołania subprocess.run zwracają kolejne returncode z listy."""
    seq = iter(returncodes)

    def run(*a, **k):
        rc = next(seq)
        return SimpleNamespace(returncode=rc, stdout="", stderr="err")
    return run


def test_ramdisk_create_retries_then_succeeds(monkeypatch):
    """Pierwsze próby padają (za mało pamięci), po odczekaniu udaje się —
    dysk jest utworzony, a nie porzucony po pierwszym błędzie."""
    monkeypatch.setattr(rd, "_imdisk_exe", lambda: "imdisk.exe")
    # brak zaległego RAW-urządzenia → od razu tworzymy (imdisk -a); dzięki temu
    # _fake_run mapuje wyłącznie na próby -a
    monkeypatch.setattr(rd, "_imdisk_has_device", lambda *a: False)
    monkeypatch.setattr(rd.subprocess, "run", _fake_run([3, 3, 0]))
    monkeypatch.setattr(rd.time, "sleep", lambda *_: None)   # bez realnych czekań
    # po udanym `-a` ZAWSZE formatujemy (goły imdisk zostawia RAW) — mock: OK
    monkeypatch.setattr(rd, "_format_volume", lambda *a, **k: True)
    # wolumin „gotowy" dopiero po udanym poleceniu (returncode 0)
    calls = {"n": 0}

    def ready(root):
        calls["n"] += 1
        # pierwsze 3 sprawdzenia (start pętli, próby -a==3) = False;
        # po sukcesie (-a==0) deadline-loop widzi urządzenie = True
        return calls["n"] > 3
    monkeypatch.setattr(rd, "_ready", ready)
    rd._ACTIVE = None

    root = rd.create(size_gb=1, letter="R", log=None, retry_wait=0)
    assert root == Path("R:\\")
    assert rd._ACTIVE == Path("R:\\")     # zarejestrowany jako aktywny
    rd._ACTIVE = None


def test_ramdisk_create_gives_up_after_attempts(monkeypatch):
    """Gdy wszystkie próby padają — None (fallback na dysk fizyczny), nie wyjątek."""
    monkeypatch.setattr(rd, "_imdisk_exe", lambda: "imdisk.exe")
    monkeypatch.setattr(rd, "_imdisk_has_device", lambda *a: False)
    monkeypatch.setattr(rd.subprocess, "run", _fake_run([3, 3, 3, 3]))
    monkeypatch.setattr(rd.time, "sleep", lambda *_: None)
    monkeypatch.setattr(rd, "_ready", lambda root: False)
    rd._ACTIVE = None
    logs: list[str] = []

    root = rd.create(size_gb=1, attempts=4, retry_wait=0, log=logs.append)
    assert root is None
    assert any("po 4 próbach" in m for m in logs)


def test_ramdisk_formats_existing_raw(monkeypatch):
    """Gdy R: ISTNIEJE jako ImDisk, ale RAW (niesformatowany) — formatujemy go,
    a NIE próbujemy tworzyć na zajętej literze (to dawało mylący błąd 3)."""
    monkeypatch.setattr(rd, "_imdisk_exe", lambda: "imdisk.exe")
    monkeypatch.setattr(rd, "_ready", lambda root: False)      # RAW: nie pisze
    monkeypatch.setattr(rd, "_fs_name", lambda root: "")       # RAW: brak FS
    monkeypatch.setattr(rd, "_imdisk_has_device", lambda *a: True)  # ale JEST
    fmt = {"n": 0}

    def _fmt(letter, label, log=None):
        fmt["n"] += 1
        return True                                           # udane formatowanie
    monkeypatch.setattr(rd, "_format_volume", _fmt)

    def _boom(*a, **k):
        raise AssertionError("nie wolno wołać imdisk -a na zajętej literze RAW")
    monkeypatch.setattr(rd.subprocess, "run", _boom)
    monkeypatch.setattr(rd.time, "sleep", lambda *_: None)
    rd._ACTIVE = None
    root = rd.create(size_gb=1, letter="R", log=None)
    assert root == Path("R:\\") and rd._ACTIVE == Path("R:\\")
    assert fmt["n"] == 1                                       # sformatowano raz
    rd._ACTIVE = None


def test_ramdisk_create_always_formats_after_a(monkeypatch):
    """Po UDANYM `imdisk -a` (rc=0) create() ZAWSZE formatuje jawnie i nie uznaje
    R: za gotowy, dopóki Format-Volume nie przejdzie. Goły imdisk.exe IGNORUJE
    `-p /fs` (zostawia RAW), a write-probe bywa mylący — user musiał formatować
    RĘCZNIE. Regresja: „twórz od razu z formatowaniem"."""
    monkeypatch.setattr(rd, "_imdisk_exe", lambda: "imdisk.exe")
    state = {"has": False}
    monkeypatch.setattr(rd, "_imdisk_has_device", lambda *a: state["has"])
    monkeypatch.setattr(rd, "_ready", lambda root: False)     # RAW: write-probe False
    def run(*a, **k):
        state["has"] = True                                   # `-a` utworzyło (RAW)
        return SimpleNamespace(returncode=0, stdout="", stderr="")
    monkeypatch.setattr(rd.subprocess, "run", run)
    monkeypatch.setattr(rd.time, "sleep", lambda *_: None)
    fmt = {"n": 0}
    def _fmt(letter, label, log=None):
        fmt["n"] += 1
        return True
    monkeypatch.setattr(rd, "_format_volume", _fmt)
    rd._ACTIVE = None
    root = rd.create(size_gb=1, letter="R", log=None)
    assert root == Path("R:\\") and fmt["n"] == 1             # sformatowany po -a
    rd._ACTIVE = None


def test_ramdisk_existing_formatted_busy_not_reformatted(monkeypatch):
    """Gdy urządzenie ImDisk JEST, write-probe padł PRZEJŚCIOWO (zajęty przez
    równoległe ekstrakcje), ale wolumin MA system plików — NIE formatujemy
    (to zniszczyłoby trwające operacje innych wątków); uznajemy za gotowy."""
    monkeypatch.setattr(rd, "_imdisk_exe", lambda: "imdisk.exe")
    monkeypatch.setattr(rd, "_ready", lambda root: False)          # chwilowo nie pisze
    monkeypatch.setattr(rd, "_fs_name", lambda root: "NTFS")       # ale sformatowany
    monkeypatch.setattr(rd, "_imdisk_has_device", lambda *a: True)

    def _boom_fmt(*a, **k):
        raise AssertionError("nie wolno formatować zajętego, sformatowanego R:")
    monkeypatch.setattr(rd, "_format_volume", _boom_fmt)

    def _boom_run(*a, **k):
        raise AssertionError("nie wolno wołać imdisk -a na sformatowanym R:")
    monkeypatch.setattr(rd.subprocess, "run", _boom_run)
    monkeypatch.setattr(rd.time, "sleep", lambda *_: None)
    rd._ACTIVE = None
    root = rd.create(size_gb=1, letter="R", log=None)
    assert root == Path("R:\\") and rd._ACTIVE == Path("R:\\")
    rd._ACTIVE = None


def test_ramdisk_create_retries_when_format_fails(monkeypatch):
    """Gdy Format-Volume po `-a` PADA — nie uznajemy R: za gotowy; przy ostatniej
    próbie zwracamy None (fallback na dysk fizyczny), nie fałszywy sukces."""
    monkeypatch.setattr(rd, "_imdisk_exe", lambda: "imdisk.exe")
    monkeypatch.setattr(rd, "_imdisk_has_device", lambda *a: True)
    monkeypatch.setattr(rd, "_ready", lambda root: False)
    monkeypatch.setattr(rd, "_fs_name", lambda root: "")              # RAW: brak FS
    monkeypatch.setattr(rd.subprocess, "run",
                        lambda *a, **k: SimpleNamespace(returncode=0, stdout="", stderr=""))
    monkeypatch.setattr(rd.time, "sleep", lambda *_: None)
    monkeypatch.setattr(rd, "_format_volume", lambda *a, **k: False)   # format pada
    rd._ACTIVE = None
    logs: list[str] = []
    root = rd.create(size_gb=1, attempts=2, retry_wait=0, log=logs.append)
    assert root is None
    assert any("formatowanie nie powiodło" in m for m in logs)
    rd._ACTIVE = None


def test_ramdisk_reuses_existing(monkeypatch):
    """Gdy R: już istnieje i pisze — użyj ponownie, bez odpalania imdisk."""
    monkeypatch.setattr(rd, "_imdisk_exe", lambda: "imdisk.exe")
    def _boom(*a, **k):
        raise AssertionError("nie powinno wołać imdisk gdy dysk już jest")
    monkeypatch.setattr(rd.subprocess, "run", _boom)
    monkeypatch.setattr(rd, "_ready", lambda root: True)
    rd._ACTIVE = None
    assert rd.create(size_gb=1) == Path("R:\\")
    rd._ACTIVE = None


def test_create_elevated_reuses_without_uac(monkeypatch):
    """Bez admina: gdy R: JUŻ istnieje i pisze — przejmujemy BEZ promptu UAC
    (nie wołamy _run_elevated_ps)."""
    monkeypatch.setattr(rd, "_is_admin", lambda: False)
    monkeypatch.setattr(rd, "_imdisk_exe", lambda: "imdisk.exe")
    monkeypatch.setattr(rd, "_ready", lambda root: True)      # istnieje, zapisywalny

    def _boom(*a, **k):
        raise AssertionError("nie wolno prosić o UAC gdy R: już gotowy")
    monkeypatch.setattr(rd, "_run_elevated_ps", _boom)
    monkeypatch.setattr(rd.time, "sleep", lambda *_: None)
    rd._ACTIVE = None
    assert rd.create(size_gb=1, letter="R", log=None) == Path("R:\\")
    rd._ACTIVE = None


def test_create_elevated_runs_one_uac(monkeypatch):
    """Bez admina i bez istniejącego R:: tworzymy przez JEDEN elewowany
    PowerShell; po nim weryfikujemy realną gotowość (_ready)."""
    monkeypatch.setattr(rd, "_is_admin", lambda: False)
    monkeypatch.setattr(rd, "_imdisk_exe", lambda: "imdisk.exe")
    state = {"ready": False, "uac": 0}
    monkeypatch.setattr(rd, "_ready", lambda root: state["ready"])

    def _elev(ps, timeout=180.0):
        state["uac"] += 1
        state["ready"] = True                    # udany attach+format
        return True
    monkeypatch.setattr(rd, "_run_elevated_ps", _elev)
    monkeypatch.setattr(rd.time, "sleep", lambda *_: None)
    rd._ACTIVE = None
    root = rd.create(size_gb=1, letter="R", log=None)
    assert root == Path("R:\\") and state["uac"] == 1
    rd._ACTIVE = None


def test_create_elevated_uac_denied_falls_back(monkeypatch):
    """Bez admina: odmowa UAC/błąd → None (scratch na dysku fizycznym)."""
    monkeypatch.setattr(rd, "_is_admin", lambda: False)
    monkeypatch.setattr(rd, "_imdisk_exe", lambda: "imdisk.exe")
    monkeypatch.setattr(rd, "_ready", lambda root: False)     # nigdy nie gotowy
    monkeypatch.setattr(rd, "_run_elevated_ps", lambda *a, **k: False)
    monkeypatch.setattr(rd.time, "sleep", lambda *_: None)
    rd._ACTIVE = None
    assert rd.create(size_gb=1, letter="R", log=None) is None
    rd._ACTIVE = None


def test_remove_without_admin_keeps_mounted(monkeypatch):
    """Bez admina remove() NIE odmontowuje (zero promptu przy zamknięciu) —
    zostawia R:; następny start go przejmie."""
    monkeypatch.setattr(rd, "_is_admin", lambda: False)
    monkeypatch.setattr(rd, "_imdisk_exe", lambda: "imdisk.exe")
    monkeypatch.setattr(rd.Path, "exists", lambda self: True)

    def _boom(*a, **k):
        raise AssertionError("bez admina nie wolno wołać imdisk -D przy zamknięciu")
    monkeypatch.setattr(rd.subprocess, "run", _boom)
    logs: list[str] = []
    rd.remove(letter="R", log=logs.append)
    assert any("zostaje zamontowany" in m for m in logs)


def test_active_root_detects_mounted_when_active_unset(monkeypatch):
    """active_root() gdy _ACTIVE puste WYKRYWA zamontowany RAM-dysk po literze
    (create() szło w tle / relaunch elewacji) — inaczej pick_scratch_root omijał
    ramdysk i chdman pisał temp na NVMe."""
    rd._ACTIVE = None
    rd._LETTER = "R"
    monkeypatch.setattr(rd, "_ready", lambda root: str(root).upper().startswith("R:"))
    got = rd.active_root()
    assert got == Path("R:\\")
    assert rd._ACTIVE == Path("R:\\")            # zapamiętane → dalej szybka ścieżka
    # gdy niezamontowany → None
    rd._ACTIVE = None
    monkeypatch.setattr(rd, "_ready", lambda root: False)
    assert rd.active_root() is None
    rd._ACTIVE = None


def test_maybe_elevate_guards(monkeypatch):
    """Auto-admin: NIE podnosi gdy wyłączone / już admin / --no-elevate;
    podnosi (woła relaunch) gdy włączone i nie-admin. Bez realnego UAC."""
    import os
    import sys
    from chd_buddy.main import _maybe_elevate
    import chd_buddy.core.elevate as el
    from chd_buddy.core.settings import Settings

    monkeypatch.setattr(os, "name", "nt")           # udawaj Windows
    called = {"n": 0}
    monkeypatch.setattr(el, "is_admin", lambda: False)
    monkeypatch.setattr(el, "relaunch_as_admin",
                        lambda: (called.__setitem__("n", called["n"] + 1), True)[1])
    s = Settings()

    # wyłączone ustawieniem
    s.auto_elevate = False
    monkeypatch.setattr(sys, "argv", ["prog"])
    assert _maybe_elevate(s) is False and called["n"] == 0

    # --no-elevate w argv
    s.auto_elevate = True
    monkeypatch.setattr(sys, "argv", ["prog", "--no-elevate"])
    assert _maybe_elevate(s) is False and called["n"] == 0

    # już administrator
    monkeypatch.setattr(sys, "argv", ["prog"])
    monkeypatch.setattr(el, "is_admin", lambda: True)
    assert _maybe_elevate(s) is False and called["n"] == 0

    # włączone + nie-admin + brak flagi => podnosi (woła relaunch)
    monkeypatch.setattr(el, "is_admin", lambda: False)
    assert _maybe_elevate(s) is True and called["n"] == 1


def test_scratch_fallback_used_before_prefer(tmp_path, monkeypatch):
    """Kolejność scratcha: RAM (nieaktywny) → fallback (z ustawień) → prefer.
    Gdy fallback ma miejsce, jest wybrany PRZED katalogiem obok pliku."""
    import chd_buddy.core.scratch as sc
    import chd_buddy.core.ramdisk as rd
    monkeypatch.setattr(rd, "active_root", lambda: None)   # brak RAM
    fallback = tmp_path / "fallback"; fallback.mkdir()
    prefer = tmp_path / "obok"; prefer.mkdir()
    got = sc.pick_scratch_root(1024, prefer=str(prefer), fallback=str(fallback))
    assert got is not None
    assert str(fallback) in str(got)          # wybrano fallback, nie prefer
    assert got.name == "chdbuddy_scratch"


def test_scratch_dir_persists(tmp_path, monkeypatch):
    monkeypatch.setattr(Settings, "path", classmethod(
        lambda cls: tmp_path / "settings.json"))
    s = Settings()
    assert s.scratch_dir == ""
    s.scratch_dir = str(tmp_path / "temp")
    s.save()
    assert Settings.load().scratch_dir == str(tmp_path / "temp")


def test_fix_options_persist(tmp_path, monkeypatch):
    """Opcje naprawy (nieznane→ToSort, konwertuj, ...) przetrwają zapis/odczyt."""
    monkeypatch.setattr(Settings, "path", classmethod(
        lambda cls: tmp_path / "settings.json"))
    s = Settings()
    # domyślne
    assert s.fix_clean is False and s.fix_convert is False
    assert s.fix_del_tosort is True and s.fix_dedup is True
    # zmień i zapisz
    s.fix_clean = True
    s.fix_convert = True
    s.fix_del_tosort = False
    s.save()
    # wczytaj na nowo
    s2 = Settings.load()
    assert s2.fix_clean is True
    assert s2.fix_convert is True
    assert s2.fix_del_tosort is False
    assert s2.fix_dedup is True


def test_auto_elevate_default_true():
    """Domyślnie jeden UAC przy starcie daje jednocześnie symlinki i RAM-dysk."""
    assert Settings().auto_elevate is True


def test_relaunch_as_admin_frozen(tmp_path, monkeypatch):
    """Build PyInstaller (frozen=True): bez `-m chd_buddy.main`, workdir obok .exe."""
    import ctypes
    import sys
    from types import SimpleNamespace
    import chd_buddy.core.elevate as el

    exe = tmp_path / "ROM Helper.exe"
    calls: list = []
    fake_wd = SimpleNamespace(
        shell32=SimpleNamespace(ShellExecuteW=lambda *a: (calls.append(a), 42)[1]))
    monkeypatch.setattr(el, "os", SimpleNamespace(name="nt"))
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(exe))
    monkeypatch.setattr(ctypes, "windll", fake_wd, raising=False)

    assert el.relaunch_as_admin() is True
    assert len(calls) == 1
    _hwnd, verb, target, args, workdir, show = calls[0]
    assert verb == "runas"
    assert target == str(exe)
    assert args == "--no-elevate"
    assert Path(workdir) == tmp_path.resolve()
    assert show == 1


def test_relaunch_as_admin_source(monkeypatch):
    """Start ze źródeł (frozen=False): `-m chd_buddy.main --no-elevate`, workdir = repo."""
    import ctypes
    import sys
    from types import SimpleNamespace
    import chd_buddy.core.elevate as el

    calls: list = []
    fake_wd = SimpleNamespace(
        shell32=SimpleNamespace(ShellExecuteW=lambda *a: (calls.append(a), 42)[1]))
    monkeypatch.setattr(el, "os", SimpleNamespace(name="nt"))
    monkeypatch.delattr(sys, "frozen", raising=False)
    monkeypatch.setattr(sys, "executable", r"C:\Python\pythonw.exe")
    monkeypatch.setattr(ctypes, "windll", fake_wd, raising=False)

    assert el.relaunch_as_admin() is True
    assert len(calls) == 1
    _hwnd, verb, target, args, workdir, _show = calls[0]
    assert verb == "runas"
    assert target == r"C:\Python\pythonw.exe"
    assert args == "-m chd_buddy.main --no-elevate"
    assert Path(workdir) == Path(el.__file__).resolve().parents[2]


def test_relaunch_as_admin_failures(monkeypatch):
    """Odmowa UAC (<=32), wyjątek, pusty executable i non-Windows zwracają False."""
    import ctypes
    import sys
    from types import SimpleNamespace
    import chd_buddy.core.elevate as el

    # non-Windows
    monkeypatch.setattr(el, "os", SimpleNamespace(name="posix"))
    assert el.relaunch_as_admin() is False

    # pusty sys.executable
    monkeypatch.setattr(el, "os", SimpleNamespace(name="nt"))
    monkeypatch.setattr(sys, "executable", "")
    assert el.relaunch_as_admin() is False

    # odmowa UAC (rc <= 32)
    monkeypatch.setattr(sys, "executable", r"C:\Apps\ROM Helper.exe")
    monkeypatch.setattr(
        ctypes, "windll",
        SimpleNamespace(shell32=SimpleNamespace(ShellExecuteW=lambda *a: 5)),
        raising=False)
    assert el.relaunch_as_admin() is False

    # wyjątek w ShellExecuteW
    def _boom(*_a):
        raise OSError("boom")

    monkeypatch.setattr(
        ctypes, "windll",
        SimpleNamespace(shell32=SimpleNamespace(ShellExecuteW=_boom)),
        raising=False)
    assert el.relaunch_as_admin() is False
