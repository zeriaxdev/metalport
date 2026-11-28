#!/usr/bin/env python3
"""A small local mod manager for your native Mac ports (stdlib only, serves 127.0.0.1): modpacks (profiles) with mod icons and details,
add a mod by name or Thunderstore link, turn mods on or off, update or pick a version, launch, duplicate, share and import modpack codes,
a default modpack, activity, logs and tools. Changes go through tools/mp-mods. Pages have real URLs (#/mods/<game>/<modpack>/<tab>).
usage: tools/dashboard.py [--port 8765] [--no-open]
       tools/dashboard.py --install-url <ror2mm:// or thunderstore link>    (what a Thunderstore "Install with App" click runs; see tools/install_handler.py)"""
import argparse, glob, json, os, re, subprocess, sys, threading, time, webbrowser
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parent.parent
HOME = Path.home()
LOGS = HOME / 'Library/Logs/metalport'
SUPPORT = HOME / 'Library/Application Support/metalport'
SETTINGS = SUPPORT / 'dashboard.json'
GAMES = {'local.port.lethalcompany.metal': ('lc', 'Lethal Company', 'LethalCompany'), 'local.repo.port': ('repo', 'R.E.P.O.', 'REPO')}   # bundle id -> mp-mods key, title, binary
APPS = {'lc': '/Applications/Lethal Company.app', 'repo': '/Applications/R.E.P.O.app'}
COMMUNITY = {'lc': 'lethal-company', 'repo': 'repo'}
NAME = re.compile(r'^[A-Za-z0-9._-]+$')
CODE = re.compile(r'[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}')
PART = r'[A-Za-z0-9_]+'
# (pattern, what it means, what to do). Only things this project has actually hit.
HINTS = [
    (r'DllNotFoundException: (\S+)', 'A Windows-only native plugin has no Mac version', 'tools/natives.py has stand-ins for Steam, Discord and voice'),
    (r'Desired shader compiler platform 14 is not available', 'A mod bundle ships a shader with no Metal version (magenta)', 'tools/patch_mod_bundles.py <plugins dir>'),
    (r'NetworkConfig mismatch', 'A joining player has a different mod list or versions', 'compare mod lists; networked mods must match'),
    (r'same key has already been added', 'The host is stuck approving a join', 'restart the lobby'),
    (r'_deltas cannot be null', 'A CSync mod breaks joining on Mac', 'disable Lategame Upgrades, Peeper, Wheelbarrow and test'),
    (r'Unhandled RPC exception', 'A mod network handler threw', 'disable the mod named in the stack trace'),
    (r'because of process filters', 'A mod is skipped: it only starts for "Lethal Company.exe"', 'harmless, the mod does nothing on Mac'),
    (r'Voice Error', 'Voice chat preprocessing is failing', 'tools/natives.py --app <app> --dissonance'),
    (r'FixPluginTypesSerialization\] System\.TypeInitializationException', 'A serialization helper mod cannot run on Mac', 'mod data in bundles may load empty'),
    (r'Could not enumerate patch classes: System\.TypeLoadException: Could not load type (\S+)', 'A mod patches a game class that no longer exists in this game version', 'the mod may only partly work; look for an update'),
]


def read_tail(path, lines=400):
    try:
        with open(path, 'rb') as f:
            f.seek(0, 2); size = f.tell(); f.seek(max(0, size - 2_000_000))
            return f.read().decode(errors='replace').splitlines()[-lines:]
    except OSError:
        return []


def head_match(path, pattern, limit=600_000):
    if not path: return None
    try:
        with open(path, 'rb') as f: m = re.search(pattern, f.read(limit).decode(errors='replace'))
        return m.group(1) if m else None
    except OSError:
        return None


def scan(path):
    if not path: return []
    text = '\n'.join(read_tail(path, 20000)); out = []
    for pattern, meaning, action in HINTS:
        hits = re.findall(pattern, text)
        if hits: out.append({'count': len(hits), 'meaning': meaning, 'action': action, 'sample': hits[0] if isinstance(hits[0], str) and hits[0] else ''})
    return out


