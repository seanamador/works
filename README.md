# Sean Amador — Works

Live site: https://seanamador.github.io/works/

All works live in `content.json`. Edit them with the local admin instead of editing the file by hand.

## Run the admin

```bash
python3 admin/server.py
```

It opens http://127.0.0.1:4321/admin/ in your browser. It runs only on your Mac and needs nothing installed beyond Python 3.

- **Sections:** rename a section, show or hide it, and choose its order: newest first, oldest first, or manual (↑ ↓).
- **Items:** edit the title, roles/details and date, untick "Shown on site" to hide an item, move it to another section, or remove it.
- **Dates:** never appear on the site; they only set the order. Dates for YouTube and Instagram links are filled in automatically.
- **Add a link:** paste a YouTube or Instagram link. For YouTube links the title and date are filled in for you.
- **Photography:** drop photos in to upload them to Cloudinary. The date comes from the photo's camera data when it has any.
- **Save** (⌘S) writes `content.json`. **Publish** commits it and pushes, and the live site updates in about a minute.
- **Preview site** shows your saved changes locally before you publish.

## Cloudinary setup (once)

1. Copy `.env.example` to `.env`.
2. In Cloudinary, open **Settings → API Keys** and paste either the `CLOUDINARY_URL` value or the cloud name, API key and API secret into `.env`.
3. Restart the admin.

`.env` is git-ignored, so your keys never get committed or published. Uploads are signed by the local server, so the secret never reaches the browser.

## Backups

Every save keeps a copy of the previous `content.json` in `admin/backups/` (the last 30, git-ignored). Git history also has every published version.
