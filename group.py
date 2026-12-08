"""Group probed audio files into candidate book units -> units.json"""
import json, sqlite3, os, re, collections, unicodedata, difflib

from config import CATALOG_DB as DB, UNITS as OUT, SOURCES

# disc folder: "CD1", "Disc 02 - xyz", "Part 3", a bare "2"  (but NOT "01 Left Behind" = a numbered book)
DISC = re.compile(r'^\s*(?:(?:cd|disc|disk|disque|part|teil|d|side|tape|kassette|cassette|seite)[\s_\-\.]*\d+\w?(?:\s*(?:of|von)\s*\d+)?\b.*|\d{1,3}|cd\d+\s*mp3s?)\s*$', re.I)
# disc marker at the end: "Ready Player One (Disc 12)", "Dune - CD 3"
DISC_END = re.compile(r'[\(\[\s_\-](?:cd|disc|disk|disque)[\s_\-\.]*\d+\s*(?:of\s*\d+)?[\)\]]?\s*$', re.I)
TRANSPARENT = re.compile(r'^(mp3|mp3s|m4b|m4a|audio|audiobook|files|unabridged|ungekürzt|ungekuerzt|aac|128k|64k|\d+\s*kbps)$', re.I)

def nfc(s): return unicodedata.normalize("NFC", s)

def container_of(d):
    """Climb out of disc / transparent subfolders."""
    while True:
        b = os.path.basename(d)
        parent = os.path.dirname(d)
        if d in SOURCES or parent in SOURCES:
            return d  # never merge into a source root
        if DISC.match(b) or DISC_END.search(b) or TRANSPARENT.match(b):
            d = parent
            continue
        return d

# strip disc/part/track markers and edition noise but KEEP other numbers (book 1 vs book 2 must stay apart)
NOISE = re.compile(r'\b(cd|disc|disk|part|teil|track|chapter|kapitel|ch|pt|d)\s*[\-_\.#]?\s*\d+(\s*(of|von|/)\s*\d+)?\b|\(\s*\d+\s*(of|von|/)\s*\d+\s*\)|\b\d+\s*(of|von)\s*\d+\b|\(?\s*unabridged\s*\)?|\(?\s*ungek(ü|ue)rzt\s*\)?|\[[^\]]*\]|[^\w]+', re.I)
def key(s):
    s = nfc(s or "").lower()
    s = NOISE.sub(" ", s)
    return " ".join(s.split())

def nodigits(k):
    return " ".join(re.sub(r'\d+', ' ', k).split())

DISC_SIZED = 2.5 * 3600   # clusters this short that differ only by a number are discs of one book

def tags(p):
    t = {}
    for k, v in (p.get("format", {}).get("tags") or {}).items():
        t[k.lower()] = v
    return t

con = sqlite3.connect(DB)
rows = con.execute("SELECT path, src, size, ext, probe, err FROM files").fetchall()
files = []
for path, src, size, ext, pj, err in rows:
    if not pj:
        files.append(dict(path=path, src=src, size=size, ext=ext, dur=0, bad=True, err=err, tags={}, chapters=0, codec=None, br=0, ch=0, sr=0, cover=False))
        continue
    p = json.loads(pj)
    fmt = p.get("format", {})
    a = [s for s in p.get("streams", []) if s.get("codec_type") == "audio"]
    vids = [s for s in p.get("streams", []) if s.get("codec_type") == "video"]
    v = [s for s in vids if (s.get("disposition") or {}).get("attached_pic") or s.get("codec_name") in ("mjpeg", "png", "bmp", "gif")]
    if len(v) < len(vids):
        continue  # real video file (lecture/movie), not an audiobook
    files.append(dict(path=path, src=src, size=size, ext=ext,
        dur=float(fmt.get("duration") or 0), bad=not a, err=err, tags=tags(p),
        chapters=len(p.get("chapters", [])),
        codec=a[0]["codec_name"] if a else None,
        br=int(a[0].get("bit_rate") or fmt.get("bit_rate") or 0) if a else 0,
        ch=int(a[0].get("channels") or 0) if a else 0,
        sr=int(a[0].get("sample_rate") or 0) if a else 0,
        cover=bool(v)))

containers = collections.defaultdict(list)
for f in files:
    d = os.path.dirname(f["path"])
    c = container_of(d) if d not in SOURCES else None
    if c is None:
        # loose file in a source root: its own container
        c = f["path"]
    containers[c].append(f)

