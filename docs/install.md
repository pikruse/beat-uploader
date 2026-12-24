# Install, update, remove

Download the file for your computer from the [front page](../readme.md#download). Runout is free and isn't signed with a paid
Apple or Microsoft certificate. That's why your computer warns you the first time.

## Mac

1. Double-click the `.pkg` file. macOS says it couldn't check it for malware. Click **Done**, not Move to Trash.
2. Open **System Settings → Privacy & Security** and scroll down to the message about Runout. Click **Open Anyway**.
3. Enter your password, then follow the installer.
4. Open **Runout** from Applications. This time there's no warning.

macOS may ask whether Runout can use a folder. Click **Allow**, or Runout can't read or save there.

## Windows

1. If your browser holds the download back, choose **Keep**.
2. Double-click `Runout-Setup.exe`. When "Windows protected your PC" shows, click **More info**, then **Run anyway**.
3. Follow the installer. You don't need an administrator password.
4. Open **Runout** from the Start menu.

If Runout says WebView2 is missing, install it from the page that opens, then start Runout again. Windows 11 has it built in.

## Update

Quit Runout and install the newer version over the old one. Your settings and logins stay.

Versions with "beta" in their name are marked **Pre-release** on the [releases page](https://github.com/pikruse/runout/releases).
They have the newest fixes and get less testing.

## Remove

- **Mac:** drag Runout from Applications to the Trash.
- **Windows:** **Settings → Apps → Installed apps → Runout → Uninstall**.

Your settings and logins stay behind. [Help](help.md#your-files-and-logins) says where they are.

## Coming from Beat Uploader

Runout is Beat Uploader's new name. Quit Beat Uploader, then open Runout. The first time, it brings over your logins,
settings, waiting reels and learned plugins, and opens one browser tab to fetch the choices you made on the old page.

If something is missing, run `Runout.command` from the old project folder once. The old `.env` file isn't read anymore.
