import hashlib, sys
from pathlib import Path
sys.path.insert(0, "/home/factory-user/repos/financial-spreading")
from app import fetcher
url = sys.argv[1]
data = (Path("/tmp/reports") / hashlib.md5(url.encode()).hexdigest()).read_bytes()
doc = fetcher.pdf_to_document(data, url)
for spec in sys.argv[2:]:
    pg, pat = (spec.split(":", 1) + [""])[:2]
    lines = doc.pages[int(pg) - 1]
    print(f"===== page {pg} ({len(lines)} lines)")
    for i, ln in enumerate(lines):
        if not pat or __import__("re").search(pat, ln, 2):
            print(i, ln)
