#!/usr/bin/env python3
"""A tiny local dashboard: what you've built, whether it runs, what the logs say, mod profiles, backups, and a compatibility check.
usage: tools/dashboard.py [--port 8765] [--no-open]     (stdlib only; serves 127.0.0.1 and runs only `metalport check` on request)"""
import argparse, glob, json, os, plistlib, re, subprocess, sys, threading, webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parent.parent
HOME = Path.home()
LOGS = HOME / 'Library/Logs/metalport'
SUPPORT = HOME / 'Library/Application Support/metalport'
# (pattern, what it means, what to do). Only things this project has actually hit.
HINTS = [
    (r'DllNotFoundException: (\S+)', 'A Windows-only native plugin has no Mac version', 'tools/natives.py has stand-ins for Steam, Discord and voice'),
    (r'Desired shader compiler platform 14 is not available', 'A mod or game bundle ships a shader with no Metal version (magenta)', 'tools/patch_mod_bundles.py <plugins dir>'),
    (r'NetworkConfig mismatch', 'A joining player has a different mod list or mod versions', 'compare mod lists; networked mods must match exactly'),
    (r'same key has already been added', 'The host is stuck approving a join and retries forever', 'restart the lobby'),
    (r'_deltas cannot be null', 'A CSync-based mod breaks joining on Mac', 'disable Lategame Upgrades, Peeper, Wheelbarrow and test'),
    (r'Unhandled RPC exception', 'A mod network handler threw (DawnLib moon loading showed this)', 'disable the mod named in the stack trace'),
    (r'because of process filters', 'A mod is skipped: it only starts for "Lethal Company.exe"', 'harmless, but the mod does nothing on Mac'),
    (r'Voice Error', 'Voice chat preprocessing is failing', 'tools/natives.py --app <app> --dissonance'),
    (r'FixPluginTypesSerialization\] System\.TypeInitializationException', 'The serialization helper mod cannot run on Mac; mod data in bundles may load empty', 'see docs/ROADMAP.md'),
]


def apps():
    found = []
    for pattern in (ROOT / 'ports/*.app', ROOT / 'ports/*/*.app', Path('/Applications/*.app'), HOME / 'Applications/*.app'):
        for path in sorted(glob.glob(str(pattern))):
            try: info = plistlib.loads((Path(path) / 'Contents/Info.plist').read_bytes())
            except Exception: continue        # any unreadable or malformed Info.plist of some other app
            if 'MetalportSteamAppID' in info:
                real = [f for f in os.listdir(Path(path) / 'Contents/MacOS') if f != 'launch']     # CFBundleExecutable is the launcher script; the game binary names the log
                found.append({'path': path, 'appid': str(info['MetalportSteamAppID']), 'bundle': info.get('CFBundleIdentifier'), 'exe': real[0] if real else info.get('CFBundleExecutable'), 'mtime': os.path.getmtime(path)})
    return found


def game_log(exe):
    files = [f for f in glob.glob(str(LOGS / f'{exe}*.log')) if not re.search(r'\.(prev|opus|warmup)', f)]
    return max(files, key=os.path.getmtime) if files else None


def read_tail(path, lines=400):
    try:
        with open(path, 'rb') as f:
            f.seek(0, 2); size = f.tell(); f.seek(max(0, size - 2_000_000))
            return f.read().decode(errors='replace').splitlines()[-lines:]
    except OSError:
        return []


def head_match(path, pattern, limit=600_000):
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


def games():
    running = subprocess.run(['ps', '-axo', 'command='], capture_output=True, text=True).stdout
    built = apps(); out = []
    for spec in sorted(glob.glob(str(ROOT / 'games/*.json'))):
        g = json.load(open(spec)); appid = str(g.get('steam_appid', ''))
        mine = [dict(a) for a in built if a['appid'] == appid]
        for a in mine: a['running'] = f"{a['path']}/Contents/MacOS" in running
        owner = max(mine, key=lambda a: (a['running'], a['mtime']), default=None)     # apps share one log per binary name: the live or newest app owns it
        for a in mine:
            log = game_log(a['exe'] or '') if a is owner else None; a['log'] = log
            a['version'] = head_match(log, r'VERSION: (\S+)') if log else None
            a['problems'] = scan(log)
        depot = g.get('windows_depot', {})
        out.append({'name': g.get('name'), 'appid': appid, 'status': g.get('status'), 'recorded': depot.get('game_version') or g.get('supported_versions'),
                    'manifest': depot.get('manifest'), 'apps': mine})
    return out


