"""Step 5: build one verified, tagged, chaptered .m4b per book in plan.json.

    python build.py [--workers N] [--only ID ...] [--limit N] [--retry-failed] [--plan PATH]

For each book:
  1. probe the source files
  2. make one AAC audio track
       - sources already AAC with matching format  -> lossless remux (no re-encoding)
       - anything else (MP3, OGG, FLAC, mixed)      -> decode every file to PCM and stream it into ONE
         AAC encoder; counting PCM bytes gives sample-exact chapter positions
  3. add chapters (source chapters if present, otherwise one per source file)
  4. add cover art and tags
  5. verify: AAC, duration == decoded source duration, chapter count matches, no untitled chapters
  6. deliver into the library as "<name>.partial", then rename

Safety
  - Source files are only ever READ.
  - Output is only written inside LIBRARY; temp files only inside WORK/tmp.
  - The only deletion is remove_temp_dir(), which refuses any path outside WORK/tmp.
  - A book that fails any check is recorded as failed and nothing is delivered.

Progress is stored in build_state.db, so the run can be stopped and resumed.
"""
import argparse
import json
import os
import re
import shutil
import sqlite3
import subprocess
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor, as_completed

from mutagen.mp4 import MP4, MP4Cover, MP4FreeForm

from config import TMP, PLAN, BUILD_DB, LIBRARY, WORK, STAGE

NO_CONSOLE_WINDOW = 0x08000000 if os.name == "nt" else 0    # Windows-only flag (worker.py also runs on macOS/Linux)
COPYABLE_EXTENSIONS = {".m4b", ".m4a", ".mp4", ".aac"}
DURATION_TOLERANCE = 0.005        # output may differ from the decoded source by 0.5% (min 3 s)
READ_CHUNK = 1 << 20              # 1 MiB of PCM per pipe read
STOP_FILE = os.path.join(WORK, "STOP")   # create this file to stop starting new books (running ones finish)


# ================================================================ small helpers

def is_inside(path, root):
    """True if path is root itself or somewhere below it (works across drives: C: vs F: is simply False)."""
    path = os.path.normcase(os.path.abspath(path))
    root = os.path.normcase(os.path.abspath(root))
    return path == root or path.startswith(root.rstrip("\\/") + os.sep)


def remove_temp_dir(path):
    """Delete a temp folder - but ONLY if it lives inside WORK/tmp. Anything else is refused."""
    if not is_inside(path, TMP) or os.path.normcase(os.path.abspath(path)) == os.path.normcase(os.path.abspath(TMP)):
        raise RuntimeError(f"refusing to delete outside the temp area: {path}")
    shutil.rmtree(path, ignore_errors=True)


def run(cmd):
    return subprocess.run(cmd, capture_output=True, creationflags=NO_CONSOLE_WINDOW)


def emit_progress(callback, phase, **details):
    """Optional per-build observer; no shared callback or global progress state."""
    if callback is not None:
        callback(dict(phase=phase, **details))


def ffprobe(path):
    result = run(["ffprobe", "-v", "error", "-print_format", "json",
                  "-show_format", "-show_streams", "-show_chapters", path])
    return json.loads(result.stdout.decode("utf-8", "replace") or "{}")


def audio_stream(probe):
    return next((s for s in probe.get("streams", []) if s.get("codec_type") == "audio"), None)


def has_embedded_cover(probe):
    return any(s.get("codec_type") == "video"
               and ((s.get("disposition") or {}).get("attached_pic") or s.get("codec_name") in ("mjpeg", "png"))
               for s in probe.get("streams", []))


def duration_of(probe):
    return float(probe.get("format", {}).get("duration") or 0)


def packet_seconds(path):
    """Exact length of the first audio stream, from its packets (read without decoding, so it is fast).
    Header durations (duration_of, and the plan's src_hours) can be far off for VBR MP3s without a Xing
    header. Returns None if ffmpeg cannot read the packets."""
    result = run(["ffmpeg", "-hide_banner", "-nostats", "-stats_period", "100000", "-stats", "-i", path,
                  "-map", "0:a:0", "-c", "copy", "-f", "null", "-"])
    times = re.findall(r"time=(\d+):(\d+):(\d+\.\d+)", stderr_text(result, limit=100000))
    if result.returncode != 0 or not times:
        return None
    hours, minutes, seconds = times[-1]
    return int(hours) * 3600 + int(minutes) * 60 + float(seconds)


