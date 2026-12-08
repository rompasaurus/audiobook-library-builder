"""Independent check of finished books - trusts nothing the build recorded except which book is which.

    python validate.py                     structure + tags of every built book
    python validate.py --content           + audio content check against the original source files
    python validate.py --decode            + decode every book completely (finds corrupt audio frames)
    python validate.py --worker laptop     only books built by computers whose name contains this
    python validate.py --threads 6

Checks per book
  structure  file exists, size as recorded, AAC, duration close to the source length,
             chapters: count as recorded, all titled, in order, no overlaps/gaps > 1 s, cover the whole file
  tags       title / author / narrator as in the plan, media kind = audiobook, cover art embedded,
             folder name and cover.jpg as planned
  content    for the first, middle and last source file: a 3-second sample of the ORIGINAL file must be found
             in the finished book at the expected position (normalised cross-correlation >= 0.8).
             That proves the right audio is in the book, in the right order, aligned with the chapters.
  decode     ffmpeg decodes the whole book without a single error

Results: WORK/validate_report.csv (one row per book) and a summary per computer. Read-only: nothing is changed.
"""
import argparse
import collections
import csv
import json
import os
import re
import sqlite3
import subprocess
from concurrent.futures import ThreadPoolExecutor, as_completed

import numpy as np
from mutagen.mp4 import MP4

from config import PLAN, BUILD_DB, CATALOG_DB, WORK

REPORT = os.path.join(WORK, "validate_report.csv")
NO_CONSOLE_WINDOW = 0x08000000 if os.name == "nt" else 0
SAMPLE_RATE = 8000          # content check works on 8 kHz mono - plenty to recognise speech
NEEDLE_SECONDS = 3.0        # length of the source sample
SEARCH_SECONDS = 10.0       # how far around the expected position we search
MATCH_THRESHOLD = 0.8


def run(cmd):
    return subprocess.run(cmd, capture_output=True, creationflags=NO_CONSOLE_WINDOW)


def ffprobe(path):
    result = run(["ffprobe", "-v", "error", "-print_format", "json", "-show_format", "-show_streams",
                  "-show_chapters", path])
    return json.loads(result.stdout.decode("utf-8", "replace") or "{}")


def source_duration(path, catalog):
    row = catalog.execute("SELECT probe FROM files WHERE path = ?", (path,)).fetchone()
    probe = json.loads(row[0]) if row and row[0] else ffprobe(path)
    return float(probe.get("format", {}).get("duration") or 0)


# ================================================================ structure + tags

def packet_seconds(path):
    """Exact audio length of path from its packets (no decoding). Own copy, so this check does not use build.py."""
    result = subprocess.run(["ffmpeg", "-hide_banner", "-nostats", "-stats_period", "100000", "-stats", "-i", path,
                             "-map", "0:a:0", "-c", "copy", "-f", "null", "-"],
                            capture_output=True, text=True, encoding="utf-8", errors="replace")
    times = re.findall(r"time=(\d+):(\d+):(\d+\.\d+)", result.stderr)
    if result.returncode != 0 or not times:
        return None
    hours, minutes, seconds = times[-1]
    return int(hours) * 3600 + int(minutes) * 60 + float(seconds)


def check_structure(item, record, probe):
    problems = []
    info = record["info"]
    out = record["out"]
    if os.path.getsize(out) != info.get("size"):
        problems.append(f"size {os.path.getsize(out)} but recorded {info.get('size')}")
    stream = next((s for s in probe.get("streams", []) if s.get("codec_type") == "audio"), None)
    if not stream or stream.get("codec_name") != "aac":
        problems.append("not AAC")
    duration = float(probe.get("format", {}).get("duration") or 0)
    source_seconds = (item.get("src_hours") or 0) * 3600
    if source_seconds and abs(duration - source_seconds) > max(120, 0.10 * source_seconds):
        # src_hours is a header estimate (wrong for many VBR MP3s): measure the sources exactly before complaining
        lengths = [packet_seconds(f) for f in item["files"]]
        measured = sum(lengths) if None not in lengths else None
        if measured is None or abs(duration - measured) > max(30, 0.02 * measured):
            problems.append(f"length {duration / 3600:.2f} h but sources are {source_seconds / 3600:.2f} h"
                            + (f" (measured: {measured / 3600:.2f} h)" if measured else ""))

    chapters = probe.get("chapters") or []
    if len(chapters) != info.get("chapters"):
        problems.append(f"{len(chapters)} chapters but recorded {info.get('chapters')}")
    if any(not ((c.get("tags") or {}).get("title") or "").strip() for c in chapters):
        problems.append("untitled chapters")
    previous_end = 0.0
    for c in chapters:
        start, end = float(c["start_time"]), float(c["end_time"])
        if end <= start or start < previous_end - 0.05 or start - previous_end > 1.0:
            problems.append(f"chapter '{(c.get('tags') or {}).get('title')}' out of order / gap / overlap")
            break
        previous_end = end
    if chapters and abs(previous_end - duration) > 2.0:
        problems.append(f"chapters end at {previous_end:.1f}s but audio is {duration:.1f}s")
    return problems, duration, chapters


