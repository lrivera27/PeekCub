"""Windows browser, launch ticket and folder selection for a local session."""
from collections.abc import Iterator
import os
from pathlib import Path
import secrets
import subprocess
import sys
import threading
import webbrowser

from dashboard import Dashboard
from local_git import link, local_directory, ReviewError


def children(parent: Path, *, checkouts: bool = False) -> Iterator[Path]:
    try:
        local_directory(parent)
        with os.scandir(parent) as entries:
            for entry in entries:
                try:
                    # Skip ordinary project folders before running the full
                    # checkout checks on every ancestor of every candidate.
                    if not entry.is_dir(follow_symlinks=False) or link(entry.stat(follow_symlinks=False)):
                        continue
                    folder = Path(entry.path)
                    if checkouts and not os.path.lexists(folder / ".git"):
                        continue
                    yield folder
                except OSError:
                    continue
    except (OSError, ReviewError):
        return


def discover() -> Iterator[Path]:
    # Inspect known checkout locations, never recurse through arbitrary user files.
    yield Path.cwd()
    yield from children(Path.home() / "Documents" / "Codex", checkouts=True)
    for folder in children(Path.home() / ".codex" / "worktrees"):
        yield from children(folder, checkouts=True)


def choose_checkout() -> Path | None:
    """Use the Windows folder dialog from Python's optional standard Tk binding."""
    try:
        from tkinter import Tk, TclError, filedialog
    except (ImportError, OSError) as err:
        raise ReviewError("Folder dialog unavailable. Pass the repository path when starting PeekCub.") from err
    try:
        root = Tk()
        try:
            root.withdraw()
            root.attributes("-topmost", True)
            chosen = filedialog.askdirectory(parent=root, mustexist=True,
                                             title="PeekCub · Choose a Git repository or worktree")
        finally:
            root.destroy()
    except TclError as err:
        raise ReviewError("Folder dialog unavailable. Pass the repository path when starting PeekCub.") from err
    return Path(chosen) if chosen else None


def window_browser() -> Path | None:
    """Use a standard installed Chromium app window; no profile or policy changes."""
    if os.name != "nt":
        return None
    choices = {
        "edge": Path("Microsoft/Edge/Application/msedge.exe"),
        "chrome": Path("Google/Chrome/Application/chrome.exe"),
    }
    order = ["edge", "chrome"]
    try:
        import winreg
        key = r"Software\Microsoft\Windows\Shell\Associations\UrlAssociations\http\UserChoice"
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key) as handle:
            progid = winreg.QueryValueEx(handle, "ProgId")[0].lower()
            if progid.startswith("chrome"):
                order.reverse()
    except (OSError, ImportError):
        pass
    for name in order:
        for variable in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
            home = os.environ.get(variable)
            if not home or not Path(home).is_absolute():
                continue
            exe = Path(home) / choices[name]
            if exe.is_file():
                return exe
    return None


def explain(text: str) -> None:
    if sys.stdout:
        print(text, flush=True)
    elif os.name == "nt":
        import ctypes
        ctypes.windll.user32.MessageBoxW(None, text, "PeekCub", 0x40)


def open_default(url: str) -> bool:
    try:
        if os.name == "nt":
            os.startfile(url)
            return True
        return webbrowser.open(url)
    except (OSError, webbrowser.Error):
        return False


def launch(server: Dashboard, browser_only: bool, *, handoff: bool = False) -> threading.Timer:
    """Issue a disposable launch URL. Return a cancellable deadline for failed starts."""
    server.open_ticket = "open." + secrets.token_urlsafe(32)
    server.window_id = ""
    link = server.origin + "/#" + server.open_ticket
    exe = None if browser_only or handoff else window_browser()
    if handoff:
        # Only the launching process gets this one-use link over its pipe.
        print(link, flush=True)
    elif exe is not None:
        try:
            subprocess.Popen([str(exe), "--app=" + link], cwd=exe.parent,
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError:
            exe = None
    if not handoff and exe is None and not open_default(link):
        explain("Open this private local link in a browser:\n" + link)

    def timeout() -> None:
        if not server.open_ticket:
            return
        server.stopping.set()
        if not handoff:
            explain("PeekCub could not connect to a window. Run the app with --browser "
                        "or use --no-browser to open the private link yourself.")

    # Some enterprise browsers accept a start request without opening a window.
    # Do not strand an invisible server indefinitely in that situation.
    timer = threading.Timer(90, timeout)
    timer.daemon = True
    timer.start()
    return timer
