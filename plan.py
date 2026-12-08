"""Step 4: turn identified candidates into a build plan.

Inputs
  units.json              candidates from group.py
  ident/result_*.json     identification of every candidate (author, title, narrator, ...)
  overrides.json          (repo) manual decisions for ambiguous cases - see below
Outputs
  plan.json               one entry per book to build
  report.csv              what happened to EVERY candidate and why
  multi_edition.json      titles kept in more than one edition (different narrator / length) - for checking

Decisions
  DUPLICATE   another copy of the same book with a compatible narrator and similar length (within 10%):
              only the best copy is built (complete > no bad files > audio quality > chapters > cover)
  BUILD       a book (or a separate edition: different known narrator, or abridged vs unabridged)
  JOINED      a piece of a book joined to its other pieces (same folder, or part folders "1 of 5"...)
  INCOMPLETE  an excerpt/partial copy of a title that is being built complete from another source
              (not built; the original stays on disk)
  SKIPPED     junk / music

overrides.json format (a list, applied in order):
  {"join": ["12.0", "12.1", "12.2"], "why": "..."}         files of all these become one book (path order)
  {"uid": "12.3", "set": {"title": "...", ...}, "why": ""} change identification fields
  {"uid": "12.4", "skip": true, "why": "..."}              do not build
  {"duplicate": ["7.0", "9.0"], "why": "..."}              these are copies of one book: keep the best
"""
import collections
import csv
import glob
import hashlib
import json
import os
import re
import unicodedata

from config import UNITS, WORK, PLAN, LIBRARY, SOURCES
from group import natural_key

HERE = os.path.dirname(os.path.abspath(__file__))
OVERRIDES = os.path.join(HERE, "overrides.json")
IDENT_DIR = os.path.join(WORK, "ident")
REPORT = os.path.join(WORK, "report.csv")
MULTI_EDITION = os.path.join(WORK, "multi_edition.json")

SKIP_KINDS = {"junk", "music"}
SAME_LENGTH = 0.10          # copies within 10% duration of each other are duplicates
COMPLETE = 0.97             # a copy shorter than 97% of the longest copy is incomplete
IMAGE_EXTENSIONS = (".jpg", ".jpeg", ".png")


# ================================================================ text helpers

def strip_accents(text):
    return "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c))


def title_key(title):
    text = strip_accents((title or "").lower()).replace("&", " and ")
    text = re.sub(r"\b(the|a|an|der|die|das|ein|eine)\b", " ", text)
    return " ".join(re.sub(r"[^a-z0-9]+", " ", text).split())


def person_key(name):
    return " ".join(re.sub(r"[^a-z ]+", " ", strip_accents((name or "").lower())).split())


def first_author(author):
    return re.split(r",|;| & | and ", author or "")[0].strip() or (author or "")


def author_key(author):
    words = person_key(first_author(author)).split()
    return words[-1] if words else ""


FORBIDDEN = {":": " -", '"': "'", "/": "-", "\\": "-", "|": "-", "?": "", "*": "", "<": "(", ">": ")"}

def safe_name(text, max_length=90):
    """Make text usable as a Windows file/folder name."""
    text = "".join(FORBIDDEN.get(ch, ch) for ch in (text or "") if ord(ch) >= 32)
    text = " ".join(text.split()).strip(" .")
    if len(text) > max_length:
        text = text[:max_length].rsplit(" ", 1)[0].strip(" .")
    return text or "Unknown"


# ================================================================ loading

def load_identifications():
    ident = {}
    for path in sorted(glob.glob(os.path.join(IDENT_DIR, "result_*.json"))):
        with open(path, encoding="utf-8") as fh:
            for r in json.load(fh):
                ident[r["uid"]] = r
    return ident


def load_overrides():
    if not os.path.exists(OVERRIDES):
        return []
    with open(OVERRIDES, encoding="utf-8") as fh:
        return json.load(fh)


