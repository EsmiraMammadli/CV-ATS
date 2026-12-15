"""Run only against an authorized staging instance; bounded read-only health probe."""
import argparse, concurrent.futures, time, urllib.request, statistics
p=argparse.ArgumentParser(); p.add_argument('base'); p.add_argument('--requests',type=int,default=100); p.add_argument('--workers',type=int,default=5); a=p.parse_args()
assert 1<=a.requests<=1000 and 1<=a.workers<=20

def check(_):
    start=time.monotonic()
    try:
        with urllib.request.urlopen(a.base.rstrip('/')+'/healthz',timeout=10) as r: ok=r.status==200
    except Exception: ok=False
    return ok,(time.monotonic()-start)*1000
with concurrent.futures.ThreadPoolExecutor(max_workers=a.workers) as pool: results=list(pool.map(check,range(a.requests)))
lat=sorted(x[1] for x in results); failures=sum(not x[0] for x in results)
print(f'requests={len(lat)} failures={failures} median_ms={statistics.median(lat):.1f} p95_ms={lat[int(.95*(len(lat)-1))]:.1f}')
raise SystemExit(bool(failures))
