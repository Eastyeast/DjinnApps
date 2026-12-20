"""Djinn Pin — The Midnight Palace."""
import json
import os
from pathlib import Path
import tempfile
import aio_paths
import theme

NAME = "Djinn Pin"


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
from math import sin, cos, pi, hypot, ceil
from PIL import Image, ImageDraw, ImageTk

GOLD='#ffd37b'
ICE='#60ffe5'
PINK='#ff699d'
INK='#100e29'
WHITE='#fff4dc'
DIM='#b7b4db'
GEMS=[(89,199),(311,199),(79,347),(321,347)]
LAMP=(200,272)
COINS=[(65,125),(200,110),(335,125),(130,300),(270,300),(170,408),(230,408)]
WALLS=[(12,125,12,520),(388,125,388,520),(12,520,102,604),(388,520,298,604)]
for x,sign in [(12,1),(388,-1)]:
    points=[(x+sign*103*(1-cos(i*pi/32)),125-103*sin(i*pi/32)) for i in range(17)]
    WALLS.extend((*a,*b) for a,b in zip(points,points[1:]))
WALLS.append((115,22,285,22))
SLINGS=[]
for x,s in [(56,1),(344,-1)]:
    a,b,c=(x,451),(x,500),(x+62*s,546)
    SLINGS.extend([(*a,*b),(*b,*c),(*c,*a)])

# Center lines in table coordinates. Sample at nearly uniform distance for
# both the polished wire guides and the ball carried on top of them.
def make_ramp(side):
    control=[(133,407),(132,378),(125,311),(130,258),(146,198),
             (140,159),(114,135),(78,131),(49,151),(35,196),
             (34,272),(34,426),(34,497),(39,523),(63,546),(91,569)]
    pts=[control[0]]+control+[control[-1]]
    path=[]
    for i in range(1,len(pts)-2):
        for j in range(160):
            t=j/160
            def curve(a,b,c,d):
                return b+.5*t*(c-a+t*(2*a-5*b+4*c-d+t*(3*b-a-3*c+d)))
            x,y=[curve(*axis) for axis in zip(*pts[i-1:i+3])]
            x=200+side*(200-x)
            if not path or hypot(x-path[-1][0],y-path[-1][1])>=1:
                path.append((x,y))
    return path

RAMPS=[make_ramp(i) for i in (-1,1)]
LANES=[(x,63,x,105) for x in range(88,313,56)]
DROPS=[(168,380),(200,375),(232,380)]
POPS=[(86,438),(314,438)]
GUIDES=[(x,409,x,452) for x in (56,344)]
COLORS=('#56f5ff','#ff71b3')

class Effects:
    """Short preloaded cues with a shared voice limit and per-event cooldowns."""
    def __init__(self):
        self.folder=aio_paths.tool_dir(NAME)
        self.path=self.folder/'sound.json'
        self.level=40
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
            for wav in (Path(__file__).parent/'sounds').glob('*.wav'):
                self.clips[wav.stem]=mixer.Sound(str(wav))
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
        if now-self.recent.get(key,-1)<(.055 if key=='flip' else .105):
            return
        self.playing=[ch for ch in self.playing if ch.get_busy()]
        # Leave two channels for flippers and mission cues during multiball.
        limit=3 if key in ('gem','pop','lane','drop','coin','lamp') else 5
        if len(self.playing)>=limit:
            return
        channel=self.clips[key].play()
        if channel is not None:
            self.playing.append(channel)
            self.recent[key]=now

    def save(self):
        if self.dirty:
            try:
                atomic_write(self.path,json.dumps(dict(level=self.level,mute=self.muted)).encode())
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


# Both side courts share the main playfield, including during multiball.
COURTS=[]
JEWELS=[]
for side in (1,-1):
    points=[(200+side*(x-200),y) for x,y in [(12,125),(-64,145),(-94,186),(-94,413),(12,520)]]
    COURTS.extend((*a,*b) for a,b in zip(points,points[1:]))
    JEWELS.extend((200+side*(x-200),y) for x,y in [(-39,204),(-11,282),(-52,362)])
MILESTONES=[(10000,'Comet Chase'),(20000,'Djinn & Bazaar'),(35000,'Lamp & wishes'),
            (50000,'Elemental ball'),(75000,'Secret vault'),(100000,'Golden balls')]