def stderr_text(result_or_bytes, limit=1500):
    raw = result_or_bytes if isinstance(result_or_bytes, bytes) else result_or_bytes.stderr
    return (raw or b"").decode("utf-8", "replace").strip()[-limit:]


# ================================================================ build order + staging SSD

ENCODE_EXTENSIONS = {".mp3", ".ogg", ".flac", ".wma", ".wav", ".opus"}


def needs_encoding(item):
    return any(os.path.splitext(f)[1].lower() in ENCODE_EXTENSIONS for f in item["files"])


def local_order(plan):
    """This PC builds the biggest books first."""
    return sorted(plan, key=lambda p: -p.get("est_bytes", 0))


def remote_order(plan):
    """Remote workers get MP3/OGG/... books (CPU work, small downloads) smallest first; copy-only books last."""
    return sorted(plan, key=lambda p: (not needs_encoding(p), p.get("est_bytes", 0)))


def staged_name(n, source_path):
    return f"{n:04d}{os.path.splitext(source_path)[1].lower()}"


def staged_copy(item):
    """Paths of this book's source files on the staging SSD (made by stage.py), or None if the book is not
    completely staged. 'complete.json' is written only after every file was copied and size-checked.
    The staged files are numbered 0000, 0001, ... in the order the plan had WHEN THEY WERE COPIED, so the copy is
    only used if that file list is exactly the plan's current one (after the plan is re-sorted it no longer is)."""
    folder = os.path.join(STAGE, item["id"])
    marker = os.path.join(folder, "complete.json")
    if not os.path.exists(marker):
        return None
    try:
        with open(marker, encoding="utf-8") as fh:
            staged = json.load(fh)
        if staged.get("files") != item["files"]:
            return None
        sizes = staged["sizes"]
        files = [os.path.join(folder, staged_name(n, f)) for n, f in enumerate(item["files"])]
        if len(sizes) == len(files) and all(os.path.getsize(f) == s for f, s in zip(files, sizes)):
            return files
    except (OSError, ValueError, KeyError):
        pass
    return None


# ================================================================ build state (resumable)

state_lock = threading.Lock()

def open_state_db():
    con = sqlite3.connect(BUILD_DB, timeout=60)
    con.execute("CREATE TABLE IF NOT EXISTS builds(id TEXT PRIMARY KEY, status TEXT, out TEXT, info TEXT, ts REAL)")
    return con


def set_state(book_id, status, out=None, info=None):
    with state_lock:
        con = open_state_db()
        con.execute("INSERT OR REPLACE INTO builds VALUES(?,?,?,?,?)",
                    (book_id, status, out, json.dumps(info, ensure_ascii=False) if info is not None else None, time.time()))
        con.commit()
        con.close()


def claim(book_id, worker, allow_failed=False, allow_done=False):
    """Atomically mark a book 'running' for this worker. Returns False if it is already done, failed
    (unless allowed), skipped, or being built by someone else - so local and remote workers never build the
    same book. 'skipped' is set by hand for books left out on purpose (e.g. a second copy of a built book)."""
    with state_lock:
        con = sqlite3.connect(BUILD_DB, timeout=60, isolation_level=None)
        try:
            con.execute("BEGIN IMMEDIATE")              # lock the db for the read-then-write
            row = con.execute("SELECT status FROM builds WHERE id = ?", (book_id,)).fetchone()
            status = row[0] if row else None
            taken = (status in ("running", "skipped")
                     or (status == "done" and not allow_done)
                     or (status == "failed" and not allow_failed))
            if not taken:
                con.execute("INSERT OR REPLACE INTO builds VALUES(?,?,?,?,?)",
                            (book_id, "running", None, json.dumps({"worker": worker}), time.time()))
            con.execute("COMMIT")
            return not taken
        finally:
            con.close()


def release_claims(worker_prefix):
    """Forget 'running' marks left behind by a stopped run of this worker (the books become pending again).
    Only state rows are removed - no files. Rows without a worker name come from the old local build."""
    with state_lock:
        con = open_state_db()
        rows = con.execute("SELECT id, info FROM builds WHERE status = 'running'").fetchall()
        released = [book_id for book_id, info in rows
                    if (json.loads(info).get("worker", "") if info else "local").startswith(worker_prefix)]
        con.executemany("DELETE FROM builds WHERE id = ? AND status = 'running'", [(i,) for i in released])
        con.commit()
        con.close()
    return released


