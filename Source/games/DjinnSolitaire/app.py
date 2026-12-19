"""Djinn Solitaire. Klondike with a hand-drawn deck."""
import json
import os
from pathlib import Path
import tempfile
import aio_paths
import theme

NAME = "Djinn Solitaire"


def atomic_write(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix='.draft-', delete=False) as f:
            temp = Path(f.name)
            f.write(content)
        os.replace(temp, path)
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)


import time
import random
from math import pi, cos, sin
from PIL import Image, ImageDraw, ImageFont, ImageTk

INK='#09272a'
FELT='#104545'
GOLD='#f7d38a'
CREAM='#fff8e5'
MINT='#86efd0'
MUTED='#aed0c6'
RANKS='A 2 3 4 5 6 7 8 9 10 J Q K'.split()

W,H=112,154
X=[42+i*134 for i in range(7)]
SLOTS=X+[X[0],X[1]]+X[3:]

def rank(c):
    return c%13

def suit(c):
    return c//13

def red(c):
    return suit(c)%2

def follows(top,child):
    return red(top)!=red(child) and rank(top)==rank(child)+1

def fresh(draw=1):
    cards=list(range(52))
    random.SystemRandom().shuffle(cards)
    piles=[[cards.pop() for _ in range(i+1)] for i in range(7)]
    return dict(p=piles+[cards,[],[],[],[],[]],hidden=list(range(7)),draw=draw,moves=0)

def valid(s):
    try:
        p,h=s['p'],s['hidden']
        if len(p)!=13 or len(h)!=7 or s['draw'] not in (1,3) or type(s['moves'])!=int or s['moves']<0:
            return False
        cards=sum(p,[])
        if any(type(x)!=int for x in cards) or sorted(cards)!=list(range(52)):
            return False
        for i,n in enumerate(h):
            if type(n)!=int or not 0<=n<=min(i,max(0,len(p[i])-1)):
                return False
            if any(not follows(a,b) for a,b in zip(p[i][n:],p[i][n+1:])):
                return False
        return all(p[9+i]==list(range(i*13,i*13+len(p[9+i]))) and len(p[9+i])<=13 for i in range(4))
    except (KeyError,ValueError,TypeError,IndexError):
        return False

def total(s):
    return sum(map(len,s['p'][9:]))

def legal(s,src,j,dst):
    p=s['p']
    if src==dst or src==7 or dst in (7,8) or not 0<=j<len(p[src]):
        return False
    if j<(s['hidden'][src] if src<7 else len(p[src])-1):
        return False
    c=p[src][j]
    if dst>=9:
        return j==len(p[src])-1 and dst==9+suit(c) and len(p[dst])==rank(c)
    return follows(p[dst][-1],c) if p[dst] else rank(c)==12

def move(s,src,j,dst):
    if not legal(s,src,j,dst):
        return False
    p=s['p']
    p[dst].extend(p[src][j:])
    del p[src][j:]
    if src<7 and j and j==s['hidden'][src]:
        s['hidden'][src]-=1
    s['moves']+=1
    return True

def draw_cards(s):
    stock,waste=s['p'][7:9]
    if stock:
        for _ in range(min(s['draw'],len(stock))):
            waste.append(stock.pop())
    elif waste:
        stock.extend(reversed(waste))
        waste.clear()
    else:
        return False
    s['moves']+=1
    return True

def reachable_waste(s):
    # The unfinished pass can have different groups from the next full pass.
    stock,waste=s['p'][7:9]
    cards=set(waste[-1:])
    for order in (stock[::-1],waste+stock[::-1]):
        for i in range(0,len(order),s['draw']):
            cards.add(order[min(i+s['draw'],len(order))-1])
    return cards

def stalled(s):
    if total(s)==52:
        return False
    cards=reachable_waste(s)
    initial=tuple(map(len,s['p'][9:]))
    # Explore rearrangements, including pulls back from foundations. Column
    # permutations and reversible loops do not count as progress.
    def signature(p):
        return (tuple(sorted((h,tuple(col)) for h,col in zip(s['hidden'],p))),
                tuple(map(len,p[9:])))
    queue=[s['p']]
    seen={signature(s['p'])}
    for p in queue:
        for card in cards:
            if len(p[9+suit(card)])==rank(card) or any(
                    follows(col[-1],card) if col else rank(card)==12 for col in p[:7]):
                return False
        for src,col in enumerate(p):
            if not col or src in (7,8):
                continue
            for j in range(s['hidden'][src] if src<7 else len(col)-1,len(col)):
                card=col[j]
                home=9+suit(card)
                for dst in ([home] if src<7 and j==len(col)-1 else [])+list(range(7)):
                    if dst==src:
                        continue
                    if dst>=9:
                        if len(p[dst])!=rank(card):
                            continue
                        if rank(card)>=initial[dst-9]:
                            return False
                    elif p[dst]:
                        if not follows(p[dst][-1],card):
                            continue
                    elif rank(card)!=12 or (src<7 and j==0):
                        continue
                    if src<7 and j and j==s['hidden'][src]:
                        return False
                    nxt=p.copy()
                    nxt[src]=col[:j]
                    nxt[dst]=p[dst]+col[j:]
                    key=signature(nxt)
                    if key not in seen:
                        if len(seen)>=300:
                            return False  # Inconclusive. Never declare a loss on timeout.
                        seen.add(key)
                        queue.append(nxt)
    return True