class Table:
    def __init__(self,play=lambda key:None):
        self.play=play
        self.score=self.wish=self.rush=self.charge=self.age=0
        self.remaining=3  # Unused manual launches. Live balls are tracked separately.
        self.mode='ready'
        self.x,self.y=522,611
        self.vx=self.vy=0
        self.flip=[0,0]
        self.fx=[]
        self.coins=set()
        self.sling_ready=0
        self.note=''
        self.until=0
        self.trail=[]
        self.count=1
        self.extra=[]
        self.boss=self.collected=self.victories=self.hp=0
        self.combo=self.combo_end=self.peak=self.nudge_ready=0
        self.portal_ready=0
        self.targets=set()
        self.multiball=False
        self.sweet=.62
        self.rings=[]
        self.spins=self.spin_angle=self.spin_speed=self.spin_lock=0
        self.comet_time=self.comet_clock=self.catches=0
        self.ride=None
        self.ramps=set()
        self.drops=set()
        self.reset_bank=0
        self.lanes=set()
        self.lane_reset=0
        self.last_pop=[-1,-1]
        self.circuits=self.banks=self.rollovers=0

    def guardian(self):
        if self.floor==100 and self.hp<=4:
            return 200+57*sin(3.1*self.age),483+10*cos(4*self.age)
        return 200+31*sin(self.age*(1.8+.16*min(5,self.victories))),144+6*cos(self.age*3)

    def comet(self,offset=0):
        t=self.comet_clock-offset
        return 200+55*sin(2.35*t),166+20*sin(4.7*t)

    def spin(self):
        self.spin_lock=self.age+.15
        self.spin_speed=min(42,12+abs(self.vy)*.04)
        self.play('lane')
        self.hit(200,429,300,ICE)
        if self.comet_time:
            return
        if self.score<10000:
            return
        self.spins+=1
        if self.spins==3:
            self.spins=0
            self.comet_time=18
            self.comet_clock=0
            self.say('Comet chase!')
            self.play('award')

    def nudge(self):
        if self.mode!='live' or self.age<self.nudge_ready or self.y>=(582 if self.mini else 650):
            return
        self.nudge_ready=self.age+5
        self.vy=min(self.vy-320,-250)
        self.vx+=110 if self.x<200 else -110
        for b in self.extra:
            if b[1]<650:
                b[3]=min(b[3]-320,-250)
        self.say('Nudge!')

    def bumper(self,x,y,value,col):
        self.combo=min(5,self.combo+1) if self.age<self.combo_end else 1
        self.combo_end=self.age+2+self.rank("Momentum")
        self.peak=max(self.peak,self.combo)
        self.play('lamp' if (x,y)==LAMP else 'pop' if (x,y) in POPS else 'gem')
        self.hit(x,y,value*self.combo,col)

    def next_stage(self):
        if self.multiball:
            self.play('duel')
            self.boss=30
            self.hp=min(7,3+self.floor//20)
            self.say('Defeat the djinn!')
        else:
            self.say('Rush complete!')
        self.multiball=False
        self.combo=self.combo_end=0

    def summon(self):
        self.play('multi')
        self.multiball=True
        self.extra.extend([[160,112,-185,270,[],None],[240,112,185,270,[],None]][:3-self.count])
        self.say('Triple multiball!')


    def light(self,gem=None):
        if self.score<35000:
            return
        if self.floor>=11:
            if gem is None:
                gem=next((pt for pt in GEMS if pt not in self.targets),GEMS[0])
            self.targets.add(gem)
            self.wish=len(self.targets)
        else:
            self.wish=min(4,self.wish+1)

    def launch(self):
        if self.mode=='ready' and self.remaining>0:
            self.remaining-=1
            self.play('launch')
            self.mode='shoot'
            if abs(self.charge-self.sweet)<=.08:
                self.play('award')
                self.hit(300,586,2500,GOLD)
                self.say('Skill shot +2,500')
                self.light()
            self.speed=(750+420*self.charge)*(1.14 if self.gold else 1)
            self.distance=0
            self.origin=self.y
            self.charge=0

    def hit(self,x,y,value,color):
        self.score+=value
        self.fx.append((x,y,value,color,self.age))

    def say(self,msg):
        self.note=msg
        self.until=self.age+1.6

    def contact(self,a,b,c,d,r=4,elastic=.78,kick=0,omega=0):
        dx,dy=c-a,d-b
        u=max(0,min(1,((self.x-a)*dx+(self.y-b)*dy)/(dx*dx+dy*dy or 1)))
        nx,ny=self.x-a-u*dx,self.y-b-u*dy
        dist=hypot(nx,ny)
        if dist>=r+10 or not dist:
            return False
        nx/=dist
        ny/=dist
        self.x+=nx*(r+10-dist)
        self.y+=ny*(r+10-dist)
        approach=(self.vx+omega*u*dy)*nx+(self.vy-omega*u*dx)*ny
        if approach>=0:
            return False
        impulse=max(-elastic*approach,kick)-approach
        self.vx+=nx*impulse
        self.vy+=ny*impulse
        return approach < -25 or kick>0

    def bat(self,i):
        s=1-2*i
        a=.39-.87*self.flip[i]
        x=200-98*s
        return x,604,x+s*73*cos(a),604+73*sin(a)

    def step(self,h,keys):
        self.age+=h
        self.fx=[f for f in self.fx if self.age-f[-1]<.55]
        self.rings=[r for r in self.rings if self.age-r[0]<.5]
        self.omega=[]
        for i,(arrow,letter) in enumerate((('left','a'),('right','d'))):
            old=self.flip[i]
            self.flip[i]=min(1,old+14*h) if arrow in keys or letter in keys else max(0,old-9*h)
            if old==0 and self.flip[i]>0:
                self.play("flip")
                # Move the completed rollover lights, leaving a fresh lane open.
                if self.mode=='live' and not self.lane_reset:
                    self.lanes={(lane+2*i-1)%4 for lane in self.lanes}
            self.omega.append((old-self.flip[i])*.87*(1-2*i)/h)
        if self.mode=='ready':
            if 'space' in keys:
                self.charge=min(1,self.charge+h*1.15)
            self.y=611+37*self.charge
            return
        if self.mode=='shoot':
            self.distance+=self.speed*h
            t=self.distance-self.origin+128
            if t<0:
                self.y=128-t
                self.x=522
            elif t<94*pi/2:
                self.x=428+94*cos(t/94)
                self.y=128-94*sin(t/94)
            elif t<94*pi/2+108:
                self.x=428-(t-94*pi/2)
                self.y=34
            else:
                self.x,self.y=320,40
                self.vx,self.vy=-self.speed*.57,55
                self.mode='live'
            return
        if self.mode!='live':
            return
        self.spin_angle=(self.spin_angle+self.spin_speed*h)%(2*pi)
        self.spin_speed=max(0,self.spin_speed-27*h)
        if not self.spin_speed:
            self.spin_angle=0
        if self.comet_time and not (self.rush or self.boss):
            self.comet_time=max(0,self.comet_time-h)
            self.comet_clock+=h
            if not self.comet_time:
                self.say('Comet escaped')
        if self.reset_bank and self.age>=self.reset_bank:
            self.drops.clear()
            self.code=[]
            self.reset_bank=0
        if self.lane_reset and self.age>=self.lane_reset:
            self.lanes.clear()
            self.lane_reset=0
        if self.rush:
            self.rush=max(0,self.rush-h)
            if not self.rush:
                self.next_stage()
        elif self.boss:
            self.boss=max(0,self.boss-h)
            if not self.boss:
                self.say('The djinn escaped')
        # All balls share a clock and the same pair of flippers.
        active=[[self.x,self.y,self.vx,self.vy,self.trail,self.ride]]+self.extra
        self.count=len(active)
        self.extra=[]
        for self.x,self.y,self.vx,self.vy,self.trail,self.ride in active:
            self.advance(h)
            if self.y<662:
                self.extra.append([self.x,self.y,self.vx,self.vy,self.trail,self.ride])
        self.resume_survivor()

    def resume_survivor(self):
        if self.extra:
            self.x,self.y,self.vx,self.vy,self.trail,self.ride=self.extra.pop(0)
            return
        self.play('drain')
        self.rush=self.boss=self.comet_time=0
        self.multiball=False
        self.pending_room=self.mini=''
        self.gold=False
        self.mode='ready' if self.remaining else 'over'
        self.x,self.y=522,611
        self.vx=self.vy=self.charge=0
        self.trail=[]
        self.ride=None
        self.sweet=random.choice([.36,.52,.68,.81])
        self.combo=self.combo_end=self.until=0
        if self.mode=='over':
            self.open_shop()
        elif self.cleared():
            self.advance_floor()

    def on_rail(self,h):
        side,position,speed=self.ride
        track=RAMPS[side]
        speed=min(790,max(345,speed+(360 if position>315 else -390)*h))
        position+=h*speed
        self.ride=side,position,speed
        self.x,self.y=track[min(int(position),len(track)-1)]
        if position>=len(track)-1:
            self.ride=None
            self.vx=165 if side==0 else -165
            self.vy=118
            self.play('award')
            self.mark('Ramps')
            self.wallet+=3
            if self.rank('Mint') or self.spirit==0:
                self.hit(200,345,1000*(self.rank('Mint')+int(self.spirit==0)),GOLD)
            if self.modifier=='Rich ramps':
                self.hit(200,330,4000,ICE)
            self.ramps.add(side)
            jackpot=len(self.ramps)==2
            self.hit(200,445,10000 if jackpot else 2000,COLORS[side])
            self.say('Twin ramps +10,000' if jackpot else 'Ramp complete +2,000')
            if jackpot:
                self.ramps.clear()
                self.circuits+=1
                self.try_bonus('Forge')
                self.rings.append((self.age,200,420,GOLD))

    def advance(self,h):
        if self.ride is not None:
            self.on_rail(h)
            return
        old_y=self.y
        for i,omega in enumerate(self.omega):
            self.contact(*self.bat(i),10,.38,0,omega)
        self.vy+=self.gravity()*h
        v=hypot(self.vx,self.vy)
        limit=1150 if self.gold else 1040
        if v>limit:
            self.vx*=limit/v
            self.vy*=limit/v
        self.x+=self.vx*h
        self.y+=self.vy*h
        for wall in (WALLS[2:] if self.y<145 else WALLS[2:4]):
            self.contact(*wall)
        if self.x<30 or self.x>370:
            for wall in COURTS:
                self.contact(*wall)
            for i,(x,y) in enumerate(JEWELS):
                if self.contact(x,y,x,y,19,.82,345):
                    self.play('gem')
                    self.hit(x,y,300,COLORS[i//3])
                    self.jewels.add(i)
                    if len(self.jewels)==6:
                        self.jewels.clear()
                        self.hit(200,404,5000,GOLD)
                        self.wallet+=4
                        self.play('award')
                        self.say('Six stars! +5,000')
                        self.sets+=1
                        self.try_bonus('Oasis')
            if 402<self.y<504:
                i=int(self.x>200)
                self.contact(*self.wing(i),8,.45,0,self.omega[i])
                if abs(self.vx)<45 and abs(self.vy)<45 and not self.flip[i]:
                    self.vx=110*(1-2*i)
        if self.x<-81 or self.x>481:
            self.x=max(-81,min(481,self.x))
            self.vx=abs(self.vx)*(1 if self.x<0 else -1)
        # A short rubber fillet joins the inlane floor to each flipper pivot.
        if 557<self.y<594:
            for side in (0,1):
                pivot=102+196*side
                sign=1-side*2
                if -15<(self.x-pivot)*sign<10 and not self.flip[side]:
                    if abs(self.vx)<52 and abs(self.vy)<60:
                        self.vx=sign*86
        if (old_y<428<=self.y or old_y>428>=self.y) and abs(self.x-200)<34 and self.age>=self.spin_lock:
            self.spin()
        if self.comet_time and not (self.boss or self.rush):
            cx,cy=self.comet()
            if hypot(cx-self.x,cy-self.y)<24:
                self.comet_time=0
                self.catches+=1
                self.play('win')
                self.hit(cx,cy,15000,ICE)
                self.say('Comet caught! +15,000')
                self.try_bonus('Starfall')
        if old_y>=407>self.y and self.vy<-140:
            for side,track in enumerate(RAMPS):
                if abs(self.x-track[0][0])<21:
                    self.play('rail')
                    self.ride=side,0,min(780,470+abs(self.vy)*.32)
                    self.trail.clear()
                    self.say('Moon ramp' if side==0 else 'Sun ramp')
                    return
        if self.y<124:
            for wall in LANES:
                self.contact(*wall,4,.72)
            if (old_y-84)*(self.y-84)<=0:
                for i in range(4):
                    x=116+i*56
                    if abs(self.x-x)<25 and i not in self.lanes:
                        self.play('lane')
                        self.lanes.add(i)
                        self.hit(x,100,500,ICE)
                        if len(self.lanes)==4:
                            self.play('award')
                            self.rollovers+=1
                            self.lane_reset=self.age+2
                            self.hit(200,145,5000,GOLD)
                            self.say('Four lanes +5,000')
                            if not (self.rush or self.boss):
                                self.light()
        if 350<self.y<473:
            for wall in GUIDES:
                self.contact(*wall,4)
            for i,(x,y) in enumerate(POPS):
                if self.contact(x,y,x,y,14,.85,425):
                    self.last_pop[i]=self.age
                    self.bumper(x,y,150,PINK)
            for i,(x,y) in enumerate(DROPS):
                if i not in self.drops and self.contact(x-10,y,x+10,y,5,.83,220):
                    self.play('drop')
                    self.drops.add(i)
                    self.mark('Drops')
                    self.code.append(str(i+1))
                    self.hit(x,y,400,WHITE)
                    if len(self.drops)==3:
                        self.play('award')
                        self.banks+=1
                        if self.score>=75000 and ''.join(self.code)==self.secret and not (self.rush or self.boss):
                            self.pending_room='Vault'
                        self.reset_bank=self.age+8
                        self.hit(200,421,3000,GOLD)
                        self.say('Bank down +3,000')
                        if not (self.rush or self.boss):
                            self.light()
        for wall in SLINGS:
            active=wall[1]==546 and self.age>self.sling_ready
            if self.contact(*wall,5,.69,345 if active else 0) and active:
                self.play('pop')
                self.sling_ready=self.age+1.25
                self.hit(self.x,self.y,50,PINK)
        if self.age>self.portal_ready and abs(self.y-282)<20 and abs(abs(self.x-200)-120)<18:
            self.play('portal')
            self.mark('Portals')
            if self.element==3:
                self.wallet+=4
                if not (self.boss or self.rush):
                    self.light()
            self.portal_ready=self.age+1.2
            sign=1 if self.x<200 else -1
            self.x=200+sign*102
            self.y=280
            self.vx=-sign*440
            self.vy=-random.uniform(180,400)
            self.trail.clear()
            self.hit(self.x,self.y,600,ICE)
            self.rings.append((self.age,self.x,self.y,ICE))
        if not self.boss:
            for x,y in self.posts():
                if self.contact(x,y,x,y,9,.93,330):
                    self.play('pop')
                    self.hit(x,y,350,ICE)
        if self.boss:
            x,y=self.guardian()
            if self.contact(x,y,x,y,27,.9,530):
                self.play('drop')
                self.hp-=1
                if self.floor==100 and self.hp==4:
                    self.say('Aim below the spinner!')
                self.hit(x,y,2000,PINK)
                if self.hp==0:
                    if self.floor<100:
                        self.play('win')
                    self.victories+=1
                    self.unlock(2)
                    self.mark('Duel wins')
                    self.boss=0
                    self.hit(200,428,25000,GOLD)
                    self.say('Duel won! +25,000')
                    self.rings.append((self.age,200,272,GOLD))
        for x,y in GEMS+[LAMP]:
            lamp=(x,y)==LAMP
            if self.contact(x,y,x,y,43 if lamp else 30,.94,480):
                self.vx+=random.uniform(-32,32)
                if self.rush:
                    self.bumper(x,y,750,GOLD)
                elif lamp and self.score>=35000 and self.wish==4:
                    self.targets.clear()
                    self.collected=0
                    self.play('rush')
                    self.pending_room="Lamp"
                    self.rings.append((self.age,x,y,GOLD))
                    self.wish=0
                    self.coins=set(COINS)
                    self.hit(x,y,2000,GOLD)
                    self.say('Inside the lamp!')
                else:
                    self.bumper(x,y,500 if lamp else 250, GOLD if lamp else ICE)
                    if not lamp and not self.boss:
                        self.light((x,y))
        if self.rush:
            for x,y in list(self.coins):
                if hypot(self.x-x,self.y-y)<23+7*self.rank("Magnet"):
                    self.play('coin')
                    self.coins.remove((x,y))
                    self.collected+=1
                    self.wallet+=2
                    if self.collected==3:
                        self.summon()
                    self.hit(x,y,2000 if self.rank('Fortune') else 1000,GOLD)
                    if not self.coins:
                        self.play('award')
                        self.hit(200,360,5000,GOLD)
                        self.coins=set(COINS)

SPIRITS=[
    ('Safa','Ramps pay 1,000 extra points.',''),
    ('Rami','Gem hits also pay 250 points.',''),
    ('Noor','Each new floor starts with 2 letters.','Win a djinn duel'),
    ('Ziya','Golden balls score triple.','Find a hidden chamber')]
ELEMENTS=[
    ('Fire','Gems pay twice their normal points.','#ff8954'),
    ('Ice','Slow gravity for easier shots.',ICE),
    ('Storm','Every third gem sends a 2,000 bolt.','#bc96ff'),
    ('Shadow','Portals grant coins and a WISH letter.',PINK)]
LOOT={
    'Long arms':(15,'Lengthen both flippers by 4 px.'),
    'Hourglass':(10,'Add 3s to every lamp visit.'),
    'Heart':(20,'Double pop bumper points.'),
    'Compass':(9,'Begin each floor with another letter.'),
    'Amber':(12,'Add 10% to all scoring.'),
    'Magnet':(8,'Widen coin pickup range by 7 px.'),
    'Feather':(9,'Reduce the nudge cooldown by 1s.'),
    'Mint':(14,'Ramps pay 1,000 extra points.'),
    'Sunstone':(16,'Guarantee a golden ball next launch.')}
GROUPS={'bazaar':['equipment','spirit','element','magic'],
        'equipment':['table','treasures','scoring'],'magic':['wish','pact']}
GEAR={'table':['Long arms','Feather','Magnet'],'treasures':['Heart','Hourglass','Compass'],
      'scoring':['Amber','Mint','Sunstone']}
PRICES={'Long arms':30000,'Feather':20000,'Magnet':20000,'Heart':40000,'Hourglass':25000,
        'Compass':25000,'Amber':30000,'Mint':25000,'Sunstone':100000}
MINI_WALLS=[(53,201,94,134),(94,134,306,134),(306,134,347,201),
            (347,201,347,475),(347,475,282,545),(53,201,53,475),(53,475,118,545)]
MINI_GEMS=[(129,248),(271,248),(200,342)]
MINI_COINS=[(117,177),(200,196),(283,177),(88,324),(312,324),(156,411),(244,411)]

# Score gate, jackpot, objective, targets, coin sockets
BONUS={
    'Starfall':(15000,18000,'Catch two shooting stars',
                [(121,235),(279,235),(121,390),(279,390)],[(200,174),(108,168),(292,168),(200,452)]),
    'Forge':(25000,24000,'Strike all four sun seals',
             [(200,198),(111,311),(289,311),(200,402)],[(112,210),(288,210),(151,360),(249,360)]),
    'Oasis':(30000,20000,'Collect five emeralds',
             [(118,274),(282,274),(200,375)],[(117,184),(283,184),(200,317),(91,399),(309,399),(200,463)])}
ROOM_NAMES={'Lamp':'Inside the Lamp','Vault':'Hidden Vault','Mirror':'Mirror Vault',
            'Starfall':'Starfall','Forge':'Sun Forge','Oasis':'Emerald Oasis'}

class Run(Table):
    def __init__(self,play=lambda key:None,unlocked=None):
        super().__init__(play)
        self.unlocked=set(unlocked or [])
        self.menu=''
        self.spirit=self.element=-1
        self.jewels=set()
        self.sets=0
        self.ruleset=7
        self.spent=0
        self.cart=[]
        self.wish_credits=0
        self.x=522
        self.floor=1
        self.wallet=0
        self.items={}
        self.offers=[]
        self.curse=''
        self.wishes=0
        self.wish_granted=False
        self.power=0
        self.gold=False
        self.floor_start=self.progress=self.gem_hits=0
        self.goal='Gems'
        self.need=5
        self.quota=20000
        self.code=[]
        self.secret=random.choice(['123','321','213','312','231','132'])
        self.mini=''
        self.mini_time=self.mini_hits=0
        self.treasure=set()
        self.bonus_marks=set()
        self.star_ready=0
        self.star_count=0
        self.bonus_floors={}
        self.focus_left=3.0
        self.in_order=True
        self.chest_open=False
        self.flow=0
        self.slow=False
        self.pending_room=''
        self.rooms=self.vaults=0
        self.done=False
        self.bought=set()
        self.after_shop=''
        self.last_unlocked=''
        self.bolt=0
        self.layout=3
        self.modifier="Calm"

    def wing(self,i):
        sign=1-2*i
        angle=.44-1.04*self.flip[i]
        x=200-247*sign
        return x,451,x+sign*56*cos(angle),451+56*sin(angle)

    def milestone(self):
        return next(((v,name) for v,name in MILESTONES if self.score<v),None)

    def rank(self,key):
        return self.items.get(key,0)

    def unlock(self,i):
        if i not in self.unlocked:
            self.unlocked.add(i)
            self.last_unlocked=SPIRITS[i][0]+' unlocked'

    def mark(self,name):
        if self.goal==name and not self.mini:
            self.progress=min(self.need,self.progress+1)

    def cleared(self):
        return self.progress>=self.need and (self.floor==100 or self.score-self.floor_start>=self.quota)

    def configure_floor(self):
        self.layout=random.randrange(4)
        self.floor_start=self.score
        self.progress=0
        tier=(self.floor-1)//10
        self.quota=20000+450*(self.floor-1)
        self.modifier=random.choice(['Swift','Calm','Low gravity','Rich ramps']) if self.floor>1 else 'Calm'
        if self.floor%10==0:
            self.goal,self.need='Duel wins',1
        elif self.floor>1:
            self.goal,self.need=random.choice([('Gems',5+tier),('Ramps',1+tier//3),
                ('Drops',2+tier//2),('Spinner',2+tier//2),('Lamp visits',1),('Portals',1+tier//3)])
        self.secret=''.join(random.sample('123',3))
        if self.floor%10==0:
            self.wallet+=10
        self.targets.clear()
        self.wish=0
        self.rush=self.boss=self.combo=self.combo_end=self.charge=0
        self.multiball=False
        self.fx=[]
        self.rings=[]
        self.lanes.clear()
        self.drops.clear()
        self.code=[]
        self.ramps.clear()
        self.reset_bank=self.lane_reset=self.nudge_ready=self.portal_ready=0
        # Keep the same shot and any earned multiball across floor changes.
        for _ in range(min(4,self.rank('Compass')+2*(self.spirit==2))):
            self.light()
        self.menu=''
        self.note=''
        self.until=0
        self.curse=''


    def advance_floor(self):
        if not self.cleared() or self.done or self.menu or self.mini or self.mode=='over':
            return
        if self.floor==100:
            self.mode='over'
            self.extra.clear()
            self.boss=self.rush=0
            self.done=True
            self.play('win')
        else:
            self.floor+=1
            self.configure_floor()
            self.play('award')

    def out_of_balls(self):
        return self.mode=='over' and self.remaining==0 and not self.extra and not self.done

    def balance(self):
        return self.score-self.spent

    def open_shop(self):
        if not self.out_of_balls() or self.score<20000:
            return
        self.menu='bazaar'
        self.unlocked.update((0,1))
        self.play('award')

    def catalog(self):
        if self.menu=='spirit':
            return [(name,20000,desc if i in self.unlocked else goal,i in self.unlocked)
                    for i,(name,desc,goal) in enumerate(SPIRITS)]
        if self.menu=='element':
            return [(name,50000,desc,True) for name,desc,_ in ELEMENTS]
        if self.menu=='wish':
            return [('Momentum',35000,'Keep combos alive for 1s longer.',True),
                    ('Fortune',35000,'Double the value of coin pickups.',True),
                    ('Star power',35000,'Add 25% to all scoring.',True)]
        if self.menu=='pact':
            return [('No nudge',20000,'2× on floor 1. No nudging.',True),
                    ('Short bats',20000,'2× on floor 1. Shorter flippers.',True),
                    ('Heavy ball',20000,'2× on floor 1. Stronger gravity.',True)]
        if self.menu in GEAR:
            return [(k,PRICES[k],LOOT[k][1],True) for k in GEAR[self.menu]]
        return []

    def choices(self):
        if not self.out_of_balls() or not self.menu:
            return []
        if self.menu=='bazaar':
            return [('Equipment','Flippers, bumpers and more',True),
                    ('Djinn   •   20,000','One companion for your next run',True),
                    ('Element   •   50,000','One special ball for your next run',True),
                    ('Wishes and curses','Spend lamp wishes or take a risk',True)]
        if self.menu=='equipment':
            return [('Table','Long arms, feather, magnet',True),
                    ('Treasures','Heart, hourglass, compass',True),
                    ('Scoring','Amber, mint, sunstone',True)]
        if self.menu=='magic':
            return [('Wishes   •   35,000 each',f'{self.wish_credits} earned inside the lamp',self.wish_credits>0),
                    ('Cursed treasure   •   20,000','Double points on the first floor',True)]
        result=[]
        for name,price,desc,available in self.catalog():
            group=self.menu
            owned=any(k==name for group_id,k in self.cart)
            taken=group in ('spirit','element','pact') and any(group_id==group for group_id,k in self.cart)
            if group=='wish' and not self.wish_credits:
                available=False
            label='Selected' if owned else 'Locked' if not available else 'Slot full' if taken else f'{price:,}'
            result.append((name+'   •   '+label,desc,
                           available and not owned and not taken and self.balance()>=price))
        return result

    def choose(self,i):
        opts=self.choices()
        if not 0<=i<len(opts) or not opts[i][2]:
            return
        self.last_unlocked=''
        if self.menu in GROUPS:
            self.menu=GROUPS[self.menu][i]
            self.play('lane')
            return
        name,cost,_,_=self.catalog()[i]
        self.spent+=cost
        self.cart.append((self.menu,name))
        if self.menu=='wish':
            self.wish_credits-=1
        self.play('coin')
        self.last_unlocked=name+' ready for next run'

    def next_run(self):
        new=Run(self.play,self.unlocked-{0,1})
        if not self.out_of_balls():
            return new
        for group,k in self.cart:
            if group=='spirit':
                new.spirit=next(i for i,r in enumerate(SPIRITS) if r[0]==k)
            elif group=='element':
                new.element=next(i for i,r in enumerate(ELEMENTS) if r[0]==k)
            elif group=='pact':
                new.curse=k
            elif k=='Star power':
                new.power+=1
            elif k=='Second life':
                new.items['Momentum']=1
            else:
                new.items[k]=1
        return new

    def launch(self):
        if self.mode!='ready' or self.menu or self.remaining<=0:
            return
        self.gold=bool(self.rank('Sunstone') or (self.score>=100000 and random.random()<.09))
        self.items['Sunstone']=0
        super().launch()
        if self.gold:
            self.say('Golden ball!')

    def bat(self,i):
        sign=1-2*i
        a=.39-.87*self.flip[i]
        x,y=(200-82*sign,545) if self.mini else (200-98*sign,604)
        length=(59 if self.mini else 73)+4*self.rank('Long arms')-12*(self.curse=='Short bats')
        return x,y,x+sign*length*cos(a),y+length*sin(a)

    def nudge(self):
        if self.curse=='No nudge':
            self.say('Nudge cursed')
        elif self.mode=='live' and self.age>=self.nudge_ready:
            super().nudge()
            self.nudge_ready-=self.rank('Feather')

    def hit(self,x,y,value,color):
        multiplier=(2 if self.curse else 1)*(1+.25*self.power+.1*self.rank('Amber'))
        if self.gold:
            multiplier*=3 if self.spirit==3 else 2
        super().hit(x,y,round(value*multiplier),color)
        if self.score>=35000 and not self.wish_granted:
            self.wishes=3
            self.wish_granted=True
            for _ in range(min(4,self.rank('Compass')+2*(self.spirit==2))):
                self.light()
            self.play('award')
            self.say('Lamp unlocked!')

    def bumper(self,x,y,value,col):
        if (x,y) in GEMS:
            self.mark('Gems')
            self.gem_hits+=1
            self.wallet+=1
            if self.spirit==1:
                value+=250
            if self.element==0:
                value*=2
            if self.element==2 and not self.gem_hits%3:
                self.bolt=self.age+.22
                self.hit(200,217,2000,'#c295ff')
        if (x,y) in POPS and self.rank('Heart'):
            value*=2
        super().bumper(x,y,value,col)

    def spin(self):
        self.mark('Spinner')
        super().spin()

    def try_bonus(self,room):
        if (self.score>=BONUS[room][0] and self.floor<100 and self.count==1
                and not (self.rush or self.boss or self.pending_room)
                and self.bonus_floors.get(room)!=self.floor):
            self.pending_room=room

    def shooting_star(self):
        return 200+99*sin(self.age*2.25),313+20*sin(self.age*3.7)

    def room_key(self):
        return 'Mirror' if self.mini=='Vault' and self.floor%2==0 else self.mini

    def wisps(self):
        n=min(3,self.mini_hits)
        for i in range(n):
            a=self.age*4.3+2*pi*i/n
            yield self.x+48*cos(a),self.y+48*sin(a)

    def room_tip(self):
        key=self.room_key()
        if key=='Starfall':
            return 'Hold Space to slow time',f'Focus left   {self.focus_left:.1f}s'
        if key=='Forge':
            return ('Seals break on impact','In order 1–4   +8,000' if self.in_order else 'Finish the remaining seals')
        if key=='Oasis':
            return 'Steer in the blue current','Hold A for left, D for right'
        if key=='Lamp':
            return 'Hits summon orbiting wisps','Wisps collect coins for you'
        if key=='Vault':
            return ('Chest opened!','+12,000 and 10 coins') if self.chest_open else ('Hit the chest in the middle' if len(self.bonus_marks)>=3 else 'Hit 3 different locks','Chest   +12,000 and 10 coins')
        return 'Your reflection takes coins','Clear both sides for +10,000'

    def room_progress(self):
        if self.mini=='Forge':
            return len(self.bonus_marks),4
        if self.mini=='Oasis':
            return 6-len(self.treasure),5
        if self.mini=='Starfall':
            return self.star_count,2
        if self.mini=='Lamp':
            return min(3,self.mini_hits),3
        if self.room_key()=='Vault':
            return min(3,len(self.bonus_marks)),3
        n=6
        return n-len(self.treasure),n

    def enter_room(self,room):
        self.pending_room=''
        if room=='Vault':
            self.vaults+=1
            self.unlock(3)
        elif room=='Lamp':
            self.rooms+=1
            self.mark('Lamp visits')
        self.mini=room
        self.mini_time=16+3*self.rank('Hourglass')
        self.mini_hits=0
        self.bonus_marks.clear()
        self.focus_left=3.0
        self.in_order=True
        self.chest_open=False
        self.flow=0
        self.slow=False
        self.star_count=self.star_ready=0
        self.treasure=set(MINI_COINS)
        if room in BONUS:
            self.bonus_floors[room]=self.floor
            self.treasure=set(BONUS[room][4])
            self.say(ROOM_NAMES[room])
        if room=='Vault' and self.floor%2:
            self.treasure={(117,177),(200,161),(283,177),(99,367),(301,367),(137,439),(263,439)}
        if room=='Vault' and self.floor%2==0:
            self.treasure={(100,190),(300,190),(200,276),(127,353),(273,353),(200,454)}
        self.x,self.y,self.vx,self.vy=200,252,235,-280
        self.ride=None
        self.trail=[]
        self.fx=[]
        self.rings=[]
        self.play('portal')

    def leave_room(self):
        room=self.mini
        earned,needed=self.room_progress()
        self.mini=''
        self.x,self.y,self.vx,self.vy=200,188,-260,-240
        self.trail=[]
        self.fx=[]
        if room=='Lamp':
            self.rush=20
            self.coins=set(COINS)
            self.collected=0
            if self.wishes and self.mini_hits>=3:
                self.wishes-=1
                self.wish_credits+=1
                self.say('Wish saved for Bazaar')
        elif room in BONUS:
            if earned>=needed:
                prize=BONUS[room][1]
                if room=='Forge' and self.in_order:
                    prize+=8000
                self.hit(200,188,prize,GOLD)
                self.play('win')
                self.say(f'Jackpot! +{prize:,}')
            else:
                self.say('Time up • coins kept')
        else:
            if self.floor%2==0 and not self.treasure:
                self.hit(200,188,10000,ICE)
                self.play('win')
            self.gold=self.score>=100000
            self.say('Golden ball!' if self.gold else 'Vault complete!')
        self.play('rush')

    def room_gems(self):
        if self.mini in BONUS:
            return BONUS[self.mini][3]
        if self.mini=='Lamp':
            return MINI_GEMS
        if self.floor%2==0:
            return [(136,251),(264,251),(200,347),(92,411),(308,411)]
        return [(200,218),(110,301),(290,301),(200,399)]

    def posts(self):
        if self.floor==1:
            return []
        x=143+10*sin(self.age*1.6)
        return [[(200,213)],[(x,183),(400-x,183)],[(145,320),(255,320)],[]][self.layout]

    def mini_step(self,h,keys):
        key=self.room_key()
        self.slow=key=='Starfall' and 'space' in keys and self.focus_left>0
        if self.slow:
            self.focus_left=max(0,self.focus_left-h)
            h*=.38
        self.age+=h
        self.mini_time=max(0,self.mini_time-h)
        self.fx=[f for f in self.fx if self.age-f[-1]<.55]
        for i,(arrow,letter) in enumerate((('left','a'),('right','d'))):
            old=self.flip[i]
            self.flip[i]=min(1,old+14*h) if arrow in keys or letter in keys else max(0,old-9*h)
            if old==0 and self.flip[i]:
                self.play('flip')
            self.contact(*self.bat(i),10,.38,0,(old-self.flip[i])*.87*(1-2*i)/h)
        if key=='Oasis':
            self.flow=int('d' in keys or 'right' in keys)-int('a' in keys or 'left' in keys)
            if 410<=self.y<501:
                self.vx+=(self.flow*1850-self.vx*1.4)*h
        self.vy+=self.gravity()*h
        speed=max(1,hypot(self.vx,self.vy)/900)
        self.vx/=speed
        self.vy/=speed
        self.x+=self.vx*h
        self.y+=self.vy*h
        for wall in MINI_WALLS:
            self.contact(*wall)
        if 521<self.y<541 and abs(self.vx)<45 and abs(self.vy)<50 and abs(abs(self.x-200)-82)<15:
            self.vx=88 if self.x<200 else -88
        if self.y>545:
            self.x=max(132,min(268,self.x))
        if self.mini=='Starfall' and self.age>=self.star_ready:
            sx,sy=self.shooting_star()
            if hypot(self.x-sx,self.y-sy)<29:
                self.star_count+=1
                self.star_ready=self.age+1
                self.hit(sx,sy,1500,GOLD)
                self.play('coin')
        for idx,(x,y) in enumerate(self.room_gems()):
            if key=='Forge' and idx in self.bonus_marks:
                continue
            if self.contact(x,y,x,y,24,.94,430):
                if key=='Forge':
                    self.in_order &= idx==len(self.bonus_marks)
                    self.play('drop')
                self.bonus_marks.add(idx)
                self.mini_hits+=1
                self.play('gem')
                self.hit(x,y,800,ICE)
        if key=='Vault' and len(self.bonus_marks)>=3 and not self.chest_open and hypot(self.x-200,self.y-302)<33:
            self.chest_open=True
            self.hit(200,302,12000,GOLD)
            self.wallet+=10
            self.play('win')
        collectors=[(self.x,self.y)]
        if key=='Lamp':
            collectors.extend(self.wisps())
        elif key=='Mirror':
            collectors.append((400-self.x,self.y))
        for x,y in list(self.treasure):
            if any(hypot(x-u,y-v)<23+7*self.rank('Magnet') for u,v in collectors):
                self.treasure.remove((x,y))
                self.wallet+=5 if self.mini=='Vault' else 2
                self.play('coin')
                self.hit(x,y,1000 if self.rank('Fortune') else 500,GOLD)
        earned,needed=self.room_progress()
        complete=earned>=needed if self.mini in BONUS else not self.treasure and self.mini_hits>=3
        if key=='Vault':
            complete=self.chest_open and not self.treasure
        elif key=='Mirror':
            complete=not self.treasure
        if self.y>=596:
            self.mini=''
            self.resume_survivor()
        elif self.y<587 and (not self.mini_time or complete):
            self.leave_room()

    def gravity(self):
        return 690*(1.12 if self.gold else 1)*(1.35 if self.curse=='Heavy ball' else 1)*(.79 if self.element==1 else 1)*(
            1.12 if self.modifier=='Swift' else .84 if self.modifier=='Low gravity' else 1)*(1+.0016*self.floor)

    def step(self,h,keys):
        if self.menu or self.mode=='over':
            return
        if self.mini:
            self.mini_step(h,keys)
            return
        super().step(h,keys)
        if self.floor==100:
            if self.cleared():
                self.advance_floor()
                return
            if self.mode=='live' and not self.boss and not self.rush:
                self.boss=60
                self.hp=8
                self.play('duel')
                self.say('The Last Keeper')
        if self.pending_room and self.mode=='live':
            self.enter_room(self.pending_room)


def star(x,y,r,n=4,ratio=.3):
    return [(x+sin(i*pi/n)*r*(ratio if i%2 else 1),y-cos(i*pi/n)*r*(ratio if i%2 else 1)) for i in range(2*n)]

# Sky, horizon, metal light, enamel, distant silhouette.
SKIES={
 'Lamp':('#140d42','#e351a0','#74f8ee','#3377b4','#52205e'),
 'Vault':('#220d31','#d28137','#ffe49a','#db6131','#602341'),
 'Mirror':('#0b1547','#7986ed','#92efff','#8365f3','#292264'),
 'Starfall':('#0a0a35','#5d39b4','#cfabff','#6d56cd','#28216a'),
 'Forge':('#280d25','#fd582c','#ffbb52','#d44331','#741e25'),
 'Oasis':('#061f38','#13bea2','#83ffbe','#109980','#0b5263')}

def room_art(key):
    z=2
    im=Image.new('RGB',(656*z,720*z),INK)
    d=ImageDraw.Draw(im)
    rng=random.Random(key)
    top,horizon,bright,mid,far=SKIES[key]
    def mix(a,b,f):
        f=max(0,min(1,f))
        return tuple(round(int(a[i:i+2],16)*(1-f)+int(b[i:i+2],16)*f) for i in (1,3,5))
    def pts(p):
        return [(round((x+108)*z),round(y*z)) for x,y in p]
    def poly(p,c):
        d.polygon(pts(p),c)
    def line(p,c,w=1):
        d.line(pts(p),c,width=max(1,round(w*z)),joint='curve')
    def orb(x,y,r,c,h=None):
        h=r if h is None else h
        d.ellipse(pts([(x-r,y-h),(x+r,y+h)]),c)
    def rect(x,y,u,v,c):
        d.rectangle(pts([(x,y),(u,v)]),c)
    def ring(x,y,r,c,w=1):
        d.ellipse(pts([(x-r,y-r),(x+r,y+r)]),outline=c,width=round(w*z))
    for j in range(720*z):
        y=j/z
        line([(-108,y),(548,y)],mix(top,horizon,max(0,1-abs(y-400)/345)**1.7),.5)
    for _ in range(370):
        x,y=rng.uniform(-106,546),rng.uniform(60,401)
        poly(star(x,y,rng.choice([.8,1,1.4,2,3,5])),rng.choice([bright,GOLD,WHITE]))
    # An engraved celestial disc behind the live bumpers.
    for r in (118,114,87,83):
        ring(200,300,r,mix(horizon,GOLD,.43))
    for j in range(48):
        a=j*pi/24
        x,y=200+101*sin(a),300+101*cos(a)
        poly(star(x,y,6 if j%4==0 else 2),GOLD)
    if key=='Starfall':
        for x,y in [(-32,225),(391,245),(172,272),(289,162),(540,152)]:
            poly([(x+69,y-58),(x-2,y),(x+2,y+2)],'#907bec')
            poly(star(x,y,7),WHITE)
        orb(200,298,71,'#dea8fb')
        for y in range(-68,70):
            w=(70**2-y*y)**.5
            line([(200-w,298+y),(200+w,298+y)],mix('#ffbdad','#502898',.51+y/145+.07*sin(y*.3)),1.5)
        for r in (96,101,106):
            line([(200+r*cos(i*.03),298-32*cos(i*.03)+15*sin(i*.03)) for i in range(105)],GOLD if r==101 else WHITE,2)
    elif key=='Forge':
        for i in range(24):
            a=i*pi/12
            poly([(200+r*sin(t),300+r*cos(t)) for r,t in [(71,a-.12),(107,a+.12),(71,a+.12)]],GOLD)
        orb(200,300,74,'#ff9a27')
        orb(200,300,65,'#ffe785')
        orb(200,300,59,'#90202b')
        # Hammer and anvil
        poly([(153,305),(247,305),(231,319),(217,321),(212,332),(224,339),(176,339),(188,331),(182,319),(167,317)],GOLD)
        line([(174,301),(210,266)],GOLD,8)
        line([(194,252),(225,280)],WHITE,17)
    elif key=='Oasis':
        orb(200,266,63,'#ffcc79')
        for j in range(7):
            rect(134,268+j*8,266,269+j*8,mix('#f3b964',far,j/7))
    elif key=='Lamp':
        orb(200,238,61,'#ffe5a8')
        orb(218,222,57,'#542365')
        for j in range(18):
            orb(207+13*sin(j*.32),263-j*3,3+j*.21,mix(ICE,'#65458b',j/19))
        ring(165,283,14,GOLD,4)
        poly([(162,277),(222,277),(255,265),(259,269),(232,287),(219,302),(199,307),(205,313),(180,313),(187,306),(171,299)],'#fa942e')
        poly([(162,277),(225,277),(258,265),(220,289),(169,286)],'#ffe599')
        orb(193,274,21,GOLD,5)
        orb(193,266,5,WHITE)
        poly(star(195,290,10),INK)
    else:
        for r in (78,72,55):
            orb(200,300,r,bright if r!=72 else far)
        for j in range(16):
            a=j*pi/8
            poly([(200,300),(200+54*sin(a),300+54*cos(a)),(200+54*sin(a+.39),300+54*cos(a+.39))],mid if j%2 else far)
    for layer,c in enumerate([far,mix(far,top,.45),top]):
        ridge=[(-108,600)]
        for x in range(-110,580,28):
            ridge.append((x,385+layer*46+rng.uniform(-53,37)+40*cos((x-200)/90)))
        poly(ridge+[(560,630)],c)
    if key=='Oasis':
        rect(-108,418,548,599,'#147b89')
        for j in range(250):
            x,y=rng.uniform(-108,548),rng.uniform(419,590)
            line([(x,y),(x+rng.uniform(4,34),y)],rng.choice([far,bright,mid]),1)
        for x,y in [(-48,317),(13,367),(400,350),(475,276)]:
            line([(x+19,528),(x,417),(x,y)],top,11)
            for side in (1,-1):
                for j in range(4):
                    a=(x+side*(35+j*14),y-77+j*41)
                    poly([(x,y),(x+side*36,y-86+j*35),a,(x+side*23,y-44+j*25)],top)
                    line([(x,y),a],far,2)
    if key in ('Vault','Mirror'):
        for side in (1,-1):
            for j in range(17):
                x=200+side*rng.uniform(170,302)
                h=rng.randrange(60,265)
                y=525+rng.randrange(-23,34)
                tip=(x+side*rng.uniform(-65,65),y-h)
                for k,c in enumerate([far,mid,bright]):
                    poly([tip,(x-31+20*k,y),(x-12+20*k,y)],c)
                line([tip,(x+29,y)],WHITE,1)
    elif key!='Oasis':
        for x in [-68,9,389,467,525]:
            y=rng.randrange(302,384)
            rect(x-24,y,x+24,541,top)
            orb(x,y,24,top)
            poly([(x-22,y-11),(x,y-46),(x+22,y-11)],top)
            line([(x,y-55),(x,y-39)],GOLD,2)
            poly(star(x,y-55,5),GOLD)
            for j in range(4):
                for u in (-12,0,12):
                    orb(x+u,y+12+23*j,3,rng.choice([mid,GOLD,bright]),7)
    for y in range(505,720):
        c=mix(top,INK,(y-510)/93)
        if y>=550:line([(-108,y),(548,y)],c,2)
    # Suspended brass lanterns.
    for x,y in [(-71,136),(0,208),(388,180),(465,120),(511,233)]:
        line([(x,0),(x,y)],GOLD,1)
        for k in range(20,y,24):
            orb(x,k,2,GOLD)
        for r,c in [(20,GOLD),(17,top),(13,mid),(8,bright)]:
            poly([(x,y-r*1.95),(x+r,y-12),(x+r*.72,y+15),(x,y+r*1.95),(x-r*.72,y+15),(x-r,y-12)],c)
        for v in (-14,15):
            line([(x-20,y+v),(x+20,y+v)],GOLD,3)
        poly(star(x,y,12),WHITE)
        poly(star(x,y+49,6),GOLD)
    for side in (-1,1):
        for layer in range(3):
            for j in range(10):
                x=200+side*(90+j*29)
                y=586+layer*18-32*sin(j*.5)
                orb(x,y,38, [far,top,INK][layer],26)
        for j in range(42):
            x=200+side*rng.uniform(113,294)
            y=rng.uniform(564,625)
            poly(star(x,y,rng.choice([1,1,2,3])),bright)
    for x in (-98,538):
        line([(x,0),(x,720)],GOLD,2)
        for y in range(20,720,35):
            poly(star(x,y,6),bright)
    for side in (-1,1):
        for j in range(5):
            x=200+side*(183+j*24)
            poly(star(x,645,10-j,8,.52),GOLD if j%2 else bright)
    for y,h,w in [(60,49,176),(655,48,167)]:
        for k,c in [(0,GOLD),(2,mid),(5,top)]:
            poly([(200+a*(w-k),y+b*(h-k)) for a,b in [(-1,0),(-.86,-1),(.86,-1),(1,0),(.86,1),(-.86,1)]],c)
    for wall in MINI_WALLS:
        a,b,x,y=wall
        for w,c in [(18,INK),(14,'#aa6430'),(11,GOLD),(7,mid),(3,WHITE)]:
            line([(a,b),(x,y)],c,w)
        for r,c in [(10,INK),(8,GOLD),(6,mid),(3,WHITE)]:
            orb(a,b,r,c)
    return im.resize((656,720),Image.Resampling.LANCZOS)


def artwork():
    # Supersample the inlaid brass rails, midnight sky and palace.
    z=3
    im=Image.new('RGB',(440*z,720*z),INK)
    d=ImageDraw.Draw(im)
    def pts(p):
        return [(round(x*z),round(y*z)) for x,y in p]
    def poly(p,c):
        d.polygon(pts(p),fill=c)
    def line(p,c,w=1):
        d.line(pts(p),fill=c,width=round(w*z),joint='curve')
    def orb(x,y,r,c,h=None):
        h=r if h is None else h
        d.ellipse(pts([(x-r,y-h),(x+r,y+h)]),fill=c)
    for y in range(720):
        t=max(0,1-abs(y-449)/405)**2
        line([(0,y),(440,y)],(19+int(128*t),17+int(41*t),54+int(89*t)))
    rng=random.Random(173)
    for _ in range(210):
        x,y=rng.randrange(23,382),rng.randrange(36,486)
        poly(star(x,y,rng.choice([1,1.6,2,4])),rng.choice([DIM,'#9776c3',GOLD]))
    for r in range(116,78,-3):
        orb(200,450,r,(242-3*(r-79),132-2*(r-79),134))
    orb(200,431,65,'#ffbd75')
    for y in range(423,495,9):
        line([(120,y),(280,y)],'#ea847f',2)
    for layer,color in enumerate(['#67367c','#382063','#211744']):
        bottom=465+layer*37
        for x in range(0,420,32):
            y=bottom-rng.randrange(12,69)
            w=rng.choice([7,15,20])
            poly([(x-w,y),(x+w,y),(x+w,bottom+65),(x-w,bottom+65)],color)
            orb(x,y,w,color,w*.83)
            poly([(x-w*.77,y-w*.5),(x,y-w-12),(x+w*.77,y-w*.5)],color)
            line([(x,y-w),(x,y-w-17)],color,1.5)
            orb(x,y-w-13,2,GOLD)
            for j in range(3):
                if rng.random()>.4:
                    line([(x,y+6+j*10),(x,y+10+j*10)],'#ed9865',2)
        poly([(0,bottom),(400,bottom),(400,720),(0,720)],color)
    for s in [-1,1]:
        x=200+s*84
        for y,w,h in [(365,5,125),(398,10,90),(433,14,75)]:
            poly([(x-w,y),(x+w,y),(x+w,y+h),(x-w,y+h)],'#25194c')
            line([(x-w-2,y),(x+w+2,y)],'#eb9586',2)
        orb(x,363,6,'#241848',9)
        line([(x,355),(x,339)],GOLD,1)
        for i in range(5):
            line([(x-6+i*3,407),(x-6+i*3,425)],'#bb658d')
    # Launch channel
    poly([(388,128),(438,128),(438,720),(388,720)],'#131431')
    for y in range(204,570,36):
        line([(405,y+7),(414,y),(423,y+7)],'#62568e',3)
    arc=[(320+108*cos(i*pi/48),128-108*sin(i*pi/48)) for i in range(25)]
    for w,col in [(15,'#382041'),(10,'#be693f'),(6,GOLD),(2,WHITE)]:
        line([(428,705)]+arc,col,w)
        for a,b,c,e in WALLS:
            line([(a,b),(c,e)],col,w)
            orb(a,b,w/2,col)
            orb(c,e,w/2,col)
    for x,s in [(12,1),(388,-1)]:
        for y in range(148,515,23):
            poly(star(x+s*12,y,4),GOLD)

        poly([(x,526),(x,720),(x+90*s,720),(x+90*s,610)],INK)
    for i in [0,3]:
        p=[(a,b) for a,b,c,e in SLINGS[i:i+3]]
        poly(p,'#aa275d')
        for w,col in [(13,'#521842'),(8,PINK),(2,WHITE)]:
            line(p+[p[0]],col,w)
        for a,b in p:
            orb(a,b,7,GOLD)
            orb(a,b,4,'#791c54')
        poly(star(p[0][0]+(17 if not i else -17),499,13),GOLD)
    # Star mosaic around the lamp
    for i in range(24):
        a=i*pi/12
        def radial(r,t):
            return (200+r*cos(t),272+r*sin(t))
        edge=[radial(54,a-.12),radial(86 if i%2 else 105,a),radial(54,a+.12)]
        line(edge,'#9c548e',1)
        poly(star(*radial(69,a),4), '#d391ac')
    for x,y in GEMS:
        for r,col in [(34,'#311646'),(31,GOLD),(28,'#925334'),(25,INK),(22,'#34d6da'),(20,'#136e96')]:
            orb(x,y,r,col)
        p=[(x,y-19),(x+15,y),(x,y+19),(x-15,y)]
        poly(p,ICE)
        poly([p[1],p[2],p[3]],'#159bb6')
        poly([p[0],p[1],(x,y+4)],'#33d2ce')
        poly([p[0],(x-5,y),p[3]],WHITE)
    x,y=LAMP
    for r,col in [(50,'#6f3867'),(46,GOLD),(43,'#9d5739'),(39,'#321847'),(36,'#542261')]:
        orb(x,y,r,col)
    for i in range(16):
        a=i*pi/8
        poly(star(x+42*sin(a),y+42*cos(a),3),WHITE)
    orb(220,271,11,GOLD,9)
    orb(220,271,8,'#542261',6)
    poly([(167,261),(189,268),(220,268),(214,279),(204,284),(205,288),(214,292),(185,292),(195,288),(196,284),(185,278)],'#efa437')
    poly([(166,260),(188,266),(220,266),(216,273),(184,272)],'#ffe68e')
    poly([(186,264),(201,255),(216,264)],GOLD)
    orb(201,254,3,WHITE)
    poly(star(201,274,6),WHITE)
    line([(171,257),(168,253),(173,248),(171,244)],ICE,2)
    poly(star(181,246,6),ICE)
    for side in [-1,1]:
        # Pierced brass corner plates
        def mirrored(points):
            return [(200+side*(200-a),b) for a,b in points]
        plate=mirrored([(6,534),(95,617),(95,707),(6,707),(6,534)])
        poly(plate,'#281d4b')
        line(plate,'#ab6d55',2)
        for j in range(3):
            a,b=25+24*j,630+20*j
            line(mirrored([(a,b-28),(a+11,b),(a,b+28),(a-11,b),(a,b-28)]),GOLD,1)
            poly(mirrored(star(a,b,9)),ICE if j==1 else PINK)
            line(mirrored([(a,558+j*23),(a,b-29)]),'#ad765c')
            line(mirrored([(a,b+28),(a,704)]),'#ad765c')
        for y in [141,395]:
            for x in [39,361]:
                poly(star(x,y,8),GOLD)
    for x in (135,265):
        poly(star(x,537,6),GOLD)
    def chrome(path,width):
        for w,col,dx,dy in [(width+3,'#0b0d22',1,2),(width,'#485377',0,0),
                            (width*.65,'#97a1be',0,0),(width*.28,'#fffbe0',-.65,-.6)]:
            line([(x+dx,y+dy) for x,y in path],col,max(1,w))

    def bolt(x,y,r):
        for scale,col,off in [(1.1,'#10122b',2),(1,'#677593',0),(.75,'#f5f0ce',-1),(.55,'#8691a6',0)]:
            orb(x,y+off,r*scale,col)
        line([(x-r*.38,y+r*.38),(x+r*.38,y-r*.38)],'#273254',1.5)

    for a,b,c,e in LANES+GUIDES:
        chrome([(a,b),(c,e)],9)
        bolt(a,b,6)
        bolt(c,e,6)
    for x,y in GEMS:
        # Chrome bumper skirts with lamp lenses.
        for j in range(12):
            a=j*pi/6
            u,v=x+28*cos(a),y+28*sin(a)
            orb(u,v,2.35,'#7f4637')
            orb(u,v-1,1.65,WHITE)
    for x,y in POPS:
        for radius,col in [(18,INK),(16,'#a8b7c8'),(14,'#92244f'),(11,PINK),(8,'#c82665')]:
            orb(x,y,radius,col)
        poly(star(x,y,9,5,.45),WHITE)
        orb(x-6,y-8,3,'#ffd4d6',1.5)
    for x,y in DROPS:
        line([(x-13,y+6),(x+13,y+6)],'#8d7490',11)
        line([(x-13,y+5),(x+13,y+5)],INK,9)
    for side,track in enumerate(RAMPS):
        col=COLORS[side]
        def offset(j,d):
            x,y=track[j]
            a,b=track[max(0,j-3)]
            c,e=track[min(len(track)-1,j+3)]
            length=hypot(c-a,e-b)
            return x+d*(e-b)/length,y-d*(c-a)/length
        # Recessed entry, twin stainless-steel rails, braces and a lit insert strip.
        indices=list(range(0,len(track),3))
        line([(x+3,y+6) for x,y in track[::3]],'#100e24',33)
        line(track[::3],'#46577d',30)
        line(track[::3],'#1a2037',26)
        line(track[::3],'#134060' if not side else '#562142',19)
        for j in range(6,len(track)-2,22):
            line([offset(j,-13),offset(j,13)],'#11132c',5)
            line([offset(j,-13),offset(j,13)],'#8992af',2)
        for direction in (-1,1):
            chrome([offset(j,direction*(12+max(0,1-j/45)*7)) for j in indices],4.5)
            line([offset(j,direction*7) for j in indices],col,1.6)
            for j in (2,122,257,391,546,len(track)-4):
                bolt(*offset(j,direction*(18 if j==2 else 12)),4)
        for j in range(36,138,21):
            a,b=track[j]
            line([(a-6,b+4),(a,b-2),(a+6,b+4)],col,2.8)
        x,y=track[0]
        for j in range(3):
            poly([(x-12,439+j*14),(x,426+j*14),(x+12,439+j*14),(x,435+j*14)],INK)
        poly([(x-17,402),(x-14,389),(x+14,389),(x+17,402)],'#1b1732')
        line([(x-18,405),(x+18,405)],WHITE,2)
        for j in (0,1,2):
            a,b,c,e=SLINGS[side*3+j]
            bolt(a,b,5)
    # Apron, lockbar and mechanical plunger channel
    for sign in (-1,1):
        a=200+sign*98
        chrome([(a,616),(a,703)],6)
        bolt(a,704,5)
        for j in range(5):
            orb(a+sign*14,622+j*18,4,INK)
            orb(a+sign*14,621+j*18,2.3,GOLD)
    chrome([(7,712),(390,712)],8)
    chrome([(390,130),(390,707)],6)
    chrome([(435,135),(435,708)],5)
    for y in range(173,577,20):
        orb(401,y,2.1,'#aa80d5')
    for x in (11,199,383):
        bolt(x,712,4)
    # Tiny perimeter bulbs and reflecting metal on the cabinet edges.
    for j in range(13):
        x=117+j*14
        orb(x,21,2.6,'#8f4319')
        orb(x,20,1.9,'#fff8dc')
    for side in [-1,1]:
        chrome([(200+side*189,129),(200+side*189,515)],5)
        for j in range(12):
            angle=(j+.5)*pi/24
            x=200+side*(85+103*cos(angle))
            y=125-103*sin(angle)
            orb(x,y,2.5,'#a85632')
            orb(x,y-1,1.6,WHITE)
    for x,y in GEMS:
        for i in range(3):
            d.arc(pts([(x-24+i,y-24+i),(x+24-i,y+24-i)]),202,283,'#ffffff',width=2)
    original=im
    im=Image.new('RGB',(656*z,720*z),INK)
    im.paste(original.crop((0,0,396*z,720*z)),(108*z,0))
    im.paste(original.crop((396*z,132*z,440*z,720*z)),(612*z,132*z))
    d=ImageDraw.Draw(im)
    def pts(p):
        return [(round((x+108)*z),round(y*z)) for x,y in p]
    for side in (0,1):
        sign=1-2*side
        def point(x,y):
            return 200+sign*(x-200),y
        col=COLORS[side]
        def face(seq,color):
            poly([point(x,y) for x,y in seq],color)
        def edge(seq,color,width):
            line([point(x,y) for x,y in seq],color,width)
        # The opened rails connect the two extra flippers to the central table.
        face([(1,115),(19,120),(19,523),(0,533),(-99,418),(-99,176)],'#211940')
        face([(-94,187),(-64,145),(12,125),(19,125),(19,520),(12,520),(-94,413)],'#292050' if not side else '#421a45')
        for j in range(20):
            a=j*pi/10
            face([(-11,282),(min(14,-11+78*cos(a)),282+119*sin(a)),(min(14,-11+65*cos(a+.135)),282+88*sin(a+.135))],'#362a68' if not side else '#532254')
        for j in range(25):
            poly(star(*point(rng.randrange(-79,11),rng.randrange(177,410)),rng.choice([1.5,2,3])),DIM)
        for width,col2 in [(14,'#0a1024'),(10,'#485074'),(6,col),(1.6,WHITE)]:
            edge([(12,125),(-64,145),(-94,186),(-94,413),(12,520)],col2,width)
        for y in range(195,409,16):
            orb(*point(-94,y),3,WHITE)
        for x,y in [(12,125),(-64,145),(-94,186),(-94,413),(12,520)]:
            bolt(*point(x,y),5)
        for x,y in [(-39,204),(-11,282),(-52,362)]:
            a,b=point(x,y)
            for rad,c in [(24,INK),(21,'#9da4be'),(19,col),(16,INK),(13,'#493771')]:
                orb(a,b,rad,c)
            poly(star(a,b,13,5,.47),col)
            orb(a-5,b-7,2.5,WHITE)
        for x,y in [(-73,258),(-73,278),(-73,298)]:
            edge([(x-6,y+5),(x,y-1),(x+6,y+5)],col,2)
        # Inlaid corner panels
        face([(-99,435),(0,539),(0,712),(-99,712)],'#221b40')
        edge([(-99,435),(0,539),(0,712),(-99,712),(-99,435)],'#a77467',2)
        for r,c in [(36,'#543156'),(33,'#aa7465'),(30,INK)]:
            orb(*point(-49,600),r,c)
        for y in (510,677):
            poly(star(*point(-50,y),14,4,.32),col)
        for x in (-86,-12):
            bolt(*point(x,699),5)
        for x,y in [(-50,50),(-25,79),(-69,87)]:
            poly(star(*point(x,y),7),GOLD)
    # Continuous shooter track over the right arcade.
    # Fit a one-way launch gate between the feed lane and upper orbit.
    poly([(311,10),(399,10),(399,91),(368,91),(334,55),(311,43)],INK)
    gate=[(285+103*sin(i*pi/96),125-103*cos(i*pi/96)) for i in range(8,39)]
    for w,c in [(13,'#3f2841'),(9,'#b75b39'),(5,GOLD),(2,WHITE)]:
        line(gate,c,w)
    for j in (4,9,14,19,24):
        orb(*gate[j],2.4,WHITE)
    arc=[(428+108*cos(i*pi/48),128-108*sin(i*pi/48)) for i in range(25)]
    for width,c in [(16,INK),(10,'#be693f'),(6,GOLD),(2,WHITE)]:
        line([(536,705)]+arc+[(320,20)],c,width)
    chrome([(500,135),(500,707)],5)
    bolt(320,20,5)
    bolt(367,55,4)
    chrome([(498,135),(492,101),(474,77),(440,55),(368,55)],5)
    return im


SHOP_START=(108,205,332,250)
SHOP_TOP=260

class Cabinet:
    def __init__(self,page,root):
        self.root=root
        self.c=c=theme.Canvas(page,bg=INK,highlightthickness=0,takefocus=1,width=1,height=1)
        c.pack(fill='both',expand=True)
        self.board=artwork()
        self.room_cache={}
        self.audio=Effects()
        self.slider=theme.Scale(c,from_=0,to=100,orient='horizontal',showvalue=False,
                                bg=INK,troughcolor='#423966',highlightthickness=0)
        self.slider.set(self.audio.level)
        self.slider.config(command=self.adjust)
        self.slider.bind('<ButtonRelease-1>',self.commit_volume)
        self.runfile=aio_paths.tool_dir(NAME)/'palace.json'
        self.game=Run(self.audio.play)
        self.home=False
        self.run_error=False
        self.changed=False
        self.next_save=0
        self.keys=set()
        self.paused=self.ask=self.failed=False
        self.file=aio_paths.tool_dir(NAME)/'best.json'
        self.best=0
        try:
            if self.file.is_file():
                score=json.loads(self.file.read_text(encoding='utf8'))
                if type(score)==int and score>=0:
                    self.best=score
        except (ValueError,OSError):
            self.failed=True
        self.saved=self.best
        if self.runfile.exists():
            try:
                state=json.loads(self.runfile.read_text(encoding='utf8'))
                g=self.restore(state)
                self.game=g
                self.paused=g.mode in ('live','shoot') and not g.menu
            except (OSError,ValueError,KeyError,TypeError):
                self.run_error=True
        self.size=None
        self.pending={}
        self.last=time.monotonic()
        c.bind('<KeyPress>',self.down)
        c.bind('<KeyRelease>',self.up)
        c.bind('<FocusOut>',self.blur)
        c.bind('<ButtonPress-1>',self.click)
        c.bind('<ButtonRelease-1>',self.release)
        c.bind('<Map>',lambda e:c.focus_set())
        self.timer=root.after(15,self.tick)

    def save(self):
        if self.best>self.saved:
            try:
                atomic_write(self.file,str(self.best).encode())
                self.saved=self.best
                self.failed=False
            except OSError:
                self.failed=True

    def restore(self,state):
        g=Run(self.audio.play)
        g.bargain=state.get("bargain","No nudge")
        for key,value in vars(g).copy().items():
            if key=='play':
                continue
            saved=state.get(key,value)
            if isinstance(value,set):
                saved={tuple(a) if isinstance(a,list) else a for a in saved}
            setattr(g,key,saved)
        if not 1<=g.floor<=100 or g.mode not in ('live','ready','over','shoot'):
            raise ValueError()
        if state.get('ruleset',0)<6:
            g.ruleset=6
            g.menu=''
            g.open_shop()
        if state.get('ruleset',0)<7:
            # Older saves included the current shot in their ball counter.
            g.remaining=max(0,min(3,g.remaining)-int(g.mode in ('shoot','live')))
            g.ruleset=7
        if 'wish_granted' not in state:
            g.wish_granted=True
        if 'ruleset' not in state and g.floor==1 and not g.score and g.mode=='ready':
            return Run(self.audio.play,g.unlocked-{0,1})
        if g.mini=='Vault' and g.floor%2 and (200,196) in g.treasure:
            g.treasure.remove((200,196))
            g.treasure.add((200,161))
        if g.mode=='ready':
            g.x=522
        g.charge=0
        return g

    def snapshot(self):
        return {k:v for k,v in vars(self.game).items() if k!='play'}

    def back(self):
        g=self.game
        self.audio.quiet()
        self.keys.clear()
        g.charge=0
        if self.ask:
            self.ask=False
        elif self.home:
            self.home=False
        elif self.paused:
            self.paused=False
        elif g.menu and g.menu!='bazaar':
            g.menu=next((key for key,children in GROUPS.items() if g.menu in children),'bazaar')
            g.last_unlocked=''
        else:
            self.home=True
        self.checkpoint()

    def checkpoint(self):
        if not self.changed:
            return
        try:
            data=self.snapshot()
            atomic_write(self.runfile,json.dumps(data,default=list).encode())
            self.run_error=False
            self.changed=False
        except OSError:
            self.run_error=True
        self.next_save=time.monotonic()+5

    def restart(self):
        # Save pending gameplay before changing runs. A fresh table only
        # becomes the saved run when the player launches the first ball.
        self.checkpoint()
        if self.changed:
            return
        self.game=self.game.next_run()
        self.keys.clear()
        self.home=self.paused=self.ask=False

    def adjust(self,value):
        self.audio.level=int(float(value))
        self.audio.muted=False
        self.audio.dirty=True
        self.audio.volume()

    def commit_volume(self,event):
        self.c.focus_set()
        self.audio.save()
        self.audio.play('gem')

    def stop(self):
        self.checkpoint()
        self.audio.close()
        self.root.after_cancel(self.timer)
        for job in self.pending.values():
            self.root.after_cancel(job)
        self.pending.clear()
        self.save()

    def blur(self,event):
        self.audio.quiet()
        self.keys.clear()
        self.game.charge=0
        if not self.home and not self.game.menu and self.game.mode in ('shoot','live'):
            self.paused=True

    def down(self,e):
        k=e.keysym.lower()
        if k in self.pending:
            self.root.after_cancel(self.pending.pop(k))
            return 'break'
        if k in self.keys:
            return 'break'
        if k in ('left','right','a','d','m','1','2','3','4','space','up','p','n','y','escape','backspace','return'):
            self.press(k)
            return 'break'

    def up(self,e):
        k=e.keysym.lower()
        def finish():
            self.pending.pop(k,None)
            self.lift(k)
        if k in self.keys and k not in self.pending:
            self.pending[k]=self.root.after_idle(finish)
            return 'break'

    def can_restart_directly(self):
        g=self.game
        return g.mode=='over' or (
            g.mode=='ready' and g.remaining==3 and not g.score and not any(g.items.values())
            and g.spirit<0 and g.element<0 and not g.curse and not g.power)

    def press(self,k):
        g=self.game
        self.keys.add(k)
        if k=='space':
            self.launch_armed=g.mode=='ready' and not (self.home or self.ask or self.paused or g.menu)
        if k=='m':
            if self.audio.level==0:
                self.audio.level=40
                self.slider.set(40)
                self.audio.muted=False
            else:
                self.audio.muted=not self.audio.muted
            self.audio.dirty=True
            self.audio.volume()
            self.audio.save()
            self.audio.play('gem')
        elif k in ('escape','backspace'):
            self.back()
        elif self.ask:
            if k=='y':
                self.restart()
            elif k in ('escape','n'):
                self.ask=False
        elif self.home:
            if k in ('return','1','p'):
                self.home=False
            elif k in ('n','2'):
                if self.can_restart_directly():
                    self.restart()
                else:
                    self.ask=True
        elif g.done:
            if k=='n':
                self.restart()
        elif k=='n':
            if self.can_restart_directly():
                self.restart()
            else:
                self.ask=True
                g.charge=0
                self.audio.quiet()
        elif g.menu:
            if k=='return':
                self.restart()
            elif k in ('1','2','3','4'):
                i=int(k)-1
                options=g.choices()
                if i>=len(options) or not options[i][2]:
                    return
                before=len(g.cart)
                g.choose(i)
                if len(g.cart)>before:
                    self.changed=True
                    self.checkpoint()
        elif k=='p' and g.mode!='over':
            self.audio.quiet()
            self.paused=not self.paused
            g.charge=0
            self.checkpoint()
        elif not self.paused:
            if g.mode=='over' and k in ('space','return'):
                self.restart()
            elif k=='return' and g.cleared() and not g.mini:
                g.advance_floor()
                self.changed=True
                self.checkpoint()
            elif k=='up':
                g.nudge()

    def lift(self,k):
        if k=='space' and getattr(self,'launch_armed',False) and k in self.keys and not self.paused and not self.ask and not self.home and not self.game.menu and self.game.mode=='ready':
            self.game.launch()
            self.changed=True
            self.checkpoint()
        if k=='space':
            self.launch_armed=False
        self.keys.discard(k)

    def click(self,e):
        self.c.focus_set()
        if self.size is None:
            return
        x,y=(e.x-self.ox)/self.s,(e.y-self.oy)/self.s
        if not self.home and not self.game.done and x>=556:
            x-=108
        elif not self.home and not self.game.done and 440<=x<556:
            if self.game.menu or self.ask:
                return
            x=435
        if self.home:
            if self.ask:
                if 236<x<514 and 403<y<457:
                    if x<375:
                        self.restart()
                    else:
                        self.ask=False
            elif 231<x<519 and 344<y<398:
                self.back()
            elif 231<x<519 and 417<y<471:
                self.press('n')
                self.keys.discard('n')
            return
        if self.game.done:
            if 250<x<500 and 611<y<667:
                self.restart()
            return
        if 460<x<600 and 605<y<645:
            k='m'
        elif self.ask:
            k='y' if x<200 else 'escape'
            if not (60<x<340 and 353<y<410):
                return
        elif 466<x<735 and 645<y<696:
            if self.game.menu and x<606:
                return
            k='p' if x<600 else 'n'
        elif self.game.menu:
            def inside(rect):
                left,top,right,bottom=rect
                return left<=x<=right and top<=y<=bottom
            if inside(SHOP_START):
                k='return'
            elif 42<x<398 and SHOP_TOP<=y<SHOP_TOP+80*len(self.game.choices()):
                k=str(1+int((y-SHOP_TOP)//80))
            else:
                return
        elif self.paused:
            k='p'
        elif 466<x<735 and 252<y<446 and self.game.cleared():
            k='return'
        elif 464<x<736 and 531<y<566:
            k='up'
        elif x<440:
            k='space' if self.game.mode in ('ready','over') else ('left' if x<200 else 'right')
        else:
            return
        self.mouse=k
        self.press(k)

    def release(self,e):
        self.lift(getattr(self,'mouse',''))

    def tick(self):
        now=time.monotonic()
        dt=min(.05,now-self.last)
        self.last=now
        g=self.game
        if not self.home and not self.paused and not self.ask:
            prior=(g.mode,g.menu,g.mini)
            if not g.menu and g.mode in ('shoot','live'):
                self.changed=True
            n=max(1,ceil(dt*240))
            for _ in range(n):
                g.step(dt/n,self.keys)
            if g.mode=='live' and not g.menu:
                for b in g.extra:
                    b[4]=(b[4]+[(b[0],b[1])])[-8:]
                g.trail=(g.trail+[(g.x,g.y)])[-8:]
            if g.score>self.best:
                self.best=g.score
                self.save()
            if self.changed and (now>=self.next_save or prior!=(g.mode,g.menu,g.mini)):
                self.checkpoint()
        self.draw()
        self.timer=self.root.after(14,self.tick)

    def draw(self):
        c=self.c
        w,h=c.winfo_width(),c.winfo_height()
        if min(w,h)<20:
            return
        s=self.s=min(w/972,h/726)
        ox=self.ox=(w-750*s)/2
        oy=self.oy=(h-720*s)/2
        if self.size!=(w,h):
            self.size=w,h
            c.delete('all')
            self.photo=ImageTk.PhotoImage(self.board.resize((round(656*s),round(720*s)),Image.Resampling.LANCZOS),master=c)
            c.create_image(ox-108*s,oy,image=self.photo,anchor='nw')
        c.delete('moving')
        g=self.game
        def coords(*p):
            return [a*s+(oy if i%2 else ox) for i,a in enumerate(p)]
        def oval(x,y,r,col,b=''):
            c.create_oval(*coords(x-r,y-r,x+r,y+r),fill=col,outline=b,width=max(1,2*s),tags='moving')
        def line(p,col,width):
            c.create_line(*coords(*p),fill=col,width=max(1,width*s),capstyle='round',tags='moving')
        def box(a,b,x,y,col,border=''):
            c.create_rectangle(*coords(a,b,x,y),fill=col,outline=border,tags='moving')
        def txt(x,y,t,size=15,col=WHITE,b=True,font='Arial'):
            c.create_text(*coords(x,y),text=t,font=(font,-max(7,round(size*s)),'bold' if b else 'normal'),fill=col,tags='moving')
        def ball(x,y,r):
            for dx,dy,f,col in [(0,0,1,'#68649b'),(0,-1,.88,'#bbceef'),(-1,-2,.69,'#e4ffff'),(-3,-4,.34,'white')]:
                oval(x+dx*r/10,y+dy*r/10,r*f,col)
        def polygon(points,col):
            c.create_polygon(*coords(*(v for p in points for v in p)),fill=col,tags='moving')
        hue=GOLD if g.gold else ELEMENTS[g.element][2] if g.element>=0 else '#bbcde6'
        def magicball(x,y):
            oval(x,y,11,INK,hue)
            oval(x,y,8,hue)
            oval(x-3,y-3,4,WHITE)
            oval(x-4,y-4,2,'white')
        def portrait(x,y,col,i):
            oval(x,y,18,'#19132c',col)
            oval(x,y+2,12,'#53528a')
            for d in (-1,1):
                polygon([(x+d*9,y),(x+d*17,y-3),(x+d*11,y+6)],col)
                line((x+d*3,y+3,x+d*7,y+1),WHITE,2)
                oval(x+d*6,y-8,7,col)
            polygon([(x-7,y+8),(x,y+16),(x+7,y+8),(x,y+10)],INK)
            polygon(star(x,y-8,6,4+i,.54),GOLD)
        if self.home:
            self.slider.place_forget()
            box(-108,0,548,720,INK)
            box(0,0,750,720,INK)
            box(75,95,675,622,'#1d183b',GOLD)
            txt(375,158,'Djinn Pin',48,GOLD,True,'Georgia')
            txt(375,214,'P A L A C E   O F   1 0 0',16,ICE)
            portrait(375,268,hue,g.spirit)
            txt(375,309,f'Floor {g.floor}    •    {g.score:,} points',17,WHITE)
            for y,label in [(344,'View ending' if g.done else 'Continue'),(417,'New run')]:
                box(231,y,519,y+54,'#302853',ICE if y==344 else DIM)
                txt(375,y+27,label,18,WHITE)
            txt(375,526,'Esc or Backspace to return',16,DIM,False)
            if self.ask:
                box(205,331,545,485,INK,GOLD)
                txt(375,371,'End this run?',25,GOLD)
                txt(305,430,'Yes  (Y)',17,PINK)
                txt(442,430,'Cancel',17,ICE)
            return
        if g.done:
            self.slider.place_forget()
            # Dawn over the liberated palace.
            box(-ox/s,-oy/s,750+ox/s,720+oy/s,INK)
            box(18,15,732,705,'#1c1739','#554071')
            box(26,23,724,697,INK,GOLD)
            for i in range(86):
                t=i/85
                col='#%02x%02x%02x'%(int(23+207*t*t),int(22+81*t*t),int(58+67*t))
                box(28,25+i*3,722,29+i*3,col)
            for i in range(71):
                x,y=40+(i*233)%667,39+(i*79)%173
                if abs(x-375)>192 or y>134:
                    polygon(star(x,y,2+i%4),GOLD if i%3 else ICE)
            for r,col in [(88,'#bf5775'),(76,'#ef855e'),(65,GOLD),(54,WHITE)]:
                oval(375,232,r,col)
            for x in range(46,720,38):
                y=239+19*sin(.13*x)
                box(x-18,y,min(721,x+19),289,'#482552')
                oval(x,y,16,'#482552')
                line((x,y-24,x,y),'#482552',2)
            for x,y,r in [(375,216,42),(273,239,25),(477,239,25),(190,202,11),(560,202,11),(108,229,9),(642,229,9)]:
                oval(x,y,r,INK)
                polygon([(x-r,y),(x,y-r-10),(x+r,y)],INK)
                line((x,y-r-20,x,y),INK,3)
                polygon(star(x,y-r-20,6),GOLD)
                box(x-r,y,x+r,295,INK)
                line((x-r-2,y+6,x+r+2,y+6),GOLD,2)
                for j in (-1,0,1):
                    a=x+j*r*.55
                    line((a,y+16,a,y+26),GOLD,3)
            box(28,278,722,324,INK)
            txt(375,60,'D J I N N    P I N     /     1 0 0   O F   1 0 0',14,ICE)
            txt(375,108,'The Palace Is Free',39,WHITE,True,'Georgia')
            portrait(375,303,ELEMENTS[g.element][2],g.spirit)
            companion=SPIRITS[g.spirit][0]
            txt(375,355,'The Keeper’s crown breaks. A hundred doors swing open.',18,WHITE,False)
            txt(375,388,f'{companion} sets the lamp on the steps and takes your hand.',18,WHITE,False)
            txt(375,421,'Together you walk out into the first sunrise in a thousand years.',17,WHITE,False)
            txt(375,468,'T H E    E N D',18,GOLD)
            line((138,494,612,494),'#54406a',1)
            txt(375,532,f'{g.score:,} points',30,WHITE,True,'Georgia')
            txt(375,576,f'Duels won   {g.victories}      •      Vaults   {g.vaults}      •      Wishes used   {3-g.wishes}',16,DIM)
            box(250,611,500,666,'#302650',ICE)
            txt(375,639,'New run    [N]',18,ICE)
            return
        if g.mini:
            key=g.room_key()
            accent=SKIES[key][2]
            if key not in self.room_cache:
                self.room_cache[key]=room_art(key)
            if getattr(self,'scene',None)!=(key,s):
                self.scene=key,s
                self.scene_photo=ImageTk.PhotoImage(self.room_cache[key].resize((round(656*s),round(720*s)),Image.Resampling.LANCZOS),master=c)
            c.create_image(ox-108*s,oy,image=self.scene_photo,anchor='nw',tags='moving')
            earned,needed=g.room_progress()
            txt(200,43,ROOM_NAMES[key],30,WHITE,True,'Georgia')
            txt(200,78,f'{ceil(g.mini_time)}s    •    {earned} / {needed}',17,accent)
            for x in (87,313):
                polygon(star(x,78,9,4,.34),GOLD)
            for j in range(14):
                for x in (53,347):
                    oval(x,211+j*19,3,WHITE if (j+int(g.age*6))%5==0 else accent,INK)
            if key=='Starfall':
                for j in range(15):
                    x=106+j*13
                    box(x,98,x+9,103,ICE if j<g.focus_left*5 else '#383451')
                if g.slow:
                    for r in (22,32):
                        oval(g.x,g.y,r,'',ICE)
            elif key=='Oasis':
                for j in range(5):
                    y=416+j*19
                    line([v for x in range(62,345,5) for v in (x,y+4*sin(x*.056+g.age*3-j))],'#4fcee4',2)
                    for k in range(4):
                        sign=g.flow or (1 if j%2 else -1)
                        x=74+(k*66+g.age*sign*65+10*j)%254
                        line((x-sign*6,y-4,x,y,x-sign*6,y+4),WHITE if g.flow else ICE,2)
            elif key=='Vault':
                opened=earned==3
                color=GOLD if opened else '#b47b61'
                if not g.chest_open:
                    if opened:
                        polygon(star(200,302,40+4*sin(g.age*5),12,.64),GOLD)
                    box(173,284,227,320,'#612331',color)
                    box(174,285,226,298,'#c05632',color)
                    for x in (180,216):
                        box(x,285,x+4,319,color)
                    box(194,294,206,306,GOLD,INK)
                    oval(200,299,3,INK)
                    if opened:
                        line((174,299,226,299),WHITE,5)
                    for j in range(3):
                        oval(185+j*15,329,5,GOLD if j<earned else INK,WHITE)
            elif key=='Mirror':
                for y in range(152,513,18):
                    line((200,y,200,y+7),accent,2)
                for j,(x,y) in enumerate(g.trail[-6:]):
                    oval(400-x,y,1+j,'#9653de')
                x,y=400-g.x,g.y
                oval(x,y,15,'#451989',ICE)
                polygon(star(x,y,13,6,.56),accent)
                oval(x,y,5,WHITE)
            elif key=='Lamp' and g.mini_hits:
                oval(g.x,g.y,48,'','#5d9eaf')
                for x,y in g.wisps():
                    oval(x,y,11,'#216d99',ICE)
                    polygon(star(x,y,9),WHITE)
                    oval(x,y,4,WHITE)
            for idx,(x,y) in enumerate(g.room_gems()):
                lit=idx in g.bonus_marks
                if key=='Forge' and lit:
                    for j in range(8):
                        a=j*pi/4
                        line((x+14*cos(a),y+14*sin(a),x+21*cos(a),y+21*sin(a)),GOLD,2)
                    polygon(star(x,y,8),WHITE)
                    continue
                color=GOLD if lit else accent
                for r,fill,border in [(27,INK,GOLD),(23,SKIES[key][3],WHITE),(18,INK,color)]:
                    oval(x,y,r,fill,border)
                if key=='Forge':
                    txt(x,y,str(idx+1) if not lit else '✓',19,color)
                elif key=='Vault':
                    oval(x,y-4,8,'',color)
                    box(x-10,y-2,x+10,y+11,color)
                    oval(x,y+3,3,INK)
                    line((x,y+3,x,y+8),INK,2)
                elif key in ('Mirror','Oasis'):
                    polygon([(x,y-15),(x+12,y),(x,y+15),(x-12,y)],color)
                    polygon([(x,y-15),(x,y+15),(x-12,y)],WHITE)
                else:
                    polygon(star(x,y,16,5 if key=='Starfall' else 8,.5),color)
                    oval(x,y,5,WHITE)
            for x,y in g.treasure:
                if key=='Oasis':
                    polygon([(x-14,y-4),(x-8,y-12),(x+8,y-12),(x+14,y-4),(x,y+15)],INK)
                    polygon([(x-11,y-4),(x-6,y-9),(x+6,y-9),(x+11,y-4),(x,y+12)],accent)
                    polygon([(x-5,y-4),(x+5,y-4),(x,y+12)],'#00855e')
                    line((x-9,y-4,x+9,y-4),WHITE,2)
                else:
                    oval(x,y,12,INK,GOLD)
                    oval(x,y,9,'#ffa332','#fff6b2')
                    polygon(star(x,y,8),WHITE)
            if key=='Starfall' and g.age>=g.star_ready:
                x,y=g.shooting_star()
                for j in range(9,0,-1):
                    t=g.age-.028*j
                    oval(200+99*sin(2.25*t),313+20*sin(3.7*t),11-j,accent)
                polygon(star(x,y,26,5,.52),INK)
                polygon(star(x,y,21,5,.52),GOLD)
                polygon(star(x,y,12,5,.52),WHITE)
            for i in (0,1):
                p=g.bat(i)
                for width,col in [(24,INK),(20,GOLD),(16,SKIES[key][3]),(9,accent),(3,WHITE)]:
                    line(p,col,width)
                oval(p[0],p[1],7,INK,GOLD)
                oval(p[0],p[1],3,WHITE)
            objective=BONUS[key][2] if key in BONUS else 'Hit the bumpers 3 times' if key=='Lamp' else 'Gather the vault coins'
            if key=='Vault':
                objective='Collect the remaining coins' if g.chest_open else 'Shoot the open chest' if earned==3 else 'Light three different locks'
            if key=='Mirror':
                objective='Sweep the coins with both balls'
            if key=='Lamp':
                objective='Summon three wisps'
            txt(200,638,objective,17,WHITE)
            reward=f'Jackpot   +{BONUS[key][1]:,}' if key in BONUS else 'Treasure Rush on exit' if key=='Lamp' else 'Golden ball on exit' if g.score>=100000 else '5 coins per pickup'
            if key=='Lamp' and g.wishes:
                reward='3 hits bank a wish on exit'
            if key=='Mirror':
                reward='Clear the vault   +10,000'
            if key=='Vault':
                reward='Chest claimed!' if g.chest_open else '+12,000 and 10 coins'
            txt(200,670,reward,16,accent)
            for j,(x,y) in enumerate(g.trail[-6:]):
                oval(x,y,1+j,accent)
            oval(g.x,g.y,13,INK,WHITE)
            magicball(g.x,g.y)

        else:
            for side in (0,1):
                col=COLORS[side]
                x=-49 if not side else 449
                txt(x,552,'STAR BANK',11,col)
                lit=sum(j in g.jewels for j in range(side*3,side*3+3))
                txt(x,599,f'{lit}/3',20,WHITE)
                txt(x,649,'A   /   ←' if not side else 'D   /   →',13,col)
                a,b,u,v=g.wing(side)
                for width,c2 in [(20,INK),(16,col),(10,'#c1c7ed'),(5,WHITE)]:
                    line((a,b,u,v),c2,width)
                oval(a,b,6,INK,GOLD)
                for j in range(side*3,side*3+3):
                    if j in g.jewels:
                        a,b=JEWELS[j]
                        oval(a,b,21,'',GOLD)
                        polygon(star(a,b,15,5,.48),GOLD)
            if g.score<35000:
                txt(200,340,'35K',15,GOLD)
            if g.score<10000:
                txt(200,474,'10K',12,DIM)
            for side,track in enumerate(RAMPS):
                color=COLORS[side]
                x=track[0][0]
                for j in range(3):
                    y=433+j*14
                    lit=side in g.ramps or int(g.age*6+j)%3==0
                    polygon([(x-10,y+4),(x,y-5),(x+10,y+4),(x,y)],color if lit else '#604570')
                txt(x,398,'MOON' if side==0 else 'SUN',10,WHITE)
                for j in range(0,len(track)-10,52):
                    a,b=track[j]
                    if j>10:
                        oval(a,b,2.1,WHITE if (j//52-int(g.age*10))%5==0 else color)
                if side in g.ramps:
                    polygon(star(x,420,8),GOLD)
            for i,(x,y) in enumerate(DROPS):
                if i not in g.drops:
                    box(x-12,y-10,x+12,y+7,'#7b2542',INK)
                    box(x-11,y-11,x+11,y+2,'#fff3c9',GOLD)
                    txt(x,y-4,str(i+1),12,'#8a2148')
                else:
                    oval(x,y+8,3,GOLD)
            for i,(x,y) in enumerate(POPS):
                if g.age-g.last_pop[i]<.16:
                    oval(x,y,17,WHITE,PINK)
            if not g.boss:
                for x,y in g.posts():
                    oval(x,y,10,'#632855',PINK)
                    polygon(star(x,y,9),WHITE)
            if g.age<g.bolt:
                line((89,199,150,182,188,214,237,173,311,199),'#b995fc',3)
            for x in (80,320):
                ink=ICE if g.age>g.portal_ready else DIM
                oval(x,282,24,INK,'#835ad5')
                oval(x,282,17,'#362676',ink)
                oval(x,282,10,INK)
                for i in range(3):
                    a=g.age*3+2*pi*i/3
                    polygon(star(x+21*cos(a),282+21*sin(a),5),ink)
            if g.boss:
                x,y=g.guardian()
                for i in range(10,0,-1):
                    oval(x+sin(g.age*6-i*.55)*i,y+20+2*i,12-i,'#9e54f2')
                if g.floor==100:
                    polygon(star(x,y,38,12,.79),GOLD)
                oval(x,y,29,'#45236b',PINK)
                oval(x,y+4,21,'#4286cf')
                for sign in (-1,1):
                    polygon([(x+sign*17,y),(x+sign*31,y-6),(x+sign*20,y+11)],ICE)
                    oval(x+sign*21,y+11,3,GOLD)
                    line((x+sign*5,y+4,x+sign*13,y+1),WHITE,4)
                    line((x+sign*4,y,x+sign*14,y-4),INK,3)
                    oval(x+sign*9,y-12,12,'#b94181')
                line((x-16,y-9,x+16,y-9),GOLD,4)
                polygon(star(x,y-12,10,4,.6),ICE)
                if g.floor==100:
                    polygon([(x-16,y-15),(x-21,y-33),(x-8,y-25),(x,y-39),(x+8,y-25),(x+21,y-33),(x+16,y-15)],GOLD)
                    polygon(star(x,y-25,7),PINK)
                polygon([(x-12,y+13),(x,y+29),(x+12,y+13),(x,y+16)],INK)
            # A pass-through spinner. The lit studs below track its three shots.
            line((163,428,237,428),'#100d24',6)
            line((163,428,237,428),'#c0bfdb',2)
            for x in (164,236):
                oval(x,428,4,'#8885a8',WHITE)
            depth=cos(g.spin_angle)
            height=abs(depth)*9+1
            box(171,428-height,229,428+height,'#194963' if depth>0 else '#653758',ICE if depth>0 else PINK)
            if height>6:
                txt(200,428,'COMET',10,WHITE)
            for i in range(3):
                oval(184+16*i,443,3,ICE if g.comet_time or i<g.spins else '#312546',INK)
            if g.comet_time and not (g.rush or g.boss):
                for j in range(7,0,-1):
                    x,y=g.comet(j*.036)
                    oval(x,y,8-j,'#437db9' if j>3 else '#55d1ed')
                x,y=g.comet()
                polygon(star(x,y,17,5,.52),ICE)
                polygon(star(x,y,11,5,.52),WHITE)
            for i,t in enumerate('WISH'):
                x=116+56*i
                lit=i<g.wish or g.rush or g.boss
                oval(x,82,23,INK,'#695988')
                oval(x,111,3.3,ICE if i in g.lanes else '#382a48',WHITE if i in g.lanes else '#867094')
                oval(x,82,21,GOLD if lit else '#282052',WHITE if lit else '#8978ac')
                txt(x,82,t,22,INK if lit else DIM)
            for i in range(2):
                p=g.bat(i)
                x,y,a,b=p
                line((x+1,y+4,a+1,b+4),'#0b0a20',23)
                for width,col in [(22,'#83213d'),(19,'#ed4f53'),(14,'#ffb859'),(11,'#ffeac3')]:
                    line(p,col,width)
                line((x,y-2,a,b-2),WHITE,3)
                line((x+.25*(a-x),y+.25*(b-y),x+.8*(a-x),y+.8*(b-y)),'#dd833f',2)
                oval(x,y,8,INK,GOLD)
                oval(x,y,5,'#818aa0',WHITE)
                line((x-2,y+2,x+2,y-2),INK,1.5)
            for i in range(3):
                x=161+i*39
                col=PINK if g.boss and i<g.hp else GOLD if g.rush and i<g.collected else ICE if i in g.drops else '#966887'
                polygon(star(x,458,14,4,.54),INK)
                polygon(star(x,458,11,4,.54),col)
            txt(200,515,'DJINN PIN',20,GOLD,True,'Georgia')
            txt(200,538,'P I N B A L L',13)
            if not g.rush:
                txt(200,687,'DJINN DUEL' if g.boss else 'D R A I N',13,PINK if g.boss else DIM)
            for x,y in g.targets:
                oval(x,y,34,'',GOLD)
                polygon(star(x,y,14),GOLD)
            if g.wish==4:
                oval(200,272,51+4*sin(9*g.age),'',GOLD)
                txt(200,341,'HIT LAMP',14,GOLD)
            if g.rush:
                for x,y in g.coins:
                    oval(x,y,12,'#e68d28',WHITE)
                    txt(x,y,'$',16)
                txt(200,691,'MULTIBALL' if g.multiball else 'TREASURE RUSH',16,GOLD)
            top=625+g.charge*37
            for i in range(9):
                y=top+(694-top)*i/9
                line((513,y,531,top+(694-top)*(i+1)/9),'#737b95',5)
                line((513,y-1,531,top+(694-top)*(i+1)/9-1),WHITE,1.5)
            line((511,top,533,top),PINK,7)
            for at,x,y,col in g.rings:
                oval(x,y,17+62*(g.age-at),'',col)
            def playball(x,y,ride):
                if ride:
                    oval(x+4,y+7,11,'#151129')
                    oval(x,y,12,'',COLORS[ride[0]])
                else:
                    oval(x+2,y+4,10,'#16172b')
                magicball(x,y)
                # A ball moving under the bridge passes behind the upper wire.
                if not ride and 20<x<380 and 110<y<565:
                    track=RAMPS[int(x>200)]
                    for j in range(8,len(track)-9,4):
                        a,b=track[j]
                        if abs(a-x)>25 or abs(b-y)>25:
                            continue
                        u,v=track[j-3]
                        dx,dy=a-u,b-v
                        length=hypot(dx,dy)
                        dx,dy=dx/length,dy/length
                        for side in (-12,12):
                            px,py=a+side*dy,b-side*dx
                            if hypot(px-x,py-y)<11:
                                line((px-3*dx,py-3*dy,px+3*dx,py+3*dy),'#707d94',3)
                                line((px-3*dx,py-3*dy,px+3*dx,py+3*dy),WHITE,1)
            for x,y,_,_,trail,ride in g.extra:
                for i,(tx,ty) in enumerate(trail):
                    oval(tx,ty,i*.95,PINK)
                playball(x,y,ride)
            if g.mode=='live':
                for i,(x,y) in enumerate(g.trail):
                    oval(x,y,i*.95,'#db9950' if g.rush else '#618eb8')
            if g.mode!='over':
                playball(g.x,g.y,g.ride)
        for x,y,v,col,at in g.fx:
            t=(g.age-at)/.55
            for j in range(8):
                a=j*pi/4
                oval(x+(30+t*38)*cos(a),y+(30+t*38)*sin(a),3*(1-t),col)
            txt(x,y-29-36*t,'+'+str(v),18,col)
        ox+=108*s
        m=600
        txt(m,31,'Djinn Pin',31,GOLD,True,'Georgia')
        txt(m,66,'P A L A C E    O F    1 0 0',13,ICE)
        line((466,86,734,86),'#554872',1)
        txt(528,111,f'Floor {g.floor} / 100',16,WHITE)
        txt(672,111,f'{g.wallet} coins' if not g.menu else '0 balls left',16,GOLD)
        txt(m,149,f'{g.score:,}',37,WHITE,True,'Courier New')
        txt(m,184,'Save unavailable' if self.failed or self.run_error else f'BEST   {self.best:,}',14,DIM)
        if g.mode not in ('live','shoot'):
            txt(m,214,f'{g.remaining} launches left' if g.remaining!=1 else '1 launch left',16,WHITE)
        if g.mode in ('live','shoot') and not g.menu:
            txt(m,214,f'Ball {3-g.remaining} of 3' + (f'    •    {1+len(g.extra)} in play' if g.extra else ''),16,WHITE)
        txt(m,239,(SPIRITS[g.spirit][0] if g.spirit>=0 else 'Solo')+'   /   '+('Golden '+('3×' if g.spirit==3 else '2×') if g.gold else ELEMENTS[g.element][0] if g.element>=0 else 'Steel')+'   /   '+(g.curse+' 2×' if g.curse else g.modifier),14,hue)
        box(466,260,734,444,'#211c40','#594876')
        earned=g.score-g.floor_start
        if g.floor==100:
            txt(m,283,'THE LAST KEEPER',18,GOLD)
            txt(m,312,f'{g.hp} hits left   •   {ceil(g.boss)}s' if g.boss else 'Final battle',15,WHITE)
        else:
            txt(m,283,f'{g.goal}   {g.progress} / {g.need}',18,ICE if g.progress>=g.need else WHITE)
            txt(m,312,f'{earned:,} / {g.quota:,} points',15,DIM)
        line((482,332,718,332),'#52406a',5)
        fill=(g.hp/8 if g.boss else 1) if g.floor==100 else min(1,earned/g.quota)
        line((482,332,482+236*fill,332),PINK if g.floor==100 else ICE,5)
        if g.menu:
            title='Run complete'
            tip=f'{g.balance():,} points available'
            hint=f'{len(g.cart)} selected for next run'
        elif g.mode=='over':
            title='Run complete'
            tip='Bazaar opens at 20,000'
            hint=f'{20000-g.score:,} points short'
        elif g.mini:
            title=ROOM_NAMES[g.room_key()]
            tip,hint=g.room_tip()
        elif g.floor==100 and g.mode!='over':
            title='Break the crown'
            tip='Hit the crowned djinn 8 times' if not g.boss else 'Aim below the spinner' if g.hp<=4 else 'Aim above the lamp'
            hint='Win to free the palace'
        elif g.score<35000:
            value,name=g.milestone()
            title=f'{name}   •   {value//1000}K'
            tip='Shop after your last ball' if value==20000 else f'{value-g.score:,} points to unlock'
            hint='Enter to climb' if g.cleared() else 'Light all six stars for 5,000'
        elif g.cleared():
            title='Floor complete!'
            tip='Enter or click here to climb' if g.floor<100 else 'Enter to claim the palace'
            hint='Stay for '+str(ceil(g.rush))+'s of Rush' if g.rush else f'Duel   {g.hp} hits left' if g.boss else 'Stay to collect more coins'
        elif g.boss:
            title=f'Duel   •   {ceil(g.boss)}s'
            tip=f'Hit the djinn {g.hp} more times'
            hint='Win 25,000 points'
        elif g.rush:
            title=f'Treasure Rush   {ceil(g.rush)}s'
            tip='Multiball! Duel follows' if g.multiball else f'Collect 3 coins   {g.collected}/3'
            hint='Keep the ball in play'
        else:
            title=f'WISH    {g.wish} / 4'
            tip='Shoot the lamp!' if g.wish==4 else 'Hit each gem, then the lamp' if g.floor>=11 else 'Hit gems, then the lamp'
            hint='Vault code   '+'   '.join(g.secret) if g.score>=75000 else 'Vault opens at 75,000'
        txt(m,361,title,18,GOLD)
        txt(m,390,tip,15,WHITE,False)
        txt(m,418,hint,15,ICE,False)
        if g.menu:
            txt(m,474,'Enter to start next run',17,ICE)
            txt(m,503,'Unspent points reset',15,WHITE)
            txt(m,530,'Your high score stays intact',14,DIM)
        elif g.mode=='ready':
            txt(m,475,'Hold Space to charge',18,GOLD)
            line((480,500,720,500),'#4b406e',8)
            x=480+240*g.sweet
            line((x-19,500,x+19,500),GOLD,8)
            x=480+240*g.charge
            line((x,492,x,508),WHITE,4)
            txt(m,530,'Release in gold for a skill shot',15,DIM,False)
        else:
            msg=f'{g.mini_hits} bumper hits' if g.mini else g.note if g.until>g.age else 'Run over' if g.mode=='over' else f'Combo   {g.combo}×' if g.combo_end>g.age else 'Chain hits for up to 5×'
            txt(m,474,msg,17,GOLD)
            if g.milestone() and not (g.mini or g.rush or g.boss or g.comet_time):
                value,name=g.milestone()
                txt(m,502,'A / D control both pairs' if g.score<35000 else 'Ball shop after last drain' if value==50000 else f'{name}   •   {value-g.score:,} left',15,ICE)
            else:
                txt(m,502,f'Emeralds left   {len(g.treasure)}' if g.mini=='Oasis' else f'Room coins left   {len(g.treasure)}' if g.mini else f'Catch the comet   {ceil(g.comet_time)}s' if g.comet_time and not (g.boss or g.rush or g.mini) else f'Spinner   {g.spins}/3    •    Bank   {len(g.drops)}/3',15,DIM)
            txt(m,529,'P   Shot guide',15,ICE)
        if g.menu:
            txt(m,564,'Backspace   Previous menu',14,DIM)
            txt(m,594,'1–4   Select     •     N   New run',14,WHITE)
        else:
            remaining=max(0,g.nudge_ready-g.age)
            txt(m,557,'Nudge cursed' if g.curse=='No nudge' else 'Up    Nudge' if not remaining else f'Nudge in {ceil(remaining)}s',15,DIM)
            line((475,574,725,574),'#4b406e',2)
            line((475,574,475+250*(1-remaining/5),574),ICE,2)
            txt(m,595,'Space  Slow time    A / D  Flip' if g.mini=='Starfall' else 'A / D or arrows   Flip' if g.mini else 'Space  Launch    A / D or arrows  Flip',14,WHITE,False)
        if self.audio.clips:
            state='Muted' if self.audio.muted or not self.audio.level else f'{self.audio.level}%'
            txt(528,624,'M   Sound   '+state,14,DIM)
            self.slider.place(x=ox+601*s,y=oy+624*s,width=131*s,anchor='w')
        else:
            txt(m,624,'Audio unavailable',14,DIM,False)
        if not g.menu:
            box(466,648,594,693,'#302853','#615782')
            txt(530,670,'Resume' if self.paused else 'Pause / Guide',16)
        box(606,648,734,693,'#302853','#615782')
        txt(670,670,'New run',16)
        ox-=108*s
        if g.menu and not self.ask:
            title={'bazaar':'The Bazaar','equipment':'Equipment','table':'Table upgrades',
                   'treasures':'Treasures','scoring':'Scoring','spirit':'Djinn','element':'Elemental balls',
                   'magic':'Wishes and curses','wish':'Make a wish','pact':'Cursed treasure'}[g.menu]
            subtitle=f'{g.balance():,} points left   •   Next run only'
            opts=g.choices()
            base=SHOP_TOP+80*len(opts)
            box(20,81,420,base+63,INK,'#78619a')
            for x in (44,396):
                polygon(star(x,110,10),GOLD)
            txt(220,110,'D J I N N    P I N',13,GOLD)
            txt(220,151,title,24 if g.menu=='pact' else 28,WHITE,True,'Georgia')
            txt(220,184,subtitle,15,DIM,False)
            box(*SHOP_START,GOLD)
            txt(220,227,'Start run   [Enter]',17,INK)
            for i,(name,desc,enabled) in enumerate(opts):
                y=SHOP_TOP+i*80
                col=('#8a82a5' if not enabled else ELEMENTS[i][2] if g.menu=='element' else PINK if g.menu=='pact' else ICE)
                box(42,y+3,398,y+73,'#26204a' if enabled else '#191731',col if enabled else '#363052')
                oval(69,y+38,14,INK,col)
                txt(69,y+38,str(i+1),15,col)
                if g.menu=='spirit':
                    portrait(362,y+25,[ICE,PINK,'#b593ff',GOLD][i] if enabled else '#6a6487',i)
                txt(240,y+25,name,17,col)
                txt(240,y+51,desc,14,WHITE if enabled else DIM,False)
            txt(220,base+29,g.last_unlocked or 'Click a card or press its number',14,GOLD)

        if self.paused and not self.ask:
            box(23,93,377,608,INK,ICE)
            txt(200,125,'Shot guide',25,WHITE,True,'Georgia')
            txt(200,154,'PAUSED   •   New bonuses once per floor',12,ICE)
            for i,(title,desc) in enumerate([
                ('CLEAR A FLOOR','Meet both goals. Enter climbs one floor.'),
                ('LAMP   /   35,000     •     BALL   /   50,000','Light WISH, then hit the lamp for a mini table.'),
                ('SECRET   /   '+'   '.join(g.secret) if g.score>=75000 else 'VAULT   /   75,000    •    GOLD   /   100,000','Drop the targets in order after unlocking.'),
                ('STARFALL   /   15,000','Spin 3 times, then catch the comet.'),
                ('SUN FORGE   /   25,000','Complete both ramps for 10,000 points.'),
                ('TREASURE RUSH','After the lamp, take 3 coins for multiball.'),
                ('EMERALD OASIS   /   30,000','Light all six stars in the side courts.')]):
                txt(200,186+47*i,title,13,ICE)
                txt(200,206+47*i,desc,14,WHITE,False)
            txt(200,517,g.curse+'  •  2×' if g.curse else 'No curse',14,GOLD)
            txt(200,541,f'Coins  {g.wallet}    Upgrades  {sum(g.items.values())}    Duels  {g.victories}',13,DIM)
            txt(200,578,'Press P or click to resume',16,WHITE)
        elif self.ask or (g.mode=='over' and not g.menu):
            box(43,273,357,422,INK,GOLD)
            txt(200,317,'End this run?' if self.ask else 'Palace won!' if g.done else 'Run over',28,GOLD)
            if self.ask:
                txt(130,380,'Yes  (Y)',17,PINK)
                txt(267,380,'Cancel',17,ICE)
            else:
                txt(200,375,f'{g.score:,} points   •   Play again',18)

def build(parent,root):
    page=theme.Frame(parent)
    cabinet=Cabinet(page,root)
    return page,cabinet.stop