def measure(c, files_db):
    """Duration, size and quality figures for a candidate (recomputed after joins)."""
    fs = [files_db[p] for p in c["files"]]
    duration = sum(f["dur"] for f in fs)
    kbps = sum((f["br"] or 0) * f["dur"] for f in fs) / (duration or 1) / 1000
    all_aac = all(f["codec"] == "aac" for f in fs)
    c.update(
        dur=duration,
        size=sum(f["size"] for f in fs),
        kbps=round(kbps),
        quality=min(kbps * (1.4 if all_aac else 1.0), 128),   # AAC ~1.4x as efficient as MP3; >128 eq. is transparent for speech
        bad_files=sum(1 for f in fs if f["bad"]),
        has_chapters=len(fs) > 1 or any(f["chapters"] for f in fs),
        has_cover=any(f["cover"] for f in fs),
        all_aac=all_aac)
    return c


def load_candidates(units, ident, files_db):
    cands = {}
    for ui, unit in enumerate(units):
        for ci, cluster in enumerate(unit["clusters"]):
            uid = f"{ui}.{ci}"
            cands[uid] = measure(dict(uid=uid, container=unit["container"], files=list(cluster["files"]),
                                      id=dict(ident[uid]) if uid in ident else None), files_db)
    return cands


# ================================================================ decisions

class Report:
    def __init__(self):
        self.rows = {}

    def __call__(self, cand, decision, detail=""):
        self.rows[cand["uid"]] = (decision, detail)


def apply_overrides(cands, overrides, report, files_db):
    forced_duplicates = []
    for o in overrides:
        why = o.get("why", "override")
        if "join" in o:
            main, *rest = [cands[u] for u in o["join"]]
            for other in rest:
                main["files"] += other["files"]
                report(other, "JOINED", f"into {main['uid']}: {why}")
                other["joined"] = True
            main["files"].sort(key=natural_key)
            measure(main, files_db)
        elif o.get("skip"):
            cands[o["uid"]]["skipped"] = why
        elif "set" in o:
            cands[o["uid"]]["id"].update(o["set"])
        elif "duplicate" in o:
            forced_duplicates.append(o["duplicate"])
    return forced_duplicates


def identity(c):
    r = c["id"]
    return (author_key(r.get("author")), title_key(r["title"]), (r.get("language") or "eng").lower())


def narrator_of(c):
    """Comparable narrator. All 'full cast' productions compare equal ("Full Cast" == "GraphicAudio full cast")."""
    key = person_key(c["id"].get("narrator"))
    if "cast" in key.split():
        return "full cast"
    return key or None


def series_key(name):
    """'The Farseer Trilogy' == 'Farseer Trilogy', 'Star Wars Radio Dramas' == 'Star Wars Radio Drama'."""
    words = [w.rstrip("s") for w in title_key(name).split()]
    return " ".join(words)


def unify_series_names(live):
    """One series = one folder:
       1. every copy of a title gets the same series name (majority vote)
       2. per author, names that only differ by "The"/plural are spelled the same way (most common spelling)"""
    votes = collections.defaultdict(collections.Counter)
    for c in live:
        if c["id"].get("series"):
            votes[identity(c)][c["id"]["series"]] += 1
    for c in live:
        if votes[identity(c)]:
            c["id"]["series"] = votes[identity(c)].most_common(1)[0][0]

    spellings = collections.defaultdict(collections.Counter)
    for c in live:
        if c["id"].get("series"):
            spellings[(author_key(c["id"].get("author")), series_key(c["id"]["series"]))][c["id"]["series"]] += 1
    for c in live:
        if c["id"].get("series"):
            c["id"]["series"] = spellings[(author_key(c["id"].get("author")), series_key(c["id"]["series"]))].most_common(1)[0][0]


def rank(c, longest):
    """Higher is better."""
    return (c["dur"] >= COMPLETE * longest, c["id"].get("kind") != "fragment", c["bad_files"] == 0,
            round(c["quality"] / 8), c["has_chapters"], c["has_cover"], c["all_aac"], c["dur"])


def same_length(a, b):
    return abs(a["dur"] - b["dur"]) <= SAME_LENGTH * max(a["dur"], b["dur"])


PART_WORDS = re.compile(r"\b(part|parts|pair|disc|half|halves|sibling|belongs with)\b", re.I)


def is_piece(c):
    """Looks like a piece of a book rather than a whole book."""
    r = c["id"]
    return r.get("kind") in ("fragment", "course") or bool(PART_WORDS.search(r.get("notes") or ""))