def finishable(s):
    return total(s)<52 and not any(s['hidden']) and not any(s['p'][7:9])

def finish(s):
    if not finishable(s):
        return False
    count=s['moves']
    while total(s)<52:
        for i,pile in enumerate(s['p'][:7]):
            if pile and move(s,i,len(pile)-1,9+suit(pile[-1])):
                break
        else:
            return False
    s['moves']=count+1
    return True

def star(x,y,r,n=4,ratio=.32):
    return [(x+sin(i*pi/n)*r*(ratio if i%2 else 1),y-cos(i*pi/n)*r*(ratio if i%2 else 1)) for i in range(n*2)]

def letterfont(size):
    for name in ('arialbd.ttf','DejaVuSans-Bold.ttf'):
        try:
            return ImageFont.truetype(name,size)
        except OSError:
            pass
    return ImageFont.load_default(size=size)

# Render card art in logical points before resizing it to the player's window.
def card_art(c,skin):
    z=3
    im=Image.new('RGBA',(W*z,H*z))
    d=ImageDraw.Draw(im)
    def pts(p):
        return [(round(x*z),round(y*z)) for x,y in p]
    def poly(p,color):
        d.polygon(pts(p),fill=color)
    def line(p,color,w=1):
        d.line(pts(p),fill=color,width=max(1,round(w*z)),joint='curve')
    def circle(x,y,r,color):
        d.ellipse(pts([(x-r,y-r),(x+r,y+r)]),fill=color)
    def border(n,col,b,w=1):
        d.rounded_rectangle(pts([(n,n),(W-n-.35,H-n-.35)]),radius=max(2,8-n*.42)*z,fill=col,outline=b,width=round(w*z))
    def pip(s,x,y,r,col,reverse=False):
        k=-1 if reverse else 1
        def shape(raw):
            poly([(x+a*r,y+b*r*k) for a,b in raw],col)
        if s==3:
            shape([(0,-1),(.78,0),(0,1),(-.78,0)])
        if s in (0,2):
            shape([(-.16,.25),(-.23,.76),(-.48,1),(.48,1),(.23,.76),(.16,.25)])
        if s==2:
            for a,b in [(0,-.5),(-.44,.18),(.44,.18)]:
                circle(x+a*r,y+k*b*r,r*.49,col)
        if s in (0,1):
            f=1 if s==1 else -1
            for a in (-.41,.41):
                circle(x+a*r,y-.32*k*r*f,.48*r,col)
            shape([(-.83,-.09*f),(0,.97*f),(.83,-.09*f)])
    if c<0:
        base,inner,gem=[('#182449','#253865','#67e3cf'),('#51213e','#743456','#ffc28b'),('#103f46','#155960','#f7d376')][skin]
        border(0,base,'#051e26',1.1)
        border(2.1,None,GOLD,1.3)
        border(5,inner,'#b6905a',.7)
        for y in range(12,148,13):
            for x in range(11,105,13):
                poly(star(x,y,5,4,.38),base)
                circle(x,y,.95,gem)
        for x in (12,100):
            for y in (13,141):
                poly(star(x,y,6),GOLD)
        for r,col,q in [(51,base,.6),(46,GOLD,.67),(44,base,.68),(36,gem,.74),(34,inner,.74)]:
            poly(star(56,77,r,8,q),col)
        circle(56,77,25,GOLD)
        circle(56,77,23,base)
        circle(68,77,6,GOLD)
        circle(68,77,4,base)
        poly([(35,71),(48,75),(68,75),(64,82),(57,85),(57,88),(64,91),(47,91),(54,88),(54,85),(46,81)],'#e69946')
        poly([(35,71),(48,74),(69,74),(66,78),(44,78)],GOLD)
        poly([(48,73),(57,68),(66,73)],GOLD)
        circle(57,67,2,CREAM)
        line([(38,69),(36,65),(40,62),(38,58)],gem,1.4)
        poly(star(48,62,4),CREAM)
        for y in (19,135):
            poly(star(56,y,8),GOLD)
        return im
    s,n=suit(c),rank(c)+1
    col='#bd324c' if red(c) else '#172b40'
    if skin:
        border(1,None,'#44827d',1.4)
        pip(s,56,77,23,'#4b8983')
        return im
    border(0,'#fff9e9','#092f32',.85)
    border(3,None,'#e5d8bd',.55)
    f=letterfont(19*z if n!=10 else 16*z)
    d.text((16*z,15*z),RANKS[n-1],fill=col,font=f,anchor='mm')
    pip(s,34 if n==10 else 31,15,6.6,col)
    corner=im.crop((4*z,4*z,42*z,26*z)).transpose(Image.Transpose.ROTATE_180)
    im.paste(corner,(70*z,128*z))
    if n==1:
        for i in range(16):
            a=i*pi/8
            poly(star(56+36*sin(a),77+39*cos(a),4 if i%2==0 else 2), '#c69d55')
        pip(s,56,77,27,col)
    elif n>=11:
        dark='#55223b' if red(c) else '#18345a'
        jewel='#ec8295' if red(c) else '#65d9c4'
        # Two mirrored court portraits.
        poly([(26,76),(28,66),(43,59),(70,59),(84,67),(86,76)],dark)
        poly([(36,77),(37,65),(56,72),(75,65),(76,77)],jewel)
        circle(56,50,17,dark)
        circle(56,51,13,'#df9c68')
        for x in (51,61):
            line([(x-2,50),(x+1,50)],dark,1.8)
        if n==13:
            poly([(42,53),(55,61),(70,53),(65,65),(56,70),(46,64)],dark)
        else:
            line([(53,57),(56,58),(59,57)],col,1)
        if n==11:
            for x in [48,63]:
                circle(x,40,10,dark)
            line([(39,44),(73,44)],GOLD,3)
        else:
            poly([(40,44),(36,30),(47,36),(56,25),(65,36),(76,30),(72,44)],'#d59b3b')
            line([(41,43),(71,43)],GOLD,3)
        poly(star(56,40,6,4,.6),jewel)
        pip(s,26,50,7,col)
        poly(star(86,50,7), '#c99a48')
        lower=im.crop((22*z,24*z,90*z,77*z)).transpose(Image.Transpose.ROTATE_180)
        im.paste(lower,(22*z,77*z))
        poly(star(56,77,13,8,.66),GOLD)
        pip(s,56,77,7,col)
    else:
        if n<4:
            points=[(56,39),(56,115)]+([(56,77)] if n==3 else [])
        else:
            rows=[39,115] if n<=5 else [39,77,115] if n<=8 else [36,63,91,118]
            points=[(x,y) for x in (31,81) for y in rows]
            if n in (5,9):points.append((56,77))
            if n in (7,8,10):points.append((56,56 if n<10 else 50))
            if n in (8,10):points.append((56,98 if n<10 else 104))
        for x,y in points:
            pip(s,x,y,10,col,y>77)
    return im


