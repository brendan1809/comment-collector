#!/usr/bin/env python3
"""
comment_scraper.py - extract all comments from an Instagram, Facebook or X (Twitter) post to CSV.

These sites have no free public API for comments, so this script drives a real
Chromium browser with Playwright. You log in once in that browser window; the
login is saved in a local profile folder and reused on later runs.

Setup (once):
    pip install playwright
    playwright install chromium

Usage:
    python comment_scraper.py "https://www.instagram.com/p/XXXXXXXX/"
    python comment_scraper.py "https://www.facebook.com/somepage/posts/123..." -o fb.csv
    python comment_scraper.py "https://x.com/someone/status/123..." --max-rounds 300

On the first run, log in inside the browser window that opens, go back to the
post if needed, then press Enter in the terminal to start collecting.

Options:
    -o / --output       CSV file to write (default: comments_<platform>_<timestamp>.csv)
    --max-rounds        max scroll/expand cycles (default 200); raise it for huge posts
    --patience          stop after this many cycles with no new comments (default 6)
    --delay             seconds to wait after each cycle (default 2.0)
    --profile           browser profile folder that keeps you logged in
    --channel chrome    use your installed Google Chrome instead of bundled Chromium
    --platform          force instagram|facebook|x if the URL isn't recognised
    --no-wait           don't pause for login (use once the profile is logged in)
    --headless          run without a visible window (implies --no-wait)

Note: these sites change their page layout often. If the script suddenly finds
0 comments, the selectors in the *_EXTRACT_JS blocks below need updating.
Automated collection may be against a site's terms; use it on posts you have a
right to collect, and keep --delay reasonable to avoid rate limits.
"""

import argparse
import csv
import os
import random
import sys
import time
from datetime import datetime
from urllib.parse import urlparse

from playwright.sync_api import sync_playwright

CSV_FIELDS = [
    "platform", "comment_id", "parent_id", "is_reply", "author", "handle",
    "text", "timestamp", "likes", "permalink",
]

# --------------------------------------------------------------------------- #
# X / Twitter
# --------------------------------------------------------------------------- #
X_EXTRACT_JS = r"""
() => {
  const out = [];
  const m = location.pathname.match(/status\/(\d+)/);
  const postId = m ? m[1] : null;

  // Everything below the "Discover more" heading is unrelated suggested posts.
  let stopAt = null;
  for (const h of document.querySelectorAll('h2, [role="heading"]')) {
    if (/^(Discover more|More posts)/i.test((h.innerText || '').trim())) { stopAt = h; break; }
  }

  for (const art of document.querySelectorAll('article[data-testid="tweet"]')) {
    if (stopAt && (stopAt.compareDocumentPosition(art) & Node.DOCUMENT_POSITION_FOLLOWING)) continue;
    const t = art.querySelector('a[href*="/status/"] time');
    const link = t ? t.closest('a') : null;
    const idm = link ? link.getAttribute('href').match(/status\/(\d+)/) : null;
    if (!idm) continue;
    const id = idm[1];
    if (id === postId) continue;               // the post itself

    let author = '', handle = '';
    const nameBox = art.querySelector('[data-testid="User-Name"]');
    if (nameBox) {
      const parts = [...nameBox.querySelectorAll('span')]
        .map(s => (s.innerText || '').trim()).filter(Boolean);
      author = parts[0] || '';
      handle = parts.find(s => s.startsWith('@')) || '';
    }
    const textEl = art.querySelector('[data-testid="tweetText"]');
    const likeBtn = art.querySelector('[data-testid="like"], [data-testid="unlike"]');
    const lm = likeBtn ? (likeBtn.getAttribute('aria-label') || '').match(/([\d,.]+)/) : null;

    out.push({
      comment_id: id, parent_id: '', is_reply: '',
      author, handle,
      text: textEl ? textEl.innerText.trim() : '',
      timestamp: t.getAttribute('datetime') || '',
      likes: lm ? lm[1].replace(/,/g, '') : '0',
      permalink: link.href,
    });
  }
  return out;
}
"""
X_BUTTONS = r"^(Show more replies|Show additional replies.*|Show replies|Show probable spam|Show)$"
X_ITEM_SELECTOR = 'article[data-testid="tweet"]'

