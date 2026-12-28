"""2D simulator of a Portal II run with the whole tree owned, and the fit portal_model.py uses.

    python -X utf8 tools/portal2_sim.py STAGE     # STAGE 0-5 = Portal II milestones already reached; prints the P2_FIT row

Steps Birb's Auto steering, popcorn spawns, bursts, embers, Harvest, Shard Stride, Echo Arc, crystals, the run shop, heat and
drain every 0.05 s with the game's constants (Dec 26 build). Simplified: burst landing spots and the island's rounded edge.
Checked against two real runs (12.9x popcorn, 1.41x speed, 1.56x pickup): stage 2 9:17 and 197k feathers, simulated 9:54 and 206k;
stage 3 13:45 and 336k, simulated 13:26 and 304k."""
import math,random,sys
from concurrent.futures import ProcessPoolExecutor

LINK = 4.012                                      # Corrupted bond in the fitted runs
STAGES = [(120, .6), (300, .6), (480, .6), (720, .6), (1200, .6), (1200, .25)]   # heat starts at, extra drain per minute after 8:00
P=[(126,202),(155,165),(202,146),(224,111),(254,148),(329,155),(382,140),(483,146),(560,132),(610,148),(660,175),(657,208),(604,229),(613,268),(602,304),(630,321),(625,357),(640,379),(557,374),(547,414),(474,446),(442,415),(383,420),(323,426),(264,444),(249,391),(202,403),(167,364),(113,366),(146,323),(143,271),(99,250)]
P=[(2*a,2*b) for a,b in P]
def inside(x,y):
    c=False;j=P[-1]
    for i in P:
        if (i[1]>y)!=(j[1]>y) and x<(j[0]-i[0])*(y-i[1])/(j[1]-i[1])+i[0]: c=not c
        j=i
    return c