# ================================================================ chapters

def chapter_names_from_tags(probes):
    """Use each file's title tag as its chapter name only if every file has one and they are all different."""
    titles = [(p.get("format", {}).get("tags") or {}).get("title") for p in probes]
    if len(titles) > 1 and all(titles) and len(set(titles)) == len(titles):
        return [t.strip() for t in titles]
    return None


def chapter_name_from_filename(path, number):
    stem = os.path.splitext(os.path.basename(path))[0].replace("_", " ").strip()
    return stem or f"Chapter {number:02d}"


def chapters_for_file(probe, start, end, fallback_name, chapters_so_far):
    """The file's own embedded chapters (shifted to its position in the book), or one chapter for the whole file."""
    own = probe.get("chapters") or []
    if not own:
        return [[start, end, fallback_name]]
    result = []
    for c in own:
        name = (c.get("tags") or {}).get("title") or f"Chapter {chapters_so_far + len(result) + 1:02d}"
        result.append([start + float(c["start_time"]), min(end, start + float(c["end_time"])), name])
    return result


def tidy_chapters(chapters):
    if len(chapters) > 1 and len({c[2] for c in chapters}) == 1:   # all the same name -> number them
        for i, c in enumerate(chapters):
            c[2] = f"Chapter {i + 1:02d}"
    return [c for c in chapters if c[1] - c[0] > 0.05]               # drop zero-length chapters


def write_ffmetadata(chapters, path):
    def escape(text):
        return re.sub(r"([=;#\\\n])", r"\\\1", text)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(";FFMETADATA1\n")
        for start, end, name in chapters:
            fh.write(f"[CHAPTER]\nTIMEBASE=1/1000\nSTART={round(start * 1000)}\nEND={round(end * 1000)}\ntitle={escape(name)}\n")


# ================================================================ audio: remux or encode

def can_remux(files, probes):
    streams = [audio_stream(p) for p in probes]
    return ({s["codec_name"] for s in streams} == {"aac"}
            and len({s.get("sample_rate") for s in streams}) == 1
            and len({s.get("channels") for s in streams}) == 1
            and {os.path.splitext(f)[1].lower() for f in files} <= COPYABLE_EXTENSIONS)


def remux_aac(files, probes, out_audio, workdir, names):
    """Lossless: join the AAC streams without re-encoding."""
    if len(files) == 1:
        source = ["-i", files[0]]
    else:
        list_file = os.path.join(workdir, "list.txt")
        with open(list_file, "w", encoding="utf-8") as fh:
            for f in files:
                fh.write("file '" + f.replace("'", "'\\''") + "'\n")
        source = ["-f", "concat", "-safe", "0", "-i", list_file]
    result = run(["ffmpeg", "-y", "-v", "error", *source, "-map", "0:a:0", "-c:a", "copy",
                  "-map_metadata", "-1", "-map_chapters", "-1", "-movflags", "+faststart", out_audio])
    if result.returncode != 0:
        raise RuntimeError("remux failed: " + stderr_text(result))

    chapters, position = [], 0.0
    for i, (f, p) in enumerate(zip(files, probes)):
        length = duration_of(p)
        chapters += chapters_for_file(p, position, position + length, names[i], len(chapters))
        position += length
    return chapters, position


def encode_settings(probes):
    """Pick sample rate, channels and AAC bitrate that preserve the source quality."""
    weight_by_rate, channels, bitrate_x_time, total = {}, [], 0.0, 0.0
    for p in probes:
        s = audio_stream(p)
        length = duration_of(p)
        rate = int(s.get("sample_rate") or 44100)
        weight_by_rate[rate] = weight_by_rate.get(rate, 0) + length
        channels.append(int(s.get("channels") or 2))
        bitrate_x_time += int(s.get("bit_rate") or p["format"].get("bit_rate") or 0) * length
        total += length
    sample_rate = min(max(weight_by_rate, key=weight_by_rate.get), 48000)   # most-used rate, max 48 kHz
    channel_count = min(max(channels), 2)
    source_bitrate = bitrate_x_time / total if total and bitrate_x_time else 128000

    if channel_count == 1:
        bitrate = min(max(source_bitrate, 32000), 96000)
    else:
        bitrate = min(max(source_bitrate, 64000), 160000 if source_bitrate >= 256000 else 128000)
    bitrate = int(round(bitrate / 16000) * 16000) or 64000
    if sample_rate <= 24000:                       # AAC-LC can't use high bitrates at low sample rates
        bitrate = min(bitrate, 64000 if channel_count == 1 else 96000)
    return sample_rate, channel_count, bitrate


