"""Offline loss shape experiment. No server, sockets or external dependencies."""
from collections import deque
from itertools import groupby
from random import Random
import csv, statistics
from math import inf

N=6000  # pairs: 60 s at 200 sources/s
MODES=['no_fec','fixed_2plus1','shape']
SCENES=['iid20','out50','out100','switch','clean']

def advise(raw, active):
    """Raw original erasures, not post-recovery loss. Hold on short history."""
    if len(raw)<200: return active
    lengths=[sum(1 for _ in g) for lost,g in groupby(raw) if lost]
    n=sum(lengths)
    if n<2: return False
    clustered=sum(k for k in lengths if k>=4)/n
    if clustered>=0.55: return False
    if clustered<=0.30: return True
    return active

def trace(scene,seed):
    # Times in thirds of a millisecond. Same risk field even for unused slots.
    rng=Random(41443+seed)
    offset=seed*75
    for i in range(N):
        s=scene if scene!='switch' else ('iid20','out50','iid20','out100')[i//1500]
        u=[rng.random() for _ in range(3)]
        if s=='iid20': yield [v<.20 for v in u]
        elif s=='clean': yield [False]*3
        else:
            period=750 if s=='out50' else 1500
            yield [(30*i+t+offset)%period < period//5 for t in (5,15,25)]

def run(path,mode):
    raw=deque(maxlen=200)
    reports=deque()
    enabled=True
    on=received=repairs=raw_loss=0
    last=None
    gap=0
    for i,(a,b,p) in enumerate(path):
        # At the start of an epoch only reports at least 200 ms old are used.
        if reports and reports[0][0]<=i: enabled=reports.popleft()[1]
        send=mode=='fixed_2plus1' or (mode=='shape' and enabled)
        repairs+=int(send)
        raw.extend((a,b))
        raw_loss+=a+b
        if mode=='shape' and (i+1)%10==0:
            prev=reports[-1][1] if reports else enabled
            reports.append((i+1+20,advise(raw,prev)))
        # Delivered time = emission + 80 ms propagation + 2.7 ms serialization.
        # Two original symbols and, if sent, their XOR at t=25/3 ms.
        repair=25/3+82.7 if send and not p and a!=b else inf
        arrivals=(repair if a else 5/3+82.7,repair if b else 5+82.7)
        timely=[]
        for j,t in enumerate(arrivals):
            received+=t<inf
            if t<=100+5*j:
                on+=1
                timely.append(10*i+t)
        for t in sorted(timely):
            if last is not None: gap=max(gap,t-last)
            last=t
    return dict(raw_pct=100*raw_loss/(N*2),on_pct=100*on/(N*2),
        final_pct=100*received/(N*2),good_kbps=on*200*8/60000,
        wire_kbps=(N*2+repairs)*270*8/60000,gap_ms=gap,repairs=repairs)

def save(name,rows):
    with open(name,'w',encoding='utf-8',newline='') as f:
        w=csv.DictWriter(f,fieldnames=list(rows[0]))
        w.writeheader()
        for row in rows: w.writerow({k:round(v,5) if isinstance(v,float) else v for k,v in row.items()})

def main():
    rows=[]
    for scene in SCENES:
        for seed in range(20):
            path=list(trace(scene,seed))
            for mode in MODES:
                rows.append(dict(scene=scene,seed=seed,mode=mode,**run(path,mode)))
    save('paired.csv',rows)
    summary=[]
    for s in SCENES:
        for m in MODES:
            vals=[r for r in rows if r['scene']==s and r['mode']==m]
            summary.append(dict(scene=s,mode=m,**{k:statistics.mean(r[k] for r in vals) for k in list(vals[0])[3:]}))
    save('summary.csv',summary)
if __name__=='__main__': main()
