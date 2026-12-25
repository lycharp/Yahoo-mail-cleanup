<img src="app/logo.svg" width="96" alt="PoquitoWare hummingbird carrying an envelope">

# Yahoo Mail Cleanup

Brought to you by [PoquitoWare](https://poquitoware.com).

Shows which senders fill a Yahoo mailbox, then moves the ones you pick into folders or to Trash. It runs on your own Windows PC or Mac and talks only to Yahoo.

## Start it on Windows
1. Unzip `YahooMailCleanup.zip` (right-click, **Extract All**). Python is included, so there is nothing to install.
2. Double-click **Start Yahoo Cleanup**. If Windows warns about an unknown publisher, choose **More info**, then **Run anyway**.
3. Sign in with your Yahoo address and an [app password](https://help.yahoo.com/kb/SLN15241.html), not your normal password.

## Start it on a Mac
1. Unzip `YahooMailCleanup.zip` and install [Python](https://www.python.org/downloads/macos/) if you don't have it.
2. Double-click **Start Yahoo Cleanup (Mac)**.
3. The first time, macOS will probably block it. Click **Done**, then go to **System Settings > Privacy & Security** and click [**Open Anyway**](https://support.apple.com/102445).
4. Sign in with an app password, as above.

To build the zip yourself, run `python build.py`. It is written to `dist/`.

## What it does
- **Scan** only reads. Emails are grouped by sender with counts, size and unread.
- **Move to folders** creates folders as needed.
- **Delete** moves mail to Trash, which Yahoo empties after 7 days.
- **Nest under** puts those folders inside a parent, such as `2023 > Schwab`.
- **Use last scan** reopens the last scan for 12 hours without asking Yahoo again.
- `.gov` senders are always protected. Click **Protect** to lock others, or list domains in `app/protected.txt`.

## What it keeps on your computer
Your protected senders, the last scan (senders, dates and subjects) and, if you choose Remember, your app password. On Windows the last two are encrypted, and everything is in `%LOCALAPPDATA%\YahooMailCleanup`. On a Mac the password is in your keychain and the rest is in `~/Library/Application Support/YahooMailCleanup`, readable only by your account. This repository holds none of it.