def profiles():
    out = []
    for base in sorted(glob.glob(str(SUPPORT / 'mods/*'))):
        for prof in [Path(base)] + sorted(Path(base, 'profiles').glob('*')):
            plugins = prof / 'BepInEx/plugins'
            if not plugins.is_dir(): continue
            on = [p.name for p in plugins.iterdir() if p.is_dir()]
            off = [p.parent.name for p in (prof / 'packages').glob('*/disabled')]
            log = prof / 'BepInEx/LogOutput.log'
            out.append({'game': Path(base).name, 'profile': 'default' if prof == Path(base) else prof.name, 'enabled': len(on), 'disabled': sorted(off),
                        'log': str(log) if log.exists() else None, 'player_log': str(prof / 'Player.log') if (prof / 'Player.log').exists() else None,
                        'problems': scan(str(log)) if log.exists() else []})
    return out


def logs():
    files = sorted(glob.glob(str(LOGS / '*.log')), key=os.path.getmtime, reverse=True)[:14]
    return [{'path': f, 'size': os.path.getsize(f), 'mtime': os.path.getmtime(f)} for f in files]


def backups():
    d = SUPPORT / 'backups'
    return [{'name': p.name, 'mtime': p.stat().st_mtime} for p in sorted(d.glob('*'), key=lambda p: p.stat().st_mtime, reverse=True)[:12]] if d.is_dir() else []


def allowed(path):
    p = Path(path).resolve()
    return any(str(p).startswith(str(r.resolve())) for r in (LOGS, SUPPORT / 'mods')) and p.suffix in ('.log', '.txt')