def running_games():
    ps = subprocess.run(['ps', '-axo', 'command='], capture_output=True, text=True).stdout
    return {key for key, _, exe in GAMES.values() if f'/Contents/MacOS/{exe}' in ps}


def game_log(exe):
    files = [f for f in glob.glob(str(LOGS / f'{exe}*.log')) if not re.search(r'\.(prev|opus|warmup)', f)]
    return max(files, key=os.path.getmtime) if files else None


def base_dir(game):
    return next((SUPPORT / 'mods' / bundle for bundle, (key, _, _) in GAMES.items() if key == game), None)


def load_settings():
    try: return json.loads(SETTINGS.read_text())
    except (OSError, ValueError): return {}


def save_settings(data):
    SETTINGS.parent.mkdir(parents=True, exist_ok=True); SETTINGS.write_text(json.dumps(data, indent=2))


def profiles():
    out = []
    for bundle, (key, title, exe) in GAMES.items():
        base = SUPPORT / 'mods' / bundle
        if not base.is_dir(): continue
        entries = [('default', base)] + [(p.name, p) for p in sorted((base / 'profiles').glob('*'))]
        listed = [(n, p) for n, p in entries if (p / 'BepInEx').is_dir()]
        newest = max(listed, key=lambda e: (e[1] / 'BepInEx/LogOutput.log').stat().st_mtime if (e[1] / 'BepInEx/LogOutput.log').exists() else 0, default=(None, None))[0]
        out.append({'game': key, 'title': title, 'exe': exe, 'app': APPS.get(key, ''), 'version': head_match(game_log(exe), r'VERSION: (\S+)'), 'recent': newest,
                    'profiles': [{'name': n, 'count': sum(1 for _ in (p / 'packages').glob('*/manifest.json'))} for n, p in listed]})
    return out


def profile_dir(game, profile):
    base = base_dir(game)
    if not base or not NAME.match(profile): return None
    path = base if profile == 'default' else base / 'profiles' / profile
    return path if path.is_dir() else None


def mods(game, profile):
    path = profile_dir(game, profile)
    if not path or not (path / 'packages').is_dir(): return []
    out = []
    for pkg in sorted((path / 'packages').iterdir(), key=lambda p: p.name.lower()):
        try: m = json.load(open(pkg / 'manifest.json', encoding='utf-8-sig'))        # some manifests start with a byte-order mark
        except (OSError, ValueError): continue
        author = m.get('namespace') or (pkg.name.split('-')[0] if '-' in pkg.name else '')        # some manifests lack "namespace"; the folder is Author-Name
        deps = [re.sub(r'-\d+(\.\d+)*$', '', d) for d in m.get('dependencies', []) if isinstance(d, str)]
        out.append({'id': pkg.name, 'name': m.get('name', pkg.name), 'author': author, 'version': m.get('version_number', ''), 'desc': m.get('description') or '', 'website': m.get('website_url') or '',
                    'deps': deps, 'enabled': not (pkg / 'disabled').is_dir(), 'icon': (pkg / 'icon.png').is_file(), 'online': '-' in pkg.name})
    return out


def clean_markdown(text):
    text = re.sub(r'!\[[^\]]*\]\([^)]*\)|<[^>]+>', '', text)                      # drop images and html
    text = re.sub(r'\[\]\([^)]*\)', '', text)                                      # badge links left empty by that
    text = re.sub(r'\[([^\]]+)\]\([^)]*\)', r'\1', text)                          # [label](url) -> label
    return re.sub(r'^#+\s*', '', re.sub(r'\n{3,}', '\n\n', text), flags=re.M).strip()


