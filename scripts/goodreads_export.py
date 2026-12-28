#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = ["playwright==1.63.0"]
# ///
"""Download my Goodreads library export, using a saved sign-in.

    uv run scripts/goodreads_export.py login
    uv run scripts/goodreads_export.py export goodreads_library_export.csv

`login` opens Chrome to sign in by hand, then saves the Goodreads cookies (and
no others) to SESSION_FILE. `export` uses that file, or the GOODREADS_SESSION
environment variable if set, which is how it runs in GitHub Actions.

The logs there are public, so this only ever prints counts, never page or
export content. If Goodreads asks for a CAPTCHA, it stops rather than trying
to get around it.
"""

import argparse
import json
import os
import sys
import time
from pathlib import Path
from urllib.parse import urljoin, urlparse

from book_releases import read_export
from playwright.sync_api import Browser, Page, Playwright, sync_playwright
from playwright.sync_api import Error as PlaywrightError

BASE = "https://www.goodreads.com"
SESSION_FILE = Path.home() / ".config" / "book-releases" / "goodreads-session.json"
EXPORT_BUTTON = "button.js-LibraryExport, button:has-text('Export Library')"
EXPORT_LINK = "#exportFile a[href*='.csv'], .fileList a[href*='export']"
WAIT_SECONDS = 600
POLL_SECONDS = 10


class ExportError(Exception):
    """The export couldn't be downloaded, for a reason worth telling me."""


def launch(playwright: Playwright, headless: bool) -> Browser:
    """Start the installed Chrome, or the browser at BROWSER_PATH."""
    if path := os.environ.get("BROWSER_PATH"):
        return playwright.chromium.launch(executable_path=path, headless=headless)
    return playwright.chromium.launch(channel="chrome", headless=headless)


def goodreads_only(state: dict) -> dict:
    """Drop everything that isn't a Goodreads cookie, such as Amazon's own."""
    cookies = [c for c in state["cookies"] if c["domain"].lstrip(".").endswith("goodreads.com")]
    return {"cookies": cookies, "origins": []}


def open_export_page(page: Page) -> None:
    """Go to the import/export page, or explain why that didn't work."""
    try:
        response = page.goto(f"{BASE}/review/import", wait_until="domcontentloaded")
    except PlaywrightError as e:
        raise ExportError(f"Couldn't open the export page: {e.message.splitlines()[0]}") from e
    page.wait_for_timeout(5000)  # Lets a browser check that needs no input finish by itself.
    if "sign_in" in page.url or "/ap/signin" in page.url:
        raise ExportError("Signed out: run the login step again and update the secret.")
    if page.locator(EXPORT_BUTTON).count():
        return
    status = response.status if response else "unknown"
    action = response.headers.get("x-amzn-waf-action", "none") if response else "unknown"
    raise ExportError(
        "No export button, so either blocked or signed out. "
        f"Status {status}, bot check: {action}, page: {urlparse(page.url).path}"
    )


def download(page: Page) -> bytes:
    """Ask for a new export, wait until it's ready, and fetch it."""
    open_export_page(page)
    print("Reached the export page while signed in.")
    page.locator(EXPORT_BUTTON).first.click()
    deadline = time.monotonic() + WAIT_SECONDS
    while time.monotonic() < deadline:
        page.wait_for_timeout(POLL_SECONDS * 1000)
        open_export_page(page)
        link = page.locator(EXPORT_LINK)
        if not link.count():
            continue
        url = urljoin(page.url, link.first.get_attribute("href"))
        if urlparse(url).netloc != urlparse(BASE).netloc:
            raise ExportError("The export link points somewhere other than Goodreads.")
        response = page.request.get(url)
        if response.ok and response.body().lstrip(b"\xef\xbb\xbf").startswith(b"Book Id,"):
            return response.body()
    raise ExportError(f"The export wasn't ready after {WAIT_SECONDS} seconds.")


def login() -> None:
    """Sign in by hand and save the session."""
    with sync_playwright() as playwright:
        browser = launch(playwright, headless=False)
        context = browser.new_context()
        page = context.new_page()
        page.goto(f"{BASE}/user/sign_in")
        input("Sign in (tick 'keep me signed in'), then press Enter here. ")
        open_export_page(page)
        state = goodreads_only(context.storage_state())
        browser.close()
    SESSION_FILE.parent.mkdir(parents=True, exist_ok=True)
    SESSION_FILE.touch(mode=0o600)
    SESSION_FILE.chmod(0o600)
    SESSION_FILE.write_text(json.dumps(state), encoding="utf-8")
    print(f"Saved to {SESSION_FILE}. Treat it like a password.")


def export(output: Path) -> None:
    """Download the export to a file."""
    saved = os.environ.get("GOODREADS_SESSION")
    if not saved and not SESSION_FILE.exists():
        raise ExportError("No saved session: run the login step first.")
    state = json.loads(saved or SESSION_FILE.read_text(encoding="utf-8"))
    with sync_playwright() as playwright:
        browser = launch(playwright, headless=True)
        context = browser.new_context(storage_state=state)
        content = download(context.new_page())
        after = goodreads_only(context.storage_state())
        browser.close()
    output.write_bytes(content)
    books = read_export(output)
    fractional = sum(b["rating"] % 1 != 0 for b in books)
    print(f"Downloaded {len(books)} read or current books, {fractional} with part-star ratings.")

    def values(cookies: list[dict]) -> dict:
        return {(c["name"], c["domain"]): c["value"] for c in cookies}

    old, new = values(state["cookies"]), values(after["cookies"])
    changed = sum(new.get(key) != value for key, value in old.items())
    print(f"Goodreads changed {changed} of {len(old)} saved cookies.")


def main() -> None:
    """Parse arguments and run."""
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("login", help="sign in by hand and save the session")
    exporter = commands.add_parser("export", help="download the export")
    exporter.add_argument("output", type=Path)
    args = parser.parse_args()
    try:
        if args.command == "login":
            login()
        else:
            export(args.output)
    except ExportError as e:
        sys.exit(str(e))


if __name__ == "__main__":
    main()
