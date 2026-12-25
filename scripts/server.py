"""Portable, read-only Git worktree viewer. Python standard library plus local Git."""
import argparse
from importlib.util import find_spec
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import threading
import webbrowser

sys.dont_write_bytecode = True
if not getattr(__loader__, "archive", None):
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from app_updates import AppUpdates, installed_build
from dashboard import Dashboard, port_number
from install_update import UpdateTarget
from local_git import local_directory, ReviewError


def children(parent):
    try:
        local_directory(parent)
        yield from parent.iterdir()
    except (OSError, ReviewError):
        return


def discover():
    # Inspect known checkout locations, never recurse through arbitrary user files.
    yield Path.cwd()
    yield from children(Path.home() / "Documents" / "Codex")
    for folder in children(Path.home() / ".codex" / "worktrees"):
        yield from children(folder)


def choose_checkout():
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


def window_browser():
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
            if home and Path(home).is_absolute():
                exe = Path(home) / choices[name]
                if exe.is_file():
                    return exe
    return None


def explain(text):
    if sys.stdout:
        print(text, flush=True)
    elif os.name == "nt":
        import ctypes
        ctypes.windll.user32.MessageBoxW(None, text, "PeekCub", 0x40)


def open_default(url):
    try:
        if os.name == "nt":
            os.startfile(url)
            return True
        return webbrowser.open(url)
    except (OSError, webbrowser.Error):
        return False


def launch(server, browser_only, *, handoff=False):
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

    def timeout():
        if server.open_ticket:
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


def main():
    config = os.environ.get("LOCALAPPDATA" if os.name == "nt" else "XDG_CONFIG_HOME")
    directory = Path(config) if config and Path(config).is_absolute() else Path.home() / ".config"
    settings = directory / "PeekCub" / "preferences.json"
    if sys.argv[1:2] == ["story"]:
        from story_cli import run
        return run(sys.argv[2:], settings.with_name("stories.sqlite3"))
    cli = argparse.ArgumentParser(description=__doc__, epilog="Use story --help to track worktrees and commits.")
    cli.add_argument("repos", nargs="*", type=Path, help="Limit discovery to these local repositories")
    cli.add_argument("--port", type=port_number, default=0)
    cli.add_argument("--no-update-check", action="store_true", help="Disable PeekCub network checks for this session")
    mode = cli.add_mutually_exclusive_group()
    mode.add_argument("--resume-window", help=argparse.SUPPRESS)
    mode.add_argument("--browser", action="store_true", help="Open a normal tab in the default browser")
    mode.add_argument("--no-browser", action="store_true", help="Print the private URL and stay running")
    args = cli.parse_args()
    if sys.version_info < (3, 10):
        explain("PeekCub needs Python 3.10 or newer.")
        return 1
    if not shutil.which("git"):
        explain("PeekCub needs an installed Git on PATH. No repository has been opened.")
        return 1
    roots = [p.absolute() for p in args.repos] if args.repos else discover
    timer = None
    try:
        with Dashboard(port=args.port, roots=roots, preferences=settings) as server:
            build = None if args.no_update_check else installed_build()
            if args.resume_window and (not sys.stdout or not build or build[0] != args.resume_window):
                return 1
            archive = getattr(__loader__, "archive", None)
            server.offline = args.no_update_check
            if build or (archive and not server.offline):
                entry = archive or __file__
                target = UpdateTarget(entry, restart=not (args.port or args.no_browser), roots=roots if args.repos else ())
                server.updates = AppUpdates(build, server.preferences.values.get("updates") != "off", target)
            if os.name == "nt" and find_spec("_tkinter") and find_spec("tkinter"):
                server.choose_checkout = choose_checkout
            if args.no_browser:
                explain("PeekCub - Private local session")
                explain(server.origin + "/#" + server.token)
                explain("Stop from the worktree list or press Ctrl+C here.")
            else:
                timer = launch(server, args.browser, handoff=bool(args.resume_window))
                if sys.stdout and not args.resume_window:
                    print("PeekCub is running locally. Close the window or press Ctrl+C to stop.", flush=True)
            server.run()
    except KeyboardInterrupt:
        pass
    except OSError as error:
        if args.resume_window:
            return 1
        explain("Could not start the local PeekCub session. Check permission to use localhost "
                "and try a free port.\n" + str(error))
        return 1
    finally:
        if timer:
            timer.cancel()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
