"""One bounded load step using exclusively generated synthetic records."""
import argparse
import concurrent.futures
import io
import os
from pathlib import Path
import resource
import sys
import time
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import analyzer
import parser as cv_parser
from PIL import Image, ImageDraw

def probe(i):
    text = f"Synthetic candidate {i}. Python developer with three years of SQL experience."
    started = time.monotonic()
    if args.provider == "azure":
        img = Image.new("RGB",(1100,150),"white")
        ImageDraw.Draw(img).text((20,40), text, fill="black", font_size=22)
        buf = io.BytesIO()
        img.save(buf,format="PNG")
        result = cv_parser._azure_ocr(buf.getvalue())
        if "Python" not in result: raise RuntimeError("OCR result incomplete")
    else:
        contact, fields = analyzer.extract_cv(text)
        if not isinstance(fields,dict) or not fields: raise RuntimeError("No extracted fields")
    return time.monotonic()-started

if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("provider",choices=["azure","gemini"])
    parser.add_argument("count",type=int,choices=[1,5,10,25,50])
    args=parser.parse_args()
    if os.getenv("ATS_PROVIDER_STAGING")!="1" or os.getenv("ATS_TEST_SPEND_APPROVED")!="1":
        sys.exit("Approved provider staging required")
    start=time.monotonic()
    try:
        with concurrent.futures.ThreadPoolExecutor(max_workers=min(3,args.count)) as pool:
            timings=sorted(pool.map(probe,range(args.count)))
    except Exception as exc:
        sys.exit("Load step incomplete: "+type(exc).__name__)
    print(f"calls={len(timings)} max_parallel=3 p95_s={timings[int(.95*(len(timings)-1))]:.2f} "
          f"elapsed_s={time.monotonic()-start:.2f} cpu_s={time.process_time():.2f} "
          f"peak_rss_kib={resource.getrusage(resource.RUSAGE_SELF).ru_maxrss}")
