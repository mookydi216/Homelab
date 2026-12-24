import re,sys,subprocess
from PIL import Image
h=open(sys.argv[1]).read();b=h[h.index('const I={')+9:h.index('};\nconst ic')]
I=dict(re.findall(r"(\w+):'(.*?)'",b))
I['spk']=I['vol'];I['moon']='<path d="M19 14.500A8 8 0 0 1 9.500 5a8 8 0 1 0 9.500 9.500z"/>';I['lock']='<path d="M6 11h12v9H6zM8.500 11V8a3.500 3.500 0 0 1 7 0v3"/>';I['chev']='<path d="M9.500 6l6 6-6 6"/>';I['back']='<path d="M14.500 6l-6 6 6 6"/>'
I['tune']='<path d="M4 6h8M18 6h2M4 12h1M11 12h9M4 18h9M19 18h1"/><circle cx=15 cy=6 r=2.300 /><circle cx=8 cy=12 r=2.300 /><circle cx=16 cy=18 r=2.300 />'
n=sorted(I);C=48
html='<body style="margin:0;background:#000">'+''.join(f'<svg style="position:absolute;left:{(i%8)*C}px;top:{(i//8)*C}px" width={C} height={C} viewBox="0 0 24 24" fill=none stroke=#fff stroke-width=1.9 stroke-linecap=round stroke-linejoin=round>{I[k]}</svg>' for i,k in enumerate(n))
W=sys.argv[2];open(W+'/ic.html','w').write(html)
w=W.replace('/mnt/c/','C:/')
subprocess.run(['/mnt/c/Program Files/Google/Chrome/Application/chrome.exe','--headless=new','--disable-gpu','--hide-scrollbars','--window-size=600,600','--screenshot='+w+'/ic.png','file:///'+w+'/ic.html'],stderr=subprocess.DEVNULL,timeout=60)
im=Image.open(W+'/ic.png').convert('L')
with open(sys.argv[3],'w') as f:
    f.write('/* made by mkicons.py: 48 x 48, 4 bits a dot */\nstatic const char *const icon_name[]={'+','.join(f'"{k}"' for k in n)+f'}};\n#define ICONS {len(n)}\nstatic const uint8_t icon_px[ICONS][1152]={{\n')
    for i,k in enumerate(n):
        p=im.crop(((i%8)*C,(i//8)*C,(i%8)*C+C,(i//8)*C+C)).tobytes()
        f.write('{'+','.join(str((p[j]>>4)<<4|p[j+1]>>4) for j in range(0,2304,2))+'},\n')
    f.write('};\n')
print(len(n),n)
