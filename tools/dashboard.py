#!/usr/bin/env python3
"""A small local mod manager for your native Mac ports (stdlib only, serves 127.0.0.1): profiles, mod icons, enable/disable, update or pick a
version, launch, plus problems found in logs, logs, backups and a compatibility check. Changes go through tools/mp-mods.
usage: tools/dashboard.py [--port 8765] [--no-open]"""
import argparse, glob, json, os, re, subprocess, threading, webbrowser
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parent.parent
HOME = Path.home()
LOGS = HOME / 'Library/Logs/metalport'
SUPPORT = HOME / 'Library/Application Support/metalport'
GAMES = {'local.port.lethalcompany.metal': ('lc', 'Lethal Company', 'LethalCompany'), 'local.repo.port': ('repo', 'R.E.P.O.', 'REPO')}   # bundle id -> mp-mods key, title, binary
NAME = re.compile(r'^[A-Za-z0-9._-]+$')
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


def profiles():
    out = []
    for bundle, (key, title, exe) in GAMES.items():
        base = SUPPORT / 'mods' / bundle
        if not base.is_dir(): continue
        entries = [('default', base)] + [(p.name, p) for p in sorted((base / 'profiles').glob('*'))]
        listed = [(n, p) for n, p in entries if (p / 'BepInEx').is_dir()]
        newest = max(listed, key=lambda e: (e[1] / 'BepInEx/LogOutput.log').stat().st_mtime if (e[1] / 'BepInEx/LogOutput.log').exists() else 0, default=(None, None))[0]
        out.append({'game': key, 'title': title, 'exe': exe, 'version': head_match(game_log(exe), r'VERSION: (\S+)'), 'recent': newest,
                    'profiles': [{'name': n, 'count': sum(1 for _ in (p / 'packages').glob('*/manifest.json'))} for n, p in listed]})
    return out


def profile_dir(game, profile):
    for bundle, (key, _, _) in GAMES.items():
        if key == game:
            base = SUPPORT / 'mods' / bundle
            path = base if profile == 'default' else base / 'profiles' / profile
            if NAME.match(profile) and path.is_dir(): return path
    return None


def mods(game, profile):
    path = profile_dir(game, profile)
    if not path or not (path / 'packages').is_dir(): return []
    out = []
    for pkg in sorted((path / 'packages').iterdir(), key=lambda p: p.name.lower()):
        try: m = json.load(open(pkg / 'manifest.json'))
        except (OSError, ValueError): continue
        author = m.get('namespace') or (pkg.name.split('-')[0] if '-' in pkg.name else '')        # some manifests lack "namespace"; the folder is Author-Name
        out.append({'id': pkg.name, 'name': m.get('name', pkg.name), 'author': author, 'version': m.get('version_number', ''), 'desc': (m.get('description') or '')[:140],
                    'enabled': not (pkg / 'disabled').is_dir(), 'icon': (pkg / 'icon.png').is_file(), 'online': '-' in pkg.name})
    return out


JOB = {'id': 0, 'label': '', 'state': 'idle', 'output': ''}
LOCK = threading.Lock()
OUTDATED = {}


def mp(game, profile, *cmd):
    return [str(ROOT / 'tools/mp-mods'), '--game', game] + ([] if profile == 'default' else ['--profile', profile]) + list(cmd)


def start_job(label, argv, after=None):
    with LOCK:
        if JOB['state'] == 'running': return False
        JOB.update(id=JOB['id'] + 1, label=label, state='running', output='')

    def work():
        try:
            r = subprocess.run(argv, capture_output=True, text=True, timeout=1800, cwd=ROOT)
            out = re.sub(r'\x1b\[[0-9;]*m', '', r.stdout + r.stderr); ok = r.returncode == 0
            if ok and after: after(out)
        except Exception as error:
            out, ok = str(error), False
        with LOCK: JOB.update(state='done' if ok else 'failed', output=out[-4000:])
    threading.Thread(target=work, daemon=True).start()
    return True


COMMUNITY = {'lc': 'lethal-company', 'repo': 'repo'}


def versions(pkg, game):
    # ponytail: the JSON API only returns the latest version, so read the package's /versions/ page; it breaks if Thunderstore changes that page.
    namespace, _, name = pkg.partition('-')
    request = urllib.request.Request(f'https://thunderstore.io/c/{COMMUNITY.get(game, "lethal-company")}/p/{namespace}/{name}/versions/', headers={'User-Agent': 'Mozilla/5.0 metalport-dashboard'})
    with urllib.request.urlopen(request, timeout=20) as r: html = r.read().decode(errors='replace')
    found = {v for v in re.findall(r'/v/(\d+\.\d+\.\d+(?:\.\d+)?)/', html)}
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


