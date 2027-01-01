<img src="source/icon/icon.png" width="96" alt="">

# XPM2ADG

Turns MPC drum and keygroup programs (`.xpm`) into racks for Ableton Live 12 (`.adg`).

XPM2ADG is free. If it saves you time, you can support it on [Ko-fi](https://ko-fi.com/xpm2adg). Nothing is locked.

<img src="screenshot.png" width="800" alt="The XPM2ADG window: add XPMs or expansion folders, choose an output folder, convert">

## What it does

- **Drum programs** become a Drum Rack with a Simpler per pad: samples, layers, tuning, volume, pan, velocity, envelopes, filters, choke groups and loops with Warp.
- **Keygroup programs** become an Instrument Rack with Sampler: key and velocity zones, root notes, envelopes, filters, LFOs, the modulation wheel, mono and polyphony.
- **Insert effects** are replaced by stock Live devices with settings matched to the MPC.
- **Whole expansions at once.** Choose a folder and every program in it is converted. Samples are copied and shared between the kits of an expansion, and your original files are not changed.
- **Previews in Live's browser.** A kit keeps the preview that came with it. Kits without one get a short preview made from their samples.
- **A log** lists only what failed or sounds different from the MPC.

## It is not a 100 % copy

The MPC and Live have different sound engines. Filters, envelopes, LFOs and effects do not work the same way in both, and some MPC settings have no counterpart in Live at all. XPM2ADG aims for the same character: many settings were measured on both sides and matched, others are the closest that Live offers. The log names the known differences of each kit. Converted kits are usually quieter than on the MPC, to leave headroom.

So please use your ears, and keep your original kits.

## For your own kits

XPM2ADG is made for one thing: taking the MPC kits **you own** with you to Live. It contains no samples, kits or presets, and it does not unlock anything. Please do not use it to pass on packs that you have no right to share.

## Compatibility

54 packs were converted while making this app. See the [compatibility list](COMPATIBILITY.md).

## What you need

- A Mac with Apple Silicon and macOS 13 or later, or a PC with 64-bit Windows 10 or 11
- Ableton Live 12. It was made and tested with **Live 12.4.17 Suite**. Keygroups need Sampler, and some effects use devices that only come with Suite, a few of them Max for Live. Other editions and older 12 versions are untested.
- MPC programs with their WAV files in the same folder

## Install

Download the zip for your system from the [Releases](../../releases) page and unzip it.

**Mac:** Move the app to your Applications folder and open it. The app is not signed by Apple, so macOS blocks it the first time. Open **System Settings > Privacy & Security**, scroll down and click **Open Anyway**. You only do this once.

**Windows:** Keep the whole folder together and open `XPM2ADG 2.5.exe` in it. The app is not signed, so Windows may show a blue warning the first time. Click **More info > Run anyway**.

## Use

1. Click **Add expansion folders…** or **Add XPMs…**, or drop them on the window. Add the **expansion folders themselves**, not the folder that holds them all ([why](#add-each-expansion-on-its-own)).
2. Choose an output folder. It must be outside your original kits. On Windows take a short path such as `D:\XPM2ADG`, because it stops at 260 characters.
3. Click **Convert**. macOS may ask for access to the folders.
4. Drag the `.adg` files into Live. Keep the `Samples` folder next to them, because the racks use the WAVs in it.

You can cancel at any time. To go on later, start again and choose **Skip** for the kits that are already there.

The app is in Korean on a Korean system and in English everywhere else. The button at the bottom switches the language.

### Add each expansion on its own

XPM2ADG makes one pack out of each folder that you add. If your expansions are all in one folder, such as `MPC Content`, open it, select the expansions in it and add those. You can add many at once: hold ⌘ or Shift in the Mac's folder window, or select them in Finder or Explorer and drop them on the window.

```
Output folder
├─ Deep House                  <- add this one to Live
│  ├─ Ableton Folder Info      <- the previews
│  ├─ Drums                    <- the racks
│  ├─ Samples
│  └─ Reports
└─ Korg M1                     <- and this one
   ├─ Ableton Folder Info
   ├─ Instruments              <- the racks
   ├─ Samples
   └─ Reports
```

This way each expansion is a pack of its own in Live, with its own racks, samples and previews, so it is easy to find, move, convert again or delete. If you add `MPC Content` itself, the kits still work and have previews, but all expansions end up in one pack with their samples mixed together.

### Previews

Live plays previews only for folders that it knows as a Pack, so XPM2ADG makes one out of each expansion. Open the output folder in Finder or Explorer, select the **expansion folders** in it and drag them onto **Places** in Live's browser, just above **Add Folder…**. They show up under **Packs**, and a click on a kit plays its preview. **Add Folder…** works too, but takes one folder at a time.

- Do not add the output folder that holds them all: Live finds no previews that way. Only if you converted single XPMs instead of folders, the output folder itself is the pack.
- If you added a folder before it had previews, remove it from the sidebar and add it again.
- Version 2.4 put all previews at the top of the output folder. Kits from 2.4 keep working that way. To get a pack for each expansion, convert them again with 2.5 into a new output folder.
- Live looks for new kits in a Pack only when it starts. Restart it after converting more.
- **Uninstall Live Pack** in Live moves the whole folder of that expansion, with your converted kits, to the trash.
- A preview made from the samples is dry: it has no filters and no effects.
- There are no previews in the User Library or in a Live project folder.

## What it does not convert

- Programs saved in the new format of MPC 3
- Plugin, MIDI, clip and audio programs
- XYFX, and a few settings that Live has no counterpart for. The log names them.
- Kits whose WAV files are missing. If only some are missing, those pads stay empty.

In the author's library of about 3,300 programs, about 3,200 were converted. The rest were other program types, empty programs, or kits without their samples.

## Check it yourself

The whole source is in [`source`](source). The app on the Releases page is built from it by GitHub, not on the author's computer: the [Build](../../actions) log shows every step, and `SHA256.txt` has the checksum of the zip.

To build it yourself you need Python 3.12. On a Mac:

```sh
cd source
python3.12 -m venv ../.venv
../.venv/bin/python -m pip install -r requirements.txt
QT_QPA_PLATFORM=offscreen ../.venv/bin/python -m unittest
sh build.sh
```

The device templates in `templates.gz` and `effects.gz` are Live's own default devices without any preset or pack content. `prepare_templates.py` shows how they were made.

## How it was made

One MPC and Live user made this app with [Claude Code](https://claude.com/claude-code). Yes, it is vibe coded: the AI wrote the code, the human had the ideas, listened to the kits and said what was wrong. MPC and Live were recorded side by side to measure the settings, and automatic tests check the converter. There can still be bugs. That is one reason why the whole source is here.

## What about Live 13?

No plans for now. I have a little son, and until he turns into a proper human being, the household budget is spoken for. So I am staying on Live 12, and so is XPM2ADG.

Live normally opens racks from older versions, so your converted kits may well work in 13, but I cannot test that. The source is open, so anyone who wants to take it to Live 13 is welcome to.

## Problems and ideas

Please [open an issue](../../issues) and add what the log says. The log is in the `XPM2ADG Logs` folder, next to the app or in the output folder. **Issues are public and the log contains your folder paths and kit names**, so take out what you do not want to show.

## License

XPM2ADG is free software under the [GNU General Public License, version 3](LICENSE). You may use, change and share it. If you share a changed version, you have to share its source under the same license.

## Legal

XPM2ADG is an independent project. It is not affiliated with or endorsed by Ableton AG, Akai Professional or inMusic. Ableton and Live are trademarks of Ableton AG. Akai Professional and MPC are trademarks of inMusic Brands.

The app comes as is, without any warranty. Please keep a backup of anything important.

No samples, kits or presets come with the app. Converted kits contain the samples of the original kits, so check the license of the samples before you share them.

The app sends nothing over the internet. It contains Qt for Python (LGPL 3), Python, PyObjC and the PyInstaller bootloader. Their licenses are in `LICENSES.txt` and in the app under **About > Licenses**.
