"""Job server: lets other computers on the tailnet build books (they run worker.py).
Run it on the PC that holds the sources and the library, next to (or instead of) build.py.

    python server.py [--host ADDRESS] [--port 8765]      (default address: this PC's Tailscale IP)

What a remote worker can do - and nothing else:
  - claim a book from plan.json (marked 'running' in build_state.db, exactly like a local build,
    so this PC's build.py and the workers never build the same book)
  - download that book's OWN source files and cover, addressed by number (no other path is reachable)
  - upload the finished .m4b and cover into WORK/tmp/remote/<id>/
  - report done/failed

On "done" this PC checks the uploaded book again (AAC, chapter count, all chapters titled, duration equals
what the worker decoded AND is close to the source length) and only then delivers it into LIBRARY with
build.deliver() - the same function local builds use. Remote workers never write to the library themselves.

Every request needs the token from WORK/remote_token.txt (created on first start) as header
"X-Token: ..." or "?token=...".
"""
import argparse
import json
import os
import re
import secrets
import shutil
import sqlite3
import threading
import time
import traceback
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs

import build
from config import WORK, TMP, PLAN, BUILD_DB

REPO = os.path.dirname(os.path.abspath(__file__))
# Files a worker may download (its program code and start scripts): name -> path in the repo
BUNDLE = {"build.py": "build.py", "config.py": "config.py", "worker.py": "worker.py",
          "run-worker-mac.sh": os.path.join("remote-scripts", "run-worker-mac.sh"),
          "run-worker-linux.sh": os.path.join("remote-scripts", "run-worker-linux.sh"),
          "run-worker-windows.ps1": os.path.join("remote-scripts", "run-worker-windows.ps1")}
TOKEN_FILE = os.path.join(WORK, "remote_token.txt")
UPLOADS = os.path.join(TMP, "remote")
STALE_AFTER = 30 * 60          # a remote claim without heartbeat for 30 min is given back
COPY_CHUNK = 4 << 20
BOOK_ID = re.compile(r"^[0-9a-f]{12}$")
UPLOAD_NAMES = {"book.m4b", "cover.jpg", "cover.png"}


def load_token():
    if not os.path.exists(TOKEN_FILE):
        with open(TOKEN_FILE, "w", encoding="utf-8") as fh:
            fh.write(secrets.token_urlsafe(24))
    with open(TOKEN_FILE, encoding="utf-8") as fh:
        return fh.read().strip()


with open(PLAN, encoding="utf-8") as fh:
    PLAN_ITEMS = json.load(fh)
PLAN_BY_ID = {p["id"]: p for p in PLAN_ITEMS}


# Remote workers take MP3/OGG/... books smallest first; this PC's build.py works from the biggest down.
REMOTE_ORDER = build.remote_order(PLAN_ITEMS)


def statuses():
    con = build.open_state_db()
    rows = con.execute("SELECT id, status, info, ts FROM builds").fetchall()
    con.close()
    return {r[0]: r for r in rows}


def release_stale_remote_claims():
    """Give back books whose remote worker stopped sending heartbeats (crashed, switched off, ...)."""
    now = time.time()
    for book_id, status, info, ts in statuses().values():
        worker = (json.loads(info).get("worker", "") if info else "")
        if status == "running" and worker.startswith("remote:") and now - (ts or 0) > STALE_AFTER:
            print(f"releasing stale claim {book_id} from {worker}", flush=True)
            with build.state_lock:
                con = build.open_state_db()
                con.execute("DELETE FROM builds WHERE id = ? AND status = 'running'", (book_id,))
                con.commit()
                con.close()


def heartbeat(worker, book_ids):
    with build.state_lock:
        con = build.open_state_db()
        for book_id in book_ids:
            con.execute("UPDATE builds SET ts = ? WHERE id = ? AND status = 'running' AND info = ?",
                        (time.time(), book_id, json.dumps({"worker": worker})))
        con.commit()
        con.close()


def claimed_by(book_id, worker):
    row = statuses().get(book_id)
    return bool(row and row[1] == "running" and row[2] and json.loads(row[2]).get("worker") == worker)


claim_lock = threading.Lock()

def claim_next(worker):
    """Next book for a remote worker: books already on the staging SSD first (fast to serve, no HDD seeking),
    otherwise the next one in remote order."""
    with claim_lock:
        release_stale_remote_claims()
        current = statuses()
        available = [item for item in REMOTE_ORDER
                     if not (current.get(item["id"])
                             and current[item["id"]][1] in ("done", "running", "failed", "skipped"))]
        staged = [item for item in available if build.staged_copy(item)]
        for item in staged + available:
            if build.claim(item["id"], worker):
                return item
    return None


