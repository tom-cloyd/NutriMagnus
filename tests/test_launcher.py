"""Tests for web/launcher.py's startup loading page."""
import importlib.util
import pathlib
import socket
import urllib.request

_spec = importlib.util.spec_from_file_location(
    "numa_launcher", pathlib.Path(__file__).parent.parent / "web" / "launcher.py")
launcher = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(launcher)


def _get(port: int) -> str:
    with urllib.request.urlopen(f"http://127.0.0.1:{port}/meals", timeout=5) as resp:
        return resp.read().decode()


def test_loading_page_served_then_socket_handed_on() -> None:
    """The loading page answers at once on the real port; after stop() the
    same listening socket still accepts connections (for uvicorn)."""
    sock = launcher._bind_socket("127.0.0.1", 0)
    port = sock.getsockname()[1]
    loading = launcher._LoadingServer(sock)
    loading.start()
    try:
        page = _get(port)
        assert "Loading NutriMagnus" in page
        assert 'http-equiv="refresh"' in page
        loading.page = launcher._FAILED_PAGE
        assert "did not start" in _get(port)
    finally:
        loading.stop()
    client = socket.create_connection(("127.0.0.1", port), timeout=2)
    conn, _ = sock.accept()
    conn.close()
    client.close()
    sock.close()


def test_running_chromium_snap_opens_chromium_not_os_default(monkeypatch) -> None:
    """A running Chrome/Chromium shows to pgrep as "chrome", a name nothing on
    $PATH answers to; it must still launch the real browser instead of
    falling back to webbrowser.open (the OS default — Firefox, 2026-11-06)."""
    on_path = {"chromium": "/snap/bin/chromium", "firefox": "/usr/bin/firefox"}
    monkeypatch.setattr(launcher, "_resolve_executable", on_path.get)
    monkeypatch.setattr(launcher, "_preferred_browser_pref", lambda: "")
    monkeypatch.setattr(launcher, "_app_window_pref", lambda: False)
    monkeypatch.setattr(launcher, "_detect_running_browsers", lambda: ["chrome"])
    launched = []
    monkeypatch.setattr(launcher.subprocess, "Popen",
                        lambda cmd, **kw: launched.append(cmd))
    monkeypatch.setattr(launcher.webbrowser, "open",
                        lambda url: launched.append(["default", url]))
    launcher._pick_and_open_browser("http://127.0.0.1:8000")
    assert launched == [["/snap/bin/chromium", "http://127.0.0.1:8000"]]


class _FakeProfile:
    """Stands in for NuMa's window profile folder without creating one."""
    def mkdir(self, **kw) -> None:
        pass

    def __str__(self) -> str:
        return "/profile"


_APP_ARGS = ["--user-data-dir=/profile", "--no-first-run", "--no-default-browser-check"]


def _capture_launch(monkeypatch, *, preferred: str, running: list[str],
                    on_path: dict[str, str]) -> list:
    monkeypatch.setattr(launcher, "_resolve_executable", on_path.get)
    monkeypatch.setattr(launcher, "_platform_browser_paths", lambda name: [])
    monkeypatch.setattr(launcher, "_preferred_browser_pref", lambda: preferred)
    monkeypatch.setattr(launcher, "_app_window_pref", lambda: True)
    monkeypatch.setattr(launcher, "_detect_running_browsers", lambda: running)
    monkeypatch.setattr(launcher, "_prompt_browser_choice", lambda r: None)
    monkeypatch.setattr(launcher, "_ensure_linux_window_entry", lambda window_id: None)
    monkeypatch.setattr(launcher, "_app_window_profile", lambda app: _FakeProfile())
    launched = []
    monkeypatch.setattr(launcher.subprocess, "Popen",
                        lambda cmd, **kw: launched.append(cmd))
    monkeypatch.setattr(launcher.webbrowser, "open",
                        lambda url: launched.append(["default", url]))
    launcher._pick_and_open_browser("http://127.0.0.1:8000")
    return launched


def test_own_window_uses_installed_chromium_even_if_only_firefox_runs(monkeypatch) -> None:
    launched = _capture_launch(
        monkeypatch, preferred="", running=["firefox"],
        on_path={"chromium": "/snap/bin/chromium", "firefox": "/usr/bin/firefox"})
    assert launched == [["/snap/bin/chromium", "--app=http://127.0.0.1:8000/nutrimagnus-source", *_APP_ARGS]]


def test_own_window_prefers_running_chromium_family_browser(monkeypatch) -> None:
    launched = _capture_launch(
        monkeypatch, preferred="", running=["firefox", "brave"],
        on_path={"chromium": "/usr/bin/chromium", "brave": "/snap/bin/brave",
                 "firefox": "/usr/bin/firefox"})
    assert launched == [["/snap/bin/brave", "--app=http://127.0.0.1:8000/nutrimagnus-source", *_APP_ARGS]]


def test_own_window_with_firefox_chosen_opens_normal_tab(monkeypatch) -> None:
    launched = _capture_launch(
        monkeypatch, preferred="firefox", running=[],
        on_path={"chromium": "/usr/bin/chromium", "firefox": "/usr/bin/firefox"})
    assert launched == [["/usr/bin/firefox", "http://127.0.0.1:8000"]]


def test_own_window_with_no_chromium_family_falls_back_to_tab(monkeypatch) -> None:
    launched = _capture_launch(
        monkeypatch, preferred="", running=["firefox"],
        on_path={"firefox": "/usr/bin/firefox"})
    assert launched == [["/usr/bin/firefox", "http://127.0.0.1:8000"]]


