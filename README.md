# audiobook-library-builder

Consolidates several messy audiobook folders (MP3 chapter dumps, multi-disc rips, Readarr pulls,
mixed M4B/M4A) into one clean library: **one tagged, chaptered `.m4b` per book, one folder per book**,
ready for Android players (Smart AudioBook Player, Voice) and Audiobookshelf/Plex.

Sources are **read-only**: nothing is ever moved, renamed or deleted in the source folders.

## Pipeline

| Step | Script | Output |
|---|---|---|
| 1. Inventory every file in the source folders | `inventory.py` | `inventory.jsonl` |
| 2. `ffprobe` every audio file (duration, codec, bitrate, tags, chapters, cover) | `probe.py` | `catalog.db` |
| 3. Group files into candidate books (merges `CD1`/`Disc 2`/`Part 3` subfolders, splits multi-book folders by album tag) | `group.py` | `units.json` |
| 4. Identify author / title / series / narrator, dedupe, pick best copy | *(plan step)* | `plan.json` |
| 5. Build + verify + deliver each book | `build.py` | library folders |

All state lives in the work dir (`C:\AudiobookWork` by default, see `config.py`), so every step is resumable.

## Conversion rules (`build.py`)

- **Already AAC (m4b/m4a)** → lossless remux (`-c copy`); existing embedded chapters are kept.
- **MP3 / OGG / FLAC / WMA / mixed** → every source file is decoded to PCM and streamed into a single AAC
  encoder. Byte counting gives **sample-exact chapter boundaries** and copes with discs at different sample rates.
  Bitrate follows the source (mono 32–96k, stereo 64–128k, 160k for ≥256k sources); sample rate is kept.
- Chapters: the source's own chapters when present (offset per file), otherwise one chapter per source file,
  titled from track tags or filenames.
- A book is only delivered if verification passes: output is AAC, **duration equals the decoded source total**
  (±0.5%), chapter count matches, and no chapter is untitled. Any source file that fails to decode fails the book (no silent data loss).
- Output is written to `<file>.partial` first and renamed once complete.

## Tags written

| Field | MP4 atom |
|---|---|
| Title | `©nam`, `©alb` |
| Author | `©ART`, `aART` |
| Narrator | `©wrt` (composer — read as narrator by Audiobookshelf / Smart AudioBook Player), `NARRATOR` freeform, comment "Narrated by …" |
| Series / # | `©grp` ("Series #N"), `SERIES`, `SERIES-PART` freeform |
| Year, genre, language, description | `©day`, `©gen`, `LANGUAGE`, `desc`/`ldes` |
| Media kind | `stik = 2` (Audiobook) |
| Cover | `covr` + `cover.jpg` in the folder |

## Library layout

```
Audiobooks Proper/
  <Author>/
    <Title> {<Narrator>}/                       standalone
      <Author> - <Title>.m4b
      cover.jpg
    <Series>/
      <Series> <N> - <Title> {<Narrator>}/      series entry
```

Duplicates: same book + same (or unknown) narrator and similar length → keep the best copy
(completeness first, then bitrate, chapters, cover). A different narrator is kept as a separate edition.

## Requirements

- Python 3.11+, `pip install -r requirements.txt`
- `ffmpeg` / `ffprobe` on PATH (tested with 8.1)
