# tonyandrewmeyer.com

Static site (Hugo) migrated from WordPress.com. Posts are markdown; old
comments and pingbacks are preserved read-only; permalinks match the
original site.

## Local development

```sh
hugo server          # http://localhost:1313/
```

Install Hugo **extended** (>= 0.148): https://gohugo.io/installation/

## Layout

| Path | Contents |
|------|----------|
| `content/posts/` | 187 posts, one markdown file each (`YYYY-MM-DD-slug.md`) |
| `content/archive.md` | full chronological archive page |
| `data/comments/*.json` | preserved comments, keyed by original post id |
| `data/pingbacks/*.json` | preserved pingbacks ("Linked from"), keyed by post id |
| `data/menu_extra.json` | external "Elsewhere" links (footer) |
| `layouts/` | the theme (hand-rolled, no external dependency) |
| `static/uploads/` | media (18 image files migrated from WordPress) |
| `static/images/hero.jpg` | home-page hero banner (replace with any image; layout in `layouts/index.html`) |
| `layouts/shortcodes/deadlink.html` | inline placeholder for files no longer hosted |
| `content/drinks.md` | the `/drinks/` tracker page (renders from post front matter) |
| `layouts/_default/drinks.html` | tracker table layout (sortable, filterable by type and brand) |
| `static/uploads/drinks/` | product thumbnails for the drinks tracker |
| `scripts/convert.py` | the WXR-to-Hugo converter, kept for reference |
| `scripts/media_manifest.txt` | list of media URLs -> local paths |
| `scripts/fetch_media.sh` | one-shot script that downloaded the media |
| `scripts/drinks_manifest.txt` | slug -> producer product-page URL, for the image fetcher |
| `scripts/fetch_drink_images.py` | downloads og:image for each drink and sets `drink.photo` |

## Dead file links

The 2009/2010 D520 course posts originally linked to PDFs and zips on
Dropbox's since-discontinued public file hosting. Each link is now a
`{{</* deadlink "label" */>}}` shortcode that renders an inline button;
clicking opens a site-wide `<dialog>` (defined in
`layouts/_default/baseof.html`) explaining the files aren't hosted any
more and pointing readers at Mastodon to ask for a copy. Use the same
shortcode for any future link to a file that's gone away.

## Writing a new post

```sh
hugo new content posts/2026-05-21-my-title.md
```

Edit the front matter (`title`, `date`, `slug`) and write markdown. New
posts don't need a `comment_id`.

## Logging a new drink

Drink reviews are regular posts that opt in to the `/drinks/` tracker by
adding a `drink:` block to their front matter:

```yaml
tags:
  - "drink"
  - "review"
drink:
  producer: "Hakanoa"
  product: "Dry Ginger Beer"
  type: "ginger beer"        # free-form; current set: juice, soft drink, ginger beer
  packaging: "glass bottle"  # free-form
  volume_ml: 330
  rating: 8.3                # /10
  url: "https://www.hakanoa-handmade.co.nz/products/wild-ferment-dry-ginger-beer"
  availability:
    - "online direct"
```

Add the new entry to `scripts/drinks_manifest.txt` (one line:
`<post-slug><TAB><product-url>`) and then, from a network that can reach
the producer site (the Claude web sandbox is Cloudflare-blocked):

```sh
python3 scripts/fetch_drink_images.py
```

That scrapes the page's `og:image`, drops it in
`static/uploads/drinks/<slug>.<ext>`, and sets the post's `drink.photo`
field. Re-runnable: existing files are skipped, but the `photo:` field is
always rewritten so it stays in sync if a downloaded extension changes.

## New book notifications

`.github/workflows/book-releases.yml` runs `scripts/book_releases.py check`
every day. It asks Open Library what has come out from authors I've rated 4 or
higher on Goodreads, and in series I've started (unless I rated the furthest
book I've read below 2). New books go in an Atom feed at `/book-releases.xml`, and
to my phone if the `NTFY_TOPIC` repository secret is set to an
[ntfy.sh](https://ntfy.sh) topic. Anyone who knows the topic can read it, so
use a long random name.

Goodreads has no API or shelf feed any more, so the watchlist comes from an
export, which needs redoing now and then to pick up new favourites:

1. Goodreads -> My Books -> Import and export -> Export Library.
2. `python3 scripts/book_releases.py import goodreads_library_export.csv`
   (`--min-rating 4.5` to be pickier). The first import does a lookup a second
   or so per author; later ones only look up what's new.
3. Commit `data/book_releases/watchlist.json`, but not the export, which
   includes private notes.

### Trying an automatic export

`.github/workflows/goodreads-export-test.yml` is a trial, run by hand from the
Actions tab, of whether Goodreads accepts a saved sign-in from GitHub's
servers. It only prints counts. To set it up, on a computer with Chrome,
[uv](https://docs.astral.sh/uv/) and `gh`:

```sh
# Sign in by hand; saves only the Goodreads cookies.
uv run scripts/goodreads_export.py login
# Check it works from here first.
uv run scripts/goodreads_export.py export goodreads_library_export.csv

# Make an environment that only main can use, and put the session in it.
repo=repos/tonyandrewmeyer/tonyandrewmeyer.com/environments/goodreads
echo '{"deployment_branch_policy": {"protected_branches": false, "custom_branch_policies": true}}' |
  gh api -X PUT "$repo" --input -
gh api "$repo/deployment-branch-policies" -f name=main
gh secret set GOODREADS_SESSION --env goodreads < ~/.config/book-releases/goodreads-session.json
```

When the session expires, repeat the first and last commands.

Tests: `python3 -m unittest discover scripts`.

## Deployment (GitHub Pages + custom domain)

1. Create repo `tonyandrewmeyer/tonyandrewmeyer.com` and push this tree to
   the `main` branch.
2. Repo **Settings -> Pages -> Build and deployment -> Source: GitHub Actions**.
   The included workflow (`.github/workflows/deploy.yml`) builds and deploys
   on every push to `main`.
3. The `static/CNAME` file sets the custom domain. In your DNS, point the
   apex `tonyandrewmeyer.com` at GitHub Pages:
   - `A` records to `185.199.108.153`, `.109.153`, `.110.153`, `.111.153`
   - or an `ALIAS`/`ANAME` to `tonyandrewmeyer.github.io`
   GitHub provisions HTTPS automatically once DNS resolves.

Until DNS is cut over, the site is also reachable at the
`*.github.io` URL for testing.
