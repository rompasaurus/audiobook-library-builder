# Brief for writing the recommendation data

The goal is a large markdown guide of critically acclaimed books to get as audiobooks. It skips books the user
already owns. A script (`recs.py build`) turns the data files into the guide, so you write **data**, not markdown.

## Sections and how many entries each needs

The **main list** has 1,000 books across every major genre. There are also two **extra** lists: 200 fantasy and
200 science fiction books that are NOT in the main list. Write about 15% more entries than the target, because the
build script drops owned books and duplicates between sections, then keeps the best-scoring entries.

| key | section | target |
|---|---|---|
| classic-lit | Classic Literary Fiction (published before 1950) | 100 |
| poetry-drama-short | Poetry, Drama & Short Story Collections | 20 |
| romance | Romance & Love Stories | 25 |
| modern-lit | Modern & Contemporary Literary Fiction (1950 – today) | 120 |
| historical-fiction | Historical Fiction | 55 |
| mystery-thriller | Mystery, Crime & Thriller | 80 |
| horror | Horror & Gothic | 35 |
| young-readers | Young Adult & Children's Classics | 45 |
| scifi | Science Fiction (the essential canon) | 60 |
| fantasy | Fantasy (the essential canon) | 60 |
| memoir | Biography & Memoir | 80 |
| history | History | 80 |
| science | Science, Nature & Technology | 60 |
| philosophy | Philosophy, Religion & Big Ideas | 35 |
| mind-money | Psychology, Economics & Business | 55 |
| society | Politics, Society, Journalism & True Crime | 50 |
| humor-travel | Humor, Essays & Travel | 40 |
| fantasy-extra | 200 more Fantasy recommendations (not in `fantasy`) | 200 |
| scifi-extra | 200 more Science Fiction recommendations (not in `scifi`) | 200 |

## The selection rubric (score out of 100)

| criterion | points | what earns points |
|---|---|---|
| acclaim | 0–30 | Major prizes and shortlists: Nobel author, Pulitzer, Booker, National Book Award, National Book Critics Circle, Women's Prize, Costa/Whitbread, Hugo, Nebula, World Fantasy, Locus, Arthur C. Clarke, Edgar, Gold Dagger, Bram Stoker, Newbery, Printz, Baillie Gifford, Royal Society, Wolfson, and similar. Also major critics' lists (NYT 10 Best Books of the Year, Time 100, Guardian 100, Modern Library 100, NYT 21st-century 100). |
| influence | 0–25 | Shaped its genre or the wider culture: widely taught or cited, much imitated, major adaptations. |
| endurance | 0–20 | Still read and recommended long after publication. For recent books: sustained acclaim across several lists. |
| audio | 0–15 | How well it works by ear: an acclaimed narrator or full cast, an Audie Award, a strong voice or oral style, humor that reads aloud well. Dense charts, maps or heavy footnotes lower the score. |
| reward | 0–10 | How much it pays back the listening hours: pacing, and length against payoff. |

A book needs a total score of **60 or more**. Score honestly so the ranking means something: a 95 is a once-in-a-
century book, an 80 is a top book in its genre, and a 65 is very good with real acclaim.

## Rules (all required)

1. **Real books only**, with the correct author and **year of first publication** (in the original language for
   translations; use negative numbers for BCE).
2. **Not owned.** Check every candidate against `owned_books.txt` (author | title | series; made by `python recs.py owned`). Grep for
   the author's surname. Leave a book out if the user owns it under any title or as part of an owned series or
   omnibus. Other books by an owned author are fine.
3. **Acclaim must be true.** Name specific honors with the year (e.g. "Pulitzer Prize for Fiction 1961; Time 100
   Novels"). Write an honor only if you are confident it is real. Never invent star ratings, sales figures or
   review scores. If a book has no major award, name a real list it appears on or describe its standing ("standard
   university syllabus text", "basis for the 1962 film").
4. **Audio.** Include only books that you believe have a commercial **unabridged English** audiobook. Name a
   narrator in `why_listen` only if you are sure of it; otherwise describe what makes it good by ear. For
   translations, recommend a translation when it matters.
5. **Balance.**
   - Mix eras: in every section except classic-lit, at least about 30% should be from 2000 or later where the genre
     allows. Include books up to 2025.
   - Include women and men, and authors from many countries, including works in translation.
   - At most 3 books by one author in a main section. In the extra lists, at most 4 by one author and at most 3
     from one series (series entries are usually the first book; mention the series in `series`).
6. **Fantasy and science fiction agents:** the main `fantasy`/`scifi` section is the essential canon (the
   best-known, highest-scoring books). The `-extra` list goes deeper and broader. It must not repeat any book from
   the main section, and should cover many subgenres:
   - **Fantasy:** epic, sword & sorcery, grimdark, urban, historical, mythic retellings, fairy tale, cozy,
     romantasy, YA, portal, horror-tinged, LitRPG/progression with famous audio productions, and non-Western
     traditions.
   - **Science fiction:** hard SF, space opera, military, cyberpunk, dystopia, first contact, time travel,
     climate, biopunk, New Wave, Golden Age, humor, novellas, and translated SF.
7. **No spoilers** beyond the opening setup.

## File format

JSON Lines, UTF-8, one book per line, in `data/` with the name `<section-key>-<NN>.jsonl` (e.g.
`classic-lit-01.jsonl`). Split long sections into several files of about 60 lines each, because the Write tool
replaces a whole file. Fields:

```json
{"section": "fantasy", "title": "A Wizard of Earthsea", "author": "Ursula K. Le Guin", "year": 1968,
 "subgenre": "Coming-of-age high fantasy", "series": "Earthsea #1",
 "acclaim": "Boston Globe–Horn Book Award 1969; Lewis Carroll Shelf Award 1979",
 "overview": "2–3 sentences, about 40–60 words: premise, setting, what it is about.",
 "why_listen": "1–2 sentences, about 20–40 words: why this book is worth the listening hours, and what is good about it as audio.",
 "scores": {"acclaim": 24, "influence": 24, "endurance": 19, "audio": 12, "reward": 9}}
```

(One line per book in the real file. It is wrapped above only to be readable.)

`series` is `""` when not part of a series. `score` is computed by the script from `scores`.

## Check your work

When done, run the following from the `recommendations` folder:

```
python recs.py check <your section keys...>
```

It reports JSON errors, missing fields, out-of-range scores, scores below 60, books that match the owned list,
duplicates, and how many usable entries each section has against its target. Fix everything it reports, add
entries if a section is short, then run it again.