def test_app_window_pref_defaults_on(monkeypatch) -> None:
    monkeypatch.setattr(launcher, "_read_prefs", lambda: {})
    assert launcher._app_window_pref() is True
    monkeypatch.setattr(launcher, "_read_prefs", lambda: {"app_window": False})
    assert launcher._app_window_pref() is False


def test_window_id_follows_browser_and_path() -> None:
    url = "http://127.0.0.1:8000/nutrimagnus"
    assert launcher._app_window_id("/snap/bin/chromium", url) == "chrome-127.0.0.1__nutrimagnus-Default"
    assert launcher._app_window_id("/usr/bin/brave-browser", url) == "brave-127.0.0.1__nutrimagnus-Default"
    assert launcher._app_window_id("/usr/bin/microsoft-edge", url) == "msedge-127.0.0.1__nutrimagnus-Default"


def test_linux_window_entry_written_unless_already_claimed(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(launcher.sys, "platform", "linux")
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    wid = "brave-127.0.0.1__nutrimagnus-source-Default"
    launcher._ensure_linux_window_entry(wid)
    entry = (tmp_path / "applications" / f"{wid}.desktop").read_text()
    assert f"StartupWMClass={wid}" in entry and "NoDisplay=true" in entry
    icon = tmp_path / "icons" / "nutrimagnus-window.png"
    assert f"Icon={icon}" in entry and icon.read_bytes()[:4] == b"\x89PNG"

    # A menu entry that already claims the window's name: no hidden one.
    wid2 = "chrome-127.0.0.1__nutrimagnus-source-Default"
    (tmp_path / "applications" / "numa.desktop").write_text(
        f"[Desktop Entry]\nName=NuMa\nStartupWMClass={wid2}\n")
    launcher._ensure_linux_window_entry(wid2)
    assert not (tmp_path / "applications" / f"{wid2}.desktop").exists()


def test_app_window_profile_is_numa_own(monkeypatch, tmp_path) -> None:
    """Its own profile gives NuMa's window its own browser process, so KDE
    doesn't file it under the browser (no NuMa icon in Alt+Tab)."""
    monkeypatch.setattr(launcher.Path, "home", lambda: tmp_path)
    (tmp_path / "snap" / "chromium").mkdir(parents=True)
    assert launcher._app_window_profile("/snap/bin/chromium") == \
        tmp_path / "snap" / "chromium" / "common" / "numa-profile"
    monkeypatch.setattr(launcher.sys, "platform", "linux")
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    assert launcher._app_window_profile("/usr/bin/google-chrome") == \
        tmp_path / ".config" / "numa" / "browser-profile"


def test_browser_is_started_cut_loose_from_numa(monkeypatch) -> None:
    """Sharing NuMa's terminal session, the snap Chromium showing NuMa's
    window crashed on the hang-up when that session ended, as it does during
    Restart NuMa now (2026-11-22, -27, -28). It must get a session of its own
    and no terminal input."""
    monkeypatch.setattr(launcher, "_resolve_executable", {"chromium": "/snap/bin/chromium"}.get)
    monkeypatch.setattr(launcher, "_platform_browser_paths", lambda name: [])
    monkeypatch.setattr(launcher, "_preferred_browser_pref", lambda: "")
    monkeypatch.setattr(launcher, "_detect_running_browsers", lambda: ["chromium"])
    monkeypatch.setattr(launcher, "_ensure_linux_window_entry", lambda window_id: None)
    monkeypatch.setattr(launcher, "_app_window_profile", lambda app: _FakeProfile())
    for own_window in (True, False):
        monkeypatch.setattr(launcher, "_app_window_pref", lambda: own_window)
        launched = []
        monkeypatch.setattr(launcher.subprocess, "Popen",
                            lambda cmd, **kw: launched.append(kw))
        launcher._pick_and_open_browser("http://127.0.0.1:8000")
        kw = launched[0]
        assert kw["stdin"] is launcher.subprocess.DEVNULL
        if launcher.sys.platform != "win32":
            assert kw["start_new_session"] is True


def test_replace_takes_the_port_without_asking(monkeypatch) -> None:
    """Restart NuMa now passes --replace: even with a terminal on stdin, the
    launcher must not stop to ask "Kill the existing process?" (no one sees
    the question), but stop the old server and carry on."""
    busy = launcher._bind_socket("127.0.0.1", 0)
    port = busy.getsockname()[1]

    class _Carried(Exception):
        pass

    def _no_bind(host, p):
        raise _Carried

    killed = []
    monkeypatch.setattr(launcher.sys, "argv", ["launcher.py", "--port", str(port),
                                               "--no-browser", "--replace"])
    monkeypatch.setattr(launcher.sys.stdin, "isatty", lambda: True, raising=False)
    monkeypatch.setattr("builtins.input", lambda *a: (_ for _ in ()).throw(AssertionError("asked")))
    monkeypatch.setattr(launcher.subprocess, "run", lambda cmd, **kw: killed.append(cmd))
    monkeypatch.setattr(launcher.time, "sleep", lambda s: None)
    monkeypatch.setattr(launcher, "_bind_socket", _no_bind)
    try:
        try:
            launcher.main()
        except _Carried:
            pass
    finally:
        busy.close()
    assert killed, "the old server was not stopped"
