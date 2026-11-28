#!/usr/bin/env python3
"""A small local mod manager for your native Mac ports (stdlib only, serves 127.0.0.1): modpacks (profiles) with mod icons and info,
add a mod by name or Thunderstore link, turn mods on or off, update or pick a version, launch, duplicate, share and import modpack codes,
a default modpack, and tools (compatibility check, logs, backups). Changes go through tools/mp-mods.
usage: tools/dashboard.py [--port 8765] [--no-open]
       tools/dashboard.py --install-url <ror2mm:// or thunderstore link>    (what a Thunderstore "Install with App" click runs; see tools/install_handler.py)"""
import argparse, glob, json, os, re, shutil, subprocess, sys, threading, webbrowser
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
        try: m = json.load(open(pkg / 'manifest.json', encoding='utf-8-sig'))        # some manifests start with a byte-order mark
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
        print('No default modpack for this game. Open the dashboard and press ★ on a modpack.'); notify('Set a default modpack first (★ in the dashboard).'); return 3
    if game in running_games(): notify(f'Close the game first, then click Install again ({ref}).'); return 4
    r = subprocess.run(mp(game, profile, 'add', ref), capture_output=True, text=True, cwd=ROOT)
    out = re.sub(r'\x1b\[[0-9;]*m', '', r.stdout + r.stderr); print(out)
    notify(f'Installed {ref} into {profile}.' if r.returncode == 0 else f'Could not install {ref}: {out.strip().splitlines()[-1][:120] if out.strip() else "unknown error"}')
    return r.returncode