def details(game, profile, pkg):
    """README text, changelog text and size on disk of one installed mod."""
    path = profile_dir(game, profile)
    if not path or not NAME.match(pkg) or not (path / 'packages' / pkg).is_dir(): return {'text': '', 'changelog': '', 'size': 0}
    root = path / 'packages' / pkg

    def read(*names):
        for n in names:
            if (root / n).is_file(): return clean_markdown((root / n).read_text(errors='replace'))[:2500]
        return ''
    return {'text': read('README.md', 'readme.md'), 'changelog': read('CHANGELOG.md', 'changelog.md'), 'size': sum(f.stat().st_size for f in root.rglob('*') if f.is_file())}


def parse_ref(text):
    """A mod reference from what you paste: Author-Name[-1.2.3], a thunderstore.io link, or a ror2mm:// install link.
    Returns (reference, community or None) or None."""
    text = (text or '').strip()
    m = re.fullmatch(rf'ror2mm://v1/install/thunderstore\.io/({PART})/({PART})/(\d+(?:\.\d+)+)/?', text)
    if m: return f'{m[1]}-{m[2]}-{m[3]}', None
    m = re.fullmatch(rf'https://thunderstore\.io/(?:c/([a-z0-9-]+)/)?(?:p|package)/({PART})/({PART})/(?:v/(\d+(?:\.\d+)+)/)?', text)
    if m: return f'{m[2]}-{m[3]}' + (f'-{m[4]}' if m[4] else ''), m[1]
    if re.fullmatch(rf'{PART}-{PART}(?:-\d+(?:\.\d+)+)?', text): return text, None
    return None


JOB = {'id': 0, 'label': '', 'state': 'idle', 'output': ''}
HISTORY = []          # newest first, shown on the Downloads page
LOCK = threading.Lock()
OUTDATED, SHARED = {}, {}


def mp(game, profile, *cmd):
    return [str(ROOT / 'tools/mp-mods'), '--game', game] + ([] if profile == 'default' else ['--profile', profile]) + list(cmd)


def start_job(label, argv, after=None):
    with LOCK:
        if JOB['state'] == 'running': return False
        JOB.update(id=JOB['id'] + 1, label=label, state='running', output='')
        entry = {'id': JOB['id'], 'label': label, 'state': 'running', 'time': time.time(), 'output': ''}
        HISTORY.insert(0, entry); del HISTORY[30:]

    def work():
        try:
            out = ''
            for cmd in (argv if argv and isinstance(argv[0], list) else [argv]):      # one command, or several run in order until one fails
                r = subprocess.run(cmd, capture_output=True, text=True, timeout=1800, cwd=ROOT)
                out += re.sub(r'\x1b\[[0-9;]*m', '', r.stdout + r.stderr); ok = r.returncode == 0
                if not ok: break
            if ok and after: after(out)
        except Exception as error:
            out, ok = str(error), False
        with LOCK:
            JOB.update(state='done' if ok else 'failed', output=out[-4000:]); entry.update(state=JOB['state'], output=out[-1500:])
    threading.Thread(target=work, daemon=True).start()
    return True


def versions(pkg, game):
    # ponytail: the JSON API only returns the latest version, so read the package's /versions/ page; it breaks if Thunderstore changes that page.
    namespace, _, name = pkg.partition('-')
    request = urllib.request.Request(f'https://thunderstore.io/c/{COMMUNITY.get(game, "lethal-company")}/p/{namespace}/{name}/versions/', headers={'User-Agent': 'Mozilla/5.0 metalport-dashboard'})
    with urllib.request.urlopen(request, timeout=20) as r: html = r.read().decode(errors='replace')
    found = set(re.findall(r'/v/(\d+\.\d+\.\d+(?:\.\d+)?)/', html))
    return sorted(found, key=lambda s: [int(x) for x in s.split('.')], reverse=True)[:25]


def backups():
    d = SUPPORT / 'backups'
    return [{'name': p.name, 'mtime': p.stat().st_mtime} for p in sorted(d.glob('*'), key=lambda p: p.stat().st_mtime, reverse=True)[:14]] if d.is_dir() else []


