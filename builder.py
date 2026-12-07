"""Check/install project dependencies, prepare ngrok, then run the app + HTTPS tunnel."""
from __future__ import annotations
import getpass, importlib.util, json, os, platform, shutil, subprocess, sys, time, urllib.error, urllib.request, venv, zipfile
from pathlib import Path
ROOT=Path(__file__).resolve().parent
VENV=ROOT/'.venv'
TOOLS=ROOT/'tools'
REQ=ROOT/'requirements.txt'
REQUIRED_MODULES=('base64','binascii','collections','dataclasses','datetime','hashlib','hmac','http','importlib','json','logging','os','pathlib','re','secrets','select','shutil','socket','sqlite3','struct','subprocess','threading','time','typing','urllib','uuid')

def run(cmd):
    print('\n> '+' '.join(map(str,cmd)),flush=True)
    subprocess.run(cmd,cwd=ROOT,check=True)

def vpy(): return VENV/('Scripts/python.exe' if os.name=='nt' else 'bin/python')

def prepare_python():
    if sys.version_info<(3,10): raise RuntimeError(f'Python 3.10+ required; found {sys.version.split()[0]}')
    if not VENV.exists():
        print('Python environment missing: creating .venv...',flush=True)
        venv.EnvBuilder(with_pip=True).create(VENV)
    else: print('Existing .venv found: reusing it.',flush=True)
    py=vpy()
    if not py.exists(): raise RuntimeError('Broken .venv. Delete it and launch again.')
    code="import importlib.util,json,sys; names="+repr(REQUIRED_MODULES)+"; missing=[n for n in names if importlib.util.find_spec(n) is None]; print(json.dumps({'python':sys.version.split()[0],'missing_modules':missing})); sys.exit(bool(missing))"
    result=subprocess.run([str(py),'-c',code],cwd=ROOT,text=True,capture_output=True)
    print('Python dependency check: '+(result.stdout.strip() or result.stderr.strip()),flush=True)
    if result.returncode: raise RuntimeError('A required Python standard-library module is missing.')
    requirements=[]
    if REQ.exists(): requirements=[x.strip() for x in REQ.read_text(encoding='utf-8').splitlines() if x.strip() and not x.lstrip().startswith('#')]
    if requirements:
        print('Checking requirements.txt. Pip will reuse satisfied packages and install only missing/incompatible ones.',flush=True)
        run([str(py),'-m','pip','install','--disable-pip-version-check','-r',str(REQ)])
        run([str(py),'-m','pip','check'])
    else: print('Third-party Python dependencies: none required by the current app.',flush=True)
    return py

def ngrok_url():
    system=platform.system().lower(); machine=platform.machine().lower()
    if system=='windows': target='windows-arm64' if machine in ('arm64','aarch64') else 'windows-amd64'
    elif system=='darwin': target='darwin-arm64' if machine in ('arm64','aarch64') else 'darwin-amd64'
    else: raise RuntimeError('Only Windows and macOS are supported by these launchers.')
    return f'https://bin.equinox.io/c/bNyj1mQVY4c/ngrok-v3-stable-{target}.zip'

def find_ngrok():
    TOOLS.mkdir(exist_ok=True)
    local=TOOLS/('ngrok.exe' if os.name=='nt' else 'ngrok')
    if local.is_file(): print(f'Existing project ngrok found: {local}',flush=True); return local
    system=shutil.which('ngrok')
    if system: print(f'Existing system ngrok found: {system}',flush=True); return Path(system)
    archive=TOOLS/'ngrok-download.zip'
    print('ngrok not found: downloading the correct version for this OS...',flush=True)
    try:
        req=urllib.request.Request(ngrok_url(),headers={'User-Agent':'SantaSecretSetup/1.0'})
        with urllib.request.urlopen(req,timeout=90) as response, archive.open('wb') as out: shutil.copyfileobj(response,out)
        with zipfile.ZipFile(archive) as zf:
            member=next((n for n in zf.namelist() if n in ('ngrok','ngrok.exe') or n.endswith('/ngrok') or n.endswith('/ngrok.exe')),None)
            if not member: raise RuntimeError('ngrok executable missing from downloaded archive.')
            with zf.open(member) as src, local.open('wb') as dst: shutil.copyfileobj(src,dst)
    except Exception:
        local.unlink(missing_ok=True); raise
    finally: archive.unlink(missing_ok=True)
    if os.name!='nt': local.chmod(0o755)
    print(f'ngrok installed: {local}',flush=True)
    return local

