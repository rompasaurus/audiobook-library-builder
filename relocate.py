"""Move already-built books to the folder/file names in the current plan.json (after a naming change).

    python relocate.py            show what would move (dry run)
    python relocate.py --apply    do it

Only touches folders inside the library. Moves the .m4b, cover and extras of each book, then removes the
old folder and its parent folders - but only when they are completely EMPTY (os.rmdir refuses otherwise).
Every action is printed.
"""
import argparse
import json
import os
import shutil
import sqlite3

from config import PLAN, BUILD_DB, LIBRARY


def is_inside(path, root):
    path = os.path.normcase(os.path.abspath(path))
    root = os.path.normcase(os.path.abspath(root))
    return path.startswith(root.rstrip("\\/") + os.sep)


def remove_empty_folders_upwards(folder):
    """Remove folder, then its parents, while they are empty and inside the library."""
    while is_inside(folder, LIBRARY) and os.path.isdir(folder) and not os.listdir(folder):
        print(f"   removing empty folder: {folder}")
        os.rmdir(folder)                     # rmdir only ever deletes an EMPTY folder
        folder = os.path.dirname(folder)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true", help="actually move (default: dry run)")
    args = ap.parse_args()

    with open(PLAN, encoding="utf-8") as fh:
        plan = {p["id"]: p for p in json.load(fh)}
    con = sqlite3.connect(BUILD_DB)
    built = con.execute("SELECT id, out FROM builds WHERE status = 'done'").fetchall()

    moves = 0
    for book_id, old_file in built:
        item = plan.get(book_id)
        if not item or not old_file:
            continue
        new_file = os.path.join(item["out_dir"], item["out_name"])
        if os.path.normcase(old_file) == os.path.normcase(new_file):
            continue
        old_dir = os.path.dirname(old_file)
        if not (is_inside(old_dir, LIBRARY) and is_inside(item["out_dir"], LIBRARY)):
            print(f"SKIP (outside library): {old_file}")
            continue
        moves += 1
        print(f"{old_file}\n   -> {new_file}")
        if not args.apply:
            continue
        os.makedirs(item["out_dir"], exist_ok=True)
        for name in os.listdir(old_dir):     # the book file plus its cover / companion files (files only)
            source = os.path.join(old_dir, name)
            if not os.path.isfile(source):
                continue
            target = new_file if source == old_file else os.path.join(item["out_dir"], name)
            shutil.move(source, target)
        con.execute("UPDATE builds SET out = ? WHERE id = ?", (new_file, book_id))
        con.commit()
        remove_empty_folders_upwards(old_dir)

    print(f"\n{moves} book(s) {'moved' if args.apply else 'would move (dry run; use --apply)'}")


if __name__ == "__main__":
    main()