def item_for_worker(item):
    """The plan item as a worker sees it: source files by number + name + size, never as paths on this PC."""
    readable = build.staged_copy(item) or item["files"]           # sizes from the SSD copy when staged (same bytes)
    names = item.get("source_names") or item["files"]               # original names (chapter titles)
    files = [{"n": n, "name": os.path.basename(name), "size": os.path.getsize(path)}
             for n, (name, path) in enumerate(zip(names, readable))]
    cover = item.get("cover")
    return dict(id=item["id"], out_name=item["out_name"], meta=item["meta"], files=files,
                cover=os.path.basename(cover) if cover and os.path.exists(cover) else None,
                force_encode=item.get("force_encode", False), src_hours=item.get("src_hours"))


def check_uploaded_book(item, book, reported):
    """Second, independent check on this PC before anything enters the library."""
    probe = build.ffprobe(book)
    stream = build.audio_stream(probe)
    actual = build.duration_of(probe)
    chapters = probe.get("chapters") or []
    source_seconds = (item.get("src_hours") or 0) * 3600
    problems = []
    if not stream or stream.get("codec_name") != "aac":
        problems.append("uploaded file is not AAC")
    if abs(actual - reported["expected"]) > max(3.0, build.DURATION_TOLERANCE * reported["expected"]):
        problems.append(f"uploaded duration {actual:.1f}s but worker decoded {reported['expected']:.1f}s")
    if source_seconds and abs(actual - source_seconds) > max(120, 0.10 * source_seconds):
        # src_hours comes from file headers, which can be far off for VBR MP3s. Measure the sources exactly
        # (packet count) and accept the book if it matches that within 2%.
        lengths = [build.packet_seconds(f) for f in (build.staged_copy(item) or item["files"])]
        measured = sum(lengths) if None not in lengths else None
        if measured is None or abs(actual - measured) > max(30, 0.02 * measured):
            problems.append(f"uploaded duration {actual:.1f}s is far from the source length {source_seconds:.0f}s"
                            + (f" (measured from packets: {measured:.0f}s)" if measured else
                               " (some source files could not be measured)"))
        else:
            reported.setdefault("log", []).append(
                f"header estimate {source_seconds:.0f}s was wrong; sources measured {measured:.0f}s, book {actual:.0f}s")
    if len(chapters) != reported["chapters"]:
        problems.append(f"{len(chapters)} chapters but worker reported {reported['chapters']}")
    if any(not ((c.get("tags") or {}).get("title") or "").strip() for c in chapters):
        problems.append("untitled chapters")
    if problems:
        raise RuntimeError("SERVER CHECK FAILED: " + "; ".join(problems))
    return actual


