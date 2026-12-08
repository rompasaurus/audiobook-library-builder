# audiobook-library-builder

Consolidates several messy audiobook folders (MP3 chapter dumps, multi-disc rips, Readarr pulls,
Audible downloads, mixed M4B/M4A) into one clean library: **one tagged, chaptered `.m4b` per book,
one folder per book**, ready for Android players (Smart AudioBook Player, Voice) and Audiobookshelf/Plex.

## Safety rules

- Source folders are **only read** — nothing in them is moved, renamed or deleted.
- Output is only written inside the library folder (`config.LIBRARY`); `build.py` refuses anything else.
- The only deletion in the code is `build.remove_temp_dir()`, which refuses any path outside `WORK\tmp`.
- A book is only delivered after verification (see below); failures are recorded, never half-delivered.
- Every source candidate gets a recorded decision in `report.csv` — nothing disappears silently.

## Pipeline

| Step | Script | Output (in the work dir) |
|---|---|---|
| 1. List every file in the source folders (long-path safe) | `inventory.py` | `inventory.jsonl` |
| 2. `ffprobe` every audio file (duration, codec, bitrate, tags, chapters, cover) | `probe.py` | `catalog.db` |
| 3. Group files into candidate books | `group.py` | `units.json` |
| 4a. Write compact candidate summaries in batches | `summarize.py` | `ident/batch_NN.jsonl` |
| 4b. Identify author / title / series / narrator / language per candidate (LLM agents, rules in [`IDENTIFY_INSTRUCTIONS.md`](IDENTIFY_INSTRUCTIONS.md)) | — | `ident/result_NN.json` |
| 5. Join split books, dedupe, pick the best copy, name folders | `plan.py` | `plan.json`, `report.csv`, `multi_edition.json` |
| 6. Build + verify + deliver each book (resumable, parallel) | `build.py` | the library |

`inspect_m4b.py <file-or-folder>` prints duration, format, tags and chapters of finished books.

`validate.py [--content] [--decode] [--worker NAME]` independently re-checks every finished book: structure,
chapters, tags, cover, folder; `--content` finds 3-second samples of the first/middle/last ORIGINAL source file
in the book at their expected positions (normalised cross-correlation, proves right audio / right order /
chapter alignment); `--decode` decodes every book completely. Report: `WORK/validate_report.csv`.

All paths live in [`config.py`](config.py) (override with `ABW_SOURCES`, `ABW_LIBRARY`, `ABW_WORK`).

## Grouping (`group.py`)

- Disc folders (`CD1`, `Disc 02`, `Part 3`, `Ready Player One (Disc 12)`) and format folders (`mp3`, `Audio`) belong to their parent book.
- Numbered sibling folders that are disc-sized (< 2.5 h each) are one book; `01 Left Behind`, `02 Tribulation Force` are separate books.
- Inside a folder, files are clustered by album tag (book numbers kept: *Year 1* ≠ *Year 2*).
- In single-book folders small leftovers (untagged discs, truncated tags) join the main book. In collection folders they stay separate until identified.

## Plan rules (`plan.py`)

| Decision | When |
|---|---|
| **JOINED** | pieces of one title in the same folder, or part folders (`1 of 5` … `5 of 5`, `part1`/`part 2`). Identical copies (same per-file durations) are never joined twice. |
| **DUPLICATE** | same title, compatible narrator, length within 10 % → only the best copy is built: complete > no bad files > audio quality > chapters > cover |
| **BUILD** | each edition: different known narrator, abridged vs unabridged, or a recording of clearly different length (labelled `[Alternate 16.8h]` when the name would collide) |
| **INCOMPLETE** | excerpts under half the length of a complete edition that is being built (original stays on disk) |
| **SKIPPED** | junk / music |

Manual decisions go in `overrides.json` (format in the `plan.py` docstring).

## Conversion (`build.py`)

- **Already AAC (m4b/m4a)** → lossless remux (`-c copy`); embedded chapters kept.
- **MP3 / OGG / FLAC / WMA / mixed** → each file decoded to PCM and streamed into one AAC encoder; byte counting
  gives **sample-exact chapter positions** and handles discs with different sample rates.
  Bitrate follows the source (mono 32–96k, stereo 64–128k, 160k for ≥256k sources); sample rate kept.