def check_tags(item, record):
    problems = []
    meta = item["meta"]
    tags = MP4(record["out"]).tags or {}

    def tag(key):
        value = tags.get(key)
        return str(value[0]) if value else ""

    title, author, narrator = tag("\xa9nam"), tag("\xa9ART"), tag("\xa9wrt")
    if title != meta["title"]:
        problems.append(f"title tag is '{title}'")
    if author != meta["author"]:
        problems.append(f"author tag is '{author}'")
    if meta.get("narrator") and narrator != meta["narrator"]:
        problems.append(f"narrator tag is '{narrator}'")
    if tag("stik") != "2":
        problems.append("media kind is not audiobook")
    if record["info"].get("cover") and not tags.get("covr"):
        problems.append("cover art missing")
    if os.path.normcase(os.path.dirname(record["out"])) != os.path.normcase(item["out_dir"]):
        problems.append("folder differs from plan")
    if record["info"].get("cover") and not any(
            os.path.exists(os.path.join(item["out_dir"], n)) for n in ("cover.jpg", "cover.png")):
        problems.append("cover.jpg missing in folder")
    return problems


# ================================================================ content

def pcm(path, start, seconds):
    result = run(["ffmpeg", "-v", "error", "-ss", f"{max(0.0, start):.3f}", "-i", path, "-t", f"{seconds:.3f}",
                  "-map", "0:a:0", "-ac", "1", "-ar", str(SAMPLE_RATE), "-f", "s16le", "-"])
    return np.frombuffer(result.stdout, dtype=np.int16).astype(np.float64)


def find_sample(needle, haystack):
    """Best normalised cross-correlation of needle anywhere in haystack -> (score, offset in seconds)."""
    n = len(needle)
    if n == 0 or len(haystack) < n:
        return 0.0, 0.0
    needle = needle - needle.mean()
    size = 1 << int(np.ceil(np.log2(len(haystack) + n)))
    raw = np.fft.irfft(np.fft.rfft(haystack, size) * np.conj(np.fft.rfft(needle, size)), size)[:len(haystack) - n + 1]
    # normalise by the energy of each haystack window (sliding sums via cumsum)
    sums = np.concatenate(([0.0], np.cumsum(haystack)))
    squares = np.concatenate(([0.0], np.cumsum(haystack ** 2)))
    window_sum = sums[n:] - sums[:-n]
    window_energy = np.maximum(squares[n:] - squares[:-n] - window_sum ** 2 / n, 1e-9)
    scores = raw / (np.sqrt(window_energy) * np.linalg.norm(needle))
    best = int(np.argmax(scores))
    return float(scores[best]), best / SAMPLE_RATE