def felt():
    # Woven teal felt with a pair of stepped brass borders.
    im=Image.new('RGB',(1000,740),INK)
    d=ImageDraw.Draw(im)
    for y in range(78,660):
        k=max(0,1-abs(y-290)/430)
        d.line([(0,y),(999,y)],fill=(10+int(6*k),51+int(26*k),54+int(20*k)))
    for y in range(94,650,28):
        for x in range(11,1000,28):
            d.polygon(star(x,y,2),fill='#255553')
    for y in [78,660]:
        d.line([(0,y),(1000,y)],fill='#bb985d',width=2)
        for x in range(10,1000,24):
            d.polygon(star(x,y,3),fill=GOLD)
    for x in [16,984]:
        d.line([(x,102),(x,638)],fill='#43706b')
        for y in [102,370,638]:
            d.polygon(star(x,y,8),GOLD)
    return im

class Effects:
    """Short preloaded cues with a shared voice limit and per-event cooldowns."""
    def __init__(self):
        self.folder=aio_paths.tool_dir(NAME)
        self.path=self.folder/'sound.json'
        self.level=35
        self.card_back=0
        self.muted=False
        self.dirty=False
        self.clips={}
        self.playing=[]
        self.recent={}
        self.owner=False
        self.mixer=None
        try:
            pref=json.loads(self.path.read_text(encoding='utf8'))
            if type(pref['level'])==int and type(pref['mute'])==bool:
                self.level=max(0,min(100,pref['level']))
                self.muted=pref['mute']
                back=pref.get('card_back')
                if type(back) is int and 0<=back<3:
                    self.card_back=back
        except (OSError,ValueError,KeyError,TypeError):
            pass
        try:
            import pygame.mixer as mixer
        except (ImportError,OSError):
            return
        self.mixer=mixer
        try:
            if not mixer.get_init():
                mixer.init(frequency=24000,size=-16,channels=2,buffer=512)
                self.owner=True
            for wav in (Path(__file__).parent/'sounds').glob('harp_*.wav'):
                self.clips[wav.stem.removeprefix('harp_')]=mixer.Sound(str(wav))
            self.volume()
        except (OSError,RuntimeError):
            self.close()

    def volume(self):
        for clip in self.clips.values():
            clip.set_volume(0 if self.muted else self.level/100)
        if self.muted or not self.level:
            self.quiet()

    def quiet(self):
        for clip in self.clips.values():
            clip.stop()
        self.playing.clear()

    def play(self,key):
        if self.muted or not self.level or key not in self.clips:
            return
        now=time.monotonic()
        if now-self.recent.get(key,-1)<.055:
            return
        self.playing=[ch for ch in self.playing if ch.get_busy()]
        if len(self.playing)>=2:
            self.playing.pop(0).fadeout(18)
        channel=self.clips[key].play()
        if channel is not None:
            self.playing.append(channel)
            self.recent[key]=now

    def save(self):
        if self.dirty:
            try:
                atomic_write(self.path,json.dumps(dict(level=self.level,mute=self.muted,card_back=self.card_back)).encode())
                self.dirty=False
            except OSError:
                pass

    def close(self):
        self.save()
        self.quiet()
        self.clips.clear()
        if self.owner:
            self.mixer.quit()
            self.owner=False


