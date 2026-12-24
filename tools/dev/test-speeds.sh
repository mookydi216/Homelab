apt-get update -qq; apt-get install -y -qq device-tree-compiler cpp python3 >/dev/null 2>&1; cd /k; mkdir -p /o
for b in rk3326-rg351mp-linux rk3326-odroidgo2-linux-v11 rk3326-r35s-linux rk3326-rg351v-linux rk3326-a10mini-linux; do cpp -nostdinc -I include -I arch/arm64/boot/dts/rockchip -undef -D__DTS__ -x assembler-with-cpp arch/arm64/boot/dts/rockchip/$b.dts 2>/tmp/e | dtc -q -@ -I dts -O dtb -o /o/$b.dtb - 2>>/tmp/e || tail -3 /tmp/e; done
cat > /t.py <<'P'
import sys,subprocess,os,struct,shutil,json
from pathlib import Path
sys.path.insert(0,'/q'); os.environ['QP_ROOT']='/r'
import speeds as s
for f in sorted(Path('/o').glob('*.dtb')):
    d=f.read_bytes()
    try: n=s.more(d)
    except s.No as e: print(f.name,'refused:',e); continue
    Path('/new.dtb').write_bytes(n)
    a,b=[subprocess.run(['dtc','-q','-I','dtb','-O','dts',x],capture_output=True,text=True) for x in (str(f),'/new.dtb')]
    A,B=Path('/a'),Path('/b'); A.write_text(a.stdout);B.write_text(b.stdout)
    df=subprocess.run(['diff','/a','/b'],capture_output=True,text=True).stdout
    print(f.name,len(d),'->',len(n),'dtc',b.returncode,'lines gone',sum(l.startswith('<') for l in df.splitlines()),'new',sum(l.startswith('>') for l in df.splitlines()))
    last=df

# a pretend console
Path('/usr/local/bin/systemctl').write_text('#!/bin/sh\nexit $(cat /ctl 2>/dev/null || echo 0)\n'); os.chmod('/usr/local/bin/systemctl',0o755)
def console(name):
    shutil.rmtree('/r',ignore_errors=True)
    d=(Path('/o')/name).read_bytes(); (Path('/r/boot')).mkdir(parents=True); Path('/r/boot/'+name).write_bytes(d); Path('/r/boot/other.dtb').write_bytes(Path('/o/rk3326-r35s-linux.dtb').read_bytes())
    Path('/r/boot/boot.ini').write_text('# load old.dtb\nload mmc 1:1 ${dtb_loadaddr} '+name+'\nload mmc 1:1 x other.dtb\n')
    for p,_,_,pr in s.Tree(d).walk():
        q=Path('/r/proc/device-tree'+(p if p!='/' else '')); q.mkdir(parents=True,exist_ok=True)
        for k,v in pr.items(): (q/k).write_bytes(v)
    return d
def go(a): return subprocess.run([sys.executable,'/q/speeds.py',a],capture_output=True,text=True)
for n in ('rk3326-rg351v-linux.dtb','rk3326-rg351mp-linux.dtb'):
    d=console(n); f=Path('/r/boot/'+n); print(n, go('add').returncode, go('remove').returncode, f.read_bytes()==d)
n='rk3326-rg351v-linux.dtb'; d=console(n); f=Path('/r/boot/'+n)
print(go('state').stdout); r=go('add'); print('add',r.returncode,r.stdout,r.stderr, sorted(x.name for x in Path('/r/boot').iterdir()), 'changed',f.read_bytes()!=d, 'other same', Path('/r/boot/other.dtb').read_bytes()==Path('/o/rk3326-r35s-linux.dtb').read_bytes())
h=f.read_bytes(); go('add'); print('again: same',h==f.read_bytes())
r=go('remove'); print('remove',r.returncode,r.stdout,r.stderr,'as before',f.read_bytes()==d, sorted(x.name for x in Path('/r/boot').iterdir()), Path('/r/etc/quickpanel-speeds').exists())
go('add'); f.write_bytes(b'from a system update'); r=go('remove'); print('after an update',r.returncode,f.read_bytes())
d=console(n); go('add'); k=Path(str(f)+'.before-speeds'); k.write_bytes(b'broken'); r=go('remove'); print('backup damaged',r.returncode,r.stdout.strip(), f.read_bytes()!=b'broken')
d=console(n); f.write_bytes(d[:5000]); r=go('add'); print('cut off',r.returncode,(r.stdout+r.stderr).strip()[-120:])
d=console(n); (Path('/r/proc/device-tree/model')).write_bytes(b'Other\0'); r=go('add'); print('other console',r.returncode,r.stdout.strip(), f.read_bytes()==d)
d=console(n); shutil.rmtree('/r/proc/device-tree/cpu0-opp-table/opp-1512000000'); r=go('add'); print('speeds differ',r.returncode,r.stdout.strip(), f.read_bytes()==d)
d=console(n); Path('/ctl').write_text('1'); r=go('add'); print('no service',r.returncode,r.stdout.strip(),f.read_bytes()==d,sorted(x.name for x in Path('/r/boot').iterdir()),Path('/r/etc/quickpanel-speeds').exists()); Path('/ctl').write_text('0')
d=console(n); go('add'); k=f.with_name(f.name+'.before-speeds'); print(Path('/r/boot/EXTRA SPEEDS - how to undo.txt').read_text(), k.read_bytes()==d); print(Path('/r/etc/systemd/system/quickpanel-speeds.service').read_text())
P
python3 -B /t.py