def fingerprint(c, files_db):
    """Sorted per-file durations (rounded to 2 s). Two copies of the same audio have the same fingerprint;
    two different parts of a set do not, even when their total lengths happen to be close."""
    return sorted(round(files_db[p]["dur"] / 2) for p in c["files"])


def identical_copies(a, b, files_db):
    fa, fb = fingerprint(a, files_db), fingerprint(b, files_db)
    return len(fa) == len(fb) and all(abs(x - y) <= 1 for x, y in zip(fa, fb))


def join_pieces(pieces, files_db, report, why):
    """Join pieces (in path order) into the longest one. Identical copies among them are left out of the join."""
    pieces = sorted(pieces, key=lambda c: -c["dur"])
    distinct = []
    for p in pieces:
        if not any(identical_copies(p, d, files_db) for d in distinct):
            distinct.append(p)
    if len(distinct) < 2:
        return None
    main, *rest = distinct
    for other in rest:
        main["files"] += other["files"]
        other["joined"] = True
        report(other, "JOINED", f"into {main['uid']}: {why}")
    main["files"].sort(key=natural_key)
    main["joined_pieces"] = len(distinct)      # kind stays as identified; split_editions decides if it is complete
    main["id"]["notes"] = f"joined from {len(distinct)} pieces ({why})"
    measure(main, files_db)
    return main


def join_split_books(live, files_db, report):
    """Rule A: pieces of the same title in the same folder.
    Rule B: part sets of the same title in sibling folders (e.g. GraphicAudio "1 of 5" ... "5 of 5")."""
    by_folder = collections.defaultdict(list)
    for c in live:
        by_folder[(c["container"], identity(c))].append(c)
    for group in by_folder.values():
        if len(group) > 1 and any(is_piece(c) for c in group):
            join_pieces(group, files_db, report, "pieces of one book in the same folder")
    live[:] = [c for c in live if not c.get("joined")]

    fragment_sets = collections.defaultdict(list)
    for c in live:
        if c["id"].get("kind") == "fragment":
            fragment_sets[(book_folder(c), identity(c))].append(c)
    for (folder, _title), group in fragment_sets.items():
        if len(group) > 1 and folder not in SOURCES:      # top-level folders are separate downloads
            join_pieces(group, files_db, report, "part set in sibling folders")
    live[:] = [c for c in live if not c.get("joined")]


PART_NAME = re.compile(r"^part\s*\d+$|\b\d+\s+of\s+\d+\b", re.I)    # "part1", "part 2", "1 of 5", "(2 of 3)"

def book_folder(c):
    """Folder holding all parts of a book = everything above the first folder that names a part:
         ...\\Book\\1 of 5                          -> ...\\Book
         ...\\Book\\part 3\\Title (3 of 3)\\Title   -> ...\\Book
       Without a part-named folder: the container's parent."""
    parts = c["container"].split(os.sep)
    for i, name in enumerate(parts):
        if PART_NAME.search(name):
            return os.sep.join(parts[:i])
    return os.path.dirname(c["container"])


def split_editions(group):
    """Split one title's candidates into editions (rules C and D).
    Returns (editions, incomplete_copies)."""
    longest = max(c["dur"] for c in group)
    group = sorted(group, key=lambda c: rank(c, longest), reverse=True)
    editions = []
    for c in group:
        n, abridged = narrator_of(c), c["id"].get("abridged") is True
        home = None
        for e in editions:
            narrators_differ = n and e["narrator"] and n != e["narrator"]
            if not narrators_differ and abridged == e["abridged"] and same_length(c, e["copies"][0]):
                home = e
                break
        if home:
            home["copies"].append(c)
            home["narrator"] = home["narrator"] or n
        else:
            editions.append(dict(narrator=n, abridged=abridged, copies=[c]))

    # Rule C: an edition made only of fragments that is under half the length of a whole edition is an
    # incomplete excerpt - not built (originals stay on disk; listed in the report).
    whole = [e for e in editions if e["copies"][0]["id"].get("kind") != "fragment"]
    incomplete = []
    if whole:
        longest_whole = max(e["copies"][0]["dur"] for e in whole)
        for e in list(editions):
            if e not in whole and e["copies"][0]["dur"] < 0.5 * longest_whole:
                incomplete += e["copies"]
                editions.remove(e)
    # Rule D: everything else that is left is a separate edition and is kept.
    return editions, incomplete


