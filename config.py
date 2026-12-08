"""Shared paths. Override with environment variables if your layout differs."""
import os

# Folders scanned for audiobooks (read-only; never modified).
SOURCES = [p for p in os.environ.get("ABW_SOURCES", "").split(";") if p] or [
    r"F:\MEDIA\Audiobooks",
    r"F:\MEDIA\Audiobooks Readarr pull",
    r"F:\MEDIA\German Audiobooks",
    r"F:\MEDIA\readarr",
    r"F:\MEDIA\AAX",  # Audible downloads: the .m4b files are already decrypted
]

# Extensions never used as sources: .aaxc = still-encrypted Audible copy,
# .aax = byte-identical to the decrypted .m4b next to it.
SKIP_EXT = {".aax", ".aaxc"}

def longpath(p):
    """Windows extended-length path so >260-char folders (common in Readarr pulls) are readable."""
    p = str(p)
    return p if p.startswith("\\\\?\\") else "\\\\?\\" + p

# Final organised library (one folder per book).
LIBRARY = os.environ.get("ABW_LIBRARY", r"F:\MEDIA\Audiobooks Proper")

# Working area for state + temp encodes. Put it on a fast local disk (NVMe), not the source drive.
WORK = os.environ.get("ABW_WORK", r"C:\AudiobookWork")
TMP = os.path.join(WORK, "tmp")

# Optional staging SSD (stage.py copies upcoming books here so builds don't all read the slow HDD at once).
STAGE = os.environ.get("ABW_STAGE", r"D:\abw-cache")

INVENTORY = os.path.join(WORK, "inventory.jsonl")
CATALOG_DB = os.path.join(WORK, "catalog.db")      # ffprobe results per file
UNITS = os.path.join(WORK, "units.json")            # grouped candidate book units
PLAN = os.path.join(WORK, "plan.json")              # final build plan (one entry per output book)
BUILD_DB = os.path.join(WORK, "build_state.db")     # build status per book

os.makedirs(WORK, exist_ok=True)
