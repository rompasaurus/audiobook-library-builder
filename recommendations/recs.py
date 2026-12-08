"""Recommends acclaimed audiobooks that are not in the library yet: checks the data and builds the guide.

    python recs.py owned                     write owned_books.txt from the build plan (config.PLAN)
    python recs.py check [section keys...]   report problems in data/*.jsonl (all sections if none are given)
    python recs.py build                     write audiobook-recommendations.md

The data files are data/<section>-NN.jsonl, one JSON object per line (format and rubric in BRIEF.md).
owned_books.txt lists the books in your own library, so it is kept out of git (.gitignore).
Nothing is deleted. Each command writes only its one output file.
"""
import glob
import json
import os
import re
import sys
import unicodedata
from urllib.parse import quote_plus

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, "data")
OUTPUT = os.path.join(HERE, "audiobook-recommendations.md")
OWNED_FILE = os.path.join(HERE, "owned_books.txt")

# (key, title, target, part). The order is the order in the guide, and the priority when a book appears twice:
# it stays in the first section and is dropped from the later one.
SECTIONS = [
    ("classic-lit", "Classic Literary Fiction (before 1950)", 100, "Fiction"),
    ("modern-lit", "Modern & Contemporary Literary Fiction (1950 – today)", 120, "Fiction"),
    ("historical-fiction", "Historical Fiction", 55, "Fiction"),
    ("mystery-thriller", "Mystery, Crime & Thriller", 80, "Fiction"),
    ("scifi", "Science Fiction — The Essential Canon", 60, "Fiction"),
    ("fantasy", "Fantasy — The Essential Canon", 60, "Fiction"),
    ("horror", "Horror & Gothic", 35, "Fiction"),
    ("romance", "Romance & Love Stories", 25, "Fiction"),
    ("young-readers", "Young Adult & Children's Classics", 45, "Fiction"),
    ("poetry-drama-short", "Poetry, Drama & Short Story Collections", 20, "Fiction"),
    ("memoir", "Biography & Memoir", 80, "Nonfiction"),
    ("history", "History", 80, "Nonfiction"),
    ("science", "Science, Nature & Technology", 60, "Nonfiction"),
    ("philosophy", "Philosophy, Religion & Big Ideas", 35, "Nonfiction"),
    ("mind-money", "Psychology, Economics & Business", 55, "Nonfiction"),
    ("society", "Politics, Society, Journalism & True Crime", 50, "Nonfiction"),
    ("humor-travel", "Humor, Essays & Travel", 40, "Nonfiction"),
    ("fantasy-extra", "200 More Fantasy Recommendations", 200, "Extra"),
    ("scifi-extra", "200 More Science Fiction Recommendations", 200, "Extra"),
]
SECTION_BY_KEY = {key: (title, target, part) for key, title, target, part in SECTIONS}
FIELDS = ["section", "title", "author", "year", "subgenre", "series", "acclaim", "overview", "why_listen", "scores"]
SCORE_MAX = {"acclaim": 30, "influence": 25, "endurance": 20, "audio": 15, "reward": 10}
MIN_SCORE = 60


# ---------- matching books by title and author ----------

def plain(text):
    """Lowercase ASCII letters, digits and single spaces ("Les Misérables!" -> "les miserables")."""
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower()
    text = text.replace("&", " and ")
    return re.sub(r"[^a-z0-9]+", " ", text).strip()


def title_key(title):
    """The main title without subtitle or leading article ("The Hobbit: There and Back Again" -> "hobbit")."""
    main = re.split(r":| - | — ", title)[0]
    return re.sub(r"^(the|a|an) ", "", plain(main))


def surname(author):
    """Last word of the first author ("Ursula K. Le Guin and X" -> "guin")."""
    first = re.split(r",| and | & |;", author)[0]
    words = plain(first).split()
    return words[-1] if words else ""


def write_owned():
    """owned_books.txt from the build plan: one line per book, "author | title | series"."""
    sys.path.insert(0, os.path.dirname(HERE))
    import config
    with open(config.PLAN, encoding="utf-8") as f:
        items = json.load(f)
    rows = sorted({(i["meta"]["author"] or "?", i["meta"]["title"] or "?", i["meta"].get("series") or "")
                   for i in items})
    with open(OWNED_FILE, "w", encoding="utf-8") as f:
        f.write("# Audiobooks already in the library (author | title | series). Sorted by author.\n")
        for author, title, series in rows:
            f.write(f"{author} | {title}" + (f" | {series}" if series else "") + "\n")
    print(f"wrote {OWNED_FILE}: {len(rows)} books from {config.PLAN}")