def encode_to_aac(files, probes, out_audio, names, log, progress_callback=None):
    """Decode each file to PCM and feed them all, in order, into one AAC encoder."""
    sample_rate, channel_count, bitrate = encode_settings(probes)
    bytes_per_second = 2 * channel_count * sample_rate           # 16-bit PCM
    estimated_seconds = sum(duration_of(probe) for probe in probes)
    last_progress = time.monotonic()

    encoder = subprocess.Popen(
        ["ffmpeg", "-y", "-v", "error", "-f", "s16le", "-ar", str(sample_rate), "-ac", str(channel_count), "-i", "pipe:0",
         "-c:a", "aac", "-b:a", str(bitrate), "-movflags", "+faststart", out_audio],
        stdin=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=NO_CONSOLE_WINDOW)
    encoder_errors = []
    threading.Thread(target=lambda: encoder_errors.append(encoder.stderr.read()), daemon=True).start()

    chapters, written, decoder = [], 0, None
    try:
        for i, (f, p) in enumerate(zip(files, probes)):
            decoder = subprocess.Popen(
                ["ffmpeg", "-v", "error", "-i", f, "-map", "0:a:0", "-f", "s16le",
                 "-ar", str(sample_rate), "-ac", str(channel_count), "pipe:1"],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=NO_CONSOLE_WINDOW)
            decoder_errors = []
            reader = threading.Thread(target=lambda: decoder_errors.append(decoder.stderr.read()), daemon=True)
            reader.start()

            file_start = written
            while chunk := decoder.stdout.read(READ_CHUNK):
                encoder.stdin.write(chunk)
                written += len(chunk)
                now = time.monotonic()
                if now - last_progress >= 1.0:
                    done = written / bytes_per_second
                    emit_progress(progress_callback, 'CONVERTING_M4B', done_seconds=done,
                                  total_seconds=estimated_seconds, percent=min(99.9, 100*done/estimated_seconds) if estimated_seconds else None,
                                  estimate=True, current_file=os.path.basename(f), source_index=i+1,
                                  source_files=len(files), chapter_count=len(chapters), mode='encode')
                    last_progress = now
            decoder.wait()
            reader.join()

            warnings = stderr_text(decoder_errors[0] if decoder_errors else b"", 800)
            if decoder.returncode != 0 or written == file_start:
                raise RuntimeError(f"could not decode {f}: {warnings}")
            if warnings:
                log.append(f"decode warnings in {os.path.basename(f)}: {warnings[:300]}")

            start, end = file_start / bytes_per_second, written / bytes_per_second
            reported = duration_of(p)
            if reported and abs((end - start) - reported) > max(5, 0.03 * reported):
                log.append(f"length differs from probe in {os.path.basename(f)}: probe {reported:.1f}s, decoded {end - start:.1f}s")
            chapters += chapters_for_file(p, start, end, names[i], len(chapters))
            emit_progress(progress_callback, 'CONVERTING_M4B', done_seconds=end,
                          total_seconds=estimated_seconds, percent=min(99.9, 100*end/estimated_seconds) if estimated_seconds else None,
                          estimate=True, current_file=os.path.basename(f), source_index=i+1,
                          source_files=len(files), chapter_count=len(chapters), mode='encode')
        encoder.stdin.close()
    except BaseException:
        encoder.kill()
        encoder.wait()
        if decoder is not None and decoder.poll() is None:
            decoder.kill()
            decoder.wait()
        raise
    encoder.wait()
    if encoder.returncode != 0:
        raise RuntimeError("encode failed: " + stderr_text(encoder_errors[0] if encoder_errors else b""))
    return chapters, written / bytes_per_second, dict(sr=sample_rate, ch=channel_count, br=bitrate)


# ================================================================ cover + tags

