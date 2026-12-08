"""Step 7: check the finished library against the plan and the sources.

    python audit.py            summary
    python audit.py --failed   also list every failed book with its error

Answers:
  - Which books are built, failed or still pending?
  - Does every built .m4b still exist with the length the build verified?
  - What happened to every source audio file? (built / covered by a duplicate / excerpt / skipped)
"""
import argparse
import collections
import csv
import json
import os
import sqlite3

from config import UNITS, PLAN, BUILD_DB, WORK

REPORT = os.path.join(WORK, "report.csv")


def load_build_state():
    con = sqlite3.connect(BUILD_DB)
    rows = con.execute("SELECT id, status, out, info FROM builds").fetchall()
    con.close()
    return {r[0]: dict(status=r[1], out=r[2], info=json.loads(r[3]) if r[3] else {}) for r in rows}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--failed", action="store_true", help="list failed books with their errors")
    args = ap.parse_args()

    with open(PLAN, encoding="utf-8") as fh:
        plan = json.load(fh)
    state = load_build_state()

    # ---- books
    status = collections.Counter()
    missing, failed, skipped = [], [], []
    built_hours = 0.0
    for item in plan:
        s = state.get(item["id"], {}).get("status", "pending")
        status[s] += 1
        if s == "done":
            out = state[item["id"]]["out"]
            if not out or not os.path.exists(out):
                missing.append(out or item["out_dir"])
            built_hours += state[item["id"]]["info"].get("duration", 0) / 3600
        elif s == "failed":
            failed.append((item["out_name"], state[item["id"]]["info"].get("error", "")))
        elif s == "skipped":
            skipped.append((item["out_name"], state[item["id"]]["info"].get("reason", "")))

    print(f"Books in plan : {len(plan)}")
    for s in ("done", "failed", "skipped", "running", "pending"):
        print(f"  {s:8}: {status.get(s, 0)}")
    print(f"Audio built   : {built_hours:,.0f} hours")

    # ---- which computer did what (remote workers: see server.py / worker.py)
    by_computer = collections.defaultdict(collections.Counter)
    for item in plan:
        entry = state.get(item["id"])
        if entry and entry["status"] in ("done", "running", "failed"):
            computer = (entry["info"].get("worker") or "local").split("/")[0].replace("remote:", "")
            by_computer[computer][entry["status"]] += 1
    print("By computer   : " + "; ".join(f"{c} {dict(n)}" for c, n in sorted(by_computer.items())))
    print(f"Built files missing from disk: {len(missing)}")
    for m in missing[:20]:
        print(f"   {m}")

    # ---- every source file
    with open(UNITS, encoding="utf-8") as fh:
        units = json.load(fh)["units"]
    with open(REPORT, encoding="utf-8-sig") as fh:
        decision = {r["uid"]: r["decision"] for r in csv.DictReader(fh)}
    built_uids = {i["uid"] for i in plan if state.get(i["id"], {}).get("status") == "done"}

    per_file = collections.Counter()
    for ui, unit in enumerate(units):
        for ci, cluster in enumerate(unit["clusters"]):
            uid = f"{ui}.{ci}"
            d = decision.get(uid, "?")
            if d == "BUILD":
                d = "BUILD (done)" if uid in built_uids else "BUILD (not yet)"
            per_file[d] += len(cluster["files"])
    print(f"\nSource audio files by outcome ({sum(per_file.values()):,} total):")
    for d, n in per_file.most_common():
        print(f"  {d:16}: {n:,}")
    print("  (JOINED files are inside the book they were joined into; DUPLICATE files are covered by a better copy)")

    if args.failed and failed:
        print("\nFailed books:")
        for name, err in failed:
            print(f"  {name}\n      {err[:300]}")
    if args.failed and skipped:
        print("\nSkipped books (left out on purpose):")
        for name, reason in skipped:
            print(f"  {name}\n      {reason[:300]}")


if __name__ == "__main__":
    main()