def load_owned():
    """[(plain author, set of title keys)] for each owned book. Each " - " part of an owned title counts, so
    "Star Wars - Fate of the Jedi - Vortex" matches a recommendation titled "Vortex"."""
    owned = []
    with open(OWNED_FILE, encoding="utf-8") as f:
        for line in f:
            if line.startswith("#") or not line.strip():
                continue
            parts = [p.strip() for p in line.split(" | ")]
            author, title = parts[0], parts[1]
            keys = {title_key(title)} | {title_key(piece) for piece in title.split(" - ")}
            owned.append((plain(author), {k for k in keys if k}))
    return owned


def owned_match(book, owned):
    """The owned entry this book matches, or None: same title key and the surname appears in the owned author."""
    key, name = title_key(book["title"]), surname(book["author"])
    for author, keys in owned:
        if key in keys and name and name in author.split():
            return f"{author} | {key}"
    return None


# ---------- reading and checking the data ----------

def load_entries():
    """All entries from data/*.jsonl with their file and line, plus a list of parse errors."""
    entries, errors = [], []
    for path in sorted(glob.glob(os.path.join(DATA, "*.jsonl"))):
        with open(path, encoding="utf-8") as f:
            for number, line in enumerate(f, 1):
                if not line.strip():
                    continue
                where = f"{os.path.basename(path)}:{number}"
                try:
                    book = json.loads(line)
                except json.JSONDecodeError as error:
                    errors.append(f"{where}: not valid JSON ({error})")
                    continue
                book["_where"] = where
                entries.append(book)
    return entries, errors


def problems_of(book):
    """Problems that make an entry unusable."""
    problems = [f"missing {field}" for field in FIELDS if field not in book]
    if problems:
        return problems
    if book["section"] not in SECTION_BY_KEY:
        problems.append(f"unknown section {book['section']!r}")
    if not isinstance(book["year"], int):
        problems.append("year is not a whole number")
    for field in ["title", "author", "acclaim", "overview", "why_listen"]:
        if not str(book[field]).strip():
            problems.append(f"empty {field}")
    scores = book["scores"]
    if not isinstance(scores, dict) or set(scores) != set(SCORE_MAX):
        problems.append(f"scores must have exactly {sorted(SCORE_MAX)}")
    else:
        for name, top in SCORE_MAX.items():
            if not isinstance(scores[name], int) or not 0 <= scores[name] <= top:
                problems.append(f"score {name}={scores[name]} not a whole number in 0..{top}")
        if sum(scores.values()) < MIN_SCORE:
            problems.append(f"total score {sum(scores.values())} is below {MIN_SCORE}")
    return problems


def book_id(book):
    return (title_key(book["title"]), surname(book["author"]))


def select(entries, owned, report=print):
    """Usable entries per section: valid, not owned, not repeated, best score first, cut to the target."""
    seen = {}          # book id -> section it was kept in
    chosen = {key: [] for key, *_ in SECTIONS}
    candidates = sorted(
        (b for b in entries if not problems_of(b)),
        key=lambda b: ([k for k, *_ in SECTIONS].index(b["section"]), -sum(b["scores"].values())))
    for book in candidates:
        match = owned_match(book, owned)
        if match:
            report(f"  owned, dropped: {book['_where']} {book['title']} - {book['author']}  (owned: {match})")
            continue
        if book_id(book) in seen:
            report(f"  duplicate, dropped: {book['_where']} {book['title']} - {book['author']}"
                   f"  (already in {seen[book_id(book)]})")
            continue
        target = SECTION_BY_KEY[book["section"]][1]
        if len(chosen[book["section"]]) < target:
            seen[book_id(book)] = book["section"]
            chosen[book["section"]].append(book)
    return chosen


def check(keys):
    entries, errors = load_entries()
    owned = load_owned()
    for error in errors:
        print("  " + error)
    wanted = [b for b in entries if not keys or b.get("section") in keys]
    for book in wanted:
        for problem in problems_of(book):
            print(f"  {book['_where']}: {problem}  ({book.get('title')})")
    # Duplicates and owned books are reported for the wanted sections only, but judged against all sections.
    chosen = select(entries, owned, report=lambda line: None)
    kept_in = {book_id(b): b["section"] for books in chosen.values() for b in books}
    kept = {id(b) for books in chosen.values() for b in books}
    for book in wanted:
        if not problems_of(book) and id(book) not in kept:
            match = owned_match(book, owned)
            if match:
                reason = f"owned ({match})"
            elif kept_in.get(book_id(book), book["section"]) != book["section"]:
                reason = f"duplicate, kept in {kept_in[book_id(book)]}"
            else:
                reason = "spare (the section is full with higher scores)"
            print(f"  not used: {book['_where']} {book['title']} - {book['author']}: {reason}")
    print()
    for key, title, target, _ in SECTIONS:
        if keys and key not in keys:
            continue
        written = sum(1 for b in entries if b.get("section") == key)
        print(f"{key:20} written {written:4}  usable {len(chosen[key]):4} / target {target}"
              + ("" if len(chosen[key]) >= target else "   << SHORT"))


