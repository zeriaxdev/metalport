#!/usr/bin/env python3
"""A small local mod manager for your native Mac ports (stdlib only, serves 127.0.0.1): modpacks (profiles) with mod icons and info,
enable/disable, update or pick a version, launch, duplicate, share and import modpack codes, and tools (compatibility check, logs, backups).
Changes go through tools/mp-mods. usage: tools/dashboard.py [--port 8765] [--no-open]"""
import argparse, glob, json, os, re, shutil, subprocess, threading, webbrowser
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parent.parent
HOME = Path.home()
LOGS = HOME / 'Library/Logs/metalport'
SUPPORT = HOME / 'Library/Application Support/metalport'
GAMES = {'local.port.lethalcompany.metal': ('lc', 'Lethal Company', 'LethalCompany'), 'local.repo.port': ('repo', 'R.E.P.O.', 'REPO')}   # bundle id -> mp-mods key, title, binary
COMMUNITY = {'lc': 'lethal-company', 'repo': 'repo'}
NAME = re.compile(r'^[A-Za-z0-9._-]+$')
CODE = re.compile(r'[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}')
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


def base_dir(game):
    return next((SUPPORT / 'mods' / bundle for bundle, (key, _, _) in GAMES.items() if key == game), None)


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
    base = base_dir(game)
    if not base or not NAME.match(profile): return None
    path = base if profile == 'default' else base / 'profiles' / profile
    return path if path.is_dir() else None


def mods(game, profile):
    path = profile_dir(game, profile)
    if not path or not (path / 'packages').is_dir(): return []
    out = []
    for pkg in sorted((path / 'packages').iterdir(), key=lambda p: p.name.lower()):
        try: m = json.load(open(pkg / 'manifest.json'))
        except (OSError, ValueError): continue
        author = m.get('namespace') or (pkg.name.split('-')[0] if '-' in pkg.name else '')        # some manifests lack "namespace"; the folder is Author-Name
        deps = [re.sub(r'-\d+(\.\d+)*$', '', d) for d in m.get('dependencies', []) if isinstance(d, str)]
        out.append({'id': pkg.name, 'name': m.get('name', pkg.name), 'author': author, 'version': m.get('version_number', ''), 'desc': m.get('description') or '', 'website': m.get('website_url') or '',
                    'deps': deps, 'enabled': not (pkg / 'disabled').is_dir(), 'icon': (pkg / 'icon.png').is_file(), 'online': '-' in pkg.name})
    return out


def readme(game, profile, pkg):
    path = profile_dir(game, profile)
    if not path or not NAME.match(pkg): return ''
    for name in ('README.md', 'readme.md'):
        f = path / 'packages' / pkg / name
        if f.is_file():
            text = re.sub(r'!\[[^\]]*\]\([^)]*\)|<[^>]+>', '', f.read_text(errors='replace'))                      # drop images and html
            text = re.sub(r'\[\]\([^)]*\)', '', text)                                                                # badge links left empty by that
            text = re.sub(r'\[([^\]]+)\]\([^)]*\)', r'\1', text)                                                    # [label](url) -> label
            return re.sub(r'^#+\s*', '', re.sub(r'\n{3,}', '\n\n', text), flags=re.M)[:2500].strip()
    return ''


JOB = {'id': 0, 'label': '', 'state': 'idle', 'output': ''}
LOCK = threading.Lock()
OUTDATED, SHARED = {}, {}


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


