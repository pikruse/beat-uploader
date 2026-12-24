# Runout

Runout does what comes after the beat is made. It's a free desktop app for Mac and Windows.

- **Beats:** makes a video that moves with your beat, and uploads or schedules it to YouTube and BeatStars.
- **Reels:** schedules vertical videos to Instagram, TikTok and YouTube Shorts.
- **Ableton ↔ FL:** turns an Ableton Live project into an FL Studio one, or the other way around.

![Runout rendering a beat, with two more ready to upload](docs/beats.jpg)

Runout is in beta. It works, but you may run into bugs. [Tell me about them](https://github.com/pikruse/runout/issues).

## Download

| Your computer | Download |
|---|---|
| Mac with an M-series chip | [Runout-apple-silicon.pkg](https://github.com/pikruse/runout/releases/download/v1.1.0-beta.2/Runout-apple-silicon.pkg) |
| Mac with an Intel chip | [Runout-intel.pkg](https://github.com/pikruse/runout/releases/download/v1.1.0-beta.2/Runout-intel.pkg) |
| Windows 10 or 11 | [Runout-Setup.exe](https://github.com/pikruse/runout/releases/download/v1.1.0-beta.2/Runout-Setup.exe) |

Macs need macOS 13.5 or newer. To see which chip yours has, choose **About This Mac** in the Apple menu. Every version is on the
[releases page](https://github.com/pikruse/runout/releases).

Your computer warns you the first time, because Runout isn't signed with a paid certificate:

- **Mac:** click **Done** in the warning. Then open **System Settings → Privacy & Security**, scroll down and click **Open Anyway**.
- **Windows:** click **More info**, then **Run anyway**.

[More about installing, updating and removing](docs/install.md)

## Your first beat

1. Name the file like `NightDrive 140 pk.mp3`, so Runout knows the name, BPM and producer.
2. Drop it in the window.
3. Click **Render 1 beat**. The video lands in `Movies/Runout` on a Mac, or `Videos\Runout` on Windows.

This works without any account.

<a name="youtube"></a>
To upload as well, [connect YouTube, BeatStars or Buffer](docs/accounts.md). You only need the ones you use.

## Guides

- [Connect your accounts](docs/accounts.md)
- [Beats](docs/beats.md): scheduling, titles, tags, BeatStars, and what's in the video
- [Reels](docs/reels.md): captions, trial reels, ManyChat and Buffer's limits
- [Ableton ↔ FL](docs/projects.md): what carries over and what doesn't
- [Help](docs/help.md): when something goes wrong, and where your files and logins are
- [For developers](docs/developers.md): run it from the code, use the command line, make a release

## License

Copyright 2026 Peter Kruse. Runout is free software under the [GNU General Public License v3](LICENSE), without a warranty.
The installers include [other people's work](docs/developers.md#other-peoples-work), each under its own license.

Runout isn't connected to Ableton, Image-Line, BeatStars, Buffer, Google, Instagram or TikTok.