def finish_remote_book(book_id, worker, info):
    item = PLAN_BY_ID[book_id]
    folder = os.path.join(UPLOADS, book_id)
    book = os.path.join(folder, "book.m4b")
    cover = next((os.path.join(folder, n) for n in ("cover.jpg", "cover.png") if os.path.exists(os.path.join(folder, n))), None)
    try:
        if not os.path.exists(book) or os.path.getsize(book) != info.get("size"):
            raise RuntimeError("uploaded book is missing or incomplete")
        check_uploaded_book(item, book, info)
        destination = build.deliver(book, cover, item, info.setdefault("log", []))
        info["worker"] = worker
        build.set_state(book_id, "done", destination, info)
        print(f"DONE (remote {worker}) {item['out_name']} :: {info.get('mode')}", flush=True)
        return {"ok": True, "destination": destination}
    except Exception as ex:
        build.set_state(book_id, "failed", None, dict(error=str(ex)[:3000], worker=worker,
                                                      traceback=traceback.format_exc()[-2000:]))
        print(f"FAILED (remote {worker}) {item['out_name']} :: {str(ex)[:300]}", flush=True)
        return {"ok": False, "error": str(ex)[:1000]}
    finally:
        build.remove_temp_dir(folder)


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    token = None

    def log_message(self, fmt, *args):          # keep the console readable: only our own prints
        pass

    # ---- helpers
    def authorised(self):
        query = parse_qs(urlparse(self.path).query)
        given = self.headers.get("X-Token") or (query.get("token") or [""])[0]
        if secrets.compare_digest(given, self.token):
            return True
        self.reply_json({"error": "bad token"}, 403)
        return False

    def reply_json(self, data, code=200):
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def reply_file(self, path):
        size = os.path.getsize(path)
        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(size))
        self.end_headers()
        with open(path, "rb") as fh:
            shutil.copyfileobj(fh, self.wfile, COPY_CHUNK)

    def read_json(self):
        length = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(length) or b"{}")

    def parts(self):
        return [p for p in urlparse(self.path).path.split("/") if p]

    def book_id_ok(self, book_id):
        if BOOK_ID.match(book_id) and book_id in PLAN_BY_ID:
            return True
        self.reply_json({"error": "unknown book"}, 404)
        return False

    # ---- GET: program bundle, source files, cover
    def do_GET(self):
        if not self.authorised():
            return
        p = self.parts()
        try:
            if len(p) == 2 and p[0] == "bundle" and p[1] in BUNDLE:
                return self.reply_file(os.path.join(REPO, BUNDLE[p[1]]))
            if len(p) == 3 and p[0] == "file" and self.book_id_ok(p[1]):
                item = PLAN_BY_ID[p[1]]
                files = build.staged_copy(item) or item["files"]      # staging SSD if staged, else the HDD
                n = int(p[2])
                if 0 <= n < len(files):
                    return self.reply_file(files[n])
            if len(p) == 2 and p[0] == "cover" and self.book_id_ok(p[1]):
                cover = PLAN_BY_ID[p[1]].get("cover")
                if cover and os.path.exists(cover):
                    return self.reply_file(cover)
            self.reply_json({"error": "not found"}, 404)
        except (ConnectionError, OSError) as ex:
            print(f"transfer aborted {self.path.split('?')[0]}: {ex}", flush=True)

    # ---- PUT: upload finished book / cover into WORK/tmp/remote/<id>/
    def do_PUT(self):
        if not self.authorised():
            return
        p = self.parts()
        if not (len(p) == 3 and p[0] == "upload" and p[2] in UPLOAD_NAMES and self.book_id_ok(p[1])):
            return self.reply_json({"error": "bad upload"}, 400)
        worker = self.headers.get("X-Worker", "")
        if not claimed_by(p[1], worker):
            return self.reply_json({"error": "book is not claimed by this worker"}, 409)
        folder = os.path.join(UPLOADS, p[1])
        os.makedirs(folder, exist_ok=True)
        target = os.path.join(folder, p[2])
        remaining = int(self.headers.get("Content-Length") or 0)
        with open(target, "wb") as fh:
            while remaining > 0:
                chunk = self.rfile.read(min(COPY_CHUNK, remaining))
                if not chunk:
                    break
                fh.write(chunk)
                remaining -= len(chunk)
        self.reply_json({"ok": remaining == 0, "size": os.path.getsize(target)})

    # ---- POST: hello / claim / heartbeat / done / fail
    def do_POST(self):
        if not self.authorised():
            return
        p = self.parts()
        body = self.read_json()
        worker = "remote:" + re.sub(r"[^\w.-]", "_", str(body.get("worker", "unknown")))[:40]

        if p == ["hello"]:                       # a worker (re)started: its old unfinished claims are void
            released = build.release_claims(worker + "/")
            print(f"worker {worker} connected ({body.get('threads')} threads, {body.get('platform')}); "
                  f"released {len(released)} old claim(s)", flush=True)
            return self.reply_json({"ok": True, "released": len(released)})

        if p == ["claim"]:
            thread_name = worker + "/" + str(body.get("thread", 0))
            item = claim_next(thread_name)
            if item:
                print(f"claimed by {thread_name}: {item['out_name']} ({item.get('src_hours')} h)", flush=True)
            return self.reply_json({"item": item_for_worker(item), "worker": thread_name} if item else {"item": None})

        if p == ["heartbeat"]:
            heartbeat(body.get("thread_worker", ""), body.get("ids", []))
            return self.reply_json({"ok": True})

        if len(p) == 2 and p[0] in ("done", "fail") and self.book_id_ok(p[1]):
            thread_worker = body.get("thread_worker", "")
            if not claimed_by(p[1], thread_worker):
                return self.reply_json({"ok": False, "error": "book is not claimed by this worker"}, 409)
            if p[0] == "done":
                return self.reply_json(finish_remote_book(p[1], thread_worker, body.get("info") or {}))
            build.set_state(p[1], "failed", None, dict(error=str(body.get("error"))[:3000], worker=thread_worker,
                                                       traceback=str(body.get("traceback"))[-2000:]))
            build.remove_temp_dir(os.path.join(UPLOADS, p[1]))     # partial uploads, if any (inside WORK/tmp only)
            print(f"FAILED (remote {thread_worker}) {PLAN_BY_ID[p[1]]['out_name']} :: {str(body.get('error'))[:300]}",
                  flush=True)
            return self.reply_json({"ok": True})

        self.reply_json({"error": "unknown request"}, 404)


class QuietServer(ThreadingHTTPServer):
    def handle_error(self, request, client_address):
        """A client hanging up (worker stopped, network blip) is normal - one line instead of a traceback."""
        print(f"connection from {client_address[0]} ended abruptly", flush=True)


def tailscale_ip():
    """This PC's Tailscale IPv4 address, so only computers on the tailnet can reach the server."""
    try:
        result = build.run(["tailscale", "ip", "-4"])
        return result.stdout.decode().split()[0] if result.returncode == 0 and result.stdout.strip() else None
    except OSError:
        return None


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--host", help="address to listen on (default: this PC's Tailscale IP)")
    ap.add_argument("--port", type=int, default=8765)
    args = ap.parse_args()
    if not args.host:
        args.host = tailscale_ip()
        if not args.host:
            raise SystemExit("Tailscale IP not found (is Tailscale running?) - pass --host ADDRESS explicitly")
    Handler.token = load_token()
    os.makedirs(UPLOADS, exist_ok=True)
    server = QuietServer((args.host, args.port), Handler)
    server.daemon_threads = True
    print(f"job server on http://{args.host}:{args.port}  (token in {TOKEN_FILE})", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
