"""Build one verified .m4b per book from a plan (plan.json), never touching sources.

Usage: python build.py [--workers N] [--only ID ...] [--limit N]
State lives in C:\\AudiobookWork\\build_state.db (resumable)."""
import json, os, re, sys, shutil, sqlite3, subprocess, threading, time, argparse, traceback, hashlib
from concurrent.futures import ThreadPoolExecutor, as_completed
from mutagen.mp4 import MP4, MP4Cover, MP4FreeForm

from config import WORK, TMP, PLAN, BUILD_DB as STATE
NOWIN = 0x08000000  # CREATE_NO_WINDOW

lock = threading.Lock()

def db():
    c = sqlite3.connect(STATE, timeout=60)
    c.execute("CREATE TABLE IF NOT EXISTS builds(id TEXT PRIMARY KEY, status TEXT, out TEXT, info TEXT, ts REAL)")
    return c

def setstate(bid, status, out=None, info=None):
    with lock:
        c = db()
        c.execute("INSERT OR REPLACE INTO builds VALUES(?,?,?,?,?)", (bid, status, out, json.dumps(info, ensure_ascii=False) if info is not None else None, time.time()))
        c.commit(); c.close()

def run(cmd, **kw):
    return subprocess.run(cmd, capture_output=True, creationflags=NOWIN, **kw)

def probe(path):
    r = run(["ffprobe", "-v", "error", "-print_format", "json", "-show_format", "-show_streams", "-show_chapters", path])
    return json.loads(r.stdout.decode("utf-8", "replace") or "{}")

def astream(p):
    for s in p.get("streams", []):
        if s.get("codec_type") == "audio":
            return s
    return None

def has_cover(p):
    return any(s.get("codec_type") == "video" and (s.get("disposition", {}).get("attached_pic") or s.get("codec_name") in ("mjpeg", "png")) for s in p.get("streams", []))

def esc(s):  # FFMETADATA escaping
    return re.sub(r'([=;#\\\n])', r'\\\1', s)

TRACKNOISE = re.compile(r'^[\s\-_\.]*(\d+[\s\-_\.]+)+')

def chapter_title_from_file(path, tag_title, idx, use_tags):
    if use_tags and tag_title:
        return tag_title.strip()
    stem = os.path.splitext(os.path.basename(path))[0]
    stem = stem.replace("_", " ").strip()
    return stem or f"Chapter {idx:02d}"

def target_params(probes):
    srs, chs, brs, durs = [], [], [], []
    for p in probes:
        a = astream(p)
        srs.append(int(a.get("sample_rate") or 44100)); chs.append(int(a.get("channels") or 2))
        d = float(p["format"].get("duration") or 0); durs.append(d)
        brs.append(int(a.get("bit_rate") or p["format"].get("bit_rate") or 0))
    # most common sample rate weighted by duration, capped at 48k
    w = {}
    for s, d in zip(srs, durs): w[s] = w.get(s, 0) + d
    sr = min(max(w, key=w.get), 48000)
    ch = min(max(chs), 2)
    tot = sum(durs) or 1
    br = sum(b * d for b, d in zip(brs, durs)) / tot if any(brs) else 128000
    if ch == 1:
        tbr = min(max(br, 32000), 96000)
    else:
        tbr = min(max(br, 64000), 160000 if br >= 256000 else 128000)
    tbr = int(round(tbr / 16000.0) * 16000) or 64000
    if sr <= 24000:  # low sample rate sources: AAC-LC bitrate limits
        tbr = min(tbr, 64000 if ch == 1 else 96000)
    return sr, ch, tbr

