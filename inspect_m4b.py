"""Print a quick summary of one or more .m4b files: duration, audio format, chapters, tags.

    python inspect_m4b.py "path\\to\\book.m4b" ["another.m4b" ...]
    python inspect_m4b.py "path\\to\\folder"            (every .m4b below it)
"""
import json
import os
import subprocess
import sys


def m4b_files(paths):
    for path in paths:
        if os.path.isdir(path):
            for folder, _, names in os.walk(path):
                for name in sorted(names):
                    if name.lower().endswith(".m4b"):
                        yield os.path.join(folder, name)
        else:
            yield path


def summarize(path):
    out = subprocess.run(["ffprobe", "-v", "error", "-print_format", "json",
                          "-show_format", "-show_streams", "-show_chapters", path], capture_output=True)
    probe = json.loads(out.stdout or b"{}")
    fmt = probe.get("format", {})
    tags = {k.lower(): v for k, v in (fmt.get("tags") or {}).items()}
    audio = next((s for s in probe.get("streams", []) if s.get("codec_type") == "audio"), {})
    chapters = probe.get("chapters", [])
    hours = float(fmt.get("duration") or 0) / 3600

    print(path)
    print(f"  length   : {hours:.2f} h   ({audio.get('codec_name')}, {int(audio.get('bit_rate') or 0) // 1000} kbps, "
          f"{audio.get('sample_rate')} Hz, {audio.get('channels')} ch)")
    print(f"  title    : {tags.get('title')}")
    print(f"  author   : {tags.get('artist')}")
    print(f"  narrator : {tags.get('composer')}")
    print(f"  series   : {tags.get('grouping')}")
    print(f"  cover    : {'yes' if any(s.get('codec_type') == 'video' for s in probe.get('streams', [])) else 'no'}")
    print(f"  chapters : {len(chapters)}")
    for c in chapters[:3]:
        print(f"     {float(c['start_time']) / 60:7.1f} min  {(c.get('tags') or {}).get('title')}")
    if len(chapters) > 3:
        print(f"     ... last: {(chapters[-1].get('tags') or {}).get('title')}")
    print()


if __name__ == "__main__":
    for f in m4b_files(sys.argv[1:]):
        summarize(f)
