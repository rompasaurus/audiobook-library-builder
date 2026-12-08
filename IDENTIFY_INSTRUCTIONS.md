# Identification instructions (for the batch identification agents)

Input: `<WORK>/ident/batch_NN.jsonl` — one JSON object per line, a *candidate* audiobook (a group of audio files).
Output: `<WORK>/ident/result_NN.json` — a JSON **array** with exactly one object per input line, same `uid`.

Fields in each input: `uid`, `folder` (source-relative container path), `clusters_in_folder` (>1 = the folder holds
several candidates, e.g. a collection), `n_files`, `hours`, `exts`, `kbps`, `names` (sample filenames), and the most
common tags: `album`, `artist`, `album_artist`, `composer`, `narrator`, `genre`, `date`, `series`, `first_title`, `comment`.

## Output object

```json
{
  "uid": "12.0",
  "kind": "audiobook",              // audiobook | course | radio_drama | podcast | lecture | music | junk | fragment
  "author": "Andy Weir",            // canonical "First Last"; several authors joined with ", "; editors as author for anthologies
  "title": "Project Hail Mary",     // canonical title of THIS edition, no "(Unabridged)", no series prefix, no author
  "series": null,                   // canonical series name or null
  "series_index": null,             // number as string ("1", "2.5") or null
  "narrator": "Ray Porter",         // ONLY from evidence in the input (tags/comment/folder/file names). else null
  "narrator_source": "tag",         // tag | comment | folder | filename | null
  "narrator_known": null,           // optional: narrator you are confident of from general knowledge when evidence is missing
  "year": "2021",                   // original publication year if known (or tag date), else null
  "language": "eng",                // ISO 639-2: eng, deu, ara, spa, fra ... (language of the AUDIO)
  "abridged": false,                // true / false / null (unknown)
  "omnibus": false,                 // true if this candidate contains several books in one (e.g. a trilogy rip)
  "confidence": "high",             // high | medium | low
  "notes": ""                       // short: why low confidence, suspected incompleteness, what it is if junk, etc.
}
```

## Rules

1. **Never invent narrators.** `narrator` must come from the input (e.g. `composer`/`narrator` tag, comment "Read by X",
   folder "(Giamatti)", "read by Peter Kenny", "{Ray Porter}", "Narrated by …"). Use the narrator's full name if the
   input gives a surname that clearly maps to a famous reader of that exact book (e.g. "A Scanner Darkly (Giamatti)" →
   "Paul Giamatti") and set `narrator_source` accordingly. Graphic Audio / BBC full-cast productions: narrator = "Full Cast"
   (or the production, e.g. "GraphicAudio full cast") and kind = `radio_drama` for BBC radio adaptations.
2. The `artist` tag is often the narrator in Audible rips (e.g. artist "Ray Porter" for Project Hail Mary) and often the
   author. Use your knowledge of who wrote the book to tell them apart.
3. German editions keep their German title (e.g. "Der Wüstenplanet", author "Frank Herbert", language "deu").
   Translations are NOT the same book as the original for our purposes — language tells them apart.
4. Language courses (Pimsleur, Assimil, Michel Thomas, GermanPod101, Living Language, Kallimni Arabi…): kind `course`,
   author = publisher/teacher (e.g. "Pimsleur"), title = course + level (e.g. "German I"), series = course line.
5. `fragment`: a small piece of a larger book that is clearly incomplete (e.g. 2 tracks of a 14 h novel, a stray sample,
   a 0-minute file). Still fill author/title of the book it belongs to. `junk`: not spoken-word content we want
   (silence, test files, ads), say what in notes.
6. Use `hours` as a sanity check: a 30-minute "novel" is likely a fragment, an abridged edition, or a short story.
   Short stories/novellas are fine as audiobooks.
7. For collections (`clusters_in_folder` > 1) identify each candidate separately from its own album/names.
8. Titles: proper capitalisation, fix obvious tag typos ("Seige" → "Siege"), keep subtitles only if they are part of the
   real title. Series index: number within the series as published (Wheel of Time 1 = The Eye of the World).
9. Output must be valid JSON (no comments). Validate with `python -c "import json;json.load(open(r'PATH',encoding='utf-8'))"`
   and check the count equals the input line count.
