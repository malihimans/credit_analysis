import hashlib, json, sys, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app import fetcher
from app.parser import analyze

cache = Path("/tmp/reports"); cache.mkdir(exist_ok=True)
name, url = sys.argv[1], sys.argv[2]
p = cache / hashlib.md5(url.encode()).hexdigest()
if not p.exists():
    data, ct = fetcher.fetch_report(url)
    p.write_bytes(data)
data = p.read_bytes()
t = time.time()
doc = fetcher.pdf_to_document(data, url) if data[:5] == b"%PDF-" else fetcher.html_to_document(data, url)
t1 = time.time()
res = analyze(doc.pages, name, url, doc.kind, doc.title)
t2 = time.time()
print(f"{name}: pages={len(doc.pages)} extract={t1-t:.1f}s parse={t2-t1:.1f}s")
print(json.dumps(res["metadata"]))
print("periods", [x["label"] for x in res["periods"]])
for k, it in res["items"].items():
    print(f"  {k:20s} {it['values']}  <- p{it['source']['page']} '{it['source']['label']}' {it['source']['confidence']}")
