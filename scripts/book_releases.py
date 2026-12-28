#!/usr/bin/env python3
r"""Tell me about new books by authors I like, and in series I'm part way through.

Two steps:

    python3 scripts/book_releases.py import goodreads_library_export.csv
    python3 scripts/book_releases.py check [--dry-run]

`import` turns a Goodreads export (My Books -> Import and export) into
data/book_releases/watchlist.json. Only names, Open Library ids and the titles
of recently published books already read are kept, never reviews or notes.

`check` asks Open Library what those authors and series have published, adds
anything newly released to static/book-releases.xml (an Atom feed), and pushes
it to ntfy.sh if NTFY_TOPIC is set. What has been seen is remembered in
data/book_releases/state.json.
"""

import argparse
import csv
import datetime as dt
import json
import os
import re
import sys
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WATCHLIST = ROOT / "data" / "book_releases" / "watchlist.json"
STATE = ROOT / "data" / "book_releases" / "state.json"
FEED = ROOT / "static" / "book-releases.xml"
SITE = "https://tonyandrewmeyer.com"
OPEN_LIBRARY = "https://openlibrary.org"

BATCH = 20  # ids per Open Library query
PAGE = 200
FEED_LENGTH = 50
# When an author or series is first watched, only books this new are announced.
BASELINE_DAYS = 30

SERIES_RE = re.compile(r"\(([^()]*#[^()]*)\)\s*$")
SERIES_PART_RE = re.compile(r"^(.*?),?\s*#\s*(\d+(?:\.\d+)?)")
JUNK_RE = re.compile(
    r"^untitled\b|\b(box(ed)? set|collection set|books? set|sampler|summary of|study guide"
    r"|colou?ring book|calendar)\b",
    re.IGNORECASE,
)
MONTHS = {
    name: number
    for number, name in enumerate(
        ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1
    )
}


def norm(text: str) -> str:
    """Reduce a name or title to something comparable across sources."""
    text = unicodedata.normalize("NFKD", text).lower().replace("&", " and ")
    text = "".join(c for c in text if not unicodedata.combining(c))
    text = re.sub(r"['\u2019]", "", text)
    text = re.sub(r"^(the|a|an)\s+", "", text.strip())
    return re.sub(r"[\W_]+", "", text)


def norm_series(name: str) -> str:
    """Like norm(), but also ignoring a trailing "series", "trilogy" and so on."""
    return norm(re.sub(r"\s+(series|trilogy|saga|cycle|duology)\s*$", "", name, flags=re.I))


# --- Open Library -----------------------------------------------------------


def request(req: urllib.request.Request, tries: int = 5) -> bytes:
    """Send a request, retrying anything that looks temporary."""
    for attempt in range(1, tries + 1):
        try:
            with urllib.request.urlopen(req, timeout=20) as response:  # noqa: S310
                return response.read()
        except urllib.error.HTTPError as e:
            if attempt == tries or (e.code != 429 and e.code < 500):
                raise
        except (urllib.error.URLError, ConnectionError, TimeoutError):
            if attempt == tries:
                raise
        time.sleep(2**attempt)
    raise AssertionError("unreachable")


def search(query: str, fields: str, limit: int = PAGE) -> list[dict]:
    """Run an Open Library search; with the default limit, fetch every page."""
    docs: list[dict] = []
    page = 1
    while True:
        params = urllib.parse.urlencode(
            {"q": query, "fields": fields, "limit": limit, "page": page}
        )
        req = urllib.request.Request(  # noqa: S310
            f"{OPEN_LIBRARY}/search.json?{params}", headers={"User-Agent": "book-releases/1.0"}
        )
        result = json.loads(request(req))
        time.sleep(1)  # Open Library asks anonymous clients for at most 1 request/second.
        docs += result["docs"]
        if limit != PAGE or not result["docs"] or len(docs) >= result["numFound"]:
            return docs
        page += 1


def quoted(text: str) -> str:
    """Quote text for use in an Open Library query."""
    return '"' + re.sub(r'["\\]', " ", text) + '"'


