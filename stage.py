"""Staging: copy upcoming books from the slow source HDD to a fast SSD, one file at a time, in build order.

    python stage.py [--remote-ahead-gb 80] [--local-ahead-gb 80] [--max-gb 300]

Why: with dozens of builds reading the HDD at once it spends its time seeking (~40 MB/s). One sequential
copier reads it at full speed, and builds/downloads then read the SSD, which handles many readers easily.

  - Keeps about --remote-ahead-gb of books staged for the remote workers (server.py order) and
    --local-ahead-gb for this PC's build.py (biggest first). Never uses more than --max-gb.
  - Each book goes to STAGE/<id>/0000.mp3, 0001.mp3, ... ; 'complete.json' (file sizes) is written last,
    so a half-copied book is never used. build.py and server.py use a staged copy only when complete.
  - When a book is done or failed, its staged copy is deleted. Deletion is only ever done by
    remove_staged(), which refuses any path that is not a book folder directly inside STAGE.
  - Source files are only read.
"""
import argparse
import json
import os
import shutil
import sqlite3
import time

import build
from config import STAGE, PLAN, BUILD_DB, longpath

CHUNK = 16 << 20            # 16 MiB reads: long sequential runs on the HDD
IDLE_WAIT = 20              # seconds between checks when nothing needs staging
GB = 1e9


def remove_staged(folder):
    """Delete one staged book folder - only if it is a direct child of STAGE."""
    parent = os.path.normcase(os.path.dirname(os.path.abspath(folder)))
    if parent != os.path.normcase(os.path.abspath(STAGE)):
        raise RuntimeError(f"refusing to delete outside the staging folder: {folder}")
    print(f"   removing staged copy {folder}", flush=True)
    shutil.rmtree(folder, ignore_errors=True)


def statuses():
    con = sqlite3.connect(BUILD_DB, timeout=60)
    rows = dict(con.execute("SELECT id, status FROM builds"))
    con.close()
    return rows


def folder_size(folder):
    return sum(e.stat().st_size for e in os.scandir(folder) if e.is_file())


def copy_file(source, target):
    partial = target + ".part"
    with open(longpath(source), "rb") as src, open(partial, "wb") as dst:
        shutil.copyfileobj(src, dst, CHUNK)
    os.replace(partial, target)


def stage_book(item):
    """Copy every source file of one book; write complete.json only when all sizes check out."""
    folder = os.path.join(STAGE, item["id"])
    os.makedirs(folder, exist_ok=True)
    started, total, sizes = time.time(), 0, []
    for n, source in enumerate(item["files"]):
        target = os.path.join(folder, build.staged_name(n, source))
        expected = os.path.getsize(longpath(source))
        if not (os.path.exists(target) and os.path.getsize(target) == expected):
            copy_file(source, target)
        if os.path.getsize(target) != expected:
            raise RuntimeError(f"size mismatch after copying {source}")
        sizes.append(expected)
        total += expected
    with open(os.path.join(folder, "complete.json"), "w", encoding="utf-8") as fh:
        json.dump({"sizes": sizes, "files": item["files"]}, fh, ensure_ascii=False)
    seconds = max(time.time() - started, 0.01)
    print(f"staged {item['out_name']}  ({total / 1e6:,.0f} MB, {total / 1e6 / seconds:,.0f} MB/s)", flush=True)


def clean_up(plan_by_id, status):
    """Remove staged copies of books that are finished (done / failed) or no longer in the plan."""
    for entry in os.scandir(STAGE):
        if entry.is_dir() and (entry.name not in plan_by_id or status.get(entry.name) in ("done", "failed")):
            remove_staged(entry.path)


def next_to_stage(order, status, staged_ids, ahead_bytes):
    """First not-yet-staged book within the next `ahead_bytes` of books this builder will take."""
    upcoming = 0
    for item in order:
        if status.get(item["id"]) in ("done", "running", "failed"):
            continue
        if item["id"] not in staged_ids:
            return item, upcoming
        upcoming += item.get("est_bytes", 0)
        if upcoming >= ahead_bytes:
            return None, upcoming
    return None, upcoming


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--remote-ahead-gb", type=float, default=80)
    ap.add_argument("--local-ahead-gb", type=float, default=80)
    ap.add_argument("--max-gb", type=float, default=300, help="never use more than this on the SSD")
    args = ap.parse_args()

    with open(PLAN, encoding="utf-8") as fh:
        plan = json.load(fh)
    plan_by_id = {p["id"]: p for p in plan}
    remote, local = build.remote_order(plan), build.local_order(plan)
    os.makedirs(STAGE, exist_ok=True)
    print(f"staging into {STAGE} (remote ahead {args.remote_ahead_gb} GB, local ahead {args.local_ahead_gb} GB, "
          f"max {args.max_gb} GB)", flush=True)

    # A staged copy made before the plan was changed (files re-sorted, added or removed) is out of date:
    # build.staged_copy() would ignore it anyway, so remove it and let it be staged again in the current order.
    for entry in os.scandir(STAGE):
        marker = os.path.join(entry.path, "complete.json")
        if entry.is_dir() and entry.name in plan_by_id and os.path.exists(marker):
            with open(marker, encoding="utf-8") as fh:
                staged_files = json.load(fh).get("files")
            if staged_files != plan_by_id[entry.name]["files"]:
                print(f"out of date (plan changed since it was staged): {plan_by_id[entry.name]['out_name']}", flush=True)
                remove_staged(entry.path)

    could_not_stage = set()                     # these are simply read from the HDD by the build
    while True:
        status = statuses()
        clean_up(plan_by_id, status)
        staged_ids = {e.name for e in os.scandir(STAGE)
                      if e.is_dir() and os.path.exists(os.path.join(e.path, "complete.json"))} | could_not_stage
        used = sum(folder_size(e.path) for e in os.scandir(STAGE) if e.is_dir())

        remote_item, remote_ahead = next_to_stage(remote, status, staged_ids, args.remote_ahead_gb * GB)
        local_item, local_ahead = next_to_stage(local, status, staged_ids, args.local_ahead_gb * GB)
        # serve whichever builder has less staged ahead of it
        candidates = sorted([c for c in ((remote_ahead, remote_item), (local_ahead, local_item)) if c[1]],
                            key=lambda c: c[0])
        item = candidates[0][1] if candidates else None

        free = shutil.disk_usage(STAGE).free
        if item is None or used + item.get("est_bytes", 0) > args.max_gb * GB or free < item.get("est_bytes", 0) + 20 * GB:
            time.sleep(IDLE_WAIT)
            continue
        try:
            stage_book(item)
        except Exception as ex:                 # the build simply reads the HDD for this book instead
            print(f"could not stage {item['out_name']} (it will be read from the HDD): {ex}", flush=True)
            could_not_stage.add(item["id"])
            remove_staged(os.path.join(STAGE, item["id"]))
            time.sleep(IDLE_WAIT)


if __name__ == "__main__":
    main()
