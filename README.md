# Yahoo Mail Cleanup

Shows which senders fill a Yahoo mailbox, then moves the ones you pick into folders or to Trash. It runs on your own Windows PC and talks only to Yahoo.

## Start it
1. Unzip `YahooMailCleanup.zip` (right-click, **Extract All**). Python is included, so there is nothing to install.
2. Double-click **Start Yahoo Cleanup**. If Windows warns about an unknown publisher, choose **More info**, then **Run anyway**.
3. Sign in with your Yahoo address and an [app password](https://help.yahoo.com/kb/SLN15241.html), not your normal password.

To build the zip yourself, run `python build.py`. It is written to `dist/`.

## What it does
- **Scan** only reads. Emails are grouped by sender with counts, size and unread.
- **Move to folders** creates folders as needed.
- **Delete** moves mail to Trash, which Yahoo empties after 7 days.
- **Nest under** puts those folders inside a parent, such as `2023 > Schwab`.
- **Use last scan** reopens the last scan for 12 hours without asking Yahoo again.
- `.gov` senders are always protected. Click **Protect** to lock others, or list domains in `app/protected.txt`.

## What it keeps on your PC
Your protected senders, the last scan (senders, dates and subjects) and, if you choose Remember, your app password. Windows encrypts the last two. They are all in `%LOCALAPPDATA%\YahooMailCleanup`. This repository holds none of it.
