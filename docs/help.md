# Help

## YouTube

- **"Google hasn't verified this app":** it's your own project, so that's fine. Click **Advanced**, then the link to your app. If you
  see a **Continue** button, click that.
- **"Access blocked":** your Google project is still in testing. Click **Cancel** in Runout, then do step 4 of
  [the YouTube setup](accounts.md#youtube) and sign in again.
- **You have to sign in every week:** same cause, same fix.
- **You closed the browser tab:** click **Open the page again** in Runout.
- **The thumbnail isn't the one Runout made:** YouTube only allows that on [phone-verified channels](https://www.youtube.com/verify).

## BeatStars

- **"BeatStars needs you to log in again":** click **Connect BeatStars**, then **Retry** on the beat. The video isn't rendered again.
- **An upload fails:** BeatStars may have changed its site. There's a screenshot next to the log. Please
  [report it](https://github.com/pikruse/runout/issues).

## Buffer

- **"CERTIFICATE_VERIFY_FAILED":** that was a bug in Runout for Mac. [Update](install.md#update) to 1.1.0-beta.2 or newer.
- **"Buffer doesn't accept this API key":** copy the whole key again, or
  [create a new one](https://publish.buffer.com/settings/api). A key that worked before stays saved until a new one works.
- **"Couldn't reach Buffer":** check your internet connection, then click **Refresh from Buffer** in the **Reels** tab.

## Everything else

- **The window doesn't open:** look at the end of the log, listed below.
- **"macOS blocked access":** turn the folder on for Runout in **System Settings → Privacy & Security → Files and Folders**.
- **A converted project misses samples:** see [Ableton ↔ FL](projects.md).

Still stuck? [Open an issue](https://github.com/pikruse/runout/issues) and paste the end of the log. Check it first for names or links
you'd rather keep private.

## Your files and logins

Runout has no account and no server of its own, and it doesn't track you. Files only go to the services you connect.

| What | Mac | Windows |
|---|---|---|
| Settings and logins | `~/Library/Application Support/Runout` | `%LOCALAPPDATA%\Runout` |
| Videos | `~/Movies/Runout` | `Videos\Runout` |
| Converted projects | `~/Downloads` | `Downloads` |
| Log | `~/Library/Logs/Runout.log` | `%LOCALAPPDATA%\Runout\Runout.log` |

Don't share the first folder: your logins and Buffer key are in it. Only your own user account can read it. To start over, quit Runout
and delete it.