def prepare_cover(item, files, probes, workdir):
    """Cover image file from the plan (folder image), else the first embedded artwork."""
    source = item.get("cover")
    if source and os.path.exists(source):
        ext = os.path.splitext(source)[1].lower()
        target = os.path.join(workdir, "cover.png" if ext == ".png" else "cover.jpg")
        if ext in (".jpg", ".jpeg", ".png"):
            shutil.copyfile(source, target)
            return target
        if run(["ffmpeg", "-y", "-v", "error", "-i", source, target]).returncode == 0:
            return target
    for f, p in zip(files, probes):
        if has_embedded_cover(p):
            target = os.path.join(workdir, "cover.jpg")
            result = run(["ffmpeg", "-y", "-v", "error", "-i", f, "-map", "0:v:0", "-frames:v", "1",
                          "-c:v", "mjpeg", "-q:v", "2", target])
            if result.returncode == 0 and os.path.exists(target) and os.path.getsize(target) > 1000:
                return target
    return None


def freeform(text):
    return [MP4FreeForm(str(text).encode("utf-8"))]


def write_tags(m4b_path, meta, cover):
    """Standard audiobook tags. Narrator goes in 'composer' (read as narrator by Audiobookshelf and
    Smart AudioBook Player), in a NARRATOR tag and in the comment."""
    mp4 = MP4(m4b_path)
    if mp4.tags is None:
        mp4.add_tags()
    tags = mp4.tags
    tags["\xa9nam"] = [meta["title"]]
    tags["\xa9alb"] = [meta["title"]]
    tags["\xa9ART"] = [meta["author"]]
    tags["aART"] = [meta["author"]]
    tags["\xa9gen"] = [meta.get("genre") or "Audiobook"]
    tags["stik"] = [2]                                           # media kind: audiobook
    if meta.get("narrator"):
        tags["\xa9wrt"] = [meta["narrator"]]
        tags["----:com.apple.iTunes:NARRATOR"] = freeform(meta["narrator"])
        tags["\xa9cmt"] = [f"Narrated by {meta['narrator']}"]
    if meta.get("year"):
        tags["\xa9day"] = [str(meta["year"])]
    if meta.get("series"):
        index = meta.get("series_index")
        tags["\xa9grp"] = [meta["series"] + (f" #{index}" if index not in (None, "") else "")]
        tags["----:com.apple.iTunes:SERIES"] = freeform(meta["series"])
        if index not in (None, ""):
            tags["----:com.apple.iTunes:SERIES-PART"] = freeform(index)
    if meta.get("language"):
        tags["----:com.apple.iTunes:LANGUAGE"] = freeform(meta["language"])
    if meta.get("description"):
        tags["desc"] = [meta["description"][:250]]
        tags["ldes"] = [meta["description"]]
    if cover:
        with open(cover, "rb") as fh:
            image_format = MP4Cover.FORMAT_PNG if cover.endswith(".png") else MP4Cover.FORMAT_JPEG
            tags["covr"] = [MP4Cover(fh.read(), imageformat=image_format)]
    mp4.save()


# ================================================================ verify + deliver

def verify(m4b_path, expected_seconds, expected_chapters):
    probe = ffprobe(m4b_path)
    stream = audio_stream(probe)
    actual = duration_of(probe)
    chapters = probe.get("chapters") or []
    problems = []
    if not stream or stream.get("codec_name") != "aac":
        problems.append("output is not AAC")
    if abs(actual - expected_seconds) > max(3.0, DURATION_TOLERANCE * expected_seconds):
        problems.append(f"duration {actual:.1f}s but source is {expected_seconds:.1f}s")
    if len(chapters) != expected_chapters:
        problems.append(f"{len(chapters)} chapters but expected {expected_chapters}")
    untitled = sum(1 for c in chapters if not ((c.get("tags") or {}).get("title") or "").strip())
    if untitled:
        problems.append(f"{untitled} chapters have no title")
    if problems:
        raise RuntimeError("VERIFY FAILED: " + "; ".join(problems))
    return actual, len(chapters)


