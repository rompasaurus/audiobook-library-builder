"""ffprobe every audio file from inventory.jsonl into catalog.db (resumable, read-only on sources)."""
import json, sqlite3, subprocess, sys, time
from concurrent.futures import ThreadPoolExecutor, as_completed

from config import CATALOG_DB as DB, INVENTORY as INV, SKIP_EXT
AUDIO = {".mp3", ".m4a", ".m4b", ".aac", ".ogg", ".opus", ".flac", ".wma", ".wav", ".mp4", ".mka", ".aax", ".aaxc", ".oga", ".mp2"}

con = sqlite3.connect(DB)
con.execute("""CREATE TABLE IF NOT EXISTS files(
  path TEXT PRIMARY KEY, src TEXT, size INTEGER, ext TEXT, probe TEXT, err TEXT)""")
con.commit()
done = {r[0] for r in con.execute("SELECT path FROM files WHERE probe IS NOT NULL OR err IS NOT NULL")}

todo = []
for line in open(INV, encoding="utf-8"):
    r = json.loads(line)
    if r["ext"] in AUDIO and r["ext"] not in SKIP_EXT and r["path"] not in done:
        todo.append(r)
print("to probe:", len(todo), flush=True)

def probe(r):
    try:
        out = subprocess.run(
            ["ffprobe", "-v", "error", "-print_format", "json", "-show_format", "-show_streams", "-show_chapters", r["path"]],
            capture_output=True, timeout=300)
        if out.returncode != 0 and not out.stdout:
            return r, None, out.stderr.decode("utf-8", "replace")[:2000]
        return r, out.stdout.decode("utf-8", "replace"), (out.stderr.decode("utf-8", "replace")[:2000] or None)
    except Exception as ex:
        return r, None, repr(ex)

t = time.time()
n = 0
with ThreadPoolExecutor(12) as ex:
    futs = [ex.submit(probe, r) for r in todo]
    for f in as_completed(futs):
        r, js, err = f.result()
        con.execute("INSERT OR REPLACE INTO files VALUES(?,?,?,?,?,?)", (r["path"], r["src"], r["size"], r["ext"], js, err))
        n += 1
        if n % 500 == 0:
            con.commit()
            print(n, "/", len(todo), round(time.time() - t), "s", flush=True)
con.commit()
print("DONE", n, round(time.time() - t), "s")
