# Comment Collector

Saves every comment from an Instagram, Facebook or X post to a CSV file.
It runs on your own computer and opens in your web browser.

| File | What it is |
|---|---|
| `app.py` + `ui.html` | The app: a small local server and its web interface |
| `comment_scraper.py` | The collecting engine (also usable alone from the command line) |
| `build.py` | Packages the app as one double-clickable file for the OS you run it on |
| `.github/workflows/build.yml` | Builds the Windows, Mac and Linux files on GitHub for you |
| `site/public/index.html` | The download page for Firebase Hosting |
| `firebase.json` | Firebase Hosting settings |

## Run it from source

    pip install -r requirements.txt
    python app.py

## 1. Build the apps

You can only build for the system you're on, so pick one:

**A. On GitHub (builds all three for you).** Put this folder in a GitHub repository, open
the **Actions** tab, choose **Build apps** and **Run workflow**. When it finishes, download
the three files from the run's **Artifacts** section and put them in `site/public/downloads/`.

**B. On your own computers.** On each one:

    pip install -r requirements.txt pyinstaller
    python build.py

This puts `CommentCollector-Windows.exe`, `CommentCollector-macOS.zip` or
`CommentCollector-Linux.zip` in `site/public/downloads/`.

## 2. Put the download page on Firebase (free)

1. Go to https://console.firebase.google.com, click **Add project**, give it a name
   (this becomes your web address, e.g. `comment-collector-abc12`). You can turn Google
   Analytics off. The free **Spark** plan is enough; no card needed.
2. Install the Firebase tool (needs Node.js from https://nodejs.org) and sign in:

       npm install -g firebase-tools
       firebase login

3. From this folder:

       firebase deploy --only hosting --project YOUR-PROJECT-ID

Your page is now live at `https://YOUR-PROJECT-ID.web.app`.

### Free plan limits

Firebase's free hosting allows 10 GB of storage but only **360 MB of downloads per day**.
Each app file is about 70 MB, so that's roughly 5 downloads a day. If you expect more,
serve the files from GitHub Releases instead (free, no daily limit):

1. Push a tag (`git tag v1.0.0 && git push --tags`): the workflow creates a Release with the three files.
2. In `site/public/index.html`, change `const BASE = "downloads/";` to
   `const BASE = "https://github.com/OWNER/REPO/releases/latest/download/";`
3. Run `firebase deploy` again. You can then leave `site/public/downloads/` empty.

## Notes

- The apps aren't code-signed, so Windows and macOS ask once before opening them. The
  download page explains how to get past that.
- The Mac build from GitHub's `macos-latest` runs on Apple Silicon (M1 and later).
- If it ever finds 0 comments, the sites have changed their pages and the selectors in
  `comment_scraper.py` need updating.
