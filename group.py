"""Step 3: group probed audio files into candidate books.

Reads the ffprobe catalog and writes units.json:

    units[i].container    the folder (or loose file) the candidates came from
    units[i].clusters[j]  one candidate book: its files, total duration, album tags

A candidate's id ("uid") everywhere else in the pipeline is f"{i}.{j}", so the order produced here
must stay stable between runs.

How files become candidates
  1. Every audio file belongs to a *container*: its folder, after climbing out of disc folders
     ("CD1", "Disc 02", "Ready Player One (Disc 12)") and format folders ("mp3", "Audio").
  2. Numbered sibling folders that are disc-sized ("Book 07", "Book 08", each < 2.5 h) form one container.
  3. Inside a container, files are clustered by album tag (or by filename when untagged).
  4. Clusters whose names differ only by a number and are disc-sized are merged ("Title 01", "Title 02").
  5. In single-book folders, small leftover clusters (untagged discs, truncated tags, intro tracks)
     are merged into the main book. Nothing is ever dropped.
"""
import collections
import difflib
import json
import os
import re
import sqlite3
import unicodedata

from config import CATALOG_DB, UNITS, SOURCES

HOUR = 3600
DISC_SIZED = 2.5 * HOUR       # numbered pieces shorter than this are discs of one book, not separate books
BIG_BOOK = 3 * HOUR           # a cluster longer than this is a "real" book when deciding if a folder is a collection
SMALL_SHARE = 0.25            # a leftover cluster must be under 25% of the main book to be merged into it
NAME_SIMILARITY = 0.8         # album tags at least this similar (and with the same numbers) are the same book

# Folder names that are just a disc of a book: "CD1", "Disc 02 - xyz", "Part 3", a bare "2".
# A number followed by a title ("01 Left Behind") is a numbered BOOK, not a disc.
DISC_WORDS = r"cd|disc|disk|disque|part|teil|d|side|tape|kassette|cassette|seite"
DISC_FOLDER = re.compile(
    rf"^\s*(?:"
    rf"(?:{DISC_WORDS})[\s_\-.]*\d+\w?(?:\s*(?:of|von)\s*\d+)?\b.*"   # "Disc 2", "CD 3 of 12 - foo"
    rf"|\d{{1,3}}"                                                   # "2"
    rf"|cd\d+\s*mp3s?"                                               # "CD1 mp3s"
    rf")\s*$",
    re.I)
# Disc marker at the end of a name: "Ready Player One (Disc 12)", "Dune - CD 3"
DISC_SUFFIX = re.compile(r"[(\[\s_\-](?:cd|disc|disk|disque)[\s_\-.]*\d+\s*(?:of\s*\d+)?[)\]]?\s*$", re.I)
# Folders that only describe the format
FORMAT_FOLDER = re.compile(r"^(mp3|mp3s|m4b|m4a|audio|audiobook|files|unabridged|ungekürzt|ungekuerzt|aac|128k|64k|\d+\s*kbps)$", re.I)

# Noise removed from album tags / filenames before comparing them. Other numbers are KEPT so that
# "Super Powereds Year 1" and "Year 2" stay different books.
NOISE = re.compile(
    r"\b(cd|disc|disk|part|teil|track|chapter|kapitel|ch|pt|d)\s*[\-_.#]?\s*\d+(\s*(of|von|/)\s*\d+)?\b"  # "CD 3", "Part 2 of 5"
    r"|\(\s*\d+\s*(of|von|/)\s*\d+\s*\)"                                                              # "(3/12)"
    r"|\b\d+\s*(of|von)\s*\d+\b"                                                                      # "3 of 12"
    r"|\(?\s*unabridged\s*\)?|\(?\s*ungek(ü|ue)rzt\s*\)?"                                             # edition words
    r"|\[[^\]]*\]"                                                                                    # "[128k]"
    r"|[^\w]+",                                                                                       # punctuation
    re.I)


# ---------------------------------------------------------------- helpers

def name_key(text):
    """Comparable form of an album tag or filename."""
    text = unicodedata.normalize("NFC", text or "").lower()
    return " ".join(NOISE.sub(" ", text).split())


