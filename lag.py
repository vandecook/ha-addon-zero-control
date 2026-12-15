import csv,datetime as dt,statistics as st
R=list(csv.DictReader(open(r'C:/Users/kh/Downloads/warmwassersimulation.csv')))
def ts(s): return dt.datetime.fromisoformat(s.replace('Z','+00:00')).timestamp()
ser={}
for x in R:
    k=x['entity_id'].split('lwz303_')[1]
    ser.setdefault(k,[]).append((ts(x['last_changed']),x['state']))
for k in ser: ser[k].sort()
T=[(t,float(v)) for t,v in ser['warmwasser_isttemperatur'] if v.replace('.','').isdigit()]
pump=ser['warmwasserpumpe'];anf=ser['warmwasseranforderung'];comp=ser['verdichter']
def edges(l,on):
    return [t2 for (t,v),(t2,v2) in zip([(0,'x')]+l,l) if v2==on and v!=on]
def offs(l,on):
    return [t for (t,v),(t2,v2) in zip(l,l[1:]) if v==on and v2!='on' and v2!=on]
pon=edges(pump,'on');poff=[t for (t,v),(t2,v2) in zip(pump,pump[1:]) if v=='on' and v2=='off' for t in [t2]]
print(len(pon),len(poff))
def Tat(t):
    p=None
    for tt,v in T:
        if tt>t: break
        p=v
    return p
rows=[]
for a in pon:
    b=next((x for x in poff if x>a),None)
    if b is None or b-a<600: continue
    T0=Tat(a-60)
    if T0 is None: continue
    # first rise: first sample > T0+0.3 after a-600
    rise=next((tt for tt,v in T if tt>=a-900 and v>=T0+0.4),None)
    pk=max((v,tt) for tt,v in T if a<=tt<=b+300)
    # time temp reached within 0.2 of peak
    near=next(tt for tt,v in T if tt>=a and v>=pk[0]-0.2)
    # compressor start
    cs=max((t for t,v in comp if v=='on' and t<=a+60),default=None)
    an=next((t for t,v in anf if t>=a-120 and v!='Aus'),None)
    rows.append((a,b,rise,near,pk[0],T0,cs,an))
print("rise-pump(s)  pumpoff-near(s)  compon->pumpon(s) anf-pump(s) Tpeak Tstart dur(min)")
for a,b,rise,near,pk,T0,cs,an in rows:
    print(dt.datetime.fromtimestamp(a,dt.UTC).strftime('%d %H:%M'),
      round(rise-a) if rise else None, round(b-near), round(a-cs) if cs else None, round(an-a) if an else None, round(pk,1),round(T0,1),round((b-a)/60))
for i,n in [(2,'rise-after-pumpon'),]:
    pass
r=[x[2]-x[0] for x in rows if x[2]]; o=[x[1]-x[3] for x in rows]
print('median rise lag',st.median(r),'pumpoff after Tpeak(near)',st.median(o),min(o),max(o))
