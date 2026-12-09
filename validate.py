"""Independent check of finished books - trusts nothing the build recorded except which book is which.

    python validate.py                     structure + tags of every built book
    python validate.py --content           + audio content check against the original source files
    python validate.py --full              + find every source file in the book (no gaps, nothing missing)
    python validate.py --decode            + decode every book completely (finds corrupt audio frames)
    python validate.py --worker laptop     only books built by computers whose name contains this
    python validate.py --threads 6

Checks per book
  structure  file exists, size as recorded, AAC, duration close to the source length,
             chapters: count as recorded, all titled, in order, no overlaps/gaps > 1 s, cover the whole file
  tags       title / author / narrator as in the plan, media kind = audiobook, cover art embedded,
             folder name and cover.jpg as planned
  order      track/disc tags and numbered chapter titles agree with the file order; no numbered file missing
  full       (--full) EVERY source file is found in the book exactly where the files before it end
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


def source_probe(path, catalog):
    row = catalog.execute("SELECT probe FROM files WHERE path = ?", (path,)).fetchone()
    return json.loads(row[0]) if row and row[0] else ffprobe(path)


def source_duration(path, catalog):
    return float(source_probe(path, catalog).get("format", {}).get("duration") or 0)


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


# ================================================================ order (does not trust the plan's sorting)

def numbers_in(text):
    return tuple(int(n) for n in re.findall(r"\d+", text))


def tag_number(tags, key):
    """Tag value '3/12' -> (3, 12). Missing or unreadable -> (None, None)."""
    for name, value in (tags or {}).items():
        if name.lower() == key:
            match = re.match(r"\s*(\d+)(?:\s*/\s*(\d+))?", str(value))
            if match:
                return int(match.group(1)), int(match.group(2)) if match.group(2) else None
    return None, None


def check_order(item, chapters, catalog):
    """Three independent hints that files are in the wrong order or that a source file is missing.
    Problems start with 'order?' or 'source gap?' because tags and names can themselves be wrong: read them."""
    files = item["files"]
    problems = []

    tags = {f: source_probe(f, catalog).get("format", {}).get("tags") or {} for f in files}
    folders = collections.defaultdict(list)            # folder -> its files, in plan order
    for f in files:
        folders[os.path.dirname(f)].append(f)

    def file_numbers(folder_files):
        """Numbers in each file name, minus the leading numbers all files share ('dw16_06 ...' -> (6, ...))."""
        numbers = [numbers_in(os.path.splitext(os.path.basename(f))[0]) for f in folder_files]
        common = 0
        while all(len(n) > common + 1 for n in numbers) and len({n[common] for n in numbers}) == 1:
            common += 1
        return [n[common:] for n in numbers]

    for folder, folder_files in folders.items():
        name = os.path.basename(folder)
        folder_tags = [tags[f] for f in folder_files]

        # 1. One album, every file tagged, no repeats: the track tags must give the plan's order.
        albums = {next((v for k, v in t.items() if k.lower() == "album"), None) for t in folder_tags}
        pairs = [(tag_number(t, "disc")[0] or 0, tag_number(t, "track")[0]) for t in folder_tags]
        if (len(folder_files) > 2 and len(albums) == 1 and None not in albums
                and all(track is not None for _, track in pairs) and len(set(pairs)) == len(pairs)):
            for k in range(1, len(pairs)):
                if pairs[k] < pairs[k - 1]:
                    problems.append(f"order? {name}: '{os.path.basename(folder_files[k])}' has disc/track {pairs[k]}"
                                    f" but comes after {pairs[k - 1]}")
                    break

        # 2. Numbered file names: a number missing in between = a file missing from the download.
        numbers = file_numbers(folder_files)
        if len(folder_files) >= 3 and all(numbers):
            firsts = [n[0] for n in numbers]
            if len(set(firsts)) == len(firsts):
                sequences = [firsts]                            # '01 ...', '02 ...'
            else:                                               # 'CD01_01', 'CD01_02', 'CD02_01' ...
                by_first = collections.defaultdict(list)
                for n in numbers:
                    if len(n) > 1:
                        by_first[n[0]].append(n[1])
                sequences = list(by_first.values())
            present = set(firsts)
            for sequence in sequences:
                if len(sequence) >= 3 and len(set(sequence)) == len(sequence) and min(sequence) <= 1:
                    missing = sorted(set(range(min(sequence), max(sequence) + 1)) - set(sequence))
                    if missing and len(missing) <= len(sequence) // 2:
                        problems.append(f"source gap? {name}: file number(s) {missing[:10]} missing")
        else:
            present = set()

        # 3. Track tags 'n/total' (per disc): numbers up to the total that neither a tag nor a file name has.
        per_disc = collections.defaultdict(lambda: [set(), 0])
        for f, t in zip(folder_files, folder_tags):
            track, total = tag_number(t, "track")
            disc = tag_number(t, "disc")[0] or 0
            if track is not None:
                per_disc[disc][0].add(track)
            per_disc[disc][1] = max(per_disc[disc][1], total or 0)
        if len(per_disc) == 1:                                  # one disc per folder: file names count too
            next(iter(per_disc.values()))[0].update(present)
        for disc, (tracks, total) in per_disc.items():
            missing = [n for n in range(1, total + 1) if n not in tracks]
            # more than half missing = a story taken out of a bigger collection, not a missing file
            if missing and len(missing) <= total / 2 and len(tracks) > 1:
                problems.append(f"source gap? {name} disc {disc}: track(s) {missing[:10]} of {total} missing")

    # 4. Numbered chapter titles of the same pattern must not go backwards ('Chapter 41' then 'Chapter 15');
    #    a restart at 1 or a change of pattern ('Chapter 8' -> 'Part 2') is fine.
    titles = [((c.get("tags") or {}).get("title") or "") for c in chapters]
    for k in range(1, len(titles)):
        before, after = numbers_in(titles[k - 1]), numbers_in(titles[k])
        same_pattern = re.sub(r"\d+", "#", titles[k]) == re.sub(r"\d+", "#", titles[k - 1])
        if same_pattern and before and after and after < before and after[-1] > 1:
            problems.append(f"order? chapter '{titles[k]}' comes after '{titles[k - 1]}'")
            break
    return problems


# ================================================================ every file (--full)

def pcm_from_start(path, seconds):
    """First `seconds` of a source file, decoded from the very start: seeking in VBR MP3s without an index can land
    somewhere else, which would make a correct book look wrong."""
    result = run(["ffmpeg", "-v", "error", "-i", path, "-t", f"{seconds:.3f}",
                  "-map", "0:a:0", "-ac", "1", "-ar", str(SAMPLE_RATE), "-f", "s16le", "-"])
    return np.frombuffer(result.stdout, dtype=np.int16).astype(np.float64)


def loud_sample(path, length):
    """(offset, 3-second sample) from the start of a source file, skipping silence. None if too short or silent."""
    if length < NEEDLE_SECONDS + 2:
        return None
    audio = pcm_from_start(path, min(length, 50.0))
    n = int(NEEDLE_SECONDS * SAMPLE_RATE)
    for offset in (min(20.0, 0.3 * length), min(32.0, 0.55 * length), min(44.0, 0.8 * length)):
        needle = audio[int(offset * SAMPLE_RATE):int(offset * SAMPLE_RATE) + n]
        if len(needle) == n and np.sqrt(np.mean(needle ** 2)) > 150:
            return offset, needle
    return None


def locate(book, needle, expected, window):
    """Search the book from expected-window to expected+window -> (score, position of the sample in the book)."""
    start = max(0.0, expected - window)
    haystack = pcm(book, start, 2 * window + NEEDLE_SECONDS)
    score, found_at = find_sample(needle, haystack)
    return score, start + found_at


def check_every_file(item, chapters, duration, catalog):
    """Find every source file in the book, one after the other.
    Each file must start exactly where the files before it end. That proves no file is missing, doubled, out of
    order or cut short, and that the book does not stop early. Positions come from the last file found plus the
    lengths of the files since then; header lengths are replaced by exact (packet) lengths whenever they disagree."""
    files = item["files"]
    book = item_out(item)
    lengths = [source_duration(f, catalog) for f in files]
    measured = set()
    problems, notes = [], []

    def measure(indexes):
        for j in indexes:
            if j not in measured:
                measured.add(j)
                exact = packet_seconds(files[j])
                if exact is not None:
                    lengths[j] = exact

    starts = {}          # file index -> where it starts in the book (found)
    last = None          # index of the last file found

    def expected_start(k):
        return sum(lengths[:k]) if last is None else starts[last] + sum(lengths[last:k])

    def since_last(k):
        return range(0 if last is None else last, k)

    for k, path in enumerate(files):
        name = os.path.basename(path)
        sample = loud_sample(path, lengths[k])
        if sample is None:
            notes.append(f"file {k + 1}: too short or silent to sample")
            continue
        offset, needle = sample
        tolerance = 1.0 + 0.05 * len(since_last(k))
        score, found_at = locate(book, needle, expected_start(k) + offset, SEARCH_SECONDS)
        if score < MATCH_THRESHOLD or abs(found_at - offset - expected_start(k)) > tolerance:
            measure(since_last(k))                      # header lengths can be far off for VBR MP3s
            score, found_at = locate(book, needle, expected_start(k) + offset, SEARCH_SECONDS)
        if score < MATCH_THRESHOLD:
            score, found_at = locate(book, needle, expected_start(k) + offset, 120.0)   # misplaced?
        if score < MATCH_THRESHOLD:
            problems.append(f"file {k + 1} '{name}': not found near {expected_start(k):.0f}s (best match {score:.2f})")
            continue
        start = found_at - offset
        if abs(start - expected_start(k)) > tolerance:
            problems.append(f"file {k + 1} '{name}': starts at {start:.1f}s, expected {expected_start(k):.1f}s"
                            f" ({start - expected_start(k):+.1f}s of audio missing or extra before it)")
        starts[k] = start
        last = k

    if last is not None:
        tail, needed = duration - starts[last], sum(lengths[last:])
        if abs(tail - needed) > 1.0 + 0.05 * (len(files) - last):
            measure(range(last, len(files)))
            needed = sum(lengths[last:])
            if abs(tail - needed) > 1.0 + 0.05 * (len(files) - last):
                problems.append(f"after file {last + 1} the book has {tail:.1f}s but the sources have {needed:.1f}s"
                                f" ({tail - needed:+.1f}s)")
    if len(chapters) == len(files):
        for k, start in starts.items():
            chapter_start = float(chapters[k]["start_time"])
            if abs(chapter_start - start) > 1.0:
                problems.append(f"chapter {k + 1} starts {chapter_start - start:+.1f}s away from its file")
                break
    notes.append(f"found {len(starts)} of {len(files)} files")
    return problems, notes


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
        problems += check_order(item, chapters, catalog)
        notes = []
        if args.full:
            content_problems, notes = check_every_file(item, chapters, duration, catalog)
            problems += content_problems
        elif args.content:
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
    ap.add_argument("--full", action="store_true", help="find EVERY source file in the book (instead of 3)")
    ap.add_argument("--decode", action="store_true", help="fully decode every book")
    ap.add_argument("--ids", help="only the plan ids listed in this file (one per line)")
    ap.add_argument("--report", default=REPORT, help=f"where to write the CSV (default {REPORT})")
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

    wanted = None
    if args.ids:
        with open(args.ids, encoding="utf-8") as fh:
            wanted = {line.strip() for line in fh if line.strip()}
    todo = [(plan[i], r) for i, r in done if i in plan
            and (not args.worker or args.worker.lower() in computer(r).lower())
            and (wanted is None or i in wanted)]
    print(f"validating {len(todo)} books (content={args.content}, full={args.full}, decode={args.decode})", flush=True)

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

    with open(args.report, "w", newline="", encoding="utf-8-sig") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(rows[0]) if rows else ["computer"])
        writer.writeheader()
        writer.writerows(sorted(rows, key=lambda r: (r["result"] == "ok", r["computer"], r["book"])))
    print("\nResult per computer:")
    for who, counts in sorted(summary.items()):
        print(f"  {who:22} ok {counts['ok']:5}   problems {counts['PROBLEM']:4}")
    print(f"details: {args.report}")


if __name__ == "__main__":
    main()