def without_numbers(k):
    return " ".join(re.sub(r"\d+", " ", k).split())


def natural_key(path):
    """Sort key that puts numbers in number order: "Track 2" before "Track 10" (plain text order puts "Track 10"
    first, which scrambled the chapters of every book with unpadded file numbers)."""
    return [int(part) if part.isdigit() else part for part in re.split(r"(\d+)", path.lower())]


def by_path(files):
    return sorted(files, key=lambda f: natural_key(f["path"]))


def total_duration(files):
    return sum(f["dur"] for f in files)


def median(values):
    values = sorted(values)
    return values[len(values) // 2]


def is_disc_folder(name):
    return bool(DISC_FOLDER.match(name) or DISC_SUFFIX.search(name) or FORMAT_FOLDER.match(name))


def container_of(folder):
    """Climb out of disc/format subfolders, but never up into a source root."""
    while True:
        parent = os.path.dirname(folder)
        if folder in SOURCES or parent in SOURCES:
            return folder
        if not is_disc_folder(os.path.basename(folder)):
            return folder
        folder = parent


# ---------------------------------------------------------------- loading

def load_files():
    """One record per probed audio file. Real video files are left out."""
    con = sqlite3.connect(CATALOG_DB)
    rows = con.execute("SELECT path, src, size, ext, probe, err FROM files").fetchall()
    files = []
    for path, src, size, ext, probe_json, err in rows:
        if not probe_json:   # unreadable file: keep it so it shows up as "bad"
            files.append(dict(path=path, src=src, size=size, ext=ext, dur=0, bad=True, err=err, tags={},
                              chapters=0, codec=None, br=0, ch=0, sr=0, cover=False))
            continue
        probe = json.loads(probe_json)
        fmt = probe.get("format", {})
        streams = probe.get("streams", [])
        audio = [s for s in streams if s.get("codec_type") == "audio"]
        video = [s for s in streams if s.get("codec_type") == "video"]
        artwork = [s for s in video if (s.get("disposition") or {}).get("attached_pic")
                   or s.get("codec_name") in ("mjpeg", "png", "bmp", "gif")]
        if len(artwork) < len(video):
            continue   # has a real video stream: a lecture or movie, not an audiobook
        a = audio[0] if audio else {}
        files.append(dict(
            path=path, src=src, size=size, ext=ext, err=err,
            dur=float(fmt.get("duration") or 0),
            bad=not audio,
            tags={k.lower(): v for k, v in (fmt.get("tags") or {}).items()},
            chapters=len(probe.get("chapters", [])),
            codec=a.get("codec_name"),
            br=int(a.get("bit_rate") or fmt.get("bit_rate") or 0) if audio else 0,
            ch=int(a.get("channels") or 0),
            sr=int(a.get("sample_rate") or 0),
            cover=bool(artwork)))
    return files


# ---------------------------------------------------------------- step 1 + 2: containers

def build_containers(files):
    containers = collections.defaultdict(list)
    for f in files:
        folder = os.path.dirname(f["path"])
        # a loose file directly in a source root is its own container
        containers[f["path"] if folder in SOURCES else container_of(folder)].append(f)
    return containers


def merge_numbered_siblings(containers):
    """"Book 07", "Book 08"... next to each other and each disc-sized -> one container.
    Top-level folders in a source are separate downloads and are never merged."""
    siblings = collections.defaultdict(list)
    for c in containers:
        if os.path.isfile(c) or c in SOURCES or os.path.dirname(c) in SOURCES:
            continue
        name = os.path.basename(c)
        if re.search(r"\d+\s*\)?\s*$", name):
            stem = re.sub(r"[\s_\-.(]*\d+\s*\)?\s*$", "", name).strip()
            if stem:
                siblings[(os.path.dirname(c), stem.lower())].append(c)
    merges = []
    for (parent, _stem), group in siblings.items():
        if len(group) < 2 or median(total_duration(containers[c]) for c in group) >= DISC_SIZED:
            continue
        name = os.path.join(parent, os.path.basename(sorted(group)[0]).rstrip("0123456789 ()-_.") + " [discs merged]")
        containers[name] = by_path(f for c in group for f in containers.pop(c))
        merges.append((name, len(group)))
    return merges


# ---------------------------------------------------------------- step 3-5: clusters inside a container

def cluster_by_name(files):
    """Album tag decides; untagged files fall back to their filename (prefixed "~")."""
    clusters = collections.OrderedDict()
    for f in files:
        album = name_key(f["tags"].get("album"))
        k = album or "~" + name_key(os.path.splitext(os.path.basename(f["path"]))[0])
        clusters.setdefault(k, []).append(f)
    # Nothing tagged and no sign of several books (multiple long files / several m4b) -> one book of chapter files
    untagged = all(not f["tags"].get("album") for f in files)
    if untagged and len(clusters) > 1:
        long_files = [f for f in files if f["dur"] > BIG_BOOK]
        m4bs = [f for f in files if f["ext"] == ".m4b"]
        if len(long_files) < 2 and len(m4bs) < 2:
            return collections.OrderedDict([("~all", files)])
    return clusters


def merge_numbered_discs(clusters):
    """"Title 01", "Title 02"... that are disc-sized are one book."""
    groups = collections.OrderedDict()
    for k, v in clusters.items():
        groups.setdefault(without_numbers(k), []).append((k, v))
    merged = collections.OrderedDict()
    for stem, members in groups.items():
        if stem and len(members) > 1 and median(total_duration(v) for _, v in members) < DISC_SIZED:
            merged[members[0][0]] = by_path(f for _, v in members for f in v)
        else:
            merged.update(members)
    return merged


def belongs_to_main(k, main, durations, dirs_k, dirs_main):
    """Is small cluster k really a stray part of the main book?"""
    other_big_books = sum(1 for kk, d in durations.items() if kk != k and d > BIG_BOOK)
    if other_big_books > 1:
        return False    # collection folder: resolved after identification instead
    same_name = k.startswith("~") or (
        difflib.SequenceMatcher(None, k, main).ratio() > NAME_SIMILARITY
        and re.findall(r"\d+", k) == re.findall(r"\d+", main))
    small = durations[k] < min(BIG_BOOK, SMALL_SHARE * durations[main])
    return same_name and small and dirs_k <= dirs_main


def merge_leftovers(container, clusters, log):
    while len(clusters) > 1:
        durations = {k: total_duration(v) for k, v in clusters.items()}
        main = max(durations, key=durations.get)
        dirs_main = {os.path.dirname(f["path"]) for f in clusters[main]}
        for k in list(clusters):
            if k != main and belongs_to_main(k, main, durations, {os.path.dirname(f["path"]) for f in clusters[k]}, dirs_main):
                log.append((container, k, main, len(clusters[k])))
                clusters[main] = by_path(clusters[main] + clusters.pop(k))
                break
        else:
            return clusters
    return clusters


# ---------------------------------------------------------------- main

def main():
    files = load_files()
    containers = build_containers(files)
    sibling_merges = merge_numbered_siblings(containers)

    units, leftover_merges = [], []
    for container, members in containers.items():
        members.sort(key=lambda f: natural_key(f["path"]))
        clusters = cluster_by_name(members)
        if len(clusters) > 1:
            clusters = merge_numbered_discs(clusters)
        clusters = merge_leftovers(container, clusters, leftover_merges)
        units.append(dict(
            container=container, src=members[0]["src"], nclusters=len(clusters),
            clusters=[dict(key=k, files=[f["path"] for f in v], dur=total_duration(v), n=len(v),
                           albums=sorted({f["tags"].get("album", "") for f in v})[:5])
                      for k, v in clusters.items()]))

    with open(UNITS, "w", encoding="utf-8") as fh:
        json.dump(dict(units=units, merged_into=leftover_merges, sibling_merges=sibling_merges,
                       files={f["path"]: f for f in files}), fh, ensure_ascii=False)

    print(f"files {len(files)} | containers {len(units)} | candidates {sum(u['nclusters'] for u in units)} | "
          f"collection folders {sum(1 for u in units if u['nclusters'] > 1)} | unreadable files {sum(1 for f in files if f['bad'])} | "
          f"leftovers merged {len(leftover_merges)} | sibling disc folders merged {len(sibling_merges)}")


if __name__ == "__main__":
    main()