def run(a):
    pop,spd,pick,heat,ramp,link,seed=a     # already-halved mults
    R=random.Random(seed);dt=.05;lg=math.log2(pick);ms_=min(420,160+70*lg) if pick>1 else 0
    def rnd():
        while 1:
            x,y=R.uniform(198,1320),R.uniform(222,892)
            if inside(x,y):return x,y
    def put(x,y):
        if inside(x,y):return x,y
        for _ in range(8):
            x+=(768-x)*.2;y+=(576-y)*.2
            if inside(x,y):break
        return x,y
    # kernel: [x,y,kind,gold,doubled,availAt,flyAt]  kind n natural,b burst,h harvest,e ember,g giant
    K=[[*rnd(),'n',i==0,False,0,0] for i in range(4)]
    x,y=768.,576.;vx=vy=t=0.;stab=125.;purse=earned=0.;U=dict(v=0,s=0,m=0,p=0,sb=0,em=0)
    nat=prog=harv=norm=gold=rain=since=tw=0;cry=cryL=0;sur=0;orb=ecl=0;eclU=-1;crit=0;used=False;pend=[];lanes=[]
    base_gain=link*64*pop;GT=.1/60*.7*3;st=.65;last=(x,y,0);trail=[]
    while t<2400:
        # shop: gain per popcorn
        while 1:
            o=[];i=U['v'];late=max(0,i+1-30)
            o.append((2/(1+2*i),1 if i==0 else 90*1.4**(i-1-late)*1.18**late,'v'))
            if U['s']<7:o.append((.12,25*(U['s']+1)**3,'s'))
            if U['m']<20:o.append((.06,20*(U['m']+1)**3,'m'))
            elif U['sb']<12:o.append((.06,165e3*1.55**U['sb'],'sb'))
            if U['p']<20:o.append((.06,25*(U['p']+1)**3,'p'))
            elif U['em']<999:e=U['em'];o.append((.6*.05/(3+.05*e)+(.01 if e<200 else 0),12e4+9e4*e+900*e*e,'em'))
            g,c,k=max(o,key=lambda z:z[0]/z[1])
            if c>purse:break
            purse-=c;U[k]+=1
        t+=dt
        if t>=eclU:
            d=.5+(t+max(0,t-heat)*25)*GT+max(0,t-480)*ramp/60
            stab-=d*dt
            if stab<=0:
                if used:break
                used=True;stab=30.
        lvl=U['v']+1;fr=1.5 if lvl>=30 else 1.25 if lvl>=15 else 1
        st-=dt
        if st<=0:
            st+=2/1.5*.5/(min(2,1+.12*U['s'])*fr)
            if len(K)<64:
                since+=1;gd=since>=3
                if gd:since=0
                q=rnd();K.append([*q,'n',gd,False,0,0]);tw+=1
                if tw>=3 and len(K)<64:tw=0;K.append([*put(q[0]+42,q[1]+18),'n',False,False,0,0])
        b=40*(1+.08*U['m']);r=b*(1+.35*lg);mr=r+min(b,math.sqrt(max(0,b*pick-r)*b));rs=(1+.08*U['p'])*spd
        # bursts
        P2=[]
        for q in pend:
            if q[0]>t:P2.append(q);continue
            _,bx,by,n,kd=q;ang=R.random()*6.28
            for j in range(n):
                if len(K)>=64:break
                th=ang+6.28*j/n
                if kd=='b':
                    if j<n/3:X,Y=bx+77*math.cos(th*3),by+77*math.sin(th*3)
                    else:
                        d=155+max(0,mr+48-155)+R.random()*35;X,Y=x+d*math.cos(th),y+d*math.sin(th)
                    K.append([*put(X,Y),'b',False,False,t+.45,0])
                else:
                    rec=U['em']>=100;d=R.choice((120,240)) if rec else R.choice((77,170+max(0,mr-107)))
                    K.append([*put(bx+d*math.cos(th),by+d*math.sin(th)),'g' if kd=='g' else 'e',False,False,t+(.95 if rec else .45),t+.95 if rec else 0])
        pend=P2
        # auto steering
        sx=sy=0.
        for k in K:
            dx=k[0]-x;dy=k[1]-y;p=dx*dx+dy*dy
            if p>=100:p*=math.sqrt(p);sx+=dx/p;sy+=dy/p
        m=math.hypot(sx,sy)
        if m:vx+=sx/m*500*rs*dt;vy+=sy/m*500*rs*dt
        vx*=1-6*dt;vy*=1-6*dt;x,y=put(x+vx*dt,y+vy*dt)
        # shard stride
        if t-last[2]>=.18 and math.hypot(x-last[0],y-last[1])>=64:trail.append([x,y,t,2]);last=(x,y,t);trail=trail[-10:]
        trail=[q for q in trail if t-q[2]<1.6]
        for q in trail:
            if q[3]:
                for k in K:
                    if not k[4] and k[5]<=t and (k[0]-q[0])**2+(k[1]-q[1])**2<=168**2:
                        k[4]=True;q[3]-=1
                        if not q[3]:break
        # harvest lanes
        for L in lanes:
            while L[0] and t>=L[1]:
                L[0]-=1;L[1]+=.095;R0=380 if lvl>=15 else 240;best=None;bd=R0*R0
                for k in K:
                    d=(k[0]-x)**2+(k[1]-y)**2
                    if not k[6] and k[5]<=t and r*r<d<bd:best=k;bd=d
                if not best and lvl>=20 and len(K)<64:
                    th=R.random()*6.28;d=max(150,r+32)+R.random()*80
                    if d<380:best=[*put(x+d*math.cos(th),y+d*math.sin(th)),'h',False,False,t,0];K.append(best)
                if best:best[6]=t+.48
                if lvl>=25 and L[0]%4==0 and len(K)<64:K.append([*put(x+R.uniform(-60,60),y+R.uniform(-60,60)),'h',False,False,t+.2,0])
        lanes=[L for L in lanes if L[0]]
        got=[];N=[]
        for k in K:
            if k[6]:
                if t>=k[6]:got.append(k)
                else:N.append(k)
                continue
            if k[5]>t:N.append(k);continue
            dx=k[0]-x;dy=k[1]-y;d=math.hypot(dx,dy)
            if d<=r or (d<=mr and d-ms_*dt<=r):got.append(k);continue
            if d<=mr:k[0]-=dx/d*ms_*dt;k[1]-=dy/d*ms_*dt
            N.append(k)
        K=N;vf=3+.05*U['em'];G=(1+2*U['v'])*base_gain
        for k in got:
            kd=k[2]
            if kd in'eg':
                w=G*vf*(5 if kd=='g' else 1);purse+=w;earned+=w
                if U['em']>=100:
                    if kd=='g' and U['em']>=150:
                        ecl+=1
                        if ecl>=3:ecl=0;eclU=t+1
                    orb+=1
                    if orb>=20:orb=0;stab=min(125,stab+(3 if U['em']>=150 else 2 if U['em']>=125 else 1))
                continue
            mult=1.;rc=.4
            if kd=='n':
                nat+=1
                if U['s']<7:harv=nat//10
                else:
                    prog+=1
                    if prog>=30:
                        prog=0;harv+=3
                        for i in range(2 if lvl>=30 else 1):lanes.append([12,t])
            if kd=='b':mult*=1.5
            if k[4]:mult*=2
            if cryL:cryL-=1;mult*=3;rc*=1.5
            if stab<=125*.3:
                mult*=1.25;crit+=1
                if crit>=20:crit=0;rc+=1/1.5
            else:crit=0
            cry+=1
            if cry>=40:cry=0;cryL=12
            sur+=1
            if sur>=24:
                sur=0;c=0
                for q in K:
                    if not q[6] and q[5]<=t and r*r<(q[0]-x)**2+(q[1]-y)**2<=248**2:
                        q[6]=t+.6;c+=1
                        if c>=8:break
            if k[3]:mult*=vf
            stab=min(125,stab+rc);w=G*mult;purse+=w;earned+=w
            if kd=='n':
                norm+=1
                if norm>=8:norm=0;pend.append((t,k[0],k[1],16,'b'))
                if k[3] and (U['sb'] or U['em']>=50):
                    gold+=1
                    if gold>=5:
                        gold=0
                        if U['sb']:pend.append((t,k[0],k[1],U['sb'],'e'))
                        if U['em']>=50:pend.append((t+.22,k[0],k[1],4,'e'))
                        if U['em']>=150:pend.append((t+.12,k[0],k[1],1,'g'))
                        if U['em']>=200:
                            rain+=1
                            if rain>=3:rain=0;pend+=[(t+.52+i*.055,x,y,1,'e') for i in range(10)]
    ms=1.5+.5*sum(t>=q for q in(120,300,480,720,1200))
    f=(math.floor((t/120+math.sqrt(earned/100))*1.2*1.25*1.25*(1.1 if used else 1))+harv)*(1+min(.6,t/180*.2))*ms
    return t,f,U,earned