# --------------------------------------------------------------------------- #
# Facebook
# --------------------------------------------------------------------------- #
FB_EXTRACT_JS = r"""
() => {
  const out = [];
  for (const art of document.querySelectorAll('div[role="article"][aria-label]')) {
    const own = el => el.closest('[role="article"]') === art;   // skip nested replies' content
    const label = art.getAttribute('aria-label') || '';

    // Permalink of the comment carries comment_id / reply_comment_id.
    let id = '', parent = '', permalink = '', ts = '';
    for (const a of art.querySelectorAll('a[href*="comment_id="]')) {
      if (!own(a)) continue;
      const u = new URL(a.href, location.href);
      const cid = u.searchParams.get('comment_id');
      const rid = u.searchParams.get('reply_comment_id');
      if (rid) { id = rid; parent = cid || ''; } else { id = cid || ''; }
      permalink = a.href;
      ts = (a.innerText || '').trim();
      break;
    }

    let author = '';
    for (const a of art.querySelectorAll('a[role="link"], a')) {
      if (!own(a)) continue;
      const txt = (a.innerText || '').trim();
      if (txt && !(a.href || '').includes('comment_id=')) { author = txt.split('\n')[0]; break; }
    }
    if (!author) {
      const m = label.match(/^(?:Comment|Reply) by (.+?)(?: to | \d| a | an | about | Just)/i);
      if (m) author = m[1];
    }

    const seen = new Set();
    const text = [...art.querySelectorAll('div[dir="auto"]')]
      .filter(own)
      .map(d => (d.innerText || '').trim())
      .filter(s => s && !seen.has(s) && seen.add(s))
      .join('\n');

    const react = [...art.querySelectorAll('[aria-label*="reaction" i]')].find(own);
    const rm = react ? (react.getAttribute('aria-label') || '').match(/([\d,.]+\s*[KM]?)/i) : null;

    const isReply = !!parent || /^Reply/i.test(label) ||
      !!(art.parentElement && art.parentElement.closest('[role="article"][aria-label]'));

    out.push({
      comment_id: id || ('h' + Math.abs([...(author + text)].reduce((h, c) => (h * 31 + c.charCodeAt(0)) | 0, 7))),
      parent_id: parent, is_reply: isReply ? 'yes' : 'no',
      author, handle: '', text, timestamp: ts,
      likes: rm ? rm[1].replace(/[,\s]/g, '') : '0',
      permalink,
    });
  }
  return out;
}
"""
FB_BUTTONS = (
    r"^(View (\d+ )?more (comments|replies)|View all \d+ repl(y|ies)|View \d+ repl(y|ies)"
    r"|View previous comments|View more comments|\d+ repl(y|ies)|.*replied · \d+ repl(y|ies)|See more)$"
)
FB_ITEM_SELECTOR = 'div[role="article"][aria-label]'

# --------------------------------------------------------------------------- #
# Instagram
# --------------------------------------------------------------------------- #
# Every comment has a timestamp link like /p/<code>/c/<comment_id>/ (or
# /c/<parent_id>/r/<reply_id>/ for replies). We find those links and climb to
# the largest ancestor that contains only that one comment.
IG_EXTRACT_JS = r"""
() => {
  const out = [];
  const links = [...document.querySelectorAll('a[href*="/c/"]')].filter(a => a.querySelector('time'));
  for (const link of links) {
    const href = link.getAttribute('href');
    const m = href.match(/\/c\/(\d+)(?:\/r\/(\d+))?/);
    if (!m) continue;
    const id = m[2] || m[1];
    const parent = m[2] ? m[1] : '';

    let box = link;
    while (box.parentElement &&
           box.parentElement.querySelectorAll('a[href*="/c/"] time').length === 1 &&
           box.parentElement !== document.body) {
      box = box.parentElement;
    }

    let author = '';
    for (const a of box.querySelectorAll('a[href^="/"]')) {
      const h = a.getAttribute('href');
      const txt = (a.innerText || '').trim();
      if (/^\/[^\/]+\/$/.test(h) && txt) { author = txt; break; }
    }

    const junk = /^(Reply|See translation|Hide replies|View replies.*|Like|Liked by.*|[\d,.]+[KM]? likes?|\d+[smhdw]|Edited|·|Verified|Author)$/i;
    const texts = [...box.querySelectorAll('span[dir="auto"], h1[dir="auto"], div[dir="auto"]')]
      .map(s => (s.innerText || '').trim())
      .filter(s => s && s !== author && !junk.test(s));
    texts.sort((a, b) => b.length - a.length);

    let likes = '0';
    for (const el of box.querySelectorAll('span, button, a')) {
      const lm = (el.innerText || '').trim().match(/^([\d,.]+[KM]?) likes?$/i);
      if (lm) { likes = lm[1].replace(/,/g, ''); break; }
    }

    const t = link.querySelector('time');
    out.push({
      comment_id: id, parent_id: parent, is_reply: parent ? 'yes' : 'no',
      author, handle: author ? '@' + author : '',
      text: texts[0] || '',
      timestamp: t.getAttribute('datetime') || '',
      likes, permalink: link.href,
    });
  }
  return out;
}
"""
IG_BUTTONS = r"^(View (all )?(\d+ )?repl(y|ies)( \(\d+\))?|View more replies|Load more comments|View all \d+ comments)$"
IG_ITEM_SELECTOR = 'a[href*="/c/"] time'
IG_EXTRA_CLICK_SELECTOR = 'svg[aria-label="Load more comments"]'

