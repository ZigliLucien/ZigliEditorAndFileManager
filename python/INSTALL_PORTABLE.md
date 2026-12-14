# ZEFM portable preview — Macs, Linux, and UTM/QEMU

This is a user-local preview installer, not a signed macOS application or
a stable 1.0 release. Python 3.11+ is required by the installer. No sudo,
Java, SQL server, or pip build dependencies are needed for the core.
On macOS use a Python with Tk support (test python3 -m tkinter); on
Linux install the matching Tk package if using the graphical editor.
Alpine uses python3-tkinter. Terminal and files modes do not need Tk.
Install Midnight Commander separately using your system package manager.

## Install from checkout

    git clone --branch python-port https://github.com/ZigliLucien/ZigliEditorAndFileManager.git
    cd ZigliEditorAndFileManager
    python3 python/install.py
    export PATH="$HOME/.local/bin:$PATH"
    zefm --help

Add the PATH export to ~/.zshrc on macOS or your shell's startup file
on Linux. Existing unmanaged ~/.local/bin/zefm launchers are deliberately
not overwritten; inspect and move the old launcher aside if necessary.
If another zefm exists in /usr/local/bin, check command -v zefm.

The installer selects the invoking Python interpreter and copies code
and bundled resources to ~/.local/share/zefm-app/releases/, then switches
the current symlink. Older release directories remain for recovery.
Keyboard and general config from the previously installed release are
preserved; mode definitions and bundled keymaps/shortcut dictionaries
come from the new release. Merge any custom mode/keymap changes manually.
Personal data in ~/.config/zefm and the existing XDG data locations
(default ~/.local/share/zefm) is not copied or replaced.

## Transfer a compact source archive to other machines

From an updated checkout, with the python-port branch checked out:

    git pull --ff-only
    git archive --format=tar.gz --prefix=zefm-1.0rc1/ -o zefm-1.0rc1.tar.gz HEAD:python

Transfer the archive to the other Mac or Linux VM. Then:

    tar xzf zefm-1.0rc1.tar.gz
    cd zefm-1.0rc1
    python3 install.py

The same archive is intended for ARM64 and x86-64 Python installations.
It contains tracked source/resources only, not the imported personal
lexicons or the historical Java tree. For an upgrade rerun the installer
from an updated checkout/archive after closing running ZEFM instances.
To remove the managed launcher only: python3 install.py --uninstall.
A native Python wheel is not yet supplied.

To migrate lexical data, copy fr.jsonl and yi.jsonl from the existing
dictionary directory to the corresponding directory on the destination
machine. Default: ~/.local/share/zefm/dictionaries/ (or
$XDG_DATA_HOME/zefm/dictionaries/). Back up existing data first; do not
overwrite an independently modified dictionary blindly. Optional pandas,
bibtexparser 1.4.3, WeasyPrint, jq and LaTeX are installed separately
using the chosen interpreter/system tools.

## Midnight Commander

    export EDITOR=zefm
    export VISUAL=zefm

Disable Use internal edit in MC Options > Configuration. F4 uses the
graphical editor. For a terminal-only session use a wrapper instead:

    #!/bin/sh
    exec zefm -t "$@"

Save it as ~/.local/bin/zefm-terminal, chmod +x it, then set EDITOR and
VISUAL to zefm-terminal. Confirm command -v zefm before starting MC.

## Private LAN browser (experimental)

The default service remains bound to 127.0.0.1. LAN mode is standalone
files mode only, requires an explicit directory, private IPv4 address,
TLS certificate and key, and prompts for a password twice. The username
is zefm. Password is not persisted. All GET and POST routes require
authentication, including file reads and writes. HTTPS is mandatory.

Choose the host's actual LAN address, for example 192.168.1.100.
Obtain a TLS certificate with an IP subject alternative name for that
address, signed by a CA trusted by the iPad. One convenient local
option is mkcert (available via Homebrew on macOS):

    brew install mkcert
    mkcert -install
    mkdir -p "$HOME/.config/zefm/tls"
    chmod 700 "$HOME/.config/zefm/tls"
    cd "$HOME/.config/zefm/tls"
    mkcert -cert-file cert.pem -key-file key.pem 192.168.1.100
    chmod 600 key.pem

For a Linux host use its LAN IP in the mkcert command; securely transfer
only its issued certificate/key to that host if generating them elsewhere.
Never transfer the CA private key. To trust the local CA on your own
iPad, transfer only rootCA.pem from the directory printed by mkcert -CAROOT,
install its certificate profile in Settings, then enable full trust under
Settings > General > About > Certificate Trust Settings. Verify the CA
fingerprint before installing it. Do not bypass certificate warnings.
Remove that CA from devices when it is no longer needed.

On the host:

    zefm --mode files --root "$HOME/Documents" \
      --lan 192.168.1.100 --port 8443 --no-browser \
      --cert "$HOME/.config/zefm/tls/cert.pem" \
      --key "$HOME/.config/zefm/tls/key.pem"

On the iPad, open https://192.168.1.100:8443/listing in Safari. Sign in
as zefm with the password entered on the server. Stop with Ctrl-C.
Do not port-forward this service from the public Internet. Permit only
trusted local clients in the host firewall. The selected directory is
not an OS sandbox: tools such as LaTeX and the personal calendar/notes
operate as the server user. Only run trusted documents and grant access
to people who may use that account's ZEFM functions. Do not run as root.
Use a separate unprivileged account if stronger isolation is needed.
No multi-user authorization or production security audit is claimed.

UTM/QEMU: install ZEFM normally in each guest. For Safari to access a
guest directly, the guest must have a reachable private IP (bridged
networking where supported); NAT/shared networking may require a host
port forward or an SSH tunnel. No direct guest network access is
required if the VM only uses ZEFM from MC. The host firewall and Wi-Fi
client isolation can also prevent connections. The LAN feature needs
live validation on the actual host and iPad before routine use.

## Verification

    cd python   # omit when already inside the extracted archive
    python3 -m unittest discover -s tests -v

Test the Tk editor and F4 from MC, browser listing/edit/save, dictionary
lookup, and authenticated HTTPS on each intended host. Keep the working
checkout available until the new installation has been verified.