# ================================================================ output naming

def find_cover_and_extras(c, single_book_folder):
    """Best image in the book's folders (cover/folder/front preferred, else largest) and companion PDFs."""
    folders = {os.path.dirname(f) for f in c["files"]}
    if os.path.isdir(c["container"]):
        folders.add(c["container"])
    images, pdfs = [], []
    for folder in sorted(folders - set(SOURCES)):
        try:
            entries = list(os.scandir(folder))
        except OSError:
            continue
        for e in entries:
            if not e.is_file():
                continue
            ext = os.path.splitext(e.name)[1].lower()
            if ext in IMAGE_EXTENSIONS:
                images.append((re.match(r"(cover|folder|front)", e.name.lower()) is not None, e.stat().st_size, e.path))
            elif ext == ".pdf" and single_book_folder:
                pdfs.append(e.path)
    cover = max(images)[2] if images else None
    return cover, sorted(pdfs)[:20]


MAX_PATH_USED = 240    # Windows paths stop at 260 characters; keep room for ".partial" (used while copying)


def book_names(title, author, folder_suffix, taken=lambda folder: False):
    """(folder, file name) for a book: "Title - Author<suffix>" and "Title - Author.m4b".
    If the full path would be longer than MAX_PATH_USED, a long subtitle is left out of both names
    ("Lost Connections - Uncovering the Real Causes ..." -> "Lost Connections"), unless another book already
    has that shorter folder; then the title is cut at a word instead. The tags always keep the whole title."""
    main_title = re.split(r":| - ", title)[0].strip()       # subtitles come after ":" or " - "
    choices = [(title, 100)]
    if main_title != title and len(main_title) >= 3:
        choices.append((main_title, 100))
    choices += [(title, 70), (title, 50), (title, 35)]
    for name_title, limit in choices:
        folder = f"{safe_name(name_title, limit)} - {safe_name(first_author(author), 50)}{folder_suffix}"
        file_name = safe_name(f"{name_title} - {first_author(author)}", limit + 20) + ".m4b"
        fits = len(os.path.join(LIBRARY, folder, file_name)) + len(".partial") <= MAX_PATH_USED
        if fits and (name_title == title or not taken(folder)):
            return folder, file_name
    return folder, file_name          # still too long (very long author/narrator): the last, shortest choice


def plan_item(c, incomplete, used_folders, candidates_per_container):
    r = c["id"]
    narrator = r.get("narrator") or r.get("narrator_known")
    author = r.get("author") or "Unknown Author"
    title = r["title"].strip()

    # One flat folder per book:  "Title - Author (Year) {Narrator}"   (series lives in the tags)
    year = re.search(r"\b(1[0-9]{3}|20[0-9]{2})\b", str(r.get("year") or ""))
    suffix = ""
    if year:
        suffix += f" ({year.group(1)})"
    if r.get("abridged") is True:
        suffix += " (Abridged)"
    if incomplete:
        suffix += " [INCOMPLETE]"
    if narrator:
        suffix += " {" + safe_name(narrator, 60) + "}"
    folder, out_name = book_names(title, author, suffix,
                                  taken=lambda name: os.path.join(LIBRARY, name).lower() in used_folders)

    out_dir = os.path.join(LIBRARY, folder)
    if out_dir.lower() in used_folders:          # another edition already uses this name: label by length
        out_dir += f" [Alternate {c['dur'] / 3600:.1f}h]"
    used_folders[out_dir.lower()] += 1

    cover, extras = find_cover_and_extras(c, candidates_per_container[c["container"]] == 1)
    kind = r.get("kind") or "audiobook"
    return dict(
        id=hashlib.sha1((c["uid"] + "|" + "|".join(c["files"])).encode("utf-8")).hexdigest()[:12],
        uid=c["uid"], files=c["files"], cover=cover, extras=extras,
        out_dir=out_dir, out_name=out_name,
        meta=dict(author=author, title=title, series=r.get("series"), series_index=r.get("series_index"),
                  narrator=narrator, year=r.get("year"), language=r.get("language"),
                  genre="Audiobook" if kind in ("audiobook", "fragment") else kind.replace("_", " ").title()),
        est_bytes=c["size"], src_hours=round(c["dur"] / 3600, 2), src_kbps=c["kbps"], kind=kind,
        confidence=r.get("confidence"),
        narrator_source=r.get("narrator_source") or ("knowledge" if narrator else None))


