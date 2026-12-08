"""Remote worker: builds books for the job server (server.py) on another computer's CPU.

    python worker.py --server http://SERVER-TAILSCALE-IP:8765 --token TOKEN [--threads N] [--name NAME] [--work DIR]

Needs: Python 3.10+, ffmpeg + ffprobe on PATH, and mutagen (pip install mutagen).

For each book it claims, it
  1. downloads the book's source files into its own temp folder (only these files are reachable on the server)
  2. builds and verifies the .m4b with the SAME code as the server (build.py is downloaded from the server
     at start, so every computer runs identical conversion code)
  3. uploads the book + cover; the server checks it again and delivers it into the library
  4. deletes its temp folders (only inside <work>/tmp - build.remove_temp_dir refuses anything else)

Stopping: Ctrl+C (unfinished books are handed back to the queue automatically), or create the file
<work>/STOP to let running books finish and then exit. Running ffmpeg processes get low CPU priority, so the
computer stays usable.
"""
import argparse
import json
import os
import platform
import shutil
import socket
import sys
import threading
import time
import traceback
import urllib.error
import urllib.request

DEFAULT_WORK = r"C:\abw" if os.name == "nt" else os.path.expanduser("~/abw")
HEARTBEAT_EVERY = 5 * 60
COPY_CHUNK = 4 << 20

server_url = token = worker_name = None
active = {}                       # thread number -> (thread_worker, book id), for heartbeats
active_lock = threading.Lock()
print_lock = threading.Lock()


def say(text):
    with print_lock:
        print(time.strftime("%H:%M:%S ") + text, flush=True)


# ================================================================ talking to the server

def request(path, data=None, method=None, headers=None, timeout=300):
    req = urllib.request.Request(server_url + path, data=data, method=method,
                                 headers={"X-Token": token, **(headers or {})})
    return urllib.request.urlopen(req, timeout=timeout)


def post(path, body, attempts=60):
    """POST json, retrying for up to ~1 hour if the server or network is temporarily away."""
    for attempt in range(attempts):
        try:
            with request(path, json.dumps(body).encode("utf-8"), "POST", {"Content-Type": "application/json"}) as r:
                return json.loads(r.read())
        except urllib.error.HTTPError as ex:              # the server answered with an error: don't retry
            try:
                return json.loads(ex.read())
            except ValueError:
                return {"error": f"HTTP {ex.code}"}
        except (urllib.error.URLError, OSError) as ex:
            say(f"server not reachable ({ex}); retrying in 60 s")
            time.sleep(60)
    raise RuntimeError("server not reachable for an hour")


def download(path, target, expected_size=None):
    for attempt in range(3):
        try:
            with request(path) as r, open(target, "wb") as fh:
                shutil.copyfileobj(r, fh, COPY_CHUNK)
            if expected_size is None or os.path.getsize(target) == expected_size:
                return
            say(f"download incomplete ({os.path.getsize(target)} of {expected_size} bytes), retrying")
        except (urllib.error.URLError, OSError) as ex:
            say(f"download error {ex}, retrying")
        time.sleep(10)
    raise RuntimeError(f"could not download {path}")


def upload(book_id, name, source, thread_worker):
    size = os.path.getsize(source)
    with open(source, "rb") as fh:
        with request(f"/upload/{book_id}/{name}", fh, "PUT",
                     {"Content-Length": str(size), "Content-Type": "application/octet-stream",
                      "X-Worker": thread_worker}, timeout=600) as r:
            reply = json.loads(r.read())
    if not reply.get("ok") or reply.get("size") != size:
        raise RuntimeError(f"upload of {name} failed: {reply}")


def send_heartbeats():
    while True:
        time.sleep(HEARTBEAT_EVERY)
        with active_lock:
            current = list(active.values())
        for thread_worker, book_id in current:
            try:
                post("/heartbeat", {"thread_worker": thread_worker, "ids": [book_id]}, attempts=1)
            except Exception:
                pass


# ================================================================ one book