def build(item):
    bid = item["id"]
    work = os.path.join(TMP, bid)
    shutil.rmtree(work, ignore_errors=True); os.makedirs(work)
    log = []
    files = item["files"]
    probes = [probe(f) for f in files]
    for f, p in zip(files, probes):
        if not astream(p):
            raise RuntimeError(f"no audio stream / unreadable: {f}")
    codecs = {astream(p)["codec_name"] for p in probes}
    srs = {astream(p).get("sample_rate") for p in probes}
    chans = {astream(p).get("channels") for p in probes}
    exts = {os.path.splitext(f)[1].lower() for f in files}
    copy_mode = codecs == {"aac"} and len(srs) == 1 and len(chans) == 1 and exts <= {".m4b", ".m4a", ".mp4", ".aac"} and not item.get("force_encode")

    # chapter plan per file: list of (rel_start, rel_end, title)
    tag_titles = [((p.get("format", {}).get("tags") or {}).get("title") or (p.get("format", {}).get("tags") or {}).get("TITLE")) for p in probes]
    tt = [t for t in tag_titles if t]
    use_tags = len(tt) == len(files) and len(set(tt)) == len(files) and len(files) > 1
    audio = os.path.join(work, "audio.m4a")
    chapters = []
    expected = 0.0

    if copy_mode:
        if len(files) == 1:
            inp = ["-i", files[0]]
        else:
            lst = os.path.join(work, "list.txt")
            with open(lst, "w", encoding="utf-8") as fh:
                for f in files:
                    fh.write("file '" + f.replace("'", "'\\''") + "'\n")
            inp = ["-f", "concat", "-safe", "0", "-i", lst]
        r = run(["ffmpeg", "-y", "-v", "error", *inp, "-map", "0:a:0", "-c:a", "copy",
                 "-map_metadata", "-1", "-map_chapters", "-1", "-movflags", "+faststart", audio])
        if r.returncode != 0:
            raise RuntimeError("concat copy failed: " + r.stderr.decode("utf-8", "replace")[-1500:])
        offs = 0.0
        for i, (f, p) in enumerate(zip(files, probes)):
            d = float(p["format"].get("duration") or 0)
            ch = p.get("chapters") or []
            if ch:
                for c in ch:
                    t = (c.get("tags") or {}).get("title") or f"Chapter {len(chapters)+1:02d}"
                    chapters.append([offs + float(c["start_time"]), offs + float(c["end_time"]), t])
            else:
                chapters.append([offs, offs + d, chapter_title_from_file(f, tag_titles[i], i + 1, use_tags)])
            offs += d
        expected = offs
        mode = "copy"
        params = None
    else:
        sr, ch, tbr = target_params(probes)
        params = dict(sr=sr, ch=ch, br=tbr)
        enc = subprocess.Popen(["ffmpeg", "-y", "-v", "error", "-f", "s16le", "-ar", str(sr), "-ac", str(ch), "-i", "pipe:0",
                                "-c:a", "aac", "-b:a", str(tbr), "-movflags", "+faststart", audio],
                               stdin=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=NOWIN)
        errbuf = []
        def drain():
            errbuf.append(enc.stderr.read())
        th = threading.Thread(target=drain, daemon=True); th.start()
        bps = 2 * ch  # bytes per sample frame
        total = 0
        try:
            for i, (f, p) in enumerate(zip(files, probes)):
                dec = subprocess.Popen(["ffmpeg", "-v", "error", "-i", f, "-map", "0:a:0", "-f", "s16le", "-ar", str(sr), "-ac", str(ch), "pipe:1"],
                                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=NOWIN)
                derr = []
                dt = threading.Thread(target=lambda: derr.append(dec.stderr.read()), daemon=True); dt.start()
                start = total
                while True:
                    buf = dec.stdout.read(1 << 20)
                    if not buf: break
                    enc.stdin.write(buf); total += len(buf)
                dec.wait(); dt.join()
                n = total - start
                e = (derr[0] if derr else b"").decode("utf-8", "replace").strip()
                if dec.returncode != 0 or n == 0:
                    raise RuntimeError(f"decode failed ({dec.returncode}) {f}: {e[-800:]}")
                if e:
                    log.append(f"decode warnings in {os.path.basename(f)}: {e[:300]}")
                s0, s1 = start / bps / sr, total / bps / sr
                pd = float(p["format"].get("duration") or 0)
                if pd and abs((s1 - s0) - pd) > max(5, 0.03 * pd):
                    log.append(f"duration mismatch {os.path.basename(f)}: probe {pd:.1f}s decoded {s1-s0:.1f}s")
                chs = p.get("chapters") or []
                if chs:
                    for c in chs:
                        t = (c.get("tags") or {}).get("title") or f"Chapter {len(chapters)+1:02d}"
                        chapters.append([s0 + float(c["start_time"]), min(s1, s0 + float(c["end_time"])), t])
                else:
                    chapters.append([s0, s1, chapter_title_from_file(f, tag_titles[i], i + 1, use_tags)])
            enc.stdin.close()
        except BaseException:
            try: enc.kill()
            except Exception: pass
            raise
        enc.wait(); th.join()
        if enc.returncode != 0:
            raise RuntimeError("encode failed: " + (errbuf[0] if errbuf else b"").decode("utf-8", "replace")[-1500:])
        expected = total / bps / sr
        mode = "encode"

    # dedupe chapter titles that are all identical -> number them
    if len(chapters) > 1 and len({c[2] for c in chapters}) == 1:
        for i, c in enumerate(chapters): c[2] = f"Chapter {i+1:02d}"
    # clamp + sanity
    chapters = [c for c in chapters if c[1] - c[0] > 0.05]
    meta = os.path.join(work, "meta.txt")
    with open(meta, "w", encoding="utf-8") as fh:
        fh.write(";FFMETADATA1\n")
        for c in chapters:
            fh.write(f"[CHAPTER]\nTIMEBASE=1/1000\nSTART={int(round(c[0]*1000))}\nEND={int(round(c[1]*1000))}\ntitle={esc(c[2])}\n")
    final = os.path.join(work, "book.m4b")
    # NB: "-map_metadata -1" would also strip chapter titles (ffmpeg 8.x); take metadata from the ffmetadata file instead
    r = run(["ffmpeg", "-y", "-v", "error", "-i", audio, "-f", "ffmetadata", "-i", meta, "-map", "0:a", "-map_metadata", "1",
             "-map_chapters", "1", "-c", "copy", "-movflags", "+faststart", "-f", "mp4", final])
    if r.returncode != 0:
        raise RuntimeError("chapter mux failed: " + r.stderr.decode("utf-8", "replace")[-1500:])
    try: os.remove(audio)
    except OSError: pass

    # cover
    cover = None
    cs = item.get("cover")
    if cs and os.path.exists(cs):
        ext = os.path.splitext(cs)[1].lower()
        cover = os.path.join(work, "cover" + (".png" if ext == ".png" else ".jpg"))
        if ext in (".jpg", ".jpeg", ".png"):
            shutil.copyfile(cs, cover)
        else:
            if run(["ffmpeg", "-y", "-v", "error", "-i", cs, cover]).returncode != 0: cover = None
    if not cover:
        for f, p in zip(files, probes):
            if has_cover(p):
                c2 = os.path.join(work, "cover.jpg")
                r = run(["ffmpeg", "-y", "-v", "error", "-i", f, "-map", "0:v:0", "-frames:v", "1", "-c:v", "mjpeg", "-q:v", "2", c2])
                if r.returncode == 0 and os.path.exists(c2) and os.path.getsize(c2) > 1000:
                    cover = c2; break

    # tags
    m = item["meta"]
    mp = MP4(final)
    if mp.tags is None: mp.add_tags()
    t = mp.tags
    full_title = m["title"]
    t["\xa9nam"] = [full_title]
    t["\xa9alb"] = [full_title]
    t["\xa9ART"] = [m["author"]]
    t["aART"] = [m["author"]]
    if m.get("narrator"):
        t["\xa9wrt"] = [m["narrator"]]          # composer = narrator (Audiobookshelf/Smart AudioBook Player convention)
        t["----:com.apple.iTunes:NARRATOR"] = [MP4FreeForm(m["narrator"].encode("utf-8"))]
    if m.get("year"): t["\xa9day"] = [str(m["year"])]
    t["\xa9gen"] = [m.get("genre") or "Audiobook"]
    t["stik"] = [2]  # media kind = audiobook
    if m.get("series"):
        t["\xa9grp"] = [m["series"] + (f" #{m['series_index']}" if m.get("series_index") not in (None, "") else "")]
        t["----:com.apple.iTunes:SERIES"] = [MP4FreeForm(m["series"].encode("utf-8"))]
        if m.get("series_index") not in (None, ""):
            t["----:com.apple.iTunes:SERIES-PART"] = [MP4FreeForm(str(m["series_index"]).encode("utf-8"))]
    if m.get("language"):
        t["----:com.apple.iTunes:LANGUAGE"] = [MP4FreeForm(m["language"].encode("utf-8"))]
    if m.get("description"):
        t["desc"] = [m["description"][:250]]; t["ldes"] = [m["description"]]
    comment = f"Narrated by {m['narrator']}" if m.get("narrator") else ""
    t["\xa9cmt"] = [comment] if comment else []
    if not t["\xa9cmt"]: del t["\xa9cmt"]
    if cover:
        with open(cover, "rb") as fh:
            data = fh.read()
        t["covr"] = [MP4Cover(data, imageformat=MP4Cover.FORMAT_PNG if cover.endswith(".png") else MP4Cover.FORMAT_JPEG)]
    mp.save()

    # verify
    vp = probe(final)
    a = astream(vp)
    vd = float(vp.get("format", {}).get("duration") or 0)
    nch = len(vp.get("chapters") or [])
    tol = max(3.0, 0.005 * expected)
    problems = []
    if not a or a.get("codec_name") != "aac": problems.append("output not AAC")
    if abs(vd - expected) > tol: problems.append(f"duration {vd:.1f}s != expected {expected:.1f}s")
    if nch != len(chapters): problems.append(f"chapters {nch} != {len(chapters)}")
    blank = sum(1 for c in (vp.get("chapters") or []) if not ((c.get("tags") or {}).get("title") or "").strip())
    if blank: problems.append(f"{blank} chapters have no title")
    if problems:
        raise RuntimeError("VERIFY FAILED: " + "; ".join(problems))

    # deliver: copy to temp name in destination, then rename
    out_dir = item["out_dir"]; out_name = item["out_name"]
    os.makedirs(out_dir, exist_ok=True)
    dest = os.path.join(out_dir, out_name)
    part = dest + ".partial"
    shutil.copyfile(final, part)
    if os.path.getsize(part) != os.path.getsize(final):
        raise RuntimeError("copy size mismatch")
    os.replace(part, dest)
    if cover:
        shutil.copyfile(cover, os.path.join(out_dir, "cover" + os.path.splitext(cover)[1]))
    for extra in item.get("extras", []):  # companion PDFs etc.
        try: shutil.copyfile(extra, os.path.join(out_dir, os.path.basename(extra)))
        except OSError as ex: log.append(f"extra copy failed {extra}: {ex}")
    info = dict(mode=mode, params=params, duration=round(vd, 1), expected=round(expected, 1), chapters=nch,
                files=len(files), size=os.path.getsize(dest), cover=bool(cover), log=log)
    shutil.rmtree(work, ignore_errors=True)
    return dest, info

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--workers", type=int, default=6)
    ap.add_argument("--only", nargs="*")
    ap.add_argument("--limit", type=int)
    ap.add_argument("--retry-failed", action="store_true")
    a = ap.parse_args()
    plan = json.load(open(PLAN, encoding="utf-8"))
    c = db()
    st = {r[0]: r[1] for r in c.execute("SELECT id, status FROM builds")}
    c.close()
    items = [p for p in plan if (not a.only or p["id"] in a.only)]
    items = [p for p in items if st.get(p["id"]) != "done" and (a.retry_failed or a.only or st.get(p["id"]) != "failed")]
    # biggest first for better packing
    items.sort(key=lambda p: -p.get("est_bytes", 0))
    if a.limit: items = items[:a.limit]
    print(f"building {len(items)} books with {a.workers} workers", flush=True)
    t0 = time.time(); n = 0
    def one(p):
        try:
            setstate(p["id"], "running")
            dest, info = build(p)
            setstate(p["id"], "done", dest, info)
            return p, "done", info
        except Exception as ex:
            setstate(p["id"], "failed", None, dict(error=str(ex)[:3000], tb=traceback.format_exc()[-2000:]))
            return p, "failed", str(ex)[:300]
    with ThreadPoolExecutor(a.workers) as ex:
        for f in as_completed([ex.submit(one, p) for p in items]):
            p, s, info = f.result(); n += 1
            print(f"[{n}/{len(items)} {int(time.time()-t0)}s] {s.upper()} {p['out_name']} :: {info if s=='failed' else info.get('mode')}", flush=True)

if __name__ == "__main__":
    main()