PAGE = r"""<!doctype html><meta charset=utf-8><title>metalport</title><meta name=viewport content="width=device-width,initial-scale=1">
<style>
:root{--bg:#14151b;--side:#0e0f14;--card:#1b1d26;--line:#262935;--tx:#e4e7ee;--dim:#8a90a2;--green:#34d399;--blue:#5b9dff;--amber:#fbbf24;--red:#f87171}
*{box-sizing:border-box}body{margin:0;font:14px/1.4 system-ui,sans-serif;background:var(--bg);color:var(--tx);display:flex;height:100vh}
aside{width:230px;background:var(--side);border-right:1px solid var(--line);padding:16px 10px;overflow:auto;flex:none}
.logo{font-weight:700;letter-spacing:.04em;padding:0 8px 14px}.g{margin:10px 0 2px;padding:0 8px;display:flex;align-items:center;gap:8px;color:var(--dim);font-size:12px;text-transform:uppercase;letter-spacing:.08em}
.dot{width:8px;height:8px;border-radius:50%;background:#444}.dot.on{background:var(--green)}.p{padding:7px 10px;border-radius:7px;cursor:pointer;display:flex;justify-content:space-between}.p:hover{background:#171922}.p.sel{background:#202431}.p small{color:var(--dim)}
main{flex:1;display:flex;flex-direction:column;min-width:0}header{padding:14px 22px;border-bottom:1px solid var(--line);display:flex;gap:14px;align-items:center;flex-wrap:wrap}
h1{font-size:18px;margin:0;font-weight:650}.sub{color:var(--dim)}.sp{flex:1}
input.s{background:var(--card);border:1px solid var(--line);color:var(--tx);border-radius:8px;padding:8px 12px;width:240px}
button{background:var(--card);color:var(--tx);border:1px solid var(--line);border-radius:8px;padding:8px 14px;cursor:pointer;font:inherit}button:hover{border-color:#3a3f52}
button.go{background:var(--green);color:#06281b;border:0;font-weight:650}button.go:disabled{background:#2a2d38;color:#777}button.up{background:#16233a;border-color:#244a85;color:var(--blue);padding:5px 10px}
nav{display:flex;gap:4px;padding:0 22px;border-bottom:1px solid var(--line)}nav a{padding:10px 14px;color:var(--dim);cursor:pointer;border-bottom:2px solid transparent}nav a.on{color:var(--tx);border-color:var(--green)}
.chips{display:flex;gap:6px;padding:12px 22px 4px}.chip{padding:4px 12px;border-radius:99px;background:var(--card);color:var(--dim);cursor:pointer;font-size:13px}.chip.on{background:#25303f;color:var(--tx)}
.list{overflow:auto;padding:6px 22px 80px;flex:1}.banner{margin:12px 22px 0;background:#3a2d0c;color:var(--amber);border-radius:8px;padding:8px 14px}
.mod{display:flex;align-items:center;gap:14px;background:var(--card);border:1px solid var(--line);border-radius:10px;padding:10px 14px;margin:8px 0}.mod.off{opacity:.5}
.mod img,.ph{width:52px;height:52px;border-radius:8px;flex:none;background:#262935;object-fit:cover}.meta{flex:1;min-width:0}.meta b{font-weight:600}.by{color:var(--dim);margin-left:8px;font-size:13px}
.desc{color:var(--dim);font-size:13px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}.ver{color:var(--dim);font-variant-numeric:tabular-nums;min-width:56px;text-align:right}
.sw{position:relative;width:42px;height:24px;flex:none}.sw input{opacity:0;position:absolute;inset:0;cursor:pointer;z-index:1}.sw i{position:absolute;inset:0;background:#3a3f52;border-radius:99px;transition:.15s}
.sw i:after{content:"";position:absolute;left:3px;top:3px;width:18px;height:18px;border-radius:50%;background:#fff;transition:.15s}.sw input:checked+i{background:var(--green)}.sw input:checked+i:after{left:21px}
.more{padding:4px 10px}.row{display:flex;align-items:center;gap:12px;background:var(--card);border:1px solid var(--line);border-radius:10px;padding:10px 14px;margin:8px 0}.row .n{flex:1}.dim{color:var(--dim)}.warn{color:var(--amber)}
pre{background:#0d0e13;border:1px solid var(--line);border-radius:10px;padding:12px;overflow:auto;font-size:12px;white-space:pre-wrap;max-height:60vh}.e{color:var(--red)}.w{color:var(--amber)}a.l{color:var(--blue);cursor:pointer}
#job{position:fixed;right:18px;bottom:18px;background:var(--card);border:1px solid var(--line);border-radius:10px;padding:10px 14px;max-width:420px;display:none;box-shadow:0 8px 30px #0008}#job pre{max-height:180px;margin:8px 0 0}
#modal{position:fixed;inset:0;background:#000a;display:none;align-items:center;justify-content:center}#modal div{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:18px;min-width:300px}select{background:var(--bg);color:var(--tx);border:1px solid var(--line);border-radius:8px;padding:8px;width:100%;margin:10px 0}
.empty{color:var(--dim);padding:40px;text-align:center}
</style>
<aside><div class=logo>metalport</div><div id=side></div></aside>
<main><header><div><h1 id=title>…</h1><div class=sub id=sub></div></div><div class=sp></div><input class=s id=q placeholder="Search mods" oninput="S.q=this.value;draw()"><button id=chk onclick=checkUpdates()>Check updates</button><button class=go id=play onclick=launch()>Launch</button></header>
<nav id=tabs></nav><div id=banner></div><div class=chips id=chips></div><div class=list id=body></div></main>
<div id=job></div><div id=modal onclick="if(event.target==this)this.style.display='none'"><div id=mbox></div></div>
<script>
const S={games:[],game:null,profile:null,mods:[],out:{},tab:'mods',filter:'all',q:'',running:[],job:{id:0}};
const esc=s=>String(s??'').replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
const ago=t=>{const s=Math.round(Date.now()/1000-t);return s<90?s+' s ago':s<5400?Math.round(s/60)+' min ago':s<172800?Math.round(s/3600)+' h ago':Math.round(s/86400)+' d ago'};
const api=p=>fetch(p).then(r=>r.json());
const post=(p,b)=>fetch(p,{method:'POST',headers:{'X-MP':'1'},body:JSON.stringify(b)}).then(r=>r.json());
async function boot(){const d=await api('/api/games');S.games=d.games;S.running=d.running;
 if(!S.game&&S.games.length){const g=S.games[0];S.game=g.game;S.profile=g.recent||(g.profiles[0]||{name:'default'}).name}
 side();await loadMods();}
function side(){document.getElementById('side').innerHTML=S.games.map(g=>`<div class=g><span class="dot ${S.running.includes(g.game)?'on':''}"></span>${esc(g.title)} <span style="margin-left:auto;text-transform:none;letter-spacing:0">${esc(g.version||'')}</span></div>`+
 g.profiles.map(p=>`<div class="p ${g.game==S.game&&p.name==S.profile?'sel':''}" onclick="pick('${g.game}','${esc(p.name)}')"><span>${esc(p.name)}</span><small>${p.count}</small></div>`).join('')).join('')}
async function pick(g,p){S.game=g;S.profile=p;S.out={};side();await loadMods()}
async function loadMods(){const d=await api(`/api/mods?game=${S.game}&profile=${encodeURIComponent(S.profile)}`);S.mods=d.mods;draw()}
function draw(){const g=S.games.find(x=>x.game==S.game);if(!g)return;const on=S.mods.filter(m=>m.enabled).length;
 document.getElementById('title').textContent=S.profile;document.getElementById('sub').textContent=`${g.title} · ${on} of ${S.mods.length} enabled`;
 const run=S.running.includes(S.game);const pl=document.getElementById('play');pl.disabled=run;pl.textContent=run?'Running':'Launch';
 document.getElementById('banner').innerHTML=run?'<div class=banner>The game is running. Close it to change mods.</div>':'';
 document.getElementById('tabs').innerHTML=['mods','problems','logs','check','backups'].map(t=>`<a class="${S.tab==t?'on':''}" onclick="S.tab='${t}';draw()">${t[0].toUpperCase()+t.slice(1)}</a>`).join('');
 document.getElementById('chips').style.display=S.tab=='mods'?'flex':'none';
 document.getElementById('chips').innerHTML=[['all','All'],['on','Enabled'],['off','Disabled'],['upd','Updates '+Object.keys(S.out).length]].map(([k,l])=>`<span class="chip ${S.filter==k?'on':''}" onclick="S.filter='${k}';draw()">${l}</span>`).join('');
 document.getElementById('q').style.display=S.tab=='mods'?'':'none';document.getElementById('chk').style.display=S.tab=='mods'?'':'none';
 ({mods,problems,logs,check,backups})[S.tab]()}
function mods(){let l=S.mods.filter(m=>(m.name+m.author).toLowerCase().includes(S.q.toLowerCase())&&(S.filter=='all'||(S.filter=='on'&&m.enabled)||(S.filter=='off'&&!m.enabled)||(S.filter=='upd'&&S.out[m.id])));
 document.getElementById('body').innerHTML=l.map(m=>`<div class="mod ${m.enabled?'':'off'}">${m.icon?`<img loading=lazy src="/api/icon?game=${S.game}&profile=${encodeURIComponent(S.profile)}&pkg=${encodeURIComponent(m.id)}">`:'<div class=ph></div>'}
 <div class=meta><b>${esc(m.name)}</b><span class=by>${esc(m.author)}</span><div class=desc>${esc(m.desc)}</div></div><span class=ver>${esc(m.version)}</span>
 ${S.out[m.id]?`<button class=up onclick="doMod('update','${m.id}')">↑ ${esc(S.out[m.id])}</button>`:''}${m.online?`<button class=more onclick="versions('${m.id}')">⋯</button>`:''}
 <label class=sw><input type=checkbox ${m.enabled?'checked':''} onchange="doMod(this.checked?'enable':'disable','${m.id}')"><i></i></label></div>`).join('')||'<div class=empty>No mods here</div>'}
async function problems(){const d=await api(`/api/problems?game=${S.game}&profile=${encodeURIComponent(S.profile)}`);
 document.getElementById('body').innerHTML=d.problems.map(p=>`<div class=row><span class=warn style="min-width:34px">${p.count}×</span><div class=n>${esc(p.meaning)} ${p.sample?`<code>${esc(p.sample)}</code>`:''}<div class=dim>${esc(p.action)}</div></div></div>`).join('')||'<div class=empty>No known problems in the logs</div>'}
async function logs(){const d=await api('/api/logs');document.getElementById('body').innerHTML=d.logs.map(l=>`<div class=row><a class="l n" onclick="showLog('${esc(l.path)}')">${esc(l.name)}</a><span class=dim>${(l.size/1024).toFixed(0)} KB · ${ago(l.mtime)}</span></div>`).join('')+'<pre id=lv style="display:none"></pre>'}
async function showLog(p){const t=await fetch('/api/log?path='+encodeURIComponent(p)).then(r=>r.text());const v=document.getElementById('lv');v.style.display='block';
 v.innerHTML=esc(t).split('\n').map(x=>/error|exception|failed/i.test(x)?`<span class=e>${x}</span>`:/warn/i.test(x)?`<span class=w>${x}</span>`:x).join('\n');v.scrollIntoView()}
function check(){document.getElementById('body').innerHTML='<div class=row><input class=s style="flex:1" id=target placeholder="Steam app ID or Windows game folder"><button class=go onclick=runCheck()>Check</button></div><pre id=co style="display:none"></pre>'}
async function runCheck(){const o=document.getElementById('co');o.style.display='block';o.textContent='checking…';const r=await post('/api/check',{target:document.getElementById('target').value});o.textContent=r.output}
async function backups(){const d=await api('/api/backups');document.getElementById('body').innerHTML=d.backups.map(b=>`<div class=row><span class=n>${esc(b.name)}</span><span class=dim>${ago(b.mtime)}</span></div>`).join('')||'<div class=empty>No backups yet</div>'}
async function doMod(action,pkg,version){const r=await post('/api/mod',{game:S.game,profile:S.profile,action,pkg,version});if(r.error){alert(r.error);await loadMods();return}pollJob()}
async function versions(pkg){const m=document.getElementById('modal'),b=document.getElementById('mbox');m.style.display='flex';b.innerHTML='<div class=dim>Loading versions…</div>';
 const r=await api('/api/versions?game='+S.game+'&pkg='+encodeURIComponent(pkg));if(r.error){b.innerHTML=`<div class=warn>${esc(r.error)}</div>`;return}
 const cur=S.mods.find(x=>x.id==pkg).version;b.innerHTML=`<b>${esc(pkg)}</b><div class=dim>installed ${esc(cur)}</div><select id=vs>${r.versions.map(v=>`<option ${v==cur?'selected':''}>${v}</option>`).join('')}</select><button class=go onclick="document.getElementById('modal').style.display='none';doMod('update','${pkg}',document.getElementById('vs').value)">Install this version</button>`}
async function checkUpdates(){const r=await post('/api/outdated',{game:S.game,profile:S.profile});if(r.error)alert(r.error);else pollJob()}
async function launch(){const r=await post('/api/launch',{game:S.game,profile:S.profile});if(r.error)alert(r.error);else pollJob()}
let timer;async function pollJob(){const j=await api('/api/job');const el=document.getElementById('job');S.running=j.running;
 if(j.state=='idle'){el.style.display='none';return}
 el.style.display='block';el.innerHTML=`<b>${j.state=='running'?'⏳ ':j.state=='done'?'✓ ':'✗ '}${esc(j.label)}</b>${j.output?`<pre>${esc(j.output)}</pre>`:''}${j.state!='running'?'<div style="text-align:right;margin-top:6px"><a class=l onclick="document.getElementById(\'job\').style.display=\'none\'">dismiss</a></div>':''}`;
 if(j.state=='running'){clearTimeout(timer);timer=setTimeout(pollJob,1200)}else if(j.id!=S.job.id){S.job=j;S.out=(j.outdated||{})[S.game+'/'+S.profile]||S.out;await loadMods()}}
boot();setInterval(async()=>{const d=await api('/api/games');S.running=d.running;side();draw()},8000);
</script>"""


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
        if url.path == '/': return self.send(PAGE, 'text/html')
        if url.path == '/api/games': return self.send({'games': profiles(), 'running': sorted(running_games())})
        if url.path == '/api/mods': return self.send({'mods': mods(q.get('game', ''), q.get('profile', ''))})
        if url.path == '/api/problems': return self.send({'problems': problems(q.get('game', ''), q.get('profile', ''))})
        if url.path == '/api/logs': return self.send({'logs': logs()})
        if url.path == '/api/backups': return self.send({'backups': backups()})
        if url.path == '/api/job':
            with LOCK: job = dict(JOB, outdated=OUTDATED, running=sorted(running_games()))
            return self.send(job)
        if url.path == '/api/versions':
            if not NAME.match(q.get('pkg', '')) or '-' not in q['pkg']: return self.send({'error': 'not a Thunderstore package'})
            try: return self.send({'versions': versions(q['pkg'], q.get('game', ''))})
            except Exception as error: return self.send({'error': f'Could not load versions ({error}). Thunderstore may be rate limiting; try again in a minute.'})
        if url.path == '/api/icon':
            base = profile_dir(q.get('game', ''), q.get('profile', ''))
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
        if not profile_dir(game, profile): return self.send({'error': 'unknown game or profile'})
        if self.path == '/api/launch':
            if game in running_games(): return self.send({'error': 'Already running'})
            return self.send({'ok': start_job('Launching', mp(game, profile, 'play', profile))})
        if game in running_games(): return self.send({'error': 'Close the game first: mods cannot change while it runs.'})
        if self.path == '/api/outdated':
            def keep(out): OUTDATED[f'{game}/{profile}'] = {m.group(1): m.group(3) for m in re.finditer(r'^(\S+) (\S+) → (\S+)$', out, re.M)}
            return self.send({'ok': start_job('Checking for updates', mp(game, profile, 'outdated'), keep)})
        if self.path == '/api/mod':
            action, pkg, version = b.get('action'), b.get('pkg', ''), b.get('version') or ''
            if action not in ('enable', 'disable', 'update') or not NAME.match(pkg) or (version and not re.match(r'^[0-9][0-9A-Za-z.+-]*$', version)): return self.send({'error': 'bad request'})
            target = f'{pkg}-{version}' if version else pkg
            if action == 'update': OUTDATED.get(f'{game}/{profile}', {}).pop(pkg, None)
            return self.send({'ok': start_job(f'{action.capitalize()} {pkg}', mp(game, profile, action, target))})
        self.send({'error': 'not found'}, code=404)


def main():
    ap = argparse.ArgumentParser(); ap.add_argument('--port', type=int, default=8765); ap.add_argument('--no-open', action='store_true'); a = ap.parse_args()
    server = ThreadingHTTPServer(('127.0.0.1', a.port), Handler); url = f'http://127.0.0.1:{a.port}/'
    print('metalport dashboard:', url, '(Ctrl-C to stop)')
    if not a.no_open: threading.Timer(0.5, webbrowser.open, [url]).start()
    try: server.serve_forever()
    except KeyboardInterrupt: pass


if __name__ == '__main__':
    main()