PAGE = r"""<!doctype html><meta charset=utf-8><title>metalport</title>
<style>
*{box-sizing:border-box}body{margin:0;background:linear-gradient(#6f7380,#a4a8b3 400px,#a4a8b3);font:12px/1.35 Verdana,Arial,sans-serif;color:#222}
a,.lk{color:#2a4f9a;cursor:pointer;text-decoration:none}a:hover,.lk:hover{text-decoration:underline}
#wrap{width:1080px;max-width:100%;margin:0 auto;background:#e4e6ec;box-shadow:0 0 22px #0006;min-height:100vh}
#head{height:84px;background:linear-gradient(#f7f8fc,#c9cfe2);border-bottom:1px solid #8d97b5;display:flex;align-items:center;padding:0 22px;gap:18px}
.logo{font:italic 900 34px/1 'Arial Black',Arial,sans-serif;color:#2b3a67;text-shadow:1px 1px 0 #fff,2px 2px 3px #0003;letter-spacing:-1px}.logo b{color:#4f74c4}.tag{color:#5d6786;font-size:11px;margin-top:20px}
.sp{flex:1}#head input{border:1px solid #8d97b5;border-radius:3px;padding:5px 8px;width:220px;background:#fff;font:inherit}
#games{display:flex;background:linear-gradient(#fff,#d3d8e6);border-bottom:1px solid #9aa3bd}#games div{padding:9px 26px;font:bold 13px Arial;color:#2b3a67;border-right:1px solid #b2b9cc;cursor:pointer}
#games div.on{background:linear-gradient(#6482c0,#3d5a9d);color:#fff}#games div i{display:inline-block;width:8px;height:8px;border-radius:50%;background:#9aa3bd;margin-right:7px}#games div i.run{background:#2fbf71;box-shadow:0 0 5px #2fbf71}
#cols{display:flex;gap:14px;padding:14px}#left{width:196px;flex:none}#mid{flex:1;min-width:0}#right{width:264px;flex:none}
.ph{background:linear-gradient(#9da1ad,#777c89);color:#fff;font:bold 11px Arial;letter-spacing:.06em;text-transform:uppercase;padding:5px 10px;border-radius:3px 3px 0 0;text-shadow:0 1px 0 #0004}
.pl{background:#f6f7fa;border:1px solid #c3c8d8;border-top:0;margin-bottom:12px}.pl div{padding:6px 10px;border-bottom:1px solid #e3e6ef;cursor:pointer;display:flex;justify-content:space-between;gap:6px}.pl div:hover{background:#e9edf7}.pl div.on{background:#d5def2;font-weight:bold}.pl small{color:#7a8299}
.btn{font:bold 11px Arial;color:#2b3a67;background:linear-gradient(#fdfdfe,#cdd2e0);border:1px solid #7d869f;border-radius:4px;padding:5px 11px;cursor:pointer;text-shadow:0 1px 0 #fff}.btn:hover{background:linear-gradient(#fff,#dbe0ee)}
.btn.pri{background:linear-gradient(#7f9bd6,#3f5fa4);color:#fff;border-color:#2c4682;text-shadow:0 1px 0 #0005}.btn.go{background:linear-gradient(#7fd69c,#2f9a5a);color:#fff;border-color:#237a46;text-shadow:0 1px 0 #0005}.btn:disabled{opacity:.5;cursor:default}.btn.sm{padding:2px 8px}
.packhead{display:flex;align-items:center;gap:8px;background:linear-gradient(#fafbfd,#dde1ee);border:1px solid #b2b9cc;border-radius:5px 5px 0 0;padding:10px 14px}.packhead h2{margin:0;font:bold 18px Arial;color:#2b3a67}.sub{color:#6a738d}
.tabs{display:flex;background:#c8cddc;border-left:1px solid #b2b9cc;border-right:1px solid #b2b9cc;padding:6px 8px 0;gap:3px}.tabs span{padding:6px 18px;font:bold 12px Arial;color:#fff;background:linear-gradient(#aab1c6,#8c94ac);border-radius:6px 6px 0 0;cursor:pointer;text-shadow:0 1px 0 #0004}
.tabs span.on{background:linear-gradient(#6a88c6,#3d5a9d)}.bar{display:flex;gap:8px;align-items:center;padding:8px 10px;background:#eef0f6;border:1px solid #b2b9cc;border-top:0}.bar input{flex:1;border:1px solid #9aa3bd;border-radius:3px;padding:4px 8px;font:inherit}
.rows{background:#fff;border:1px solid #b2b9cc;border-top:0;min-height:200px}.row{display:flex;gap:10px;align-items:center;padding:8px 10px;border-bottom:1px solid #dde1ec;cursor:pointer}.row:nth-child(even){background:#f4f6fb}.row:hover{background:#e6ecf8}.row.sel{background:#d5def2}.row.off{opacity:.55}
.row img,.ph2{width:56px;height:56px;flex:none;border:1px solid #b2b9cc;background:#dde1ec;object-fit:cover}.row .m{flex:1;min-width:0}.row b{color:#2a4f9a;font-size:13px}.row .d{color:#444;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}.row .by{color:#8a90a2;font-size:10px}
.tag{font:bold 9px Arial;color:#fff;border-radius:3px;padding:1px 5px;margin-left:6px;vertical-align:1px}.tag.u{background:#4f74c4}.tag.o{background:#8a90a2}.ver{color:#6a738d;font-size:11px;min-width:46px;text-align:right}
.box{background:#f6f7fa;border:1px solid #c3c8d8;border-top:0;padding:10px;margin-bottom:12px}.box h3{margin:0 0 4px;font:bold 15px Arial;color:#2b3a67}.box img{width:84px;height:84px;float:left;margin:0 10px 6px 0;border:1px solid #b2b9cc}.box p{margin:4px 0}.box .k{color:#6a738d;font-size:11px;text-transform:uppercase;margin-top:10px}
.rd{background:#fff;border:1px solid #c3c8d8;padding:6px;max-height:150px;overflow:auto;white-space:pre-wrap;font-size:11px;color:#444;clear:both}.chip{display:inline-block;background:#dfe4f1;border:1px solid #b2b9cc;border-radius:9px;padding:0 7px;margin:2px 2px 0 0;font-size:11px}
.warn{color:#a56a00}.dim{color:#7a8299}.warnrow{padding:8px 12px;border-bottom:1px solid #dde1ec}pre{background:#fff;border:1px solid #b2b9cc;padding:8px;margin:0;max-height:55vh;overflow:auto;white-space:pre-wrap;font-size:11px}.e{color:#b3261e}.w{color:#a56a00}
#banner{background:#fff3cd;border:1px solid #e0c36a;color:#7a5b00;padding:6px 12px;margin-bottom:10px;border-radius:3px}
#job{position:fixed;right:16px;bottom:16px;background:#f6f7fa;border:1px solid #7d869f;border-radius:5px;padding:8px 12px;max-width:380px;display:none;box-shadow:0 4px 18px #0005}#job pre{max-height:140px;margin-top:6px}
#modal{position:fixed;inset:0;background:#0007;display:none;align-items:center;justify-content:center}#mbox{background:#f6f7fa;border:1px solid #7d869f;border-radius:6px;padding:16px;min-width:320px;box-shadow:0 8px 30px #0008}#mbox h3{margin:0 0 8px;font:bold 15px Arial;color:#2b3a67}#mbox select,#mbox input{width:100%;margin:6px 0 10px;padding:5px;border:1px solid #9aa3bd;border-radius:3px;font:inherit}
.empty{padding:36px;text-align:center;color:#8a90a2}
</style>
<div id=wrap>
<div id=head><div class=logo>metal<b>port</b></div><div class=tag>native mac ports</div><div class=sp></div><input id=q placeholder="Search mods" oninput="S.q=this.value;mid()"></div>
<div id=games></div><div id=cols><div id=left></div><div id=mid></div><div id=right></div></div></div>
<div id=job></div><div id=modal onclick="if(event.target==this)this.style.display='none'"><div id=mbox></div></div>
<script>
const S={games:[],game:null,profile:null,page:'pack',tab:'mods',mods:[],sel:null,out:{},q:'',running:[],job:{id:0},shared:{},probs:[],readme:''};
const $=id=>document.getElementById(id);
const esc=s=>String(s??'').replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
const ago=t=>{const s=Math.round(Date.now()/1000-t);return s<90?s+' s ago':s<5400?Math.round(s/60)+' min ago':s<172800?Math.round(s/3600)+' h ago':Math.round(s/86400)+' d ago'};
const api=p=>fetch(p).then(r=>r.json());
const post=(p,b)=>fetch(p,{method:'POST',headers:{'X-MP':'1'},body:JSON.stringify(b)}).then(r=>r.json());
const G=()=>S.games.find(x=>x.game==S.game);const icon=m=>`/api/icon?game=${S.game}&profile=${encodeURIComponent(S.profile)}&pkg=${encodeURIComponent(m.id)}`;
async function boot(pick){const d=await api('/api/games');S.games=d.games;S.running=d.running;
 if(!S.game||!G()){const g=S.games[0];if(!g)return;S.game=g.game;S.profile=g.recent||g.profiles[0].name}
 if(pick)S.profile=pick;all();await loadMods()}
async function loadMods(){const d=await api(`/api/mods?game=${S.game}&profile=${encodeURIComponent(S.profile)}`);S.mods=d.mods;S.sel=null;S.out=((S.shared.out||{})[S.game+'/'+S.profile])||S.out;all();loadProbs()}
async function loadProbs(){const d=await api(`/api/problems?game=${S.game}&profile=${encodeURIComponent(S.profile)}`);S.probs=d.problems;mid()}
function all(){bar();left();mid();right()}
function bar(){$('games').innerHTML=S.games.map(g=>`<div class="${g.game==S.game?'on':''}" onclick="swGame('${g.game}')"><i class="${S.running.includes(g.game)?'run':''}"></i>${esc(g.title)}</div>`).join('')}
function swGame(g){S.game=g;S.profile=G().recent||G().profiles[0].name;S.page='pack';S.out={};boot()}
function left(){const g=G();if(!g)return;
 $('left').innerHTML=`<div class=ph>Modpacks</div><div class=pl>${g.profiles.map(p=>`<div class="${S.page=='pack'&&p.name==S.profile?'on':''}" onclick="selPack('${esc(p.name)}')"><span>${esc(p.name)}</span><small>${p.count}</small></div>`).join('')}<div style="justify-content:flex-start;gap:6px;background:#eef0f6"><button class="btn sm" onclick="importBox()">Import code</button></div></div>
 <div class=ph>Tools</div><div class=pl>${[['check','Compatibility check'],['logs','Logs'],['backups','Backups']].map(([k,l])=>`<div class="${S.page==k?'on':''}" onclick="S.page='${k}';all()">${l}</div>`).join('')}</div>`}
function selPack(n){S.page='pack';S.profile=n;S.tab='mods';S.out={};S.q='';$('q').value='';loadMods()}
function mid(){const run=S.running.includes(S.game);$('q').style.display=S.page=='pack'?'':'none';
 if(S.page=='check')return tool('Compatibility check','<div class=bar style="border-top:1px solid #b2b9cc"><input id=target placeholder="Steam app ID or a Windows game folder"><button class="btn pri" onclick=runCheck()>Check</button></div><pre id=co style="display:none;margin:10px"></pre>');
 if(S.page=='logs')return logsPage();if(S.page=='backups')return backupsPage();
 const on=S.mods.filter(m=>m.enabled).length,up=Object.keys(S.out).length;
 let l=S.mods.filter(m=>(m.name+m.author).toLowerCase().includes(S.q.toLowerCase())&&(S.tab!='updates'||S.out[m.id]));
 $('mid').innerHTML=(run?'<div id=banner>The game is running. Close it to change mods.</div>':'')+
 `<div class=packhead><div><h2>${esc(S.profile)}</h2><div class=sub>${esc(G().title)} · ${on} of ${S.mods.length} mods on</div></div><div class=sp></div>
  <button class="btn" onclick=dupBox()>Duplicate</button><button class="btn" onclick=shareBox()>Share</button><button class="btn go" ${run?'disabled':''} onclick=launch()>${run?'Running':'▶ Launch'}</button></div>
 <div class=tabs>${[['mods','Mods ('+S.mods.length+')'],['updates','Updates ('+up+')'],['problems','Problems ('+S.probs.length+')']].map(([k,t])=>`<span class="${S.tab==k?'on':''}" onclick="S.tab='${k}';mid()">${t}</span>`).join('')}</div>`+
 (S.tab=='problems'?`<div class=rows>${S.probs.map(p=>`<div class=warnrow><span class=warn>${p.count}×</span> ${esc(p.meaning)} ${p.sample?`<span class=chip>${esc(p.sample)}</span>`:''}<div class=dim>${esc(p.action)}</div></div>`).join('')||'<div class=empty>No known problems in the logs</div>'}</div>`:
 `<div class=bar><span class=dim>${S.tab=='updates'?'Mods with a newer version':'Click a mod for details'}</span><div class=sp style="flex:1"></div><button class="btn" onclick=checkUpdates()>Check for updates</button></div>
  <div class=rows>${l.map(m=>`<div class="row ${m.enabled?'':'off'} ${S.sel==m.id?'sel':''}" onclick="S.sel='${m.id}';loadReadme();mid();right()">
   ${m.icon?`<img loading=lazy src="${icon(m)}">`:'<div class=ph2></div>'}<div class=m><b>${esc(m.name)}</b>${S.out[m.id]?`<span class="tag u">UPDATE ${esc(S.out[m.id])}</span>`:''}${m.enabled?'':'<span class="tag o">OFF</span>'}<div class=d>${esc(m.desc)}</div><div class=by>by ${esc(m.author)}</div></div>
   <span class=ver>${esc(m.version)}</span><button class="btn sm ${m.enabled?'':'pri'}" onclick="event.stopPropagation();doMod('${m.enabled?'disable':'enable'}','${m.id}')">${m.enabled?'Turn off':'Turn on'}</button></div>`).join('')||'<div class=empty>Nothing here</div>'}</div>`)}
function tool(title,body){$('mid').innerHTML=`<div class=packhead><h2>${title}</h2></div>${body}`}
async function logsPage(){const d=await api('/api/logs');tool('Logs',`<div class=rows>${d.logs.map(l=>`<div class=row onclick="showLog('${esc(l.path)}')"><div class=m><b>${esc(l.name)}</b></div><span class=dim>${(l.size/1024).toFixed(0)} KB · ${ago(l.mtime)}</span></div>`).join('')}</div><pre id=lv style="display:none;margin-top:10px"></pre>`)}
async function showLog(p){const t=await fetch('/api/log?path='+encodeURIComponent(p)).then(r=>r.text());const v=$('lv');v.style.display='block';v.innerHTML=esc(t).split('\n').map(x=>/error|exception|failed/i.test(x)?`<span class=e>${x}</span>`:/warn/i.test(x)?`<span class=w>${x}</span>`:x).join('\n');v.scrollIntoView()}
async function backupsPage(){const d=await api('/api/backups');tool('Backups',`<div class=rows>${d.backups.map(b=>`<div class=row style="cursor:default"><div class=m><b>${esc(b.name)}</b></div><span class=dim>${ago(b.mtime)}</span></div>`).join('')||'<div class=empty>No backups yet</div>'}</div>`)}
async function runCheck(){const o=$('co');o.style.display='block';o.textContent='checking…';const r=await post('/api/check',{target:$('target').value});o.textContent=r.output}
function right(){const g=G();if(!g)return;const m=S.mods.find(x=>x.id==S.sel);
 if(S.page!='pack'){$('right').innerHTML=`<div class=ph>${esc(g.title)}</div><div class=box><p>Game version <b>${esc(g.version||'unknown')}</b></p></div>`;return}
 if(!m){const off=S.mods.filter(x=>!x.enabled);$('right').innerHTML=`<div class=ph>Modpack</div><div class=box><h3>${esc(S.profile)}</h3><p>${esc(g.title)} ${esc(g.version||'')}</p><div class=k>Mods</div><p>${S.mods.length-off.length} on, ${off.length} off</p>${off.length?`<div class=k>Turned off</div>${off.map(x=>`<span class=chip>${esc(x.name)}</span>`).join('')}`:''}
  ${S.shared[S.game+'/'+S.profile]?`<div class=k>Share code</div><p><b>${esc(S.shared[S.game+'/'+S.profile])}</b></p>`:''}</div>`;return}
 const needs=m.deps.filter(d=>S.mods.some(x=>x.id==d)||true),by=S.mods.filter(x=>x.deps.includes(m.id));
 $('right').innerHTML=`<div class=ph>Mod info</div><div class=box>${m.icon?`<img src="${icon(m)}">`:''}<h3>${esc(m.name)}</h3><div class=dim>by ${esc(m.author)} · v${esc(m.version)}</div><p style="clear:both">${esc(m.desc)}</p>
  <div style="margin:8px 0"><button class="btn sm" onclick="doMod('${m.enabled?'disable':'enable'}','${m.id}')">${m.enabled?'Turn off':'Turn on'}</button> ${S.out[m.id]?`<button class="btn sm pri" onclick="doMod('update','${m.id}')">Update to ${esc(S.out[m.id])}</button> `:''}${m.online?`<button class="btn sm" onclick="versions('${m.id}')">Choose version</button>`:''}</div>
  ${m.website?`<div><a href="${esc(m.website)}" target=_blank rel=noopener>Website</a></div>`:''}
  ${needs.length?`<div class=k>Needs</div>${needs.map(d=>`<span class=chip>${esc(d)}</span>`).join('')}`:''}${by.length?`<div class=k>Needed by</div>${by.map(x=>`<span class=chip>${esc(x.name)}</span>`).join('')}`:''}
  ${S.readme?`<div class=k>About</div><div class=rd>${esc(S.readme)}</div>`:''}</div>`}
async function loadReadme(){S.readme='';if(!S.sel)return;const d=await api(`/api/readme?game=${S.game}&profile=${encodeURIComponent(S.profile)}&pkg=${encodeURIComponent(S.sel)}`);S.readme=d.text;right()}
function modal(html){$('mbox').innerHTML=html;$('modal').style.display='flex'}const close=()=>$('modal').style.display='none';
async function doMod(action,pkg,version){const r=await post('/api/mod',{game:S.game,profile:S.profile,action,pkg,version});if(r.error){alert(r.error);return}pollJob()}
async function versions(pkg){modal('<div class=dim>Loading versions…</div>');const r=await api('/api/versions?game='+S.game+'&pkg='+encodeURIComponent(pkg));if(r.error){modal(`<div class=warn>${esc(r.error)}</div><p><button class=btn onclick=close()>Close</button></p>`);return}
 const cur=S.mods.find(x=>x.id==pkg).version;modal(`<h3>${esc(pkg)}</h3><div class=dim>installed ${esc(cur)}</div><select id=vs>${r.versions.map(v=>`<option ${v==cur?'selected':''}>${v}</option>`).join('')}</select><button class="btn pri" onclick="close();doMod('update','${pkg}',$('vs').value)">Install this version</button> <button class=btn onclick=close()>Cancel</button>`)}
function dupBox(){modal(`<h3>Duplicate “${esc(S.profile)}”</h3><div class=dim>Makes a copy you can change without touching this one.</div><input id=nm placeholder="New modpack name" value="${esc(S.profile)}-copy"><button class="btn pri" onclick=dup()>Duplicate</button> <button class=btn onclick=close()>Cancel</button>`)}
async function dup(){const name=$('nm').value;close();const r=await post('/api/duplicate',{game:S.game,profile:S.profile,name});if(r.error){alert(r.error);return}S.after=name;pollJob()}
function shareBox(){modal(`<h3>Share “${esc(S.profile)}”</h3><div class=dim>This uploads the list of mod names and versions to Thunderstore and gives you a code. Friends import the code in this app or in r2modman.</div><p><button class="btn pri" onclick=share()>Upload and get code</button> <button class=btn onclick=close()>Cancel</button></p>`)}
async function share(){close();const r=await post('/api/share',{game:S.game,profile:S.profile});if(r.error){alert(r.error);return}pollJob()}
function importBox(){modal(`<h3>Import a modpack code</h3><input id=nm placeholder="Name for the new modpack"><input id=cd placeholder="Code, like 01a22304-bf80-305c-4e3d-1e2618e398d6"><button class="btn pri" onclick=imp()>Import</button> <button class=btn onclick=close()>Cancel</button>`)}
async function imp(){const name=$('nm').value,code=$('cd').value;close();const r=await post('/api/import',{game:S.game,name,code});if(r.error){alert(r.error);return}S.after=name;pollJob()}
async function checkUpdates(){const r=await post('/api/outdated',{game:S.game,profile:S.profile});if(r.error)alert(r.error);else pollJob()}
async function launch(){const r=await post('/api/launch',{game:S.game,profile:S.profile});if(r.error)alert(r.error);else pollJob()}
let timer;async function pollJob(){const j=await api('/api/job');const el=$('job');S.running=j.running;S.shared={...S.shared,...j.shared};S.shared.out=j.outdated;
 if(j.state=='idle'){el.style.display='none';return}
 el.style.display='block';el.innerHTML=`<b>${j.state=='running'?'⏳ ':j.state=='done'?'✓ ':'✗ '}${esc(j.label)}</b>${j.output?`<pre>${esc(j.output)}</pre>`:''}${j.state!='running'?`<div style="text-align:right;margin-top:4px"><a class=lk onclick="$('job').style.display='none'">dismiss</a></div>`:''}`;
 if(j.state=='running'){clearTimeout(timer);timer=setTimeout(pollJob,1200)}else if(j.id!=S.job.id){S.job=j;const n=S.after;S.after=null;await boot(n);}}
boot();setInterval(async()=>{const d=await api('/api/games');S.running=d.running;bar();if(S.page=='pack')mid()},8000);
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
        g, p = q.get('game', ''), q.get('profile', '')
        if url.path == '/': return self.send(PAGE, 'text/html')
        if url.path == '/api/games': return self.send({'games': profiles(), 'running': sorted(running_games())})
        if url.path == '/api/mods': return self.send({'mods': mods(g, p)})
        if url.path == '/api/readme': return self.send({'text': readme(g, p, q.get('pkg', ''))})
        if url.path == '/api/problems': return self.send({'problems': problems(g, p)})
        if url.path == '/api/logs': return self.send({'logs': logs()})
        if url.path == '/api/backups': return self.send({'backups': backups()})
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