PAGE = """<!doctype html><meta charset=utf-8><title>metalport</title>
<style>body{font:14px system-ui;background:#14161a;color:#d8dde6;margin:0;padding:18px 24px}h1{font-size:18px}h2{font-size:13px;text-transform:uppercase;letter-spacing:.08em;color:#8b94a5;margin:22px 0 8px}
.card{background:#1d2026;border:1px solid #2b303a;border-radius:8px;padding:10px 14px;margin:6px 0}.row{display:flex;gap:14px;flex-wrap:wrap;align-items:baseline}.dim{color:#8b94a5}
.ok{color:#5fd38d}.warn{color:#f0b429}.bad{color:#ff6b6b}code{background:#272b33;padding:1px 5px;border-radius:4px}a{color:#7cb4ff;cursor:pointer}
pre{background:#0f1115;border:1px solid #2b303a;border-radius:8px;padding:10px;max-height:340px;overflow:auto;font-size:12px;white-space:pre-wrap}.e{color:#ff6b6b}.w{color:#f0b429}
input{background:#0f1115;color:#d8dde6;border:1px solid #2b303a;border-radius:6px;padding:6px 8px;width:420px}button{background:#2b6cb0;color:#fff;border:0;border-radius:6px;padding:6px 12px;cursor:pointer}</style>
<h1>metalport <span class=dim id=t></span></h1><div id=main>loading…</div>
<h2>Is this game compatible?</h2><div class=card><input id=target placeholder="Steam app ID or a Windows game folder"> <button onclick=check()>Check</button><pre id=checkout style="display:none"></pre></div>
<h2>Log</h2><pre id=log>click a log below</pre>
<script>
const ago=t=>{const s=Math.round(Date.now()/1000-t);return s<90?s+' s ago':s<5400?Math.round(s/60)+' min ago':s<172800?Math.round(s/3600)+' h ago':Math.round(s/86400)+' d ago'};
const esc=s=>String(s).replace(/[&<>]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;'}[c]));
const probs=p=>p.length?p.map(x=>`<div class=warn>⚠ ${x.count}× ${esc(x.meaning)} ${x.sample?`<code>${esc(x.sample)}</code>`:''}<span class=dim> — ${esc(x.action)}</span></div>`).join(''):'<div class="ok dim">no known problems in the log</div>';
async function load(){const d=await (await fetch('/api/status')).json();
 let h='<h2>Games and apps</h2>';
 for(const g of d.games){h+=`<div class=card><div class=row><b>${esc(g.name)}</b><span class=dim>Steam ${g.appid}</span><span class=dim>port verified for: ${esc(g.recorded||'?')}</span></div><div class=dim>${esc(g.status||'')}</div>`;
  if(!g.apps.length)h+='<div class=dim>no built app found</div>';
  for(const a of g.apps)h+=`<div style="margin-top:8px"><div class=row><span class="${a.running?'ok':'dim'}">${a.running?'● running':'○ stopped'}</span><code>${esc(a.path.replace(/.*\\/(ports|Applications)/,'$1'))}</code><span>version <b>${esc(a.version||'?')}</b></span><span class=dim>built ${ago(a.mtime)}</span>${a.log?`<a onclick="showLog('${esc(a.log)}')">log</a>`:''}</div>${probs(a.problems)}</div>`;
  h+='</div>'}
 h+='<h2>Mod profiles</h2>';
 for(const p of d.profiles)h+=`<div class=card><div class=row><b>${esc(p.profile)}</b><span class=dim>${esc(p.game)}</span><span>${p.enabled} enabled</span><span class=warn>${p.disabled.length} disabled</span>${p.log?`<a onclick="showLog('${esc(p.log)}')">mod log</a>`:''}${p.player_log?`<a onclick="showLog('${esc(p.player_log)}')">game log</a>`:''}</div>${p.disabled.length?`<div class=dim>disabled: ${esc(p.disabled.join(', '))}</div>`:''}${probs(p.problems)}</div>`;
 h+='<h2>Recent build and game logs</h2><div class=card>'+d.logs.map(l=>`<div><a onclick="showLog('${esc(l.path)}')">${esc(l.path.split('/').pop())}</a> <span class=dim>${(l.size/1024).toFixed(0)} KB · ${ago(l.mtime)}</span></div>`).join('')+'</div>';
 h+='<h2>Backups</h2><div class="card dim">'+d.backups.map(b=>`<div>${esc(b.name)} · ${ago(b.mtime)}</div>`).join('')+'</div>';
 document.getElementById('main').innerHTML=h;document.getElementById('t').textContent='updated '+new Date().toLocaleTimeString()}
async function showLog(p){const r=await (await fetch('/api/log?path='+encodeURIComponent(p))).text();
 document.getElementById('log').innerHTML=esc(r).split('\\n').map(l=>/error|exception|failed/i.test(l)?`<span class=e>${l}</span>`:/warn/i.test(l)?`<span class=w>${l}</span>`:l).join('\\n');document.getElementById('log').scrollIntoView()}
async function check(){const o=document.getElementById('checkout');o.style.display='block';o.textContent='checking… (up to a minute)';
 const r=await fetch('/api/check',{method:'POST',body:JSON.stringify({target:document.getElementById('target').value})});o.textContent=await r.text()}
load();setInterval(load,6000);
</script>"""


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a): pass

    def send(self, body, kind='application/json', code=200):
        data = body.encode() if isinstance(body, str) else body
        self.send_response(code); self.send_header('Content-Type', kind + '; charset=utf-8'); self.send_header('Content-Length', str(len(data))); self.end_headers(); self.wfile.write(data)

    def do_GET(self):
        url = urlparse(self.path)
        if url.path == '/': return self.send(PAGE, 'text/html')
        if url.path == '/api/status': return self.send(json.dumps({'games': games(), 'profiles': profiles(), 'logs': logs(), 'backups': backups()}))
        if url.path == '/api/log':
            path = parse_qs(url.query).get('path', [''])[0]
            return self.send('\n'.join(read_tail(path, 600)) if allowed(path) else 'not a log file this dashboard may read', 'text/plain')
        self.send('not found', 'text/plain', 404)

    def do_POST(self):
        if self.path != '/api/check': return self.send('not found', 'text/plain', 404)
        target = str(json.loads(self.rfile.read(int(self.headers.get('Content-Length', 0))) or b'{}').get('target', '')).strip()
        if not (target.isdigit() or os.path.isdir(target)): return self.send('Enter a Steam app ID (digits) or an existing game folder.', 'text/plain')
        try:
            r = subprocess.run([str(ROOT / 'tools/metalport'), 'check', target], capture_output=True, text=True, timeout=240, cwd=ROOT)
            self.send(re.sub(r'\x1b\[[0-9;]*m', '', r.stdout + r.stderr), 'text/plain')
        except subprocess.TimeoutExpired:
            self.send('The check took longer than 4 minutes. Run tools/metalport check in a terminal.', 'text/plain')


def main():
    ap = argparse.ArgumentParser(); ap.add_argument('--port', type=int, default=8765); ap.add_argument('--no-open', action='store_true'); a = ap.parse_args()
    server = ThreadingHTTPServer(('127.0.0.1', a.port), Handler); url = f'http://127.0.0.1:{a.port}/'
    print('metalport dashboard:', url, '(Ctrl-C to stop)')
    if not a.no_open: threading.Timer(0.5, webbrowser.open, [url]).start()
    try: server.serve_forever()
    except KeyboardInterrupt: pass


if __name__ == '__main__':
    main()
