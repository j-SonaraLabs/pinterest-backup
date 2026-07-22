# pinterest-backup

Downloads every pin you've saved on Pinterest (all boards, including secret ones) to a local folder, organized by board, with full metadata alongside the images.

## Requirements

- Python 3.9+ and `pip install requests`
- A free Pinterest developer app (5-minute, one-time setup — Pinterest requires this for API access to your account)

## One-time setup

1. Go to https://developers.pinterest.com/, sign in with your Pinterest account, and create an app. "Trial access" is enough for reading your own account.
2. In the app's settings, add this redirect URI exactly: `http://localhost:8085/`
3. Copy the app ID and app secret, then run:

   ```
   python pinterest_backup.py auth --app-id YOUR_ID --app-secret YOUR_SECRET
   ```

   Your browser opens, you click "Allow", and tokens are saved to `~/.pinterest_backup.json` (refreshed automatically afterwards).

## Usage

```
python pinterest_backup.py boards                          # see what you have
python pinterest_backup.py download --out ~/PinterestBackup    # back up everything
python pinterest_backup.py download --board Recipes        # only certain boards
python pinterest_backup.py download --max-pins 5           # quick test run
```

Output layout:

```
PinterestBackup/
  Recipes_123456/
    86420135791.jpg
    86420135792.mp4
    pins.jsonl          <- title, description, source link, alt text per pin
  Travel_654321/
    ...
```

Re-running `download` skips files that already exist, so you can schedule it (cron / Task Scheduler) as an incremental backup.

## Notes and limitations

- Videos are downloaded when the API exposes a video file; otherwise the pin's cover image is saved. For carousel pins the API exposes the primary image.
- Tokens live in `~/.pinterest_backup.json` with file permissions set to owner-only; treat that file like a password.
- If you'd rather not create a developer app at all: the open-source tool `gallery-dl` can download public boards with `gallery-dl https://www.pinterest.com/<username>/`, and Pinterest's Settings → Privacy → "Request your data" gives you an official (but link-based, not image-based) export.