def check_content(item, chapters, catalog):
    """Find samples of the first, middle and last source file in the book at their expected positions."""
    files = item["files"]
    durations = [source_duration(f, catalog) for f in files]
    one_chapter_per_file = len(chapters) == len(files)
    problems, notes = [], []
    for k in sorted({0, len(files) // 2, len(files) - 1}):
        if durations[k] < NEEDLE_SECONDS + 2:
            notes.append(f"file {k + 1}: too short to sample")
            continue
        # where file k starts in the book: exact chapter start, or the sum of the source lengths before it
        file_start = float(chapters[k]["start_time"]) if one_chapter_per_file else sum(durations[:k])
        for fraction in (0.3, 0.6, 0.85):       # skip silent spots
            offset = min(30.0, durations[k] * fraction)
            needle = pcm(files[k], offset, NEEDLE_SECONDS)
            if len(needle) and np.sqrt(np.mean(needle ** 2)) > 150:
                break
        else:
            notes.append(f"file {k + 1}: silent where sampled")
            continue
        expected = file_start + offset
        haystack = pcm(item_out(item), expected - SEARCH_SECONDS, 2 * SEARCH_SECONDS + NEEDLE_SECONDS)
        score, found_at = find_sample(needle, haystack)
        if score < MATCH_THRESHOLD and not one_chapter_per_file and k > 0:
            # The position came from header lengths, which are wrong for many VBR MP3s: retry with exact lengths.
            exact = [packet_seconds(f) for f in files[:k]]
            if None not in exact:
                expected = sum(exact) + offset
                haystack = pcm(item_out(item), expected - SEARCH_SECONDS, 2 * SEARCH_SECONDS + NEEDLE_SECONDS)
                score, found_at = find_sample(needle, haystack)
        shift = (expected - SEARCH_SECONDS if expected > SEARCH_SECONDS else 0.0) + found_at - expected
        if score < MATCH_THRESHOLD:
            problems.append(f"file {k + 1}: source audio not found near {expected:.0f}s (best match {score:.2f})")
        elif one_chapter_per_file and abs(shift) > 0.5:
            problems.append(f"file {k + 1}: found {shift:+.1f}s away from its chapter start")
        else:
            notes.append(f"file {k + 1}: match {score:.2f} at {shift:+.2f}s")
    return problems, notes


def item_out(item):
    return os.path.join(item["out_dir"], item["out_name"])


def check_decode(path):
    result = run(["ffmpeg", "-v", "error", "-i", path, "-map", "0:a:0", "-f", "null", "-"])
    errors = result.stderr.decode("utf-8", "replace").strip()
    return [f"decode errors: {errors[:200]}"] if result.returncode != 0 or errors else []


# ================================================================ main

def validate(item, record, args):
    catalog = sqlite3.connect(CATALOG_DB)
    try:
        if not record["out"] or not os.path.exists(record["out"]):
            return ["book file missing"], []
        probe = ffprobe(record["out"])
        problems, duration, chapters = check_structure(item, record, probe)
        problems += check_tags(item, record)
        notes = []
        if args.content:
            content_problems, notes = check_content(item, chapters, catalog)
            problems += content_problems
        if args.decode:
            problems += check_decode(record["out"])
        return problems, notes
    except Exception as ex:
        return [f"validator error: {ex}"], []
    finally:
        catalog.close()


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--content", action="store_true", help="compare audio samples with the source files")
    ap.add_argument("--decode", action="store_true", help="fully decode every book")
    ap.add_argument("--worker", help="only books built by computers whose name contains this text")
    ap.add_argument("--threads", type=int, default=6)
    args = ap.parse_args()

    with open(PLAN, encoding="utf-8") as fh:
        plan = {p["id"]: p for p in json.load(fh)}
    con = sqlite3.connect(BUILD_DB)
    done = [(i, dict(out=o, info=json.loads(inf))) for i, o, inf in
            con.execute("SELECT id, out, info FROM builds WHERE status = 'done'")]
    con.close()

    def computer(record):
        return (record["info"].get("worker") or "local").split("/")[0].replace("remote:", "")

    todo = [(plan[i], r) for i, r in done if i in plan
            and (not args.worker or args.worker.lower() in computer(r).lower())]
    print(f"validating {len(todo)} books (content={args.content}, decode={args.decode})", flush=True)

    summary = collections.defaultdict(collections.Counter)
    rows = []
    with ThreadPoolExecutor(args.threads) as pool:
        futures = {pool.submit(validate, item, record, args): (item, record) for item, record in todo}
        for n, future in enumerate(as_completed(futures), 1):
            item, record = futures[future]
            problems, notes = future.result()
            who = computer(record)
            summary[who]["ok" if not problems else "PROBLEM"] += 1
            rows.append(dict(computer=who, result="ok" if not problems else "PROBLEM", book=item["out_name"],
                             problems=" | ".join(problems), notes=" | ".join(notes), path=record["out"]))
            if problems:
                print(f"PROBLEM [{who}] {item['out_name']}: {' | '.join(problems)}", flush=True)
            if n % 50 == 0:
                print(f"  {n}/{len(todo)} checked", flush=True)

    with open(REPORT, "w", newline="", encoding="utf-8-sig") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(rows[0]) if rows else ["computer"])
        writer.writeheader()
        writer.writerows(sorted(rows, key=lambda r: (r["result"] == "ok", r["computer"], r["book"])))
    print("\nResult per computer:")
    for who, counts in sorted(summary.items()):
        print(f"  {who:22} ok {counts['ok']:5}   problems {counts['PROBLEM']:4}")
    print(f"details: {REPORT}")


if __name__ == "__main__":
    main()