def deliver(m4b_path, cover, item, log):
    out_dir = os.path.abspath(item["out_dir"])
    if not is_inside(out_dir, LIBRARY) and not item.get("allow_outside_library"):
        raise RuntimeError(f"refusing to write outside the library: {out_dir}")
    os.makedirs(out_dir, exist_ok=True)
    destination = os.path.join(out_dir, item["out_name"])
    partial = destination + ".partial"
    shutil.copyfile(m4b_path, partial)
    if os.path.getsize(partial) != os.path.getsize(m4b_path):
        raise RuntimeError("copy to library is incomplete (size mismatch)")
    os.replace(partial, destination)
    if cover:
        shutil.copyfile(cover, os.path.join(out_dir, "cover" + os.path.splitext(cover)[1]))
    for extra in item.get("extras", []):                       # companion PDFs
        try:
            shutil.copyfile(extra, os.path.join(out_dir, os.path.basename(extra)))
        except OSError as ex:
            log.append(f"could not copy extra {extra}: {ex}")
    return destination


# ================================================================ one book

def make_book(item, workdir, progress_callback=None):
    """Make and verify the finished .m4b inside workdir (nothing is delivered here).
    Returns (book_path, cover_path_or_None, info). Used by build() and by worker.py on other computers."""
    log = []
    files = item["files"]
    emit_progress(progress_callback, 'CONVERTING_M4B', done_seconds=0, total_seconds=0,
                  percent=None, estimate=True, step='Probing source files', source_files=len(files))

    probes = [ffprobe(f) for f in files]
    for f, p in zip(files, probes):
        if not audio_stream(p):
            raise RuntimeError(f"unreadable / no audio: {f}")
    original_names = item.get("source_names") or files          # workers store sources under short names
    names = chapter_names_from_tags(probes) or [chapter_name_from_filename(f, i + 1) for i, f in enumerate(original_names)]
    estimated_seconds = sum(duration_of(probe) for probe in probes)
    emit_progress(progress_callback, 'CONVERTING_M4B', done_seconds=0, total_seconds=estimated_seconds,
                  percent=0, estimate=True, step='Preparing audio', source_files=len(files))

    audio = os.path.join(workdir, "audio.m4a")
    if can_remux(files, probes) and not item.get("force_encode"):
        chapters, expected_seconds = remux_aac(files, probes, audio, workdir, names)
        mode, settings = "copy", None
    else:
        chapters, expected_seconds, settings = encode_to_aac(files, probes, audio, names, log, progress_callback)
        mode = "encode"

    chapters = tidy_chapters(chapters)
    emit_progress(progress_callback, 'CONVERTING_M4B', done_seconds=expected_seconds, total_seconds=expected_seconds,
                  percent=100, estimate=False, step='Audio complete; adding chapters and tags',
                  chapter_count=len(chapters), mode=mode)
    metadata_file = os.path.join(workdir, "chapters.txt")
    write_ffmetadata(chapters, metadata_file)
    book = os.path.join(workdir, "book.m4b")
    # Note: "-map_metadata -1" would also wipe the chapter titles in ffmpeg 8, so metadata comes from the chapters file.
    result = run(["ffmpeg", "-y", "-v", "error", "-i", audio, "-f", "ffmetadata", "-i", metadata_file,
                  "-map", "0:a", "-map_metadata", "1", "-map_chapters", "1", "-c", "copy",
                  "-movflags", "+faststart", "-f", "mp4", book])
    if result.returncode != 0:
        raise RuntimeError("adding chapters failed: " + stderr_text(result))

    cover = prepare_cover(item, files, probes, workdir)
    write_tags(book, item["meta"], cover)
    emit_progress(progress_callback, 'VALIDATING_M4B', done_seconds=0, total_seconds=expected_seconds,
                  percent=0, estimate=False, step='Checking AAC, duration and chapter titles', chapter_count=len(chapters), mode=mode)
    actual_seconds, chapter_count = verify(book, expected_seconds, len(chapters))
    emit_progress(progress_callback, 'VALIDATING_M4B', done_seconds=actual_seconds, total_seconds=expected_seconds,
                  percent=100, estimate=False, step='Temporary M4B checks passed', chapter_count=chapter_count, mode=mode)
    info = dict(mode=mode, settings=settings, duration=round(actual_seconds, 1), expected=round(expected_seconds, 1),
                chapters=chapter_count, files=len(files), size=os.path.getsize(book), cover=bool(cover), log=log,
                expected_seconds=expected_seconds, actual_seconds=actual_seconds,
                duration_basis='decoded_pcm' if mode == 'encode' else 'source_aac_container_timestamps',
                chapter_titles=[str(chapter[2]).strip() for chapter in chapters])
    return book, cover, info


