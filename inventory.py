"""Walk the audiobook source folders and record every file (path, size, ext) to a JSON lines file.
Read-only: never modifies sources."""
import os, json, sys, time

from config import SOURCES, INVENTORY as OUT, longpath

def short(p):
    return p[4:] if p.startswith("\\\\?\\") else p

def walk(root):
    stack = [root]
    while stack:
        d = stack.pop()
        try:
            with os.scandir(d) as it:
                for e in it:
                    try:
                        if e.is_dir(follow_symlinks=False):
                            stack.append(e.path)
                        elif e.is_file(follow_symlinks=False):
                            yield e.path, e.stat().st_size
                    except OSError as ex:
                        print("ERR", e.path, ex, file=sys.stderr)
        except OSError as ex:
            print("ERR", d, ex, file=sys.stderr)

t = time.time()
n = 0
with open(OUT, "w", encoding="utf-8") as f:
    for src in SOURCES:
        for p, s in walk(longpath(src)):
            p = short(p)
            ext = os.path.splitext(p)[1].lower()
            f.write(json.dumps({"src": src, "path": p, "size": s, "ext": ext}, ensure_ascii=False) + "\n")
            n += 1
            if n % 5000 == 0:
                print(n, "files", round(time.time() - t), "s", flush=True)
print("DONE", n, "files", round(time.time() - t), "s")
