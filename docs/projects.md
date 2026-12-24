# Ableton ↔ FL

![An FL project converted to Ableton Live](projects.jpg)

1. Drop a project from either program. Runout works out the direction.
2. Click **Convert**.
3. Click **Open in Live** or **Open in FL Studio**.

The result goes to your Downloads folder unless you type another one. An earlier conversion is never overwritten.

- **What didn't carry over** is listed track by track in `Conversion report.md`, inside the project.
- **Missing samples?** List your kit folders under **Also look in these folders**, then click **Look for the samples again**.
- **Got an Ableton zip?** Extract it before you open it. From inside the zip, Live can't find the samples.

## FL to Ableton

Drop a zip (**File → Export → Zipped loop package**) or a single `.flp`. You get a Live 12 project with one set per FL arrangement.

| In FL | In Live |
|---|---|
| Channels | One track each. Playlist audio gets a track per mixer insert and row |
| Mixer inserts | Part of the track, a group, or a return, depending on what feeds them |
| Samplers | Simplers. Slide notes become pitch bends |
| Audio clips | Audio clips you can still edit, with trim, stretch, pitch, gain and fades |
| Plugins | The VST3 version, with its settings. Where that can't be done, the plugin is listed |
| Fruity Parametric EQ 2 | EQ Eight: close, not identical. FL's other effects are listed for you to rebuild |
| Automation | Volume, pan, sends, tempo, and an effect's mix or on/off switch. Not plugin knobs |

An Audio Unit whose settings can't move is saved as an `.aupreset`. Channels that never play are left out.

## Ableton to FL

Drop the project folder, a zip of it, or a single `.als`. In Live, run **File → Collect All and Save** first, so samples from other
folders come along.

- **Several sets in one folder:** pick one in its row. The newest is first.
- **Live Packs (`.alp`):** only Live can open them. Double-click it to unpack it, then drop that folder.
- **Clips** become patterns and audio that sound the same, with warp, pitch, gain and fades built in.
- **VST3 plugins** keep their settings. If one isn't installed, install it and reopen the project.
- **Learn my plugins** reads your own FL projects to see how FL stores each plugin you use. It changes nothing in them.
- **Doesn't carry over:** Ableton's own devices, Max for Live, automation and sidechain routing.

## Levels

Both directions match the faders, sampler volumes and clip gains. FL's faders stop at about +5.6 dB and Live's at +6 dB. Louder tracks
are capped and listed.
