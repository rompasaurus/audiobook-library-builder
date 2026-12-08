"""Turn units.json clusters into compact per-candidate summaries for identification, split into batches.

Writes <WORK>/ident/batch_NN.jsonl ; identification results go to <WORK>/ident/result_NN.json"""
import json, os, collections, sys
from config import UNITS, WORK, SOURCES

BATCH = int(sys.argv[1]) if len(sys.argv) > 1 else 250
ID_DIR = os.path.join(WORK, "ident")
os.makedirs(ID_DIR, exist_ok=True)

data = json.load(open(UNITS, encoding="utf-8"))
F = data["files"]

def common(vals, n=2):
    c = collections.Counter(v for v in vals if v)
    return [v for v, _ in c.most_common(n)]

def rel(p):
    for s in SOURCES:
        if p.startswith(s + "\\"):
            return os.path.basename(s) + "\\" + p[len(s) + 1:]
    return p

cands = []
for ui, u in enumerate(data["units"]):
    for ci, c in enumerate(u["clusters"]):
        fs = [F[p] for p in c["files"]]
        names = [os.path.relpath(p, u["container"]) if os.path.isdir(u["container"]) else os.path.basename(p) for p in c["files"]]
        T = lambda k: common([f["tags"].get(k, "") for f in fs])
        brs = [f["br"] for f in fs if f["br"]]
        summ = dict(
            uid=f"{ui}.{ci}",
            folder=rel(u["container"]),
            clusters_in_folder=u["nclusters"],
            n_files=len(fs),
            hours=round(sum(f["dur"] for f in fs) / 3600, 2),
            exts=sorted({f["ext"] for f in fs}),
            kbps=round(sum(brs) / len(brs) / 1000) if brs else 0,
            bad_files=sum(1 for f in fs if f["bad"]),
            embedded_chapters=sum(f["chapters"] for f in fs),
            names=(names[:4] + (["..."] + names[-2:] if len(names) > 6 else names[4:6])),
            album=T("album"), artist=T("artist"), album_artist=T("album_artist"),
            composer=T("composer"), narrator=T("narrator") or T("performer"),
            genre=T("genre")[:1], date=T("date")[:1] or T("year")[:1],
            series=T("series")[:1] or T("grouping")[:1],
            first_title=fs[0]["tags"].get("title", "")[:80],
            comment=(fs[0]["tags"].get("comment") or fs[0]["tags"].get("description") or "")[:160],
        )
        cands.append({k: v for k, v in summ.items() if v not in ("", [], 0, None) or k in ("hours", "n_files")})

for i in range(0, len(cands), BATCH):
    with open(os.path.join(ID_DIR, f"batch_{i // BATCH:02d}.jsonl"), "w", encoding="utf-8") as fh:
        for c in cands[i:i + BATCH]:
            fh.write(json.dumps(c, ensure_ascii=False) + "\n")
print("candidates", len(cands), "batches", (len(cands) + BATCH - 1) // BATCH)