class Game:
    def adjust(self,value):
        level=int(float(value))
        if level==self.audio.level:
            return
        self.audio.level=level
        self.audio.muted=False
        self.audio.dirty=True
        self.audio.volume()
        self.render()

    def commit_volume(self,event):
        self.c.focus_set()
        self.audio.save()
        self.audio.play('place')

    def __init__(self,page,root):
        self.root=root
        self.c=c=theme.Canvas(page,bg=INK,highlightthickness=0,width=1,height=1,takefocus=1)
        c.pack(fill='both',expand=True)
        self.file=aio_paths.tool_dir(NAME)/'deal.json'
        self.state=fresh()
        self.pending=False
        self.notice=''
        self.error=''
        if self.file.is_file():
            try:
                state=json.loads(self.file.read_text(encoding='utf8'))
                if not valid(state):
                    raise ValueError()
                self.state=state
            except (ValueError,TypeError,OSError):
                self.notice='Could not restore that deal. A fresh deck is ready.'
        self.checked=None
        self.blocked=False
        self.selected=self.press_at=self.overlay=None
        self.drag=False
        self.buttons=[]
        self.cache={}
        self.art={}
        self.mat=felt()
        self.size=None
        self.timer=None
        self.started=self.frame=None
        self.closed=False
        self.audio=Effects()
        self.back=self.audio.card_back
        self.slider=theme.Scale(c,from_=0,to=100,orient='horizontal',showvalue=False,
                                bg=INK,troughcolor='#43706b',highlightthickness=0)
        self.slider.set(self.audio.level)
        self.slider.config(command=self.adjust)
        self.slider.bind('<ButtonRelease-1>',self.commit_volume)
        if not self.file.is_file():
            self.audio.play('shuffle')
        c.bind('<Map>',lambda e:c.focus_set())
        c.bind('<Configure>',self.resize)
        c.bind('<ButtonPress-1>',self.press)
        c.bind('<B1-Motion>',self.motion)
        c.bind('<ButtonRelease-1>',self.release)
        c.bind('<Double-Button-1>',self.double)
        c.bind('<KeyPress>',self.key)
        c.bind('<FocusOut>',self.blur)
        c.bind('<Motion>',self.pointer)

    def stop(self):
        self.closed=True
        self.end_show()
        self.audio.close()
        if self.timer is not None:
            self.root.after_cancel(self.timer)
            self.timer=None
        self.flush()

    def flush(self):
        if self.pending:
            try:
                atomic_write(self.file,json.dumps(self.state).encode())
                self.pending=False
                self.error=''
            except OSError:
                self.error='Could not save. Check the app folder.'
        return not self.pending

    def resize(self,e):
        if self.closed:
            return
        if self.timer is not None:
            self.root.after_cancel(self.timer)
        self.timer=self.root.after(35,self.layout)

    def layout(self):
        self.timer=None
        c=self.c
        w,h=c.winfo_width(),c.winfo_height()
        if min(w,h)<30 or self.closed:
            return
        self.s=min(w/1000,h/740)
        self.ox=(w-1000*self.s)/2
        self.oy=(h-740*self.s)/2
        self.size=w,h
        self.cache.clear()
        self.background=ImageTk.PhotoImage(self.mat.resize((round(1000*self.s),round(740*self.s)),Image.Resampling.LANCZOS),master=c)
        self.press_at=None
        self.drag=False
        self.render()

    def point(self,e):
        return (e.x-self.ox)/self.s,(e.y-self.oy)/self.s

    def text(self,x,y,label,n=16,color=CREAM,bold=False,anchor='center',font='Arial'):
        self.c.create_text(self.ox+x*self.s,self.oy+y*self.s,text=label,anchor=anchor,fill=color,
                           font=(font,-max(7,round(n*self.s)),'bold' if bold else 'normal'))

    def box(self,x,y,w,h,color,border='',radius=8,width=1):
        r=radius
        path=[x+r,y,x+w-r,y,x+w,y,x+w,y+r,x+w,y+h-r,x+w,y+h,x+w-r,y+h,
              x+r,y+h,x,y+h,x,y+h-r,x,y+r,x,y,x+r,y]
        self.c.create_polygon(*[(self.ox if i%2==0 else self.oy)+a*self.s for i,a in enumerate(path)],
                              fill=color,outline=border,smooth=True,width=max(1,width*self.s))

    def button(self,x,y,w,label,action,style=''):
        bg,fg,border=('#173f42',CREAM,'#43706b')
        if style=='gold':
            bg,fg,border=GOLD,INK,GOLD
        if style=='jade':
            bg,fg,border=MINT,INK,MINT
        self.box(x,y,w,42,bg,border,10)
        self.text(x+w/2,y+21,label,16,fg,True)
        self.buttons.append((x,y,w,action))

    def compact(self,c,x,y,gap):
        # Compress just the exposed part of long runs, keeping both rank and suit visible.
        depth=max(8,round(gap*self.s))
        key=(c,'index',depth)
        if key not in self.cache:
            self.photo(c)
            upper=self.art[c,0].crop((0,0,W*3,26*3))
            upper=upper.resize((round(W*self.s),depth+1),Image.Resampling.LANCZOS)
            self.cache[key]=ImageTk.PhotoImage(upper,master=self.c)
        self.c.create_image(self.ox+x*self.s,self.oy+y*self.s,image=self.cache[key],anchor='nw')

    def photo(self,c,style=0):
        key=c,style
        if key not in self.cache:
            if key not in self.art:
                self.art[key]=card_art(*key)
            image=self.art[key].resize((round(W*self.s),round(H*self.s)),Image.Resampling.LANCZOS)
            self.cache[key]=ImageTk.PhotoImage(image,master=self.c)
        return self.cache[key]

    def card(self,c,x,y,style=0,tag='card'):
        self.c.create_image(self.ox+x*self.s,self.oy+y*self.s,image=self.photo(c,style),anchor='nw',tags=tag)

    def celebrate(self):
        self.started=time.monotonic()
        self.burst=[]
        for wave in range(13):
            for suit in range(4):
                x=240+150*suit
                vx=random.uniform(410,735)*(-1 if (wave+suit)%2 else 1)
                self.burst.append((.26*wave+.06*suit,13*suit+12-wave,x,vx,
                                   random.uniform(-510,40),random.uniform(.62,.87)))
        self.audio.quiet()
        self.audio.play('win')
        self.render()
        self.animate()

    def end_show(self):
        if self.frame is not None:
            self.root.after_cancel(self.frame)
            self.frame=None
        self.started=None
        self.audio.quiet()
        if not self.closed:
            self.render()

    def animate(self):
        self.frame=None
        now=time.monotonic()-self.started
        if now>=5.25:
            self.end_show()
            return
        c=self.c
        c.delete('flight')
        # Sample the same ballistic path at earlier times for short card trails.
        for delay,card,x0,vx,vy,bounce in self.burst:
            age=now-delay
            if not 0<=age<2.1:
                continue
            for step in (3,2,1,0):
                t=age-step*.034
                if t<0:
                    continue
                x=x0+vx*t
                if x<-W or x>1000:
                    continue
                speed=(vy*vy+2*2050*365)**.5
                after=t-(speed-vy)/2050
                y=132+vy*t+1025*t*t
                if after>=0:
                    speed*=bounce
                    while speed>40 and after>2*speed/2050:
                        after-=2*speed/2050
                        speed*=bounce
                    y=497 if speed<=40 else 497-speed*after+1025*after*after
                self.card(card,x,y,tag='flight')
        for i in range(38):
            t=(now*.85+i*.137)%1
            x=(i*377+34*sin(6*t+i))%1000
            y=98+553*t
            pts=star(x,y,2+7*sin(pi*t)**2)
            c.create_polygon(*[v for a,b in pts for v in (self.ox+a*self.s,self.oy+b*self.s)],
                             fill=(GOLD,MINT,CREAM)[i%3],tags='flight')
        c.tag_raise('banner')
        self.frame=self.root.after(17,self.animate)

    def render(self):
        if not self.size or self.closed:
            return
        c=self.c
        c.delete('all')
        c.create_image(self.ox,self.oy,image=self.background,anchor='nw')
        self.buttons=[]
        self.locations={}
        self.tops={}
        if self.started is not None:
            self.slider.place_forget()
            self.box(268,8,464,66,INK,GOLD,15)
            self.text(500,40,'All 52 home!',32,GOLD,True,font='Georgia')
            self.text(500,706,'Click or press Space to skip',17,CREAM,True)
            for item in c.find_all()[-3:]:
                c.addtag_withtag('banner',item)
            return
        s=self.state
        p=s['p']
        key=(s['moves'],s['draw'],tuple(map(tuple,p)),tuple(s['hidden']))
        if self.checked!=key:
            self.checked=key
            self.blocked=stalled(s)
            if self.blocked:
                self.overlay='stuck'
        for i in range(8):
            a=i*pi/4
            x,y=61+19*cos(a),39+19*sin(a)
            self.box(x-2,y-2,4,4,GOLD)
        self.text(61,39,'D',28,GOLD,True,font='Georgia')
        self.text(96,38,NAME,32,CREAM,True,'w','Georgia')
        self.text(443,27,'MOVES',12,MUTED,True)
        self.text(443,51,str(s['moves']),21,CREAM,True)
        self.text(568,27,'HOME',12,MUTED,True)
        self.text(568,51,f'{total(s)} / 52',21,GOLD,True)
        self.button(671,18,92,'Rules','rules')
        self.button(775,18,183,'New deal','new','gold')
        self.text(98,100,f'STOCK   {len(p[7])}',12,MUTED,True)
        self.text(232,100,'WASTE',12,MUTED,True)
        self.text(701,100,'F O U N D A T I O N S',12,MUTED,True)
        for i in range(7,13):
            x,y=SLOTS[i],115
            self.tops[i]=(x,y)
            self.box(x,y,W,H,'#103b3e','#47736b')
            if i==7:
                if p[i]:
                    self.card(-1,x,y,self.back)
                else:
                    self.text(x+W/2,y+H/2,'Recycle' if p[8] else 'Empty',16,MINT,True)
            elif i==8:
                start=max(0,len(p[8])-s['draw'])
                for j in range(start,len(p[8])):
                    a=x+32*(j-start)
                    self.locations[i,j]=(a,y)
                    self.tops[i]=a,y
                    self.card(p[8][j],a,y)
            elif p[i]:
                self.locations[i,len(p[i])-1]=(x,y)
                self.card(p[i][-1],x,y)
            else:
                self.card((i-9)*13,x,y,1)
        for i,x in enumerate(X):
            y=298
            self.box(x,y,W,H,'#133e40','#48756e')
            self.text(x+56,y+77,'K',29,'#538078',True,font='Georgia')
            hidden=s['hidden'][i]
            up=max(0,len(p[i])-hidden-1)
            down_gap=min(19,max(7,(641-y-H-25*up)/(hidden or 1)))
            face_gap=min(32,(641-y-H-down_gap*hidden)/(up or 1))
            self.tops[i]=(x,y)
            for j,card in enumerate(p[i]):
                self.locations[i,j]=(x,y)
                self.tops[i]=x,y
                if j<hidden:
                    self.card(-1,x,y,self.back)
                    y+=down_gap
                else:
                    if face_gap<26 and j<len(p[i])-1:
                        self.compact(card,x,y,face_gap)
                    else:
                        self.card(card,x,y)
                    y+=face_gap
        if self.selected:
            i,j=self.selected
            self.outline(self.locations[i,j],GOLD,self.tops[i][1])
        self.button(42,685,111,'Card back','skin')
        self.button(823,685,135,f'Draw {s["draw"]}','drawmode')
        if self.audio.clips:
            muted=self.audio.muted or not self.audio.level
            self.button(162,685,89,'Unmute' if muted else 'Mute','mute','jade' if muted else '')
            self.slider.place(x=self.ox+261*self.s,y=self.oy+706*self.s,width=202*self.s,anchor='w')
            self.text(495,706,f'{self.audio.level}%',14,MUTED,True)
        else:
            self.text(340,706,'Audio unavailable',14,MUTED)
        if self.blocked:
            self.text(681,706,'No moves left',17,GOLD,True)
        elif finishable(s):
            self.button(594,685,175,'Finish deal','finish','gold')
        else:
            msg=self.error or self.notice or 'Click or drag to move'
            self.text(681,706,msg,min(15,412/max(1,len(msg))),GOLD if self.error else MUTED)
        if self.overlay or total(s)==52:
            self.dialog()

    def outline(self,position,color,end=None):
        x,y=position
        self.box(x-3,y-3,W+6,H+6+(end-y if end is not None else 0),'',color,10,3)

    def dialog(self):
        self.buttons=[]
        self.box(225,189,550,350,'#061e25')
        self.box(225,181,550,350,'#0c3034',GOLD,18,2)
        title='You won!'
        lines=[f'All four suits complete in {self.state["moves"]} moves.','Every card is home.']
        if self.overlay=='stuck':
            title='No moves left'
            lines=['No more moves can advance this deal.',
                   'Going through the deck again won’t change that.',
                   'Start a fresh deal or look over the table.']
            self.button(309,451,176,'View table','cancel')
            self.button(516,451,176,'New deal','confirm','gold')
        elif self.overlay=='rules':
            title='How to play'
            lines=['Build each suit from Ace to King in the top row.',
                   'Stack cards downward in alternating colors.',
                   'Only a King or a stack starting with a King fills a gap.',
                   'Double-click a card to send it home. Space draws.',
                   'Recycle the stock as often as you like.',
                   'Out of moves? Some deals cannot be won. Try New deal.']
            self.button(426,453,148,'Back','cancel','jade')
        elif self.overlay in ('new','drawmode'):
            title='Start a new deal?'
            mode=4-self.state['draw'] if self.overlay=='drawmode' else self.state['draw']
            lines=[f'Draw {mode} from a freshly shuffled deck.',
                   'Your current game will be replaced.',
                   'The new deal saves after your first move.']
            self.button(309,451,176,'Cancel','cancel')
            self.button(516,451,176,'Deal cards','confirm','gold')
        else:
            for i in range(5):
                x,y=500+38*(i-2),384+abs(i-2)*5
                self.c.create_polygon(*[v for a,b in star(x,y,17 if i==2 else 11,5,.46)
                                        for v in (self.ox+a*self.s,self.oy+b*self.s)],fill=GOLD)
            self.button(425,450,150,'Play again','again','gold')
        self.text(500,234,title,32,GOLD,True,font='Georgia')
        for n,label in enumerate(lines):
            self.text(500,282+n*28,label,17,CREAM)

    def action_at(self,x,y):
        for left,top,width,key in self.buttons:
            if left<=x<=left+width and top<=y<=top+42:
                return key

    def identify(self,x,y):
        for i in range(13):
            left,low=self.tops[i]
            top=115 if i>=7 else 298
            if not left-4<=x<=left+W+4 or not top-4<=y<=low+H+4:
                continue
            pile=self.state['p'][i]
            if i>=7:
                return i,len(pile)-1
            for j in range(len(pile)-1,-1,-1):
                if self.locations[i,j][1]<=y+1:
                    return i,j
            return i,-1
        return None

    def pointer(self,e):
        if not self.size or self.press_at:
            return
        x,y=self.point(e)
        active=self.action_at(x,y) or (not self.overlay and total(self.state)<52 and self.identify(x,y))
        self.c.config(cursor='hand2' if active else '')

    def clear(self):
        self.selected=self.press_at=None
        self.drag=False
        self.notice=''

    def change(self,fn,*args):
        if not self.flush():
            return
        before=json.dumps(self.state)
        sound='place'
        if fn is draw_cards:
            stock=self.state['p'][7]
            sound='recycle' if not stock else 'three' if self.state['draw']==3 and len(stock)>1 else 'draw'
        if fn(self.state,*args):
            self.pending=True
            self.flush()
            self.clear()
            if total(self.state)==52:
                self.celebrate()
                return
            self.audio.play(sound)
        else:
            self.state=json.loads(before)
            self.clear()
            self.notice='That card cannot move there.'
        self.render()

    def command(self,action):
        if action=='mute':
            if not self.audio.level:
                self.audio.level=35
                self.slider.set(35)
                self.audio.muted=False
            else:
                self.audio.muted=not self.audio.muted
            self.audio.dirty=True
            self.audio.volume()
            self.audio.save()
            self.render()
            return
        if action=='stock':
            if self.blocked:
                self.overlay='stuck'
                self.render()
                return
            self.change(draw_cards)
            return
        if action=='finish':
            self.change(finish)
            return
        self.clear()
        if action=='skin':
            self.back=(self.back+1)%3
            self.audio.card_back=self.back
            self.audio.dirty=True
            self.audio.save()
        elif action=='cancel':
            self.overlay=None
        elif action in ('rules','new','drawmode'):
            self.overlay=action
        elif action in ('confirm','again') and self.flush():
            mode=self.state['draw']
            if self.overlay=='drawmode':
                mode=4-mode
            self.state=fresh(mode)
            self.audio.play("shuffle")
            self.overlay=None
        self.render()

    def press(self,e):
        if self.started is not None:
            self.end_show()
            return
        if not self.size:
            return
        self.c.focus_set()
        x,y=self.point(e)
        action=self.action_at(x,y)
        if action:
            self.command(action)
            return
        if self.overlay or total(self.state)==52:
            return
        pos=self.identify(x,y)
        if not pos:
            self.clear()
            self.render()
            return
        i,j=pos
        if i==7:
            self.command('stock')
            return
        if self.selected and legal(self.state,*self.selected,i):
            self.change(move,*self.selected,i)
            return
        if j<0 or (i<7 and j<self.state['hidden'][i]):
            self.clear()
            self.render()
            return
        same=self.selected==pos
        self.clear()
        self.selected=pos
        self.press_at=x,y,same
        self.render()

    def motion(self,e):
        if not self.press_at or not self.selected:
            return
        x,y=self.point(e)
        px,py,_=self.press_at
        if not self.drag and abs(x-px)+abs(y-py)<5:
            return
        i,j=self.selected
        if not self.drag:
            self.drag=True
            for k in range(j,len(self.state['p'][i])):
                a,b=self.locations[i,k]
                pile=self.state['p'][i]
                if k+1<len(pile) and self.locations[i,k+1][1]-b<26:
                    self.compact(pile[k],a,b,self.locations[i,k+1][1]-b)
                    self.c.addtag_withtag('dragged',self.c.find_all()[-1])
                else:
                    self.card(pile[k],a,b,tag='dragged')
            self.lastpos=px,py
        self.c.move('dragged',(x-self.lastpos[0])*self.s,(y-self.lastpos[1])*self.s)
        self.lastpos=x,y

    def release(self,e):
        if not self.press_at:
            return
        px,py,same=self.press_at
        self.press_at=None
        if self.drag:
            self.drag=False
            x,y=self.point(e)
            a,b=self.locations[self.selected]
            targets=[]
            for i,(left,top) in self.tops.items():
                if legal(self.state,*self.selected,i):
                    dx,dy=abs(a+x-px-left),abs(b+y-py-top)
                    if dx<W*.72 and dy<H*.79:
                        targets.append((dx+dy,i))
            pos=self.identify(x,y)
            if pos and legal(self.state,*self.selected,pos[0]):
                self.change(move,*self.selected,pos[0])
                return
            if targets:
                self.change(move,*self.selected,min(targets)[1])
                return
            self.clear()
        elif same:
            self.clear()
        self.render()

    def double(self,e):
        if not self.size or self.overlay or total(self.state)==52:
            return
        x,y=self.point(e)
        pos=self.identify(x,y)
        if self.action_at(x,y) or (pos and pos[0]==7):
            self.press(e)
        elif pos and pos==self.selected:
            i,j=pos
            card=self.state['p'][i][j]
            dest=9+suit(card)
            if legal(self.state,i,j,dest):
                self.change(move,i,j,dest)
            else:
                self.notice='That card is not ready for home.'
                self.render()

    def blur(self,e):
        if self.press_at:
            self.clear()
            self.render()

    def key(self,e):
        key=e.keysym.lower()
        if self.started is not None:
            if key in ('escape','space','return'):
                self.end_show()
            elif key=='m':
                self.command('mute')
            return 'break'
        if self.press_at:
            if key=='escape':
                self.command('cancel')
            return 'break'
        if self.overlay:
            if key=='escape':
                self.command('cancel')
            return 'break'
        if total(self.state)==52:
            if key=='return':
                self.command('again')
            return 'break'
        action={'m':'mute','space':'stock','n':'new','escape':'cancel','f1':'rules'}.get(key)
        if action:
            self.command(action)
            return 'break'

def build(parent,root):
    page=theme.Frame(parent)
    game=Game(page,root)
    return page,game.stop
