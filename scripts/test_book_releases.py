"""Tests for book_releases.py: python3 -m unittest discover scripts."""

import datetime as dt
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import book_releases as br

TODAY = dt.date(2026, 6, 15)


def book(title, author="Ann Author", rating=5, series=()):
    """Make a book as read_export() would."""
    return {"title": title, "author": author, "rating": rating, "series": list(series)}


def doc(title, dates, author="A1", **extra):
    """Make an Open Library search result."""
    year = min(br.parse_date(d)[0] for d in dates)
    names = {"A1": "Ann Author", "B1": "Bob Meh"}
    return {
        "key": f"/works/{title}",
        "title": title,
        "author_key": [author],
        "author_name": [names.get(author, "Someone Else")],
        "publish_date": dates,
        "first_publish_year": year,
        "language": ["eng"],
        **extra,
    }


class ParsingTests(unittest.TestCase):
    """Titles, dates and languages."""

    def test_split_title(self):
        """Series come from the trailing brackets, and only when numbered."""
        self.assertEqual(
            br.split_title("Mistborn (Mistborn, #1; The Cosmere, #3.5)"),
            ("Mistborn", [("Mistborn", 1.0), ("The Cosmere", 3.5)]),
        )
        self.assertEqual(br.split_title("Box (Dune #1-3)"), ("Box", [("Dune", 1.0)]))
        self.assertEqual(br.split_title("It (Reissue)"), ("It (Reissue)", []))

    def test_parse_date(self):
        """All the date styles seen on Open Library."""
        march = (2026, dt.date(2026, 3, 26))
        for text in ("2026-03-26", "26/03/2026", "March 26, 2026 by Tor", "26 Mar 2026"):
            self.assertEqual(br.parse_date(text), march, text)
        for text in ("2026", "2026-01-01", "03/02/2026", "September, 2026", "2026-07"):
            self.assertEqual(br.parse_date(text), (2026, None), text)
        self.assertIsNone(br.parse_date("soon"))

    def test_release_date_ignores_later_paperback(self):
        """An exact paperback date doesn't replace the original year."""
        self.assertEqual(br.release_date(["2026-03-10", "2025"]), (2025, None))

    def test_in_english(self):
        """Language wins; otherwise the ISBN group decides."""
        self.assertTrue(br.in_english({"language": ["spa", "eng"]}))
        self.assertFalse(br.in_english({"language": ["fre"]}))
        self.assertFalse(br.in_english({"isbn": ["\u200e9788804800699", "8804800690"]}))
        self.assertTrue(br.in_english({"isbn": ["193857057X"]}))
        self.assertTrue(br.in_english({"isbn": ["9798123456789"]}))
        self.assertTrue(br.in_english({}))


class ChooseTests(unittest.TestCase):
    """Who and what gets watched."""

    def test_choose(self):
        """Liked authors, plus series not abandoned."""
        books = [
            book("One", series=[("Good", 1.0)]),
            book("Two", "Bob Meh", 3, [("Okay", 1.0)]),
            book("Three", "Cat Dull", 5, [("Soured", 1.0)]),
            book("Four", "Cat Dull", 2, [("Soured", 2.0)]),
        ]
        authors, series = br.choose(books, 4)
        self.assertEqual(set(authors), {"Ann Author", "Cat Dull"})
        self.assertEqual(set(series), {"Good", "Okay"})

    def test_fractional_ratings(self):
        """Half and quarter ratings are read, and compared with the cutoffs."""
        rows = [
            "Title,Author,My Rating,Exclusive Shelf",
            '"A (Up, #1)",Four Quarter,4.25,read',
            '"B (Down, #1)",Two Half,2.5,read',
            '"C (Flat, #1)",Three Threequarter,3.75,read',
            '"D (Blank, #1)",Not Rated,0,read',
        ]
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "export.csv"
            path.write_text("\n".join(rows), encoding="utf-8")
            authors, series = br.choose(br.read_export(path), 4)
        self.assertEqual(set(authors), {"Four Quarter"})
        self.assertEqual(set(series), {"Up", "Flat", "Blank"})


class FindNewTests(unittest.TestCase):
    """What gets announced."""

    def setUp(self):
        """Watch one liked author, and one author only for a series."""
        self.watchlist = {
            "authors": {
                "Ann Author": {"keys": ["A1"], "liked": True},
                "Bob Meh": {"keys": ["B1"], "liked": False},
            },
            "series": {"Okay": {"key": "S1", "author": "Bob Meh"}},
            "read": [br.book_id("Already Read", "Ann Author")],
        }
        watching = ["author:Ann Author", "author:Bob Meh", "series:Okay"]
        self.state = {"seen": [], "watching": watching, "announced": []}

    def find(self, *docs, today=TODAY):
        """Run find_new() without asking Open Library about reprints."""
        with mock.patch.object(br, "is_reprint", return_value=False):
            found = br.find_new(list(docs), self.watchlist, self.state, today)
        return {b["title"]: b["why"] for b in found}

    def test_announced_once_on_release(self):
        """Nothing before the release date, then exactly one announcement."""
        upcoming = doc("New", ["2026-06-20"])
        self.assertEqual(self.find(upcoming), {})
        out = dt.date(2026, 6, 20)
        self.assertEqual(self.find(upcoming, today=out), {"New": "New from Ann Author"})
        self.assertEqual(self.find(upcoming, today=out), {})

    def test_duplicate_records_share_the_exact_date(self):
        """A vague duplicate doesn't trigger an early announcement."""
        self.assertEqual(self.find(doc("New", ["2026"]), doc("New", ["2026-12-08"])), {})

    def test_skipped(self):
        """Read books, translations, box sets and placeholders stay quiet."""
        found = self.find(
            doc("Already Read", ["2026-06-01"]),
            doc("Neu", ["2026-06-01"], language=["ger"]),
            doc("Ann Author Box Set", ["2026-06-01"]),
            doc("Untitled", ["2026-06-01"]),
        )
        self.assertEqual(found, {})

    def test_series_only_author(self):
        """Other series are ignored; an unlabelled book is flagged as a maybe."""
        series = {"series_name": ["Okay"], "series_key": ["S1"], "series_position": ["2"]}
        other = {"series_name": ["Else"], "series_key": ["S9"], "series_position": ["1"]}
        found = self.find(
            doc("Next", ["2026-06-01"], "B1", **series),
            doc("Different", ["2026-06-01"], "B1", **other),
            doc("Unknown", ["2026-06-01"], "B1"),
            doc("Continued", ["2026-06-01"], "Z9", **series),
        )
        self.assertEqual(
            found,
            {
                "Next": "Book 2 in Okay",
                "Unknown": "New from Bob Meh, might continue Okay",
                "Continued": "Book 2 in Okay",
            },
        )

    def test_first_run_only_announces_fresh_books(self):
        """A newly watched author doesn't bring a flood of older books."""
        self.state["watching"] = []
        docs = [doc("Old", ["2026-01-20"]), doc("Vague", ["2026"]), doc("New", ["2026-06-01"])]
        self.assertEqual(set(self.find(*docs)), {"New"})
        self.assertEqual(self.find(*docs), {})


if __name__ == "__main__":
    unittest.main()