def basis(p, s, r):
    """Terms of the fit in the logs of the popcorn, speed and pickup multipliers."""
    p, s, r = math.log(p), math.log(s), math.log(r)
    return [1, p, p * p, s, s * s, r, r * r, s * r, p * s, p * r]


def solve(X, y):
    """Least squares by normal equations."""
    n = len(X[0])
    A = [[sum(q[i] * q[j] for q in X) for j in range(n)] + [sum(q[i] * v for q, v in zip(X, y))] for i in range(n)]
    for i in range(n):
        k = max(range(i, n), key=lambda z: abs(A[z][i]))
        A[i], A[k] = A[k], A[i]
        for j in range(n):
            if j != i:
                f = A[j][i] / A[i][i]
                A[j] = [a - f * b for a, b in zip(A[j], A[i])]
    return [A[i][n] / A[i][i] for i in range(n)]


if __name__ == "__main__":
    stage = int(sys.argv[1])
    grid = [(p, s, r) for p in (1, 4, 16, 60) for s, r in ((1, 1), (1, 1.56), (1, 2.4), (1.41, 1), (1.41, 1.56), (2, 1), (2, 2.4), (1, 4))]
    jobs = [(*q, *STAGES[stage], LINK, seed) for q in grid for seed in (1, 2)]
    with ProcessPoolExecutor(14) as ex:
        res = list(ex.map(run, jobs, chunksize=1))
    X = [basis(*j[:3]) for j in jobs]
    row = []
    for k in (0, 1):
        c = solve(X, [math.log(o[k]) for o in res])
        err = [abs(sum(a * b for a, b in zip(c, x)) - math.log(o[k])) for x, o in zip(X, res)]
        print(f"# {'seconds' if k == 0 else 'feathers'}: mean error {sum(err) / len(err):.1%}, worst {max(err):.1%}", file=sys.stderr)
        row.append([round(v, 4) for v in c])
    print(row)