# ---------- building the markdown guide ----------

def cell(text):
    return str(text).replace("|", "\\|").replace("\n", " ").strip()


def year_text(year):
    return f"{-year} BCE" if year < 0 else str(year)


def links(book):
    query = quote_plus(f"{book['title']} {book['author']}")
    return (f"[Goodreads](https://www.goodreads.com/search?q={query}) · "
            f"[Audible](https://www.audible.com/search?keywords={query}) · "
            f"[Wikipedia](https://en.wikipedia.org/w/index.php?search={query})")


def table(books, start=1):
    lines = ["| # | Book | Year | Score | Critical acclaim | Overview | Why listen | Find it |",
             "|---:|---|---:|---:|---|---|---|---|"]
    for number, book in enumerate(books, start):
        details = " · ".join(x for x in [book["subgenre"], book["series"]] if x)
        name = f"**{cell(book['title'])}**<br>{cell(book['author'])}" + (f"<br>*{cell(details)}*" if details else "")
        lines.append(f"| {number} | {name} | {year_text(book['year'])} | {sum(book['scores'].values())} | "
                     f"{cell(book['acclaim'])} | {cell(book['overview'])} | {cell(book['why_listen'])} | "
                     f"{links(book)} |")
    return lines


RUBRIC = """\
Every book was scored out of 100 on five criteria. The score is this guide's own judgement, built from the
evidence in the *Critical acclaim* column (prizes, shortlists and major critics' lists). It is **not** a Goodreads,
Amazon or review-site rating; no rating numbers were invented.

| Criterion | Points | What earns points |
|---|---:|---|
| **Critical acclaim** | 0–30 | Major prizes and shortlists: Nobel (author), Pulitzer, Booker, National Book Award, National Book Critics Circle, Women's Prize, Costa, Hugo, Nebula, World Fantasy, Locus, Clarke, Edgar, Dagger, Stoker, Newbery, Printz, Baillie Gifford, Royal Society, Wolfson. Also major critics' lists (NYT 10 Best, Time 100, Guardian 100, Modern Library 100). |
| **Influence** | 0–25 | Shaped its genre or the wider culture: taught, cited, imitated, adapted. |
| **Endurance** | 0–20 | Still read and recommended decades later. For recent books: sustained acclaim across many lists. |
| **Audio experience** | 0–15 | Works well by ear: an acclaimed narrator or full cast, Audie Awards, a strong voice or oral style, humor that reads aloud well. Dense charts, maps and heavy footnotes lower the score. |
| **Listening reward** | 0–10 | Payback for the hours: pacing, and length against payoff. |

**How to read a score:** 90+ is a once-in-a-generation classic, 80–89 is a top book in its genre, 70–79 is
excellent with strong acclaim, and 60–69 is very good with real recognition.

**Rules for inclusion**

1. A total score of **60 or more**, and at least one concrete marker of critical acclaim.
2. **Not already in your library.** Every pick was checked against the {owned:,} titles in the library
   (title and author, including series and omnibus titles). Other books by authors you own are allowed.
3. A commercial **unabridged English audiobook** is believed to exist. Availability changes by region, so check
   the Audible / Libby link before buying.
4. **Balance:** classics and new releases (up to 2025), women and men, many countries and translated works. In the
   main list there are at most 3 books by one author per section. In the two extra lists there are at most 4 per
   author and 3 per series.
5. Each book appears **once**. The 400 extra fantasy and science fiction picks are all different from the 120 in
   the main list's fantasy and science fiction sections.
6. Within a section, books are ranked by score (ties by year)."""


PART_TITLES = {"Fiction": "Part 1 — Fiction", "Nonfiction": "Part 2 — Nonfiction",
               "Extra": "Part 3 — 400 Extra Fantasy & Science Fiction Picks"}
GUIDE_DIR = os.path.join(HERE, "guide")      # the same guide split into one file per section (for GitHub)
INDEX = os.path.join(HERE, "README.md")      # contents, rubric and top 50 for the split guide


def anchor(key):
    return f"sec-{key}"


def section_file(key):
    number = [k for k, *_ in SECTIONS].index(key) + 1
    return f"{number:02d}-{key}.md"


