"""Portable, read-only Git worktree viewer. Python standard library plus local Git."""
import argparse
from dataclasses import dataclass
from importlib.util import find_spec
import os
from pathlib import Path
import shutil
import sys
from threading import Timer

from app_updates import AppUpdates, installed_build
from dashboard import Dashboard, port_number
from install_update import UpdateTarget
from startup.desktop import choose_checkout, discover, explain, launch


def _absolute(value: str) -> Path:
    return Path(value).absolute()


def _arguments(argv: list[str]) -> argparse.Namespace:
    cli = argparse.ArgumentParser(description=__doc__, epilog="Use story --help to track worktrees and commits.")
    cli.add_argument("repos", nargs="*", type=_absolute, help="Limit discovery to these local repositories")
    cli.add_argument("--port", type=port_number, default=0)
    cli.add_argument("--no-update-check", action="store_true", help="Disable PeekCub network checks for this session")
    mode = cli.add_mutually_exclusive_group()
    mode.add_argument("--resume-window", help=argparse.SUPPRESS)
    mode.add_argument("--browser", action="store_true", help="Open a normal tab in the default browser")
    mode.add_argument("--no-browser", action="store_true", help="Print the private URL and stay running")
    args = cli.parse_args(argv)
    return args


@dataclass(frozen=True, slots=True)
class ViewerCommand:
    entry: Path
    settings: Path

    def run(self, argv: list[str]) -> int:
        args = _arguments(argv)
        if not shutil.which("git"):
            explain("PeekCub needs an installed Git on PATH. No repository has been opened.")
            return 1

        folders: list[Path] = args.repos
        timer = None
        try:
            with Dashboard(port=args.port, roots=folders or discover, preferences=self.settings,
                           restore_repositories=not folders) as server:
                if not self._configure(server, args, folders):
                    return 1
                timer = self._open(server, args)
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

    def _configure(self, server: Dashboard, args: argparse.Namespace, folders: list[Path]) -> bool:
        build = None if args.no_update_check else installed_build()
        if args.resume_window and (not sys.stdout or not build or build[0] != args.resume_window):
            return False

        server.offline = args.no_update_check
        if build or (getattr(__loader__, "archive", None) and not server.offline):
            target = UpdateTarget(self.entry, restart=not (args.port or args.no_browser), roots=folders)
            server.updates = AppUpdates(build, server.preferences.values.get("updates") != "off", target)
        if os.name == "nt" and find_spec("_tkinter") and find_spec("tkinter"):
            server.choose_checkout = choose_checkout
        return True

    def _open(self, server: Dashboard, args: argparse.Namespace) -> Timer | None:
        if args.no_browser:
            explain("PeekCub - Private local session")
            explain(server.origin + "/#" + server.token)
            explain("Stop from the worktree list or press Ctrl+C here.")
            return None

        timer = launch(server, args.browser, handoff=bool(args.resume_window))
        if sys.stdout and not args.resume_window:
            print("PeekCub is running locally. Close the window or press Ctrl+C to stop.", flush=True)
        return timer