- Chapters: the source's own chapters (offset per file) or one chapter per source file, titled from tags/filenames.
- **Verification before delivery:** output is AAC, duration equals the decoded source total (±0.5 %),
  chapter count matches, no chapter is untitled; any undecodable source file fails the book.
- Delivered as `<file>.partial`, renamed when complete.

## Other computers as workers (`server.py` + `worker.py`)

Encoding is CPU-bound, so other machines on the tailnet can take books:

- `server.py` runs on the PC with the sources/library. It hands out MP3/OGG books smallest-first
  (this PC's `build.py` works biggest-first), serves only the claimed book's own source files, and accepts
  the finished upload. Before delivery it re-checks the book (AAC, chapters, titles, duration vs. what the
  worker decoded and vs. the source length) and then uses the same `deliver()` as local builds.
- `worker.py` runs anywhere with Python, ffmpeg and mutagen. It downloads `build.py`/`config.py` from the
  server at start (identical conversion code everywhere), builds with low CPU priority and uploads.
- Claims live in `build_state.db` (`claim()` is atomic), so local and remote never build the same book.
  Remote claims without a heartbeat for 30 min, or from a worker that restarts, go back to the queue.
- Access needs the token in `WORK/remote_token.txt`.
- Stop gracefully: create `WORK/STOP` (local build) or `<worker work dir>/STOP` (worker); running books finish.

```
# on the server PC
python server.py
# on a worker
python worker.py --server http://<server-tailscale-ip>:8765 --token <token> [--threads N]
```

Ready-made start scripts (dependency check + install, then run) for Windows, macOS and Linux are in
[`remote-scripts/`](remote-scripts/README.txt). Put `token.txt` (from `WORK/remote_token.txt`) and `server.txt`
(e.g. `http://100.64.0.1:8765`) next to them - both are git-ignored.

## Tags written

| Field | MP4 atom |
|---|---|
| Title | `©nam`, `©alb` |
| Author | `©ART`, `aART` |
| Narrator | `©wrt` (composer — read as narrator by Audiobookshelf / Smart AudioBook Player), `NARRATOR`, comment "Narrated by …" |
| Series / # | `©grp` ("Series #N"), `SERIES`, `SERIES-PART` |
| Year, genre, language | `©day`, `©gen`, `LANGUAGE` |
| Media kind | `stik = 2` (Audiobook) |
| Cover | `covr` + `cover.jpg` in the folder |

## Library layout

Flat: one folder per book directly in the library (series is kept in the tags).

```
Audiobooks Proper/
  <Title> - <Author> (<Year>) {<Narrator>}/
    <Title> - <Author>.m4b
    cover.jpg
```

Optional suffixes before the narrator: `(Abridged)`, `[INCOMPLETE]`; a second recording that would get the
same name is labelled `[Alternate 16.8h]`. If a path would pass Windows' 260-character limit, the subtitle is
left out of the folder and file names (`Born to Run - Christopher McDougall (2009) {Fred Sanders}`); the tags keep
the full title.

Books left out on purpose (a second copy of a built book, a broken source) can be marked `skipped` in
`build_state.db` with a reason; builds never pick them up and `audit.py --failed` lists them.

## What to listen to next (`recommendations/`)

[`recommendations/audiobook-recommendations.md`](recommendations/audiobook-recommendations.md) is a guide to
1,400 critically acclaimed books that were not yet in the library when it was made:

- 1,000 books across 17 genres, from classic fiction to history, science, true crime and humor;
- 200 more fantasy and 200 more science fiction picks, none of them repeating the main list.

Each entry has the year, the book's real prizes and best-of-list placements, a 0–100 score from a published
rubric (acclaim, influence, endurance, audio experience, listening reward), an overview, a reason to listen, and
Goodreads, Audible and Wikipedia search links. The guide also has a table of contents and a top-50 list.

```
cd recommendations
python recs.py owned     # owned_books.txt from the build plan (kept out of git: it lists your library)
python recs.py check     # validates data/*.jsonl: fields, score ranges, owned books, duplicates, counts
python recs.py build     # writes audiobook-recommendations.md
```

The rubric and the data format are in [`recommendations/BRIEF.md`](recommendations/BRIEF.md). The entries were
written by AI agents following that brief. Acclaim claims, narrators and audiobook availability were checked
against the agents' knowledge and, where uncertain, web searches. Check the links before buying.

## Requirements

- Python 3.11+, `pip install -r requirements.txt`
- `ffmpeg` / `ffprobe` on PATH (tested with 8.1)
