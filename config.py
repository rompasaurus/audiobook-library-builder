"""Shared paths. Override with environment variables if your layout differs."""
import os

# Folders scanned for audiobooks (read-only; never modified).
SOURCES = [p for p in os.environ.get("ABW_SOURCES", "").split(";") if p] or [
    r"F:\MEDIA\Audiobooks",
    r"F:\MEDIA\Audiobooks Readarr pull",
    r"F:\MEDIA\German Audiobooks",
    r"F:\MEDIA\readarr",
]

# Final organised library (one folder per book).
LIBRARY = os.environ.get("ABW_LIBRARY", r"F:\MEDIA\Audiobooks Proper")

# Working area for state + temp encodes. Put it on a fast local disk (NVMe), not the source drive.
WORK = os.environ.get("ABW_WORK", r"C:\AudiobookWork")
TMP = os.path.join(WORK, "tmp")

INVENTORY = os.path.join(WORK, "inventory.jsonl")
CATALOG_DB = os.path.join(WORK, "catalog.db")      # ffprobe results per file
UNITS = os.path.join(WORK, "units.json")            # grouped candidate book units
PLAN = os.path.join(WORK, "plan.json")              # final build plan (one entry per output book)
BUILD_DB = os.path.join(WORK, "build_state.db")     # build status per book

os.makedirs(WORK, exist_ok=True)