PAGE = r"""<!doctype html><meta charset=utf-8><title>metalport</title>
<style>
*{box-sizing:border-box}html,body{height:100%}body{margin:0;overflow:hidden;background:#8e97ad;font:11.5px/1.3 Tahoma,Verdana,Arial,sans-serif;color:#1f2740}
a,.lk{color:#2a55a8;cursor:pointer;text-decoration:none}a:hover,.lk:hover{text-decoration:underline}
#wrap{width:1080px;max-width:100%;margin:0 auto;background:#dfe4ee;box-shadow:0 0 22px #0007;height:100vh;display:flex;flex-direction:column}
#status{flex:none;height:22px;display:flex;gap:16px;align-items:center;padding:0 12px;background:linear-gradient(#cfd6e8,#aab4cf);border-top:1px solid #7f8db3;box-shadow:inset 0 1px 0 #fff8;color:#33405f;font-size:10.5px}#status b{color:#1f2d55}
#head{height:70px;background:linear-gradient(#f5f8fd,#bcc7e0);border-bottom:1px solid #7f8db3;box-shadow:inset 0 -1px 0 #fff8;display:flex;align-items:center;padding:0 18px;gap:16px}
.logo{font:italic 900 30px/1 'Arial Black',Arial,sans-serif;color:#2a3a6a;text-shadow:1px 1px 0 #fff,2px 2px 3px #0003;letter-spacing:-1px}.logo b{color:#4a74c8}.tag{color:#5a6788;font-size:10px;margin-top:16px}
.sp{flex:1}#head input{border:1px solid #7f8db3;border-radius:3px;padding:4px 7px;width:210px;background:#fff;box-shadow:inset 0 1px 2px #0002;font:inherit}
#games{display:flex;background:linear-gradient(#fff,#cfd6e8);border-bottom:1px solid #8793b5;box-shadow:0 1px 0 #fff8}#games div{padding:7px 22px;font:bold 12px Tahoma,Arial;color:#2a3a6a;border-right:1px solid #aab3cc;cursor:pointer}
#games div.on{background:linear-gradient(#7390cc,#3b5a9f 50%,#2f4f96 52%,#3f60a6);color:#fff;text-shadow:0 1px 0 #0006;box-shadow:inset 0 1px 0 #fff4}#games div i{display:inline-block;width:7px;height:7px;border-radius:50%;background:#9aa3bd;margin-right:6px}#games div i.run{background:#2fbf71;box-shadow:0 0 5px #2fbf71}
#cols{display:flex;gap:10px;padding:10px;flex:1;min-height:0}#left{width:186px;flex:none;overflow:auto}#mid{flex:1;min-width:0;display:flex;flex-direction:column;min-height:0}#right{width:262px;flex:none;overflow:auto}
.ph{background:linear-gradient(#a5adc0,#707a92 50%,#656f88 52%,#76809a);color:#fff;font:bold 10px Tahoma,Arial;letter-spacing:.08em;text-transform:uppercase;padding:4px 9px;border-radius:3px 3px 0 0;text-shadow:0 1px 0 #0005;box-shadow:inset 0 1px 0 #fff3}
.pl{background:#f3f5fa;border:1px solid #b4bdd4;border-top:0;margin-bottom:10px;box-shadow:inset 0 1px 2px #0001}.pl div{padding:4px 9px;border-bottom:1px solid #dfe3ee;cursor:pointer;display:flex;justify-content:space-between;gap:6px}.pl div:hover{background:#e5eaf6}.pl div.on{background:linear-gradient(#dbe5f8,#c4d3f0);font-weight:bold}.pl small{color:#74809c}
.btn{font:bold 10.5px Tahoma,Arial;color:#26365e;background:linear-gradient(#fff,#eef1f8 48%,#d4dbeb 52%,#e8ecf5);border:1px solid #7a86a3;border-radius:4px;padding:4px 10px;cursor:pointer;text-shadow:0 1px 0 #fff;box-shadow:inset 0 1px 0 #fff,0 1px 1px #0002}.btn:hover{border-color:#4a5a86}.btn:active{background:linear-gradient(#d4dbeb,#e8ecf5)}
.btn.pri{background:linear-gradient(#93b3ee,#6189d8 48%,#3f6cc4 52%,#5a86d8);color:#fff;border-color:#2c4682;text-shadow:0 1px 0 #0006;box-shadow:inset 0 1px 0 #fff6,0 1px 1px #0003}.btn.go{background:linear-gradient(#8fe0ab,#4cbd7a 48%,#2f9a5a 52%,#46b672);color:#fff;border-color:#237a46;text-shadow:0 1px 0 #0006;box-shadow:inset 0 1px 0 #fff6,0 1px 1px #0003}.btn:disabled{opacity:.5;cursor:default}.btn.sm{padding:2px 8px;font-size:10px}.btn.star{padding:2px 7px;font-size:13px;line-height:1}
.packhead{display:flex;align-items:center;gap:6px;background:linear-gradient(#fbfcfe,#d6dcec);border:1px solid #aab3cc;border-radius:5px 5px 0 0;padding:8px 12px;box-shadow:inset 0 1px 0 #fff}.packhead h2{margin:0;font:bold 16px Tahoma,Arial;color:#26365e}.sub{color:#66738f;height:14px}
#banner{height:22px;margin:0;padding:3px 12px;font-size:11px;background:#fff3cd;color:#7a5b00;border-left:1px solid #aab3cc;border-right:1px solid #aab3cc;visibility:hidden}#banner.on{visibility:visible}
.tabs{display:flex;background:#c3cbe0;border:1px solid #aab3cc;border-bottom:0;padding:5px 6px 0;gap:2px}.tabs span{padding:4px 14px;font:bold 11px Tahoma,Arial;color:#fff;background:linear-gradient(#b3bace,#8a93ac);border-radius:5px 5px 0 0;cursor:pointer;text-shadow:0 1px 0 #0004;box-shadow:inset 0 1px 0 #fff4}
.tabs span.on{background:linear-gradient(#7595d4,#3f60a6)}.bar{display:flex;gap:6px;align-items:center;padding:6px 8px;background:#edf0f7;border:1px solid #aab3cc;border-top:0}.bar input{flex:1;border:1px solid #8a96b6;border-radius:3px;padding:3px 7px;font:inherit;box-shadow:inset 0 1px 2px #0002}
.rows{background:#fff;border:1px solid #aab3cc;border-top:0;flex:1;min-height:0;overflow:auto}.row{display:flex;gap:9px;align-items:center;padding:5px 8px;border-bottom:1px solid #dbe0ec;cursor:pointer;height:54px}.row:nth-child(even){background:#f4f6fb}.row:hover{background:#e4eaf8}.row.sel{background:#d3def5}.row.off{opacity:.55}
.row img,.ph2{width:40px;height:40px;flex:none;border:1px solid #aab3cc;background:#dbe0ec;object-fit:cover}.row .m{flex:1;min-width:0}.row b{color:#2a55a8;font-size:12px}.row .d{color:#3c4560;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}.row .by{color:#8790a6;font-size:10px}
.tag2{font:bold 9px Tahoma,Arial;color:#fff;border-radius:3px;padding:1px 5px;margin-left:6px;vertical-align:1px}.tag2.u{background:#4a74c8}.tag2.o{background:#8790a6}.ver{color:#66738f;font-size:10.5px;min-width:44px;text-align:right}
.box{background:#f3f5fa;border:1px solid #b4bdd4;border-top:0;padding:9px;margin-bottom:10px;min-height:120px}.box h3{margin:0 0 3px;font:bold 14px Tahoma,Arial;color:#26365e}.box img{width:72px;height:72px;float:left;margin:0 9px 5px 0;border:1px solid #aab3cc}.box p{margin:4px 0}.box .k{color:#66738f;font-size:10px;text-transform:uppercase;margin-top:9px}
.rd{background:#fff;border:1px solid #b4bdd4;padding:6px;height:130px;overflow:auto;white-space:pre-wrap;font-size:10.5px;color:#3c4560;clear:both}.chip{display:inline-block;background:#dce2f1;border:1px solid #aab3cc;border-radius:9px;padding:0 7px;margin:2px 2px 0 0;font-size:10.5px}
.warn{color:#a56a00}.dim{color:#74809c}.warnrow{padding:6px 10px;border-bottom:1px solid #dbe0ec}pre{background:#fff;border:1px solid #aab3cc;padding:8px;margin:0;max-height:55vh;overflow:auto;white-space:pre-wrap;font-size:10.5px}.e{color:#b3261e}.w{color:#a56a00}
#job{position:fixed;right:14px;bottom:14px;background:#f3f5fa;border:1px solid #7a86a3;border-radius:5px;padding:7px 11px;max-width:380px;display:none;box-shadow:0 4px 18px #0006}#job pre{max-height:140px;margin-top:6px}
#modal{position:fixed;inset:0;background:#0007;display:none;align-items:center;justify-content:center}#mbox{background:#f3f5fa;border:1px solid #7a86a3;border-radius:6px;padding:14px;min-width:320px;box-shadow:0 8px 30px #0009}#mbox h3{margin:0 0 6px;font:bold 14px Tahoma,Arial;color:#26365e}#mbox select,#mbox input{width:100%;margin:6px 0 9px;padding:4px;border:1px solid #8a96b6;border-radius:3px;font:inherit}
.empty{padding:30px;text-align:center;color:#8790a6}
</style>
<div id=wrap>
<div id=head><div class=logo>metal<b>port</b></div><div class=tag>native mac ports</div><div class=sp></div><input id=q placeholder="Search mods" oninput="S.q=this.value;mid()"></div>
<div id=games></div><div id=cols><div id=left></div><div id=mid></div><div id=right></div></div><div id=status></div></div>
<div id=job></div><div id=modal onclick="if(event.target==this)this.style.display='none'"><div id=mbox></div></div>
<script>
const S={games:[],game:null,profile:null,page:'pack',tab:'mods',mods:[],sel:null,out:{},q:'',running:[],job:{id:0},shared:{},probs:[],readme:'',def:null};
const $=id=>document.getElementById(id);
const esc=s=>String(s??'').replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
const ago=t=>{const s=Math.round(Date.now()/1000-t);return s<90?s+' s ago':s<5400?Math.round(s/60)+' min ago':s<172800?Math.round(s/3600)+' h ago':Math.round(s/86400)+' d ago'};
const api=p=>fetch(p).then(r=>r.json());
const post=(p,b)=>fetch(p,{method:'POST',headers:{'X-MP':'1'},body:JSON.stringify(b)}).then(r=>r.json());
const G=()=>S.games.find(x=>x.game==S.game);const icon=m=>`/api/icon?game=${S.game}&profile=${encodeURIComponent(S.profile)}&pkg=${encodeURIComponent(m.id)}`;
const keep=fn=>{const r=document.querySelector('.rows'),t=r?r.scrollTop:0;fn();const r2=document.querySelector('.rows');if(r2)r2.scrollTop=t};   // redraw without moving the list
const isDef=(g,p)=>S.def&&S.def.game==g&&S.def.profile==p;
async function boot(pick){const d=await api('/api/games');S.games=d.games;S.running=d.running;S.def=(await api('/api/settings')).default||null;
 if(!S.game||!G()){const g=(S.def&&S.games.find(x=>x.game==S.def.game))||S.games[0];if(!g)return;S.game=g.game;S.profile=(S.def&&S.def.game==g.game&&S.def.profile)||g.recent||g.profiles[0].name}
 if(pick)S.profile=pick;await loadMods(true)}
async function loadMods(reset){const [m,p]=await Promise.all([api(`/api/mods?game=${S.game}&profile=${encodeURIComponent(S.profile)}`),api(`/api/problems?game=${S.game}&profile=${encodeURIComponent(S.profile)}`)]);
 S.mods=m.mods;S.probs=p.problems;if(reset||!S.mods.some(x=>x.id==S.sel))S.sel=null;keep(all)}
function all(){bar();left();mid();right();status()}
function status(){const g=G();if(!g)return;const run=S.running.includes(g.game);$('status').innerHTML=`<span>${run?'🟢':'⚪'} <b>${esc(g.title)}</b> ${esc(g.version||'')} ${run?'running':'stopped'}</span><span>★ Default: <b>${S.def?esc(S.def.game=='repo'?'R.E.P.O.':'Lethal Company')+' / '+esc(S.def.profile):'none (press ★ on a modpack)'}</b></span><span style="margin-left:auto">${S.mods.length} mods in this modpack</span>`}
function bar(){$('games').innerHTML=S.games.map(g=>`<div class="${g.game==S.game?'on':''}" onclick="swGame('${g.game}')"><i class="${S.running.includes(g.game)?'run':''}"></i>${esc(g.title)}</div>`).join('')}
function swGame(g){S.game=g;S.profile=(S.def&&S.def.game==g&&S.def.profile)||G().recent||G().profiles[0].name;S.page='pack';S.out={};loadMods(true)}
function left(){const g=G();if(!g)return;
 $('left').innerHTML=`<div class=ph>▤ Modpacks</div><div class=pl>${g.profiles.map(p=>`<div class="${S.page=='pack'&&p.name==S.profile?'on':''}" onclick="selPack('${esc(p.name)}')"><span>${isDef(g.game,p.name)?'★ ':''}${esc(p.name)}</span><small>${p.count}</small></div>`).join('')}<div style="justify-content:flex-start;background:#eaedf5"><button class="btn sm" onclick="importBox()">Import code</button></div></div>
 <div class=ph>⚙ Tools</div><div class=pl>${[['check','Compatibility check'],['logs','Logs'],['backups','Backups']].map(([k,l])=>`<div class="${S.page==k?'on':''}" onclick="S.page='${k}';all()">${l}</div>`).join('')}</div>`}
function selPack(n){S.page='pack';S.profile=n;S.tab='mods';S.out={};S.q='';$('q').value='';loadMods(true)}
function mid(){const run=S.running.includes(S.game);$('q').style.display=S.page=='pack'?'':'none';
 if(S.page=='check')return tool('Compatibility check','<div class=bar style="border-top:1px solid #aab3cc"><input id=target placeholder="Steam app ID or a Windows game folder"><button class="btn pri" onclick=runCheck()>Check</button></div><pre id=co style="display:none;margin:8px"></pre>');
 if(S.page=='logs')return logsPage();if(S.page=='backups')return backupsPage();
 const on=S.mods.filter(m=>m.enabled).length,up=Object.keys(S.out).length;
 let l=S.mods.filter(m=>(m.name+m.author).toLowerCase().includes(S.q.toLowerCase())&&(S.tab!='updates'||S.out[m.id]));
 const prevBar=document.getElementById('addbox')?.value||'';
 $('mid').innerHTML=
 `<div class=packhead><div><h2>${esc(S.profile)}</h2><div class=sub>${esc(G().title)} · ${on} of ${S.mods.length} mods on</div></div><div class=sp></div>
  <button class="btn star" title="${isDef(S.game,S.profile)?'Default modpack for install links':'Make default for install links'}" onclick=setDefault()>${isDef(S.game,S.profile)?'★':'☆'}</button>
  <button class="btn" onclick=dupBox()>Duplicate</button><button class="btn" onclick=shareBox()>Share</button><button class="btn go" ${run?'disabled':''} onclick=launch()>${run?'Running':'▶ Launch'}</button></div>
 <div id=banner class="${run?'on':''}">The game is running. Close it to change mods.</div>
 <div class=tabs>${[['mods','Mods ('+S.mods.length+')'],['updates','Updates ('+up+')'],['problems','Problems ('+S.probs.length+')']].map(([k,t])=>`<span class="${S.tab==k?'on':''}" onclick="S.tab='${k}';keep(mid)">${t}</span>`).join('')}</div>`+
 (S.tab=='problems'?`<div class=rows>${S.probs.map(p=>`<div class=warnrow><span class=warn>${p.count}×</span> ${esc(p.meaning)} ${p.sample?`<span class=chip>${esc(p.sample)}</span>`:''}<div class=dim>${esc(p.action)}</div></div>`).join('')||'<div class=empty>No known problems in the logs</div>'}</div>`:
 `<div class=bar><input id=addbox placeholder="Add a mod: Author-Name or a Thunderstore link" onkeydown="if(event.key=='Enter')addMod()" value="${esc(prevBar)}"><button class="btn pri" onclick=addMod()>Add</button><button class="btn" onclick=checkUpdates()>Check updates</button></div>
  <div class=rows>${l.map(m=>`<div class="row ${m.enabled?'':'off'} ${S.sel==m.id?'sel':''}" onclick="S.sel='${m.id}';loadReadme();keep(mid);right()">
   ${m.icon?`<img width=40 height=40 loading=lazy src="${icon(m)}">`:'<div class=ph2></div>'}<div class=m><b>${esc(m.name)}</b>${S.out[m.id]?`<span class="tag2 u">UPDATE ${esc(S.out[m.id])}</span>`:''}${m.enabled?'':'<span class="tag2 o">OFF</span>'}<div class=d>${esc(m.desc)}</div><div class=by>by ${esc(m.author)}</div></div>
   <span class=ver>${esc(m.version)}</span><button class="btn sm ${m.enabled?'':'pri'}" onclick="event.stopPropagation();doMod('${m.enabled?'disable':'enable'}','${m.id}')">${m.enabled?'Turn off':'Turn on'}</button></div>`).join('')||'<div class=empty>Nothing here</div>'}</div>`)}
function tool(title,body){$('mid').innerHTML=`<div class=packhead><h2>${title}</h2></div>${body}`}
async function logsPage(){const d=await api('/api/logs');tool('Logs',`<div class=rows>${d.logs.map(l=>`<div class=row onclick="showLog('${esc(l.path)}')"><div class=m><b>${esc(l.name)}</b></div><span class=dim>${(l.size/1024).toFixed(0)} KB · ${ago(l.mtime)}</span></div>`).join('')}</div><pre id=lv style="display:none;margin-top:8px"></pre>`)}
async function showLog(p){const t=await fetch('/api/log?path='+encodeURIComponent(p)).then(r=>r.text());const v=$('lv');v.style.display='block';v.innerHTML=esc(t).split('\n').map(x=>/error|exception|failed/i.test(x)?`<span class=e>${x}</span>`:/warn/i.test(x)?`<span class=w>${x}</span>`:x).join('\n');v.scrollIntoView()}
async function backupsPage(){const d=await api('/api/backups');tool('Backups',`<div class=rows>${d.backups.map(b=>`<div class=row style="cursor:default"><div class=m><b>${esc(b.name)}</b></div><span class=dim>${ago(b.mtime)}</span></div>`).join('')||'<div class=empty>No backups yet</div>'}</div>`)}
async function runCheck(){const o=$('co');o.style.display='block';o.textContent='checking…';const r=await post('/api/check',{target:$('target').value});o.textContent=r.output}
function right(){const g=G();if(!g)return;const m=S.mods.find(x=>x.id==S.sel);
 if(S.page!='pack'){$('right').innerHTML=`<div class=ph>${esc(g.title)}</div><div class=box><p>Game version <b>${esc(g.version||'unknown')}</b></p></div>`;return}
 if(!m){const off=S.mods.filter(x=>!x.enabled);$('right').innerHTML=`<div class=ph>Modpack</div><div class=box><h3>${esc(S.profile)}</h3><p>${esc(g.title)} ${esc(g.version||'')}</p><div class=k>Mods</div><p>${S.mods.length-off.length} on, ${off.length} off</p>${off.length?`<div class=k>Turned off</div>${off.map(x=>`<span class=chip>${esc(x.name)}</span>`).join('')}`:''}
  ${S.shared[S.game+'/'+S.profile]?`<div class=k>Share code</div><p><b>${esc(S.shared[S.game+'/'+S.profile])}</b></p>`:''}</div>`;return}
 const by=S.mods.filter(x=>x.deps.includes(m.id));
 $('right').innerHTML=`<div class=ph>Mod info</div><div class=box>${m.icon?`<img width=72 height=72 src="${icon(m)}">`:''}<h3>${esc(m.name)}</h3><div class=dim>by ${esc(m.author)} · v${esc(m.version)}</div><p style="clear:both">${esc(m.desc)}</p>
  <div style="margin:6px 0"><button class="btn sm" onclick="doMod('${m.enabled?'disable':'enable'}','${m.id}')">${m.enabled?'Turn off':'Turn on'}</button> ${S.out[m.id]?`<button class="btn sm pri" onclick="doMod('update','${m.id}')">Update to ${esc(S.out[m.id])}</button> `:''}${m.online?`<button class="btn sm" onclick="versions('${m.id}')">Choose version</button>`:''}</div>
  ${m.website?`<div><a href="${esc(m.website)}" target=_blank rel=noopener>Website</a></div>`:''}
  ${m.deps.length?`<div class=k>Needs</div>${m.deps.map(d=>`<span class=chip>${esc(d)}</span>`).join('')}`:''}${by.length?`<div class=k>Needed by</div>${by.map(x=>`<span class=chip>${esc(x.name)}</span>`).join('')}`:''}
  ${S.readme?`<div class=k>About</div><div class=rd>${esc(S.readme)}</div>`:''}</div>`}
async function loadReadme(){S.readme='';if(!S.sel)return;const d=await api(`/api/readme?game=${S.game}&profile=${encodeURIComponent(S.profile)}&pkg=${encodeURIComponent(S.sel)}`);S.readme=d.text;keep(right)}
function modal(html){$('mbox').innerHTML=html;$('modal').style.display='flex'}const close=()=>$('modal').style.display='none';
async function doMod(action,pkg,version){const r=await post('/api/mod',{game:S.game,profile:S.profile,action,pkg,version});if(r.error){alert(r.error);return}pollJob()}
async function addMod(){const t=$('addbox').value.trim();if(!t)return;const r=await post('/api/add',{game:S.game,profile:S.profile,text:t});if(r.error){alert(r.error);return}$('addbox').value='';pollJob()}
async function setDefault(){await post('/api/default',{game:S.game,profile:S.profile});S.def={game:S.game,profile:S.profile};keep(()=>{left();mid();status()})}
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
let timer;async function pollJob(){const j=await api('/api/job');const el=$('job');S.running=j.running;S.shared={...S.shared,...j.shared};S.out=(j.outdated||{})[S.game+'/'+S.profile]||S.out;
 if(j.state=='idle'){el.style.display='none';return}
 el.style.display='block';el.innerHTML=`<b>${j.state=='running'?'⏳ ':j.state=='done'?'✓ ':'✗ '}${esc(j.label)}</b>${j.output?`<pre>${esc(j.output)}</pre>`:''}${j.state!='running'?`<div style="text-align:right;margin-top:4px"><a class=lk onclick="$('job').style.display='none'">dismiss</a></div>`:''}`;
 if(j.state=='running'){clearTimeout(timer);timer=setTimeout(pollJob,1200)}else if(j.id!=S.job.id){S.job=j;const n=S.after;S.after=null;if(n)await boot(n);else await loadMods(false)}}
boot();let lastRun='';setInterval(async()=>{const d=await api('/api/games');const key=d.running.join();if(key!==lastRun){lastRun=key;S.running=d.running;keep(()=>{bar();if(S.page=='pack')mid();status()})}},8000);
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
        if url.path == '/api/settings': return self.send(load_settings())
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
