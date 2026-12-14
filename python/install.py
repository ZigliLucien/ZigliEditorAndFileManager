#!/usr/bin/env python3
"""Install ZEFM locally, preserving its resource layout and personal data."""
import argparse
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile

SOURCE = Path(__file__).resolve().parent
MARKER = "# ZEFM portable installer"
DIRECTORIES = ("zefm", "config", "dictionaries", "legacy_keymaps", "bin")


def owned_launcher(path):
    return (path.is_file() and not path.is_symlink()
            and path.read_text(encoding="utf-8", errors="replace").splitlines()[:2]
            == ["#!/bin/sh", MARKER])


def install(source, prefix, python):
    app = prefix / "share" / "zefm-app"
    releases = app / "releases"
    current = app / "current"
    launcher = prefix / "bin" / "zefm"
    if os.path.lexists(launcher) and not owned_launcher(launcher):
        raise ValueError(f"Existing launcher not managed by this installer: {launcher}")
    if os.path.lexists(current) and (not current.is_symlink()
                                      or current.resolve().parent != releases.resolve()):
        raise ValueError(f"Refusing to replace unmanaged path: {current}")
    for folder in DIRECTORIES:
        if not (source / folder).is_dir():
            raise ValueError(f"Missing package directory: {folder}")
    releases.mkdir(parents=True, exist_ok=True)
    launcher.parent.mkdir(parents=True, exist_ok=True)
    release = Path(tempfile.mkdtemp(prefix="1.0rc1-", dir=releases))
    previous = os.readlink(current) if current.is_symlink() else None
    switched = False
    link = release / ".next-current"
    temp_launcher = None
    try:
        for folder in DIRECTORIES:
            shutil.copytree(source / folder, release / folder,
                            ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".DS_Store"))
        for path in source.glob("*.md"):
            shutil.copy2(path, release / path.name)
        # User-edited keyboard and general configuration survive upgrades.
        # Mode definitions come from the new release; old versions remain.
        if previous is not None:
            for name in ("keyboard.json", "zefm.json"):
                old = current / "config" / name
                if old.is_file():
                    shutil.copy2(old, release / "config" / name)
        for module in ("zefm.__main__", "zefm.server.http"):
            subprocess.run([python, "-c",
                            "import sys; sys.path.insert(0, sys.argv[1]); __import__(sys.argv[2])",
                            str(release), module], check=True)
        subprocess.run([python, str(release / "bin" / "zefm"), "--help"],
                       check=True, stdout=subprocess.DEVNULL)
        body = ("#!/bin/sh\n" + MARKER + "\nexec " + shlex.quote(python)
                + " " + shlex.quote(str(current / "bin" / "zefm")) + ' "$@"\n')
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", delete=False,
                                         dir=launcher.parent, prefix=".zefm-") as f:
            temp_launcher = Path(f.name)
            f.write(body)
        temp_launcher.chmod(0o755)
        link.symlink_to(release)
        os.replace(link, current)
        switched = True
        os.replace(temp_launcher, launcher)
    except BaseException:
        if switched:
            if previous is None:
                current.unlink()
            else:
                link.symlink_to(previous)
                os.replace(link, current)
        if temp_launcher is not None:
            temp_launcher.unlink(missing_ok=True)
        shutil.rmtree(release, ignore_errors=True)
        raise
    return launcher, release


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prefix", type=Path, default=Path.home()/".local")
    parser.add_argument("--uninstall", action="store_true",
                        help="Remove only the managed launcher; keep releases and user data")
    args = parser.parse_args()
    prefix = args.prefix.expanduser().resolve()
    launcher = prefix / "bin" / "zefm"
    try:
        if args.uninstall:
            if owned_launcher(launcher):
                launcher.unlink()
                print("Removed launcher; installed releases and personal data retained.")
            elif os.path.lexists(launcher):
                raise ValueError(f"Not a managed launcher: {launcher}")
            return
        if sys.version_info < (3, 11):
            raise ValueError("This preview requires Python 3.11 or newer.")
        launcher, release = install(SOURCE, prefix, sys.executable)
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        parser.exit(1, f"ZEFM installation failed: {exc}\n")
    print(f"Installed preview: {release}\nLauncher: {launcher}")
    print(f"Add {launcher.parent} to PATH if necessary.")
    print("Existing personal dictionaries, notes, calendar and preferences were not changed.")


if __name__ == "__main__":
    main()