# ================================================================ main

def main():
    with open(UNITS, encoding="utf-8") as fh:
        data = json.load(fh)
    files_db = data["files"]
    cands = load_candidates(data["units"], load_identifications(), files_db)
    report = Report()
    forced_duplicates = apply_overrides(cands, load_overrides(), report, files_db)

    # 1. drop what we can't or shouldn't build
    live = []
    for c in cands.values():
        r = c["id"]
        if c.get("joined"):
            continue
        if not r or not r.get("title"):
            report(c, "UNIDENTIFIED", "no identification")
        elif c.get("skipped"):
            report(c, "SKIPPED", c["skipped"])
        elif r.get("kind") in SKIP_KINDS:
            report(c, "SKIPPED", f"{r.get('kind')}: {r.get('notes', '')}")
        else:
            live.append(c)

    # 2. forced duplicate sets from overrides
    for uids in forced_duplicates:
        members = [cands[u] for u in uids]
        longest = max(m["dur"] for m in members)
        best, *others = sorted(members, key=lambda m: rank(m, longest), reverse=True)
        for o in others:
            report(o, "DUPLICATE", f"override: best copy is {best['uid']}")
            live.remove(o)

    # 3. join books that were split into pieces / part folders (rules A and B)
    join_split_books(live, files_db, report)
    unify_series_names(live)

    # 4. group by title, split into editions, keep the best copy of each edition
    groups = collections.defaultdict(list)
    for c in live:
        groups[identity(c)].append(c)

    per_container = collections.Counter(c["container"] for c in cands.values())
    used_folders = collections.Counter()
    plan, multi_edition = [], []
    for key, group in groups.items():
        editions, incomplete = split_editions(group)
        for c in incomplete:
            report(c, "INCOMPLETE", "excerpt/partial copy; a complete edition is being built")
        for e in editions:
            best, *copies = e["copies"]
            for copy in copies:
                report(copy, "DUPLICATE", f"best copy is {best['uid']} ({best['kbps']} kbps, {best['dur'] / 3600:.1f} h) in {best['container']}")
            still_partial = best["id"].get("kind") == "fragment" and not best.get("joined_pieces")
            item = plan_item(best, still_partial, used_folders, per_container)
            plan.append(item)
            report(best, "BUILD", item["out_dir"])
        if len(editions) > 1:
            multi_edition.append(dict(title=list(key), editions=[
                dict(uid=e["copies"][0]["uid"], hours=round(e["copies"][0]["dur"] / 3600, 2),
                     narrator=e["narrator"], abridged=e["abridged"], folder=e["copies"][0]["container"])
                for e in editions]))

    # 5. write outputs
    with open(PLAN, "w", encoding="utf-8") as fh:
        json.dump(plan, fh, ensure_ascii=False, indent=1)
    with open(MULTI_EDITION, "w", encoding="utf-8") as fh:
        json.dump(multi_edition, fh, ensure_ascii=False, indent=1)
    with open(REPORT, "w", newline="", encoding="utf-8-sig") as fh:
        w = csv.writer(fh)
        w.writerow(["uid", "decision", "detail", "author", "title", "narrator", "language", "kind",
                    "hours", "kbps", "files", "source_folder"])
        for c in cands.values():
            decision, detail = report.rows.get(c["uid"], ("?", ""))
            r = c["id"] or {}
            w.writerow([c["uid"], decision, detail, r.get("author"), r.get("title"),
                        r.get("narrator") or r.get("narrator_known"), r.get("language"), r.get("kind"),
                        round(c["dur"] / 3600, 2), c["kbps"], len(c["files"]), c["container"]])

    counts = collections.Counter(d for d, _ in report.rows.values())
    print(f"candidates {len(cands)} | " + " | ".join(f"{k} {v}" for k, v in sorted(counts.items())))
    print(f"books to build {len(plan)} ({sum(i['est_bytes'] for i in plan) / 1e12:.2f} TB of source) | "
          f"titles kept in more than one edition {len(multi_edition)}")


if __name__ == "__main__":
    main()