def logs():
    files = sorted(glob.glob(str(LOGS / '*.log')), key=os.path.getmtime, reverse=True)[:14]
    return [{'path': f, 'name': os.path.basename(f), 'size': os.path.getsize(f), 'mtime': os.path.getmtime(f)} for f in files]


def allowed(path):
    p = Path(path).resolve()
    return any(str(p).startswith(str(r.resolve())) for r in (LOGS, SUPPORT / 'mods')) and p.suffix in ('.log', '.txt')


def problems(game, profile):
    path = profile_dir(game, profile); exe = next((e for k, _, e in GAMES.values() if k == game), '')
    found = scan(str(path / 'BepInEx/LogOutput.log')) if path else []
    return found + [dict(p, meaning=p['meaning'] + ' (build log)') for p in scan(game_log(exe))]


def notify(text):
    subprocess.run(['osascript', '-e', f'display notification {json.dumps(text)} with title "Metalport"'], capture_output=True)


def install_url(url):
    """What a Thunderstore "Install with App" click runs: add the mod to the default modpack. Prints and notifies; returns an exit code."""
    parsed = parse_ref(url)
    if not parsed: print('Not a mod link:', url); notify('That link is not a mod I can install.'); return 2
    ref, community = parsed
    default = load_settings().get('default') or {}
    game = next((k for k, c in COMMUNITY.items() if c == community), None) or default.get('game')
    profile = default.get('profile') if default.get('game') == game else None
    if not game or not profile or not profile_dir(game, profile):
        print('No default modpack for this game. Open the dashboard and press the star on a modpack.'); notify('Set a default modpack first (star in the dashboard).'); return 3
    if game in running_games(): notify(f'Close the game first, then click Install again ({ref}).'); return 4
    r = subprocess.run(mp(game, profile, 'add', ref), capture_output=True, text=True, cwd=ROOT)
    out = re.sub(r'\x1b\[[0-9;]*m', '', r.stdout + r.stderr); print(out)
    notify(f'Installed {ref} into {profile}.' if r.returncode == 0 else f'Could not install {ref}: {out.strip().splitlines()[-1][:120] if out.strip() else "unknown error"}')
    return r.returncode


UI = ROOT / 'tools/dashboard_ui'
TYPES = {'index.html': 'text/html', 'style.css': 'text/css', 'app.js': 'text/javascript', 'logo.svg': 'image/svg+xml'}   # the only fixed files the page may fetch; icons/ files are listed below
ICON_TYPES = {'.png': 'image/png', '.svg': 'image/svg+xml', '.gif': 'image/gif'}