def front_matter(chosen, owned, link):
    """Title, introduction, contents, rubric and top 50. link(key) gives the link target of a section."""
    main_total = sum(len(chosen[k]) for k, *_, part in SECTIONS if part != "Extra")
    total = sum(len(b) for b in chosen.values())
    out = [
        "# Audiobook Recommendations — The 1,400-Book Guide",
        "",
        f"Critically acclaimed books, old and new, from every major genre, that are **not yet in your audiobook "
        f"library**. There are {main_total:,} books in the main list, plus {len(chosen['fantasy-extra'])} more "
        f"fantasy and {len(chosen['scifi-extra'])} more science fiction recommendations: {total:,} books in all.",
        "",
        "Each entry has an overview, its critical acclaim, a score from the rubric below, a reason to listen, and "
        "search links for Goodreads, Audible and Wikipedia.",
        "",
        "## Contents",
        "",
        "- [How books were chosen: the rubric](#rubric)",
        "- [Start here: the 50 highest-scoring picks](#top-50)",
    ]
    current = None
    for key, title, _, part in SECTIONS:
        if part != current:
            out.append(f"- **{PART_TITLES[part]}**")
            current = part
        out.append(f"  - [{title}]({link(key)}) ({len(chosen[key])})")
    out += ["- [Notes and sources](#notes)", "",
            '<a id="rubric"></a>', "", "## How books were chosen: the rubric", "",
            RUBRIC.format(owned=len(owned)), ""]

    main_books = [b for k, *_, part in SECTIONS if part != "Extra" for b in chosen[k]]
    top = sorted(main_books, key=lambda b: (-sum(b["scores"].values()), b["year"]))[:50]
    out += ['<a id="top-50"></a>', "", "## Start here: the 50 highest-scoring picks", "",
            "The top of the main list across all genres. Full entries are in each genre section.", "",
            "| # | Book | Year | Section | Score |", "|---:|---|---:|---|---:|"]
    for number, book in enumerate(top, 1):
        section_title = SECTION_BY_KEY[book["section"]][0]
        out.append(f"| {number} | **{cell(book['title'])}** — {cell(book['author'])} | {year_text(book['year'])} | "
                   f"[{section_title}]({link(book['section'])}) | {sum(book['scores'].values())} |")
    out.append("")
    return out


NOTES = ['<a id="notes"></a>', "", "## Notes and sources", "",
         "- Acclaim facts (prizes, shortlists, critics' lists) come from the published records of those prizes "
         "and lists. Check the Wikipedia link for any entry before relying on a detail.",
         "- Narrators are named only where well established. Many books have several recordings; the Audible "
         "link shows the current editions, and narrator samples help pick between them.",
         "- The links are searches, so they always work even if a store's page for the book moves.",
         "- The data behind this guide is in `recommendations/data` (`*.jsonl`), and the rubric and data "
         "format are in `recommendations/BRIEF.md`. To rebuild after editing the data, run "
         "`python recs.py build` in `recommendations`.", ""]


def write_lines(path, lines):
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))
    print(f"wrote {path}")


def build():
    """Writes the whole guide as one file (OUTPUT), and again split by section (INDEX + GUIDE_DIR)."""
    entries, errors = load_entries()
    if errors:
        print("\n".join(errors))
        sys.exit("fix the JSON errors first (python recs.py check)")
    owned = load_owned()
    chosen = select(entries, owned, report=lambda line: None)
    for books in chosen.values():
        books.sort(key=lambda b: (-sum(b["scores"].values()), b["year"]))

    # 1. One file with everything.
    out = front_matter(chosen, owned, link=lambda key: f"#{anchor(key)}")
    current = None
    for key, title, target, part in SECTIONS:
        if part != current:
            out += [f"# {PART_TITLES[part]}", ""]
            current = part
        books = chosen[key]
        out += [f'<a id="{anchor(key)}"></a>', "", f"## {title}", "",
                f"{len(books)} books, ranked by score." + ("" if len(books) >= target else f" (target {target})"),
                ""]
        out += table(books)
        out.append("")
    write_lines(OUTPUT, out + NOTES)

    # 2. The same guide split up: README.md (contents, rubric, top 50) and guide/NN-<section>.md.
    #    GitHub does not display markdown files over 1 MB, and the single file is bigger than that.
    os.makedirs(GUIDE_DIR, exist_ok=True)
    write_lines(INDEX, front_matter(chosen, owned, link=lambda key: f"guide/{section_file(key)}") + NOTES)
    for key, title, target, part in SECTIONS:
        books = chosen[key]
        lines = [f"# {title}", "",
                 f"[← Contents, rubric and top 50](../README.md) · {PART_TITLES[part]} · "
                 f"{len(books)} books, ranked by score.", ""]
        write_lines(os.path.join(GUIDE_DIR, section_file(key)), lines + table(books) + [""])

    print(f"{sum(len(b) for b in chosen.values())} books")
    for key, title, target, _ in SECTIONS:
        if len(chosen[key]) < target:
            print(f"  {key}: {len(chosen[key])} of {target}")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")     # book titles like "Sōseki" would crash a Windows console
    if len(sys.argv) == 2 and sys.argv[1] == "owned":
        write_owned()
    elif len(sys.argv) >= 2 and sys.argv[1] == "check":
        check(set(sys.argv[2:]))
    elif len(sys.argv) == 2 and sys.argv[1] == "build":
        build()
    else:
        print(__doc__)