def build(item, worker="local", progress_callback=None):
    workdir = os.path.join(TMP, item["id"])
    remove_temp_dir(workdir)                    # leftovers from an earlier failed attempt
    os.makedirs(workdir)
    staged = staged_copy(item)                  # read from the staging SSD when stage.py already copied it
    source_item = dict(item, files=staged, source_names=item["files"]) if staged else item
    book, cover, info = make_book(source_item, workdir, progress_callback)
    emit_progress(progress_callback, 'DELIVERING_M4B', done_seconds=0, total_seconds=info['expected_seconds'],
                  percent=0, estimate=False, step='Copying verified M4B into the final library',
                  chapter_count=info['chapters'], final_path=os.path.join(item['out_dir'], item['out_name']))
    destination = deliver(book, cover, item, info["log"])
    emit_progress(progress_callback, 'DELIVERING_M4B', done_seconds=info['expected_seconds'], total_seconds=info['expected_seconds'],
                  percent=100, estimate=False, step='Library copy complete; awaiting final-path validation',
                  chapter_count=info['chapters'], final_path=destination)
    info["worker"] = worker
    info["staged"] = bool(staged)
    remove_temp_dir(workdir)
    return destination, info


# ================================================================ main

def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--workers", type=int, default=6, help="books built in parallel")
    ap.add_argument("--only", nargs="*", help="build only these plan ids")
    ap.add_argument("--limit", type=int, help="build at most N books")
    ap.add_argument("--retry-failed", action="store_true", help="also retry books that failed before")
    ap.add_argument("--force", action="store_true", help="rebuild even if already done (use with --only)")
    ap.add_argument("--sample", type=int, help="build N books spread evenly over the plan (pilot run)")
    ap.add_argument("--plan", default=PLAN, help="plan file (default: WORK/plan.json)")
    args = ap.parse_args()

    with open(args.plan, encoding="utf-8") as fh:
        plan = json.load(fh)
    released = release_claims("local")          # 'running' marks left by an earlier, stopped local run
    if released:
        print(f"{len(released)} unfinished book(s) from the previous local run will be rebuilt", flush=True)
    if os.path.exists(STOP_FILE):
        print(f"note: {STOP_FILE} exists - delete it, otherwise no book will start", flush=True)
    con = open_state_db()
    status = dict(con.execute("SELECT id, status FROM builds"))
    con.close()

    todo = [p for p in plan
            if (not args.only or p["id"] in args.only)
            and (args.force or status.get(p["id"]) != "done")
            and (args.retry_failed or args.only or status.get(p["id"]) != "failed")
            and status.get(p["id"]) not in ("running", "skipped")]
    if args.sample:
        step = max(1, len(todo) // args.sample)
        todo = todo[::step][:args.sample]
    todo = local_order(todo)                               # biggest first: better use of workers
    if args.limit:
        todo = todo[:args.limit]
    print(f"building {len(todo)} books with {args.workers} workers", flush=True)

    worker = "local"
    allow_failed = bool(args.retry_failed or args.only)

    def build_one(item):
        if os.path.exists(STOP_FILE):
            return item, "not started", "stop file present"
        if not claim(item["id"], worker, allow_failed=allow_failed, allow_done=args.force):
            return item, "skipped", "already done or being built by another computer"
        try:
            destination, info = build(item, worker)
            set_state(item["id"], "done", destination, info)
            return item, "done", info["mode"]
        except Exception as ex:
            set_state(item["id"], "failed", None, dict(error=str(ex)[:3000], traceback=traceback.format_exc()[-2000:],
                                                       worker=worker))
            return item, "failed", str(ex)[:300]

    started = time.time()
    with ThreadPoolExecutor(args.workers) as pool:
        for n, future in enumerate(as_completed([pool.submit(build_one, p) for p in todo]), 1):
            item, outcome, detail = future.result()
            if outcome in ("done", "failed"):
                print(f"[{n}/{len(todo)} {int(time.time() - started)}s] {outcome.upper()} {item['out_name']} :: {detail}",
                      flush=True)
    if os.path.exists(STOP_FILE):
        print("stopped because of the stop file (finished books are kept; run again to continue)", flush=True)


if __name__ == "__main__":
    main()