def icons():
    """{name: file} for every icon file dropped in tools/dashboard_ui/icons/ (mods.png, star.svg, ...)."""
    return {p.stem: p.name for p in sorted((UI / 'icons').glob('*')) if p.suffix in ICON_TYPES and re.fullmatch(r'[a-z0-9-]+', p.stem)}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a): pass

    def send(self, body, kind='application/json', code=200):
        data = body if isinstance(body, bytes) else (body if isinstance(body, str) else json.dumps(body)).encode()
        self.send_response(code); self.send_header('Content-Type', kind + ('' if kind.startswith('image') else '; charset=utf-8')); self.send_header('Content-Length', str(len(data))); self.end_headers(); self.wfile.write(data)

    def trusted(self):   # no other website may drive this page: Host must be local, writes need the custom header
        host = self.headers.get('Host', '').split(':')[0]
        return host in ('127.0.0.1', 'localhost') and (self.command == 'GET' or self.headers.get('X-MP') == '1')

    def do_GET(self):
        if not self.trusted(): return self.send({'error': 'forbidden'}, code=403)
        url = urlparse(self.path); q = {k: v[0] for k, v in parse_qs(url.query).items()}
        g, p = q.get('game', ''), q.get('profile', '')
        if url.path == '/' or url.path.startswith('/ui/'):
            name = 'index.html' if url.path == '/' else url.path[4:]
            if name.startswith('icons/'):
                file = name[6:]; found = file in icons().values()
                return self.send((UI / 'icons' / file).read_bytes(), ICON_TYPES[Path(file).suffix]) if found else self.send({'error': 'not found'}, code=404)
            return self.send((UI / name).read_bytes(), TYPES[name]) if name in TYPES else self.send({'error': 'not found'}, code=404)
        if url.path == '/api/icons': return self.send(icons())
        if url.path == '/api/games': return self.send({'games': profiles(), 'running': sorted(running_games())})
        if url.path == '/api/settings': return self.send(load_settings())
        if url.path == '/api/mods': return self.send({'mods': mods(g, p)})
        if url.path == '/api/details': return self.send(details(g, p, q.get('pkg', '')))
        if url.path == '/api/problems': return self.send({'problems': problems(g, p)})
        if url.path == '/api/logs': return self.send({'logs': logs()})
        if url.path == '/api/backups': return self.send({'backups': backups()})
        if url.path == '/api/jobs':
            with LOCK: return self.send({'jobs': [dict(j) for j in HISTORY]})
        if url.path == '/api/job':
            with LOCK: job = dict(JOB, outdated=OUTDATED, shared=SHARED, running=sorted(running_games()))
            return self.send(job)
        if url.path == '/api/versions':
            if not NAME.match(q.get('pkg', '')) or '-' not in q['pkg']: return self.send({'error': 'not a Thunderstore package'})
            try: return self.send({'versions': versions(q['pkg'], g)})
            except Exception as error: return self.send({'error': f'Could not load versions ({error}). Thunderstore may be rate limiting; try again in a minute.'})
        if url.path == '/api/icon':
            base = profile_dir(g, p)
            icon = base / 'packages' / q.get('pkg', '') / 'icon.png' if base and NAME.match(q.get('pkg', '')) else None
            return self.send(icon.read_bytes(), 'image/png') if icon and icon.is_file() else self.send(b'', 'image/png', 404)
        if url.path == '/api/log':
            path = q.get('path', ''); return self.send('\n'.join(read_tail(path, 600)) if allowed(path) else 'not a log file this dashboard may read', 'text/plain')
        self.send({'error': 'not found'}, code=404)

    def do_POST(self):
        if not self.trusted(): return self.send({'error': 'forbidden'}, code=403)
        b = json.loads(self.rfile.read(int(self.headers.get('Content-Length', 0))) or b'{}')
        game, profile = b.get('game', ''), b.get('profile', '')
        if self.path == '/api/check':
            target = str(b.get('target', '')).strip()
            if not (target.isdigit() or os.path.isdir(target)): return self.send({'output': 'Enter a Steam app ID (digits) or an existing game folder.'})
            try:
                r = subprocess.run([str(ROOT / 'tools/metalport'), 'check', target], capture_output=True, text=True, timeout=240, cwd=ROOT)
                return self.send({'output': re.sub(r'\x1b\[[0-9;]*m', '', r.stdout + r.stderr)})
            except subprocess.TimeoutExpired:
                return self.send({'output': 'Took longer than 4 minutes. Run tools/metalport check in a terminal.'})
        base = base_dir(game)
        if not base: return self.send({'error': 'unknown game'})
        if self.path == '/api/import':
            name, code = str(b.get('name', '')), str(b.get('code', '')).strip()
            if not NAME.match(name) or name == 'default' or (base / 'profiles' / name).exists(): return self.send({'error': 'Pick a new name: letters, digits, dot, dash or underscore.'})
            if not CODE.fullmatch(code): return self.send({'error': 'That does not look like a modpack code.'})
            return self.send({'ok': start_job(f'Importing {name}', mp(game, 'default', 'import', name, code))})
        if not profile_dir(game, profile): return self.send({'error': 'unknown modpack'})
        if self.path == '/api/default':
            data = load_settings(); data['default'] = {'game': game, 'profile': profile}; save_settings(data); return self.send({'ok': True})
        if self.path == '/api/duplicate':
            name = str(b.get('name', '')); dst = base / 'profiles' / name
            if not NAME.match(name) or name == 'default' or dst.exists(): return self.send({'error': 'Pick a new name: letters, digits, dot, dash or underscore.'})
            def tidy(_):
                for junk in ('Player.log', 'Player.prev.log', 'Player.log.warmup', '.mp-share-code.json'): (dst / junk).unlink(missing_ok=True)
            return self.send({'ok': start_job(f'Duplicating {profile}', ['cp', '-cR', str(profile_dir(game, profile)), str(dst)], tidy)})
        if self.path == '/api/share':
            def keep(out):
                m = CODE.search(out)
                if m: SHARED[f'{game}/{profile}'] = m.group(0)
            return self.send({'ok': start_job(f'Sharing {profile}', mp(game, profile, 'share'), keep)})
        if self.path == '/api/launch':
            if game in running_games(): return self.send({'error': 'Already running'})
            return self.send({'ok': start_job('Launching', mp(game, profile, 'play', profile))})
        if game in running_games(): return self.send({'error': 'Close the game first: mods cannot change while it runs.'})
        if self.path == '/api/outdated':
            def keep(out): OUTDATED[f'{game}/{profile}'] = {m.group(1): m.group(3) for m in re.finditer(r'^(\S+) (\S+) → (\S+)$', out, re.M)}
            return self.send({'ok': start_job('Checking for updates', mp(game, profile, 'outdated'), keep)})
        if self.path == '/api/add':
            parsed = parse_ref(str(b.get('text', '')))
            if not parsed: return self.send({'error': 'Paste Author-Name, a thunderstore.io mod link, or an Install with App link.'})
            return self.send({'ok': start_job(f'Adding {parsed[0]}', mp(game, profile, 'add', parsed[0]))})
        if self.path == '/api/bulk':
            action, pkgs = b.get('action'), b.get('pkgs')
            if action not in ('enable', 'disable') or not isinstance(pkgs, list) or not 0 < len(pkgs) <= 200 or not all(isinstance(p, str) and NAME.match(p) for p in pkgs): return self.send({'error': 'bad request'})
            return self.send({'ok': start_job(f'{action.capitalize()} {len(pkgs)} mods', [mp(game, profile, action, p) for p in pkgs])})
        if self.path == '/api/mod':
            action, pkg, version = b.get('action'), b.get('pkg', ''), b.get('version') or ''
            if action not in ('enable', 'disable', 'update') or not NAME.match(pkg) or (version and not re.match(r'^[0-9][0-9A-Za-z.+-]*$', version)): return self.send({'error': 'bad request'})
            target = f'{pkg}-{version}' if version else pkg
            if action == 'update': OUTDATED.get(f'{game}/{profile}', {}).pop(pkg, None)
            return self.send({'ok': start_job(f'{action.capitalize()} {pkg}', mp(game, profile, action, target))})
        self.send({'error': 'not found'}, code=404)


def main():
    ap = argparse.ArgumentParser(); ap.add_argument('--port', type=int, default=8765); ap.add_argument('--no-open', action='store_true'); ap.add_argument('--install-url'); a = ap.parse_args()
    if a.install_url: sys.exit(install_url(a.install_url))
    server = ThreadingHTTPServer(('127.0.0.1', a.port), Handler); url = f'http://127.0.0.1:{a.port}/'
    print('metalport dashboard:', url, '(Ctrl-C to stop)')
    if not a.no_open: threading.Timer(0.5, webbrowser.open, [url]).start()
    try: server.serve_forever()
    except KeyboardInterrupt: pass


if __name__ == '__main__':
    main()