# --------------------------------------------------------------------------- #
# Shared browser-side helpers
# --------------------------------------------------------------------------- #
CLICK_JS = r"""
([pattern, extraSelector]) => {
  const re = new RegExp(pattern, 'i');
  const targets = new Set();
  for (const el of document.querySelectorAll('[role="button"], button')) {
    const txt = (el.innerText || '').trim();
    if (txt && txt.length < 80 && re.test(txt)) targets.add(el);
  }
  if (extraSelector) {
    for (const el of document.querySelectorAll(extraSelector)) {
      const b = el.closest('button, [role="button"]');
      if (b) targets.add(b);
    }
  }
  let n = 0;
  for (const el of targets) {
    if (!el.isConnected || el.offsetParent === null) continue;   // hidden
    try { el.click(); n++; } catch (e) {}
    if (n >= 15) break;   // don't hammer the site in one go
  }
  return n;
}
"""

SCROLL_JS = r"""
(sel) => {
  const items = document.querySelectorAll(sel);
  if (items.length) {
    const last = items[items.length - 1];
    // Comments often sit in their own scrolling panel (e.g. Instagram's desktop post view).
    // It only loads more when the panel reaches its bottom while its "Loading" spinner is
    // on screen, so scroll the panel and keep it in view instead of scrolling the page.
    let panel = null;
    for (let el = last.parentElement; el && el !== document.documentElement; el = el.parentElement) {
      if (el.scrollHeight > el.clientHeight + 5 && /(auto|scroll)/.test(getComputedStyle(el).overflowY)) {
        panel = el;
        break;
      }
    }
    if (panel) {
      panel.scrollIntoView({block: 'nearest'});
      panel.scrollTop = panel.scrollHeight;
      return true;
    }
    last.scrollIntoView({block: 'end'});
  }
  window.scrollBy(0, window.innerHeight);
  return false;
}
"""

PLATFORMS = {
    "x": (X_EXTRACT_JS, X_BUTTONS, X_ITEM_SELECTOR, None),
    "facebook": (FB_EXTRACT_JS, FB_BUTTONS, FB_ITEM_SELECTOR, None),
    "instagram": (IG_EXTRACT_JS, IG_BUTTONS, IG_ITEM_SELECTOR, IG_EXTRA_CLICK_SELECTOR),
}


def detect_platform(url):
    host = (urlparse(url).hostname or "").lower()
    if host.endswith("instagram.com"):
        return "instagram"
    if host.endswith("facebook.com") or host.endswith("fb.com") or host.endswith("fb.watch"):
        return "facebook"
    if host.endswith("x.com") or host.endswith("twitter.com"):
        return "x"
    return None


def facebook_show_all_comments(page):
    """Facebook defaults to 'Most relevant', which hides many comments. Try switching to 'All comments'."""
    try:
        page.get_by_role("button", name="Most relevant").first.click(timeout=3000)
        page.get_by_text("All comments", exact=False).first.click(timeout=3000)
        page.wait_for_timeout(2000)
        print("Switched Facebook comment filter to 'All comments'.")
    except Exception:
        pass  # filter not present or already set