def configure_ngrok(exe):
    marker=ROOT/'.ngrok_configured'
    if marker.exists(): print('ngrok token setup already completed.',flush=True); return
    print('\nCreate/sign in: https://dashboard.ngrok.com/signup')
    print('Get authtoken: https://dashboard.ngrok.com/get-started/your-authtoken')
    token=getpass.getpass('Paste ngrok authtoken (hidden input): ').strip()
    if not token: raise RuntimeError('No authtoken supplied. Launch again when ready.')
    result=subprocess.run([str(exe),'config','add-authtoken',token],cwd=ROOT)
    if result.returncode: raise RuntimeError('ngrok rejected/saved no token. Check it and retry.')
    marker.write_text('configured\n',encoding='utf-8')

def start():
    py=prepare_python(); ngrok=find_ngrok(); configure_ngrok(ngrok)
    print('\nStarting Santa\'s Secret backend on port 8080...',flush=True)
    server=subprocess.Popen([str(py),str(ROOT/'main.py')],cwd=ROOT)
    tunnel=None; log=ROOT/'ngrok.log'; logf=log.open('w',encoding='utf-8')
    try:
        time.sleep(1.5)
        if server.poll() is not None: raise RuntimeError('Backend stopped during startup; see error above.')
        print('Starting ngrok HTTPS tunnel...',flush=True)
        tunnel=subprocess.Popen([str(ngrok),'http','8080','--log=stdout'],cwd=ROOT,stdout=logf,stderr=subprocess.STDOUT)
        url=None; deadline=time.time()+40
        while time.time()<deadline:
            if server.poll() is not None: raise RuntimeError('Backend stopped unexpectedly.')
            if tunnel.poll() is not None: raise RuntimeError(f'ngrok stopped. See {log}')
            try:
                with urllib.request.urlopen('http://127.0.0.1:4040/api/tunnels',timeout=1) as r: data=json.loads(r.read().decode())
                url=next((t.get('public_url') for t in data.get('tunnels',[]) if t.get('public_url','').startswith('https://')),None)
            except Exception: pass
            if url: break
            time.sleep(.5)
        if not url: raise RuntimeError(f'No HTTPS URL received from ngrok after 40 seconds. See {log}')
        print('\n'+'='*58+'\nSANTA\'S SECRET IS ONLINE\n'+'='*58+f'\nPublic HTTPS link: {url}\nShare this link with your friends.\nKeep this window and computer running during the game.\nPress Ctrl+C to stop everything.\n'+'='*58,flush=True)
        while server.poll() is None and tunnel.poll() is None: time.sleep(1)
        if tunnel.poll() is not None: raise RuntimeError(f'ngrok exited. See {log}')
        return server.returncode or 0
    except KeyboardInterrupt: print('\nStopping Santa\'s Secret...',flush=True); return 0
    finally:
        for proc in (tunnel,server):
            if proc and proc.poll() is None:
                proc.terminate()
                try: proc.wait(timeout=5)
                except subprocess.TimeoutExpired: proc.kill()
        logf.close()

def main():
    try:
        if '--run' in sys.argv: return start()
        py=prepare_python(); exe=find_ngrok(); print(f'Setup complete. Python={py}; ngrok={exe}'); return 0
    except (OSError,RuntimeError,subprocess.CalledProcessError,urllib.error.URLError,zipfile.BadZipFile) as e:
        print(f'\nSETUP ERROR: {e}',file=sys.stderr); return 1

if __name__=='__main__': raise SystemExit(main())