def build_remote_book(build, item, thread_worker):
    book_id = item["id"]
    sources = os.path.join(build.TMP, book_id + "-src")
    workdir = os.path.join(build.TMP, book_id)
    try:
        for folder in (sources, workdir):
            build.remove_temp_dir(folder)
            os.makedirs(folder)

        # 1. download the sources under short numbered names; original names are kept for chapter titles
        local_files, original_names = [], []
        for f in item["files"]:
            ext = os.path.splitext(f["name"])[1]
            local = os.path.join(sources, f"{f['n']:04d}{ext}")
            download(f"/file/{book_id}/{f['n']}", local, f["size"])
            local_files.append(local)
            original_names.append(f["name"])
        cover = None
        if item.get("cover"):
            cover = os.path.join(sources, "cover" + os.path.splitext(item["cover"])[1].lower())
            download(f"/cover/{book_id}", cover)

        # 2. build + verify with the shared build.py code
        local_item = dict(item, files=local_files, source_names=original_names, cover=cover)
        book, cover_out, info = build.make_book(local_item, workdir)

        # 3. upload, then ask the server to check + deliver
        upload(book_id, "book.m4b", book, thread_worker)
        if cover_out:
            upload(book_id, "cover.png" if cover_out.endswith(".png") else "cover.jpg", cover_out, thread_worker)
        reply = post(f"/done/{book_id}", {"thread_worker": thread_worker, "info": info})
        if not reply.get("ok"):
            raise RuntimeError(f"server rejected the book: {reply.get('error')}")
        return info
    finally:
        build.remove_temp_dir(sources)
        build.remove_temp_dir(workdir)


def thread_loop(build, number, stop_file):
    while not os.path.exists(stop_file):
        reply = post("/claim", {"worker": worker_name, "thread": number})
        item = reply.get("item")
        if not item:
            say(f"[{number}] no more books in the queue - thread finished")
            return
        thread_worker = reply["worker"]
        with active_lock:
            active[number] = (thread_worker, item["id"])
        started = time.time()
        say(f"[{number}] building {item['out_name']} ({item.get('src_hours')} h, {len(item['files'])} files)")
        try:
            info = build_remote_book(build, item, thread_worker)
            say(f"[{number}] DONE {item['out_name']} :: {info['mode']} in {int(time.time() - started)} s")
        except Exception as ex:
            say(f"[{number}] FAILED {item['out_name']} :: {str(ex)[:300]}")
            post(f"/fail/{item['id']}", {"thread_worker": thread_worker, "error": str(ex)[:3000],
                                         "traceback": traceback.format_exc()[-2000:]})
        finally:
            with active_lock:
                active.pop(number, None)
    say(f"[{number}] stop file found - thread finished")


# ================================================================ start-up

def main():
    global server_url, token, worker_name
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--server", required=True, help="e.g. http://100.64.0.1:8765 (the server PC's Tailscale IP)")
    ap.add_argument("--token", required=True)
    ap.add_argument("--threads", type=int, default=max(1, (os.cpu_count() or 2) - 1), help="books built in parallel")
    ap.add_argument("--name", default=socket.gethostname().split(".")[0], help="worker name shown on the server")
    ap.add_argument("--work", default=DEFAULT_WORK, help=f"local work folder (default {DEFAULT_WORK})")
    args = ap.parse_args()
    server_url, token, worker_name = args.server.rstrip("/"), args.token, args.name

    for tool in ("ffmpeg", "ffprobe"):
        if not shutil.which(tool):
            sys.exit(f"{tool} not found on PATH - install ffmpeg first")
    try:
        import mutagen  # noqa: F401
    except ImportError:
        sys.exit("mutagen missing - run: python -m pip install mutagen")

    # Fetch the conversion code from the server so every computer runs the same version.
    code_dir = os.path.join(args.work, "code")
    os.makedirs(code_dir, exist_ok=True)
    for name in ("build.py", "config.py"):
        download(f"/bundle/{name}", os.path.join(code_dir, name))
    os.environ["ABW_WORK"] = args.work
    os.environ["ABW_LIBRARY"] = os.path.join(args.work, "not-used")   # workers never write to a library
    sys.path.insert(0, code_dir)
    import build

    # Low priority for every ffmpeg this worker starts, so the computer stays responsive.
    if os.name == "nt":
        build.NO_CONSOLE_WINDOW |= 0x00004000          # BELOW_NORMAL_PRIORITY_CLASS
    else:
        os.nice(10)

    reply = post("/hello", {"worker": worker_name, "threads": args.threads, "platform": platform.platform()})
    if not reply.get("ok"):
        sys.exit(f"server refused: {reply}")
    say(f"connected to {server_url} as '{worker_name}' with {args.threads} threads "
        f"(released {reply.get('released')} unfinished book(s) from an earlier run)")

    stop_file = os.path.join(args.work, "STOP")
    threading.Thread(target=send_heartbeats, daemon=True).start()
    threads = [threading.Thread(target=thread_loop, args=(build, n, stop_file), daemon=True) for n in range(args.threads)]
    for t in threads:
        t.start()
        time.sleep(2)                                   # stagger the first downloads
    try:
        while any(t.is_alive() for t in threads):
            time.sleep(5)
    except KeyboardInterrupt:
        say("stopping (unfinished books go back to the queue when this worker restarts or after 30 min)")
    say("worker finished")


if __name__ == "__main__":
    main()
