#!/usr/bin/env python3
"""Make Thunderstore's "Install with App" button add the mod to your default Metalport modpack (set it with ★ in tools/dashboard.py).
usage: install_handler.py                build ~/Applications/Metalport Install.app (changes nothing else)
       install_handler.py --register     also make it the macOS handler for ror2mm:// links (remembers the previous handler)
       install_handler.py --unregister   give the links back to the previous handler (r2modman / r2modmac)

Thunderstore's link carries no game, so the mod goes to the default modpack's game. Close the game first; installs refuse while it runs.
Only one app can own ror2mm://: while this one does, r2modman's own "Install with Mod Manager" button stops working."""
import argparse, json, os, plistlib, subprocess, sys, tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
APP = Path.home() / 'Applications/Metalport Install.app'
BUNDLE = 'com.metalport.install'
SETTINGS = Path.home() / 'Library/Application Support/metalport/dashboard.json'
SWIFT_GET = 'import Foundation\nimport CoreServices\nif let h = LSCopyDefaultHandlerForURLScheme("ror2mm" as CFString)?.takeRetainedValue() { print(h as String) } else { print("") }\n'
SWIFT_SET = 'import Foundation\nimport CoreServices\nlet r = LSSetDefaultHandlerForURLScheme("ror2mm" as CFString, (CommandLine.arguments[1] as NSString) as CFString)\nprint(r)\n'


def swift(code, *args):
    with tempfile.NamedTemporaryFile('w', suffix='.swift', delete=False) as f: f.write(code)
    try: return subprocess.run(['swift', f.name, *args], capture_output=True, text=True, timeout=120).stdout.strip()
    finally: os.unlink(f.name)


def build():
    script = (f'on open location theURL\n do shell script {json.dumps(sys.executable)} & " " & quoted form of {json.dumps(str(ROOT / "tools/dashboard.py"))} & '
              f'" --install-url " & quoted form of theURL & " >/tmp/metalport-install.log 2>&1 &"\nend open location\n'
              'on run\n display dialog "Metalport Install handles Thunderstore install links. Click Install with App on a mod page." buttons {"OK"}\nend run\n')
    APP.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile('w', suffix='.applescript', delete=False) as f: f.write(script)
    try: subprocess.run(['osacompile', '-o', str(APP), f.name], check=True)
    finally: os.unlink(f.name)
    plist = APP / 'Contents/Info.plist'; info = plistlib.loads(plist.read_bytes())
    info.update({'CFBundleIdentifier': BUNDLE, 'CFBundleName': 'Metalport Install', 'LSUIElement': True,
                 'CFBundleURLTypes': [{'CFBundleURLName': 'Thunderstore mod manager link', 'CFBundleURLSchemes': ['ror2mm']}]})
    plist.write_bytes(plistlib.dumps(info))
    subprocess.run(['codesign', '--force', '-s', '-', str(APP)], capture_output=True)
    print('built', APP)


def main():
    ap = argparse.ArgumentParser(); ap.add_argument('--register', action='store_true'); ap.add_argument('--unregister', action='store_true'); a = ap.parse_args()
    if a.unregister:
        data = json.loads(SETTINGS.read_text()) if SETTINGS.exists() else {}
        previous = data.get('previous_ror2mm_handler')
        if not previous: sys.exit('No previous handler recorded; nothing to restore.')
        print('restored', previous, swift(SWIFT_SET, previous)); return
    build()
    if a.register:
        subprocess.run(['/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister', '-f', str(APP)])
        data = json.loads(SETTINGS.read_text()) if SETTINGS.exists() else {}
        current = swift(SWIFT_GET)
        if current and current != BUNDLE:
            data['previous_ror2mm_handler'] = current; SETTINGS.parent.mkdir(parents=True, exist_ok=True); SETTINGS.write_text(json.dumps(data, indent=2))
        print('previous handler:', current or 'none', '| set result:', swift(SWIFT_SET, BUNDLE))


if __name__ == '__main__':
    main()