# sibling folders differing only by a number ("Book 07", "Book 08"...) that are disc-sized -> one book
sib = collections.defaultdict(list)
for c in containers:
    if os.path.isfile(c) or c in SOURCES or os.path.dirname(c) in SOURCES: continue  # top-level folders = separate downloads
    b = os.path.basename(c)
    if re.search(r'\d+\s*\)?\s*$', b):
        stem = re.sub(r'[\s_\-\.\(]*\d+\s*\)?\s*$', '', b).strip()
        if stem:
            sib[(os.path.dirname(c), stem.lower())].append(c)
sibling_merges = []
for (parent, stem), cs in sib.items():
    if len(cs) < 2: continue
    durs = sorted(sum(f["dur"] for f in containers[c]) for c in cs)
    if durs[len(durs) // 2] < DISC_SIZED:
        name = os.path.join(parent, os.path.basename(sorted(cs)[0]).rstrip("0123456789 ()-_.") + " [discs merged]")
        containers[name] = sorted([f for c in cs for f in containers.pop(c)], key=lambda f: f["path"].lower())
        sibling_merges.append((name, len(cs)))

units = []
merged_into = []
for c, fl in containers.items():
    fl.sort(key=lambda f: f["path"].lower())
    # cluster by album tag key, else filename key
    clusters = collections.OrderedDict()
    for f in fl:
        alb = f["tags"].get("album") or ""
        k = key(alb) if key(alb) else "~" + key(os.path.splitext(os.path.basename(f["path"]))[0])
        # disc-subfolder files share a container; long files with distinct names stay apart
        clusters.setdefault(k, []).append(f)
    # if nothing has album tags and files are many short chapter files with varying names -> one unit
    no_album = all(not f["tags"].get("album") for f in fl)
    if no_album and len(clusters) > 1:
        long_files = [f for f in fl if f["dur"] > 3 * 3600]
        m4bs = [f for f in fl if f["ext"] in (".m4b",)]
        if len(long_files) < 2 and len(m4bs) < 2:
            clusters = collections.OrderedDict([("~all", fl)])
    # merge clusters that differ only by a number when they are disc-sized ("Title 01", "Title 02"...)
    if len(clusters) > 1:
        bynd = collections.OrderedDict()
        for k, v in clusters.items():
            bynd.setdefault(nodigits(k), []).append((k, v))
        merged = collections.OrderedDict()
        for nd, group in bynd.items():
            durs = sorted(sum(x["dur"] for x in v) for _, v in group)
            median = durs[len(durs) // 2]
            if len(group) > 1 and median < DISC_SIZED and nd:
                merged[group[0][0]] = sorted([f for _, v in group for f in v], key=lambda f: f["path"].lower())
            else:
                for k, v in group: merged[k] = v
        clusters = merged
    # small clusters living in the same directories as the main book (untagged discs, truncated
    # album tags, intro/outro tracks) belong to that book. Nothing is ever dropped.
    changed = True
    while len(clusters) > 1 and changed:
        changed = False
        dur = {k: sum(x["dur"] for x in v) for k, v in clusters.items()}
        main = max(dur, key=dur.get)
        mdirs = {os.path.dirname(x["path"]) for x in clusters[main]}
        for k in list(clusters):
            if k == main: continue
            kd = {os.path.dirname(x["path"]) for x in clusters[k]}
            big = sum(1 for kk, dd in dur.items() if kk != k and dd > 3 * 3600)
            # only inside single-book folders; collection folders are resolved after identification
            same_book = big <= 1 and (k.startswith("~") or
                difflib.SequenceMatcher(None, k, main).ratio() > 0.8 and re.findall(r'\d+', k) == re.findall(r'\d+', main))
            if same_book and dur[k] < min(3 * 3600, 0.25 * dur[main]) and kd <= mdirs:
                merged_into.append((c, k, main, len(clusters[k])))
                clusters[main] = sorted(clusters[main] + clusters.pop(k), key=lambda f: f["path"].lower())
                changed = True
                break
    units.append(dict(container=c, src=fl[0]["src"], nclusters=len(clusters),
        clusters=[dict(key=k, files=[x["path"] for x in v], dur=sum(x["dur"] for x in v),
                       n=len(v), albums=sorted({x["tags"].get("album", "") for x in v})[:5]) for k, v in clusters.items()]))

json.dump(dict(units=units, merged_into=merged_into, sibling_merges=sibling_merges, files={f["path"]: f for f in files}), open(OUT, "w", encoding="utf-8"), ensure_ascii=False)
print("files", len(files), "containers", len(units), "multi-cluster containers", sum(1 for u in units if u["nclusters"] > 1),
      "clusters", sum(u["nclusters"] for u in units), "bad files", sum(1 for f in files if f["bad"]), "small clusters merged into main book", len(merged_into), "sibling disc-folder merges", len(sibling_merges))