def scrape(page, platform, max_rounds, patience, delay, on_progress=None, should_stop=None):
    """Collect comments. on_progress(round, rows, new, clicked) is called each cycle;
    should_stop() returning True ends early and returns what was collected so far."""
    extract_js, button_re, item_sel, extra_click = PLATFORMS[platform]
    comments = {}
    idle = 0

    if platform == "facebook":
        facebook_show_all_comments(page)

    for rnd in range(1, max_rounds + 1):
        if should_stop and should_stop():
            break
        clicked = page.evaluate(CLICK_JS, [button_re, extra_click])
        if clicked:
            page.wait_for_timeout(int(delay * 1000))

        before = len(comments)
        for c in page.evaluate(extract_js):
            key = c["comment_id"]
            # keep the longest text seen (handles "See more" expansions)
            if key not in comments or len(c["text"]) > len(comments[key]["text"]):
                comments[key] = c
        new = len(comments) - before

        in_panel = page.evaluate(SCROLL_JS, item_sel)
        if not in_panel:  # a page-wide wheel scroll would push a comment panel off screen
            try:
                page.mouse.wheel(0, 2500)
            except Exception:
                pass
        page.wait_for_timeout(int((delay + random.uniform(0, 0.8)) * 1000))

        if on_progress:
            on_progress(rnd, list(comments.values()), new, clicked)
        else:
            print(f"\rround {rnd}: {len(comments)} comments (+{new}), clicked {clicked} buttons   ", end="", flush=True)

        # A round counts as idle when it adds no comments, even if it clicked something:
        # some buttons stay on the page and get clicked every round without loading anything.
        idle = 0 if new else idle + 1
        if idle >= patience:
            break
    if not on_progress:
        print()
    return list(comments.values())


def write_csv_to(f, rows, platform):
    w = csv.DictWriter(f, fieldnames=CSV_FIELDS)
    w.writeheader()
    for r in rows:
        r = dict(r, platform=platform)
        w.writerow({k: r.get(k, "") for k in CSV_FIELDS})


def write_csv(rows, path, platform):
    with open(path, "w", newline="", encoding="utf-8-sig") as f:  # utf-8-sig so Excel shows emoji/accents
        write_csv_to(f, rows, platform)


def main():
    ap = argparse.ArgumentParser(description="Extract all comments from an Instagram, Facebook or X post to CSV.")
    ap.add_argument("url", help="URL of the post")
    ap.add_argument("-o", "--output", help="output CSV path")
    ap.add_argument("--platform", choices=sorted(PLATFORMS), help="override platform detection")
    ap.add_argument("--max-rounds", type=int, default=200)
    ap.add_argument("--patience", type=int, default=6)
    ap.add_argument("--delay", type=float, default=2.0)
    ap.add_argument("--profile", default=os.path.join(os.path.expanduser("~"), ".comment-scraper-profile"))
    ap.add_argument("--channel", help="e.g. 'chrome' to use installed Google Chrome")
    ap.add_argument("--no-wait", action="store_true", help="don't pause for login")
    ap.add_argument("--headless", action="store_true")
    args = ap.parse_args()

    platform = args.platform or detect_platform(args.url)
    if not platform:
        sys.exit("Couldn't tell the platform from the URL; pass --platform instagram|facebook|x")

    out = args.output or f"comments_{platform}_{datetime.now():%Y%m%d_%H%M%S}.csv"

    with sync_playwright() as p:
        ctx = p.chromium.launch_persistent_context(
            args.profile,
            headless=args.headless,
            channel=args.channel,
            viewport={"width": 1280, "height": 900},
        )
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        page.goto(args.url, wait_until="domcontentloaded")

        if not (args.no_wait or args.headless):
            input("\nLog in in the browser window if needed and make sure the post is open,\n"
                  "then press Enter here to start collecting comments... ")
        else:
            page.wait_for_timeout(4000)

        start = time.time()
        rows = scrape(page, platform, args.max_rounds, args.patience, args.delay)
        ctx.close()

    write_csv(rows, out, platform)
    print(f"Saved {len(rows)} comments to {out} ({time.time() - start:.0f}s)")
    if not rows:
        print("No comments found: check you're logged in, or the site's layout may have changed.")


if __name__ == "__main__":
    main()