def quoted_title(title: str) -> str:
    """Quote a title for a query, minus any article, which Open Library may omit."""
    return quoted(re.sub(r"^(the|a|an)\s+", "", title, flags=re.IGNORECASE))


# --- import -----------------------------------------------------------------


def split_title(title: str) -> tuple[str, list[tuple[str, float]]]:
    """Split "Title (Series, #2; Other, #5)" into a title and its series."""
    match = SERIES_RE.search(title)
    if not match:
        return title.strip(), []
    parts = [SERIES_PART_RE.match(part.strip()) for part in match.group(1).split(";")]
    series = [(p.group(1).strip(), float(p.group(2))) for p in parts if p]
    return title[: match.start()].strip(), [s for s in series if s[0]]


def read_export(path: Path) -> list[dict]:
    """Load the books that have been read (or are being read) from an export."""
    books = []
    with path.open(encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            if row["Exclusive Shelf"] not in ("read", "currently-reading"):
                continue
            title, series = split_title(row["Title"])
            year = row.get("Original Publication Year") or row.get("Year Published") or "0"
            books.append(
                {
                    "title": title,
                    "series": series,
                    "author": " ".join(row["Author"].split()),
                    "rating": float(row["My Rating"] or 0),
                    "isbn": re.sub(r"\D", "", row.get("ISBN13") or ""),
                    "year": int(year),
                }
            )
    return books


def choose(books: list[dict], min_rating: float) -> tuple[dict, dict]:
    """Pick the liked authors, and the series that haven't been given up on.

    A series counts as given up on if the furthest book read was rated below 3.
    Both results map a name to the books it was chosen for, best evidence first.
    """
    authors: dict[str, list[dict]] = {}
    series: dict[str, list[tuple[float, dict]]] = {}
    for book in books:
        if book["rating"] >= min_rating:
            authors.setdefault(book["author"], []).append(book)
        for name, number in book["series"]:
            series.setdefault(name, []).append((number, book))
    for liked in authors.values():
        liked.sort(key=lambda b: -b["rating"])
    current = {}
    for name, entries in series.items():
        entries.sort(key=lambda e: -e[0])
        rating = entries[0][1]["rating"]
        if rating == 0 or rating >= 3:  # 0 means not rated.
            current[name] = [book for _, book in entries]
    return authors, current


def look_up(book: dict) -> dict:
    """Find a book on Open Library: its author ids and {series name: id}."""
    fields = "author_name,author_key,series_name,series_key"
    title = book["title"].split(":")[0]
    docs = search(f"title:{quoted_title(title)} author:{quoted(book['author'])}", fields, 5)
    if not docs and book["isbn"]:
        docs = search(f"isbn:{book['isbn']}", fields, 1)
    found: dict = {"authors": [], "series": {}}
    for doc in docs:
        for name, key in zip(doc.get("author_name", []), doc.get("author_key", []), strict=False):
            if norm(name) == norm(book["author"]) and key not in found["authors"]:
                found["authors"].append(key)
        for name, key in zip(doc.get("series_name", []), doc.get("series_key", []), strict=False):
            found["series"].setdefault(norm_series(name), key)
    return found


def build_watchlist(books: list[dict], min_rating: float, old: dict) -> dict:
    """Resolve the chosen authors and series, reusing ids already looked up."""
    liked, current = choose(books, min_rating)
    cache: dict[tuple[str, str], dict] = {}

    def cached(book: dict) -> dict:
        key = (book["title"], book["author"])
        if key not in cache:
            cache[key] = look_up(book)
        return cache[key]

    old_authors = old.get("authors", {})
    old_series = old.get("series", {})
    author_keys: dict[str, list[str]] = {n: a["keys"] for n, a in old_authors.items()}

    series = {}
    for i, (name, evidence) in enumerate(sorted(current.items()), 1):
        print(f"series {i}/{len(current)}: {name}", file=sys.stderr)
        key = old_series.get(name, {}).get("key")
        for book in evidence[:2]:
            if key:
                break
            key = cached(book)["series"].get(norm_series(name))
        series[name] = {"key": key, "author": evidence[0]["author"]}

    evidence_for = {s["author"]: current[name] for name, s in series.items()} | liked
    authors = {}
    for i, (name, evidence) in enumerate(sorted(evidence_for.items()), 1):
        print(f"author {i}/{len(evidence_for)}: {name}", file=sys.stderr)
        keys = author_keys.get(name, [])
        for book in evidence[:3]:
            if keys:
                break
            keys = cached(book)["authors"]
        authors[name] = {"keys": keys, "liked": name in liked}

    recent = dt.datetime.now(dt.UTC).year - 2
    read = {book_id(b["title"], b["author"]) for b in books if b["year"] >= recent}
    return {"authors": authors, "series": series, "read": sorted(read)}


# --- check ------------------------------------------------------------------


def book_id(title: str, author: str) -> str:
    """Identify a book by title and author; Open Library often has duplicates."""
    return f"{norm(author)}/{norm(title)}"


def parse_date(text: str) -> tuple[int, dt.date | None] | None:
    """Get the year, and the exact date if there is one, from a publish date."""
    year_match = re.search(r"\b(?:19|20)\d\d\b", text)
    if not year_match:
        return None
    year = int(year_match.group())
    numbers = [int(n) for n in re.findall(r"\d+", text.replace(year_match.group(), " ", 1))]
    month = next(
        (
            MONTHS[w[:3].lower()]
            for w in re.findall(r"[A-Za-z]{3,}", text)
            if w[:3].lower() in MONTHS
        ),
        None,
    )
    day = None
    if month and numbers:
        day = numbers[0]
    elif len(numbers) == 2 and not month:
        first, second = numbers
        if text.strip().startswith(str(year)):
            month, day = first, second
        elif first > 12 or first == second:
            day, month = first, second
        elif second > 12:
            month, day = first, second
        # Otherwise it could be either day or month first, so only trust the year.
    if not month or not day or (month, day) == (1, 1):  # 1 January means "some time that year".
        return year, None
    try:
        return year, dt.date(year, month, day)
    except ValueError:
        return year, None


def release_date(texts: list[str]) -> tuple[int, dt.date | None] | None:
    """Find when a book first came out, given the dates of all its editions."""
    dates = [d for d in map(parse_date, texts) if d]
    if not dates:
        return None
    year = min(d[0] for d in dates)
    return year, min((d[1] for d in dates if d[0] == year and d[1]), default=None)


def in_english(doc: dict) -> bool:
    """Whether any edition is in English, going by ISBN if no language is given."""
    if doc.get("language"):
        return "eng" in doc["language"]
    isbns = [re.sub(r"[^\dX]", "", i) for i in doc.get("isbn", [])]
    groups = [i[3:] if len(i) == 13 and i.startswith("978") else i for i in isbns]
    known = [g for g in groups if len(g) in (10, 13)]
    return not known or any(g[0] in "01" or g.startswith("9798") for g in known)


def fetch_candidates(watchlist: dict, this_year: int) -> list[dict]:
    """Get everything recent or upcoming by the watched authors and series."""
    fields = (
        "key,title,author_name,author_key,series_name,series_key,series_position,"
        "publish_date,first_publish_year,language,isbn"
    )
    author_keys = sorted({k for a in watchlist["authors"].values() for k in a["keys"]})
    series_keys = sorted({s["key"] for s in watchlist["series"].values() if s["key"]})
    docs: dict[str, dict] = {}
    for field, keys in (("author_key", author_keys), ("series_key", series_keys)):
        for i in range(0, len(keys), BATCH):
            ids = " OR ".join(keys[i : i + BATCH])
            years = f"first_publish_year:[{this_year - 1} TO {this_year + 1}]"
            for doc in search(f"{field}:({ids}) AND {years}", fields):
                docs[doc["key"]] = doc
    return list(docs.values())


def match(doc: dict, watchlist: dict) -> dict | None:
    """Work out why a book is of interest, if it is."""
    by_key = {s["key"]: name for name, s in watchlist["series"].items() if s["key"]}
    by_name = {norm_series(name): name for name in watchlist["series"]}
    doc_authors = doc.get("author_key", [])
    names = doc.get("series_name", [])
    positions = doc.get("series_position", [])
    author = next(
        (n for n, a in watchlist["authors"].items() if set(a["keys"]) & set(doc_authors)), None
    )

    for i, key in enumerate(doc.get("series_key", [])):
        name = by_key.get(key)
        # A name alone isn't unique, so it only counts for an author being watched.
        if not name and author and i < len(names):
            name = by_name.get(norm_series(names[i]))
        if name:
            number = positions[i] if len(positions) == len(names) else ""
            return {
                "author": author or ", ".join(doc.get("author_name", ["Unknown"])),
                "watch": f"series:{name}",
                "why": f"Book {number} in {name}" if number else f"New in {name}",
            }
    if not author:
        return None
    if watchlist["authors"][author]["liked"]:
        return {"author": author, "watch": f"author:{author}", "why": f"New from {author}"}
    if names:
        return None  # Not a favourite author, and it's in some other series.
    mine = ", ".join(sorted(n for n, s in watchlist["series"].items() if s["author"] == author))
    return {
        "author": author,
        "watch": f"author:{author}",
        "why": f"New from {author}, might continue {mine}",
    }


def is_reprint(title: str, doc: dict, this_year: int) -> bool:
    """Whether Open Library also has an older record of the same book."""
    if not doc.get("author_name"):
        return False
    # By name rather than id, as reissues are often filed under a duplicate author.
    names = " OR ".join(quoted(n) for n in doc["author_name"])
    query = f"title:{quoted_title(title)} AND author:({names})"
    older = search(f"{query} AND first_publish_year:[1000 TO {this_year - 2}]", "title", 20)
    return any(norm(o["title"]) == norm(title) for o in older)


def find_new(docs: list[dict], watchlist: dict, state: dict, today: dt.date) -> list[dict]:
    """Pick out the books to announce, and record them as seen in state."""
    read, seen, watching = set(watchlist["read"]), set(state["seen"]), set(state["watching"])
    books: dict[str, dict] = {}
    for doc in docs:
        found = match(doc, watchlist)
        if not found or JUNK_RE.search(doc["title"]) or not in_english(doc):
            continue
        ident = book_id(doc["title"], found["author"])
        book = books.setdefault(ident, {**found, "id": ident, "doc": doc, "dates": []})
        # First_publish_year can be earlier than any listed edition; ignore stray older dates.
        book["dates"] += [
            d
            for d in doc.get("publish_date", [])
            if (p := parse_date(d)) and p[0] >= doc["first_publish_year"]
        ] or [str(doc["first_publish_year"])]
        if found["watch"].startswith("series:"):  # The more specific reason wins.
            book.update(watch=found["watch"], why=found["why"], doc=doc)

    new = []
    for ident, book in books.items():
        if ident in seen or ident in read:
            continue
        year, exact = release_date(book["dates"])
        if (exact and exact > today) or year > today.year:
            continue  # Not out yet; look again next time.
        seen.add(ident)
        fresh = exact and (today - exact).days <= BASELINE_DAYS
        if book["watch"] not in watching and not fresh:
            continue
        if is_reprint(book["doc"]["title"], book["doc"], today.year):
            continue
        new.append(
            {
                "title": book["doc"]["title"],
                "author": book["author"],
                "why": book["why"],
                "released": exact.isoformat() if exact else f"{year} (exact date unknown)",
                "url": OPEN_LIBRARY + book["doc"]["key"],
                "found": today.isoformat(),
            }
        )
    state["seen"] = sorted(seen)
    state["watching"] = sorted(
        [f"author:{n}" for n in watchlist["authors"]]
        + [f"series:{n}" for n in watchlist["series"]]
    )
    return sorted(new, key=lambda b: (b["author"], b["title"]))


def write_feed(books: list[dict], path: Path) -> None:
    """Write the Atom feed, newest first."""
    feed = ET.Element("feed", xmlns="http://www.w3.org/2005/Atom")
    ET.SubElement(feed, "title").text = "New books to read"
    ET.SubElement(feed, "id").text = f"{SITE}/book-releases.xml"
    ET.SubElement(feed, "link", rel="self", href=f"{SITE}/book-releases.xml")
    ET.SubElement(ET.SubElement(feed, "author"), "name").text = "book_releases.py"
    updated = books[0]["found"] if books else dt.datetime.now(dt.UTC).date().isoformat()
    ET.SubElement(feed, "updated").text = f"{updated}T00:00:00Z"
    for book in books:
        entry = ET.SubElement(feed, "entry")
        ET.SubElement(entry, "title").text = f"{book['title']} by {book['author']}"
        ET.SubElement(entry, "id").text = book["url"]
        ET.SubElement(entry, "link", href=book["url"])
        ET.SubElement(entry, "updated").text = f"{book['found']}T00:00:00Z"
        ET.SubElement(entry, "summary").text = f"{book['why']}. Released {book['released']}."
    ET.indent(feed)
    path.write_text(
        '<?xml version="1.0" encoding="utf-8"?>\n' + ET.tostring(feed, encoding="unicode") + "\n",
        encoding="utf-8",
    )


def push(books: list[dict], topic: str) -> None:
    """Send one ntfy.sh notification covering all the new books."""
    lines = [f"{b['title']} by {b['author']}: {b['why']}" for b in books[:15]]
    if len(books) > 15:
        lines.append(f"and {len(books) - 15} more")
    body = {
        "topic": topic,
        "title": "New book" if len(books) == 1 else f"{len(books)} new books",
        "message": "\n".join(lines),
        "tags": ["books"],
        "click": books[0]["url"] if len(books) == 1 else f"{SITE}/book-releases.xml",
    }
    request(urllib.request.Request("https://ntfy.sh/", data=json.dumps(body).encode()))


def write_json(path: Path, data: dict) -> None:
    """Write JSON in a form that diffs well."""
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(data, indent=1, ensure_ascii=False, sort_keys=True)
    path.write_text(text + "\n", encoding="utf-8")


def run_import(path: Path, min_rating: float) -> None:
    """Build the watchlist from an export."""
    old = json.loads(WATCHLIST.read_text(encoding="utf-8")) if WATCHLIST.exists() else {}
    watchlist = build_watchlist(read_export(path), min_rating, old)
    write_json(WATCHLIST, watchlist)
    missing = [n for n, a in watchlist["authors"].items() if not a["keys"]]
    liked = sum(a["liked"] for a in watchlist["authors"].values())
    print(f"Watching {liked} liked authors and {len(watchlist['series'])} series.")
    if missing:
        print(f"Not found on Open Library, so not watched: {', '.join(missing)}")


def run_check(dry_run: bool) -> None:
    """Look for new books and announce them."""
    if not WATCHLIST.exists():
        print("No watchlist yet: run the import step first.")
        return
    watchlist = json.loads(WATCHLIST.read_text(encoding="utf-8"))
    state = {"seen": [], "watching": [], "announced": []}
    if STATE.exists():
        state = json.loads(STATE.read_text(encoding="utf-8"))
    today = dt.datetime.now(dt.UTC).date()
    new = find_new(fetch_candidates(watchlist, today.year), watchlist, state, today)
    for book in new:
        print(f"{book['title']} by {book['author']}: {book['why']}. Released {book['released']}.")
    print(f"{len(new)} new.")
    if dry_run:
        return
    # Push first: if it fails, nothing is recorded and the next run tries again.
    if new and (topic := os.environ.get("NTFY_TOPIC")):
        push(new, topic)
    state["announced"] = (new + state["announced"])[:FEED_LENGTH]
    write_json(STATE, state)
    if new or not FEED.exists():
        write_feed(state["announced"], FEED)


def main() -> None:
    """Parse arguments and run."""
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    commands = parser.add_subparsers(dest="command", required=True)
    importer = commands.add_parser("import", help="build the watchlist from a Goodreads export")
    importer.add_argument("csv", type=Path)
    importer.add_argument("--min-rating", type=float, default=4, help="what counts as liked (4)")
    checker = commands.add_parser("check", help="look for new books")
    checker.add_argument("--dry-run", action="store_true", help="print, but record nothing")
    args = parser.parse_args()
    if args.command == "import":
        run_import(args.csv, args.min_rating)
    else:
        run_check(args.dry_run)


if __name__ == "__main__":
    main()
