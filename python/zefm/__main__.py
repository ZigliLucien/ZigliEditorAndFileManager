"""Unified ZEFM launcher.

    python3 -m zefm --mode editor
    python3 -m zefm --mode files [--root DIR] [--port PORT]
    python3 -m zefm --mode both [--root DIR] [--port PORT]

Existing module entry points remain supported.
"""
from __future__ import annotations

import argparse
from pathlib import Path
import threading
import webbrowser


def build_parser():
    parser = argparse.ArgumentParser(
        prog="python3 -m zefm",
        description="Launch the ZEFM editor, browser file manager, or both.")
    parser.add_argument(
        "filenames", nargs="*", metavar="FILE",
        help="file(s) to open in the editor, including new filenames")
    parser.add_argument(
        "--terminal", "-t", action="store_true",
        help="edit one file inside the current terminal, without Tk or menus")
    parser.add_argument(
        "--mode", "-m", choices=("editor", "files", "both"), default="editor",
        help="editor only (default), browser file manager only, or both")
    parser.add_argument(
        "--root", type=Path, default=None,
        help="file manager's root directory (default: home in files mode; "
             "editor's working directory in both mode)")
    parser.add_argument(
        "--port", type=int, default=0,
        help="file manager port (0: automatic)")
    parser.add_argument(
        "--no-browser", action="store_true",
        help="start file manager without automatically opening a browser tab")
    parser.add_argument("--lan", metavar="PRIVATE_IP",
                        help="authenticated HTTPS LAN server; files mode only")
    parser.add_argument("--cert", type=Path, help="TLS certificate PEM for LAN address")
    parser.add_argument("--key", type=Path, help="TLS private key PEM for LAN address")
    return parser


def launch_editor(*, root=None, port=0, with_files=False, open_browser=True,
                  filenames=None):
    """Tk owns the main thread; HTTP workers communicate through its queue."""
    from .editor.gui.tk_editor import Window

    window = Window(startup_files=filenames)
    window.root.protocol("WM_DELETE_WINDOW", window.quit)
    if with_files:
        window.open_local_file_manager(directory=root, port=port,
                                       open_browser=open_browser)
    window.root.mainloop()


def launch_files(*, root=None, port=0, open_browser=True, lan=None, cert=None, key=None):
    """Standalone HTTP manager: no tkinter import, no editor process."""
    from .server.http import BrowserServer

    directory = root if root is not None else Path.home()
    options = {}
    if lan is not None:
        from .server.lan_security import lan_address, tls_context, prompt_password
        options = dict(lan_host=lan_address(lan), tls=tls_context(cert, key),
                       password_auth=prompt_password())
    browser = BrowserServer(str(directory), port=port, **options)
    try:
        address = browser.start() + "listing"
        print(f"ZEFM file manager: {address}", flush=True)
        if open_browser:
            webbrowser.open(address)
        try:
            threading.Event().wait()
        except KeyboardInterrupt:
            pass
    finally:
        browser.close()


def main(argv=None):
    args = build_parser().parse_args(argv)
    if not 0 <= args.port <= 65535:
        build_parser().error("--port must be between 0 and 65535")
    if args.lan is not None:
        if args.mode != "files" or args.root is None or args.cert is None or args.key is None:
            build_parser().error("--lan requires --mode files, explicit --root, --cert and --key")
    elif args.cert is not None or args.key is not None:
        build_parser().error("--cert and --key require --lan")
    if args.terminal:
        if args.mode != "editor" or len(args.filenames) != 1:
            build_parser().error("--terminal requires exactly one filename in editor mode")
        if args.root is not None or args.port != 0 or args.no_browser:
            build_parser().error("--terminal cannot be combined with browser options")
        from .editor.terminal_editor import run_terminal_editor
        run_terminal_editor(args.filenames[0])
        return
    if args.filenames and args.mode == "files":
        build_parser().error("filenames require --mode editor or both")
    if args.mode == "editor":
        if args.root is not None or args.port != 0 or args.no_browser:
            build_parser().error(
                "--root, --port and --no-browser apply only to files/both modes")
        launch_editor(filenames=args.filenames or None)
    elif args.mode == "files":
        try:
            launch_files(root=args.root, port=args.port,
                         open_browser=not args.no_browser, lan=args.lan,
                         cert=args.cert, key=args.key)
        except (OSError, ValueError) as exc:
            build_parser().exit(1, f"ZEFM server: {exc}\n")
    else:
        launch_editor(root=args.root, port=args.port, with_files=True,
                      open_browser=not args.no_browser,
                      filenames=args.filenames or None)


if __name__ == "__main__":
    main()
