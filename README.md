<img src="source/icon/icon.png" width="96" alt="">

# XPM2ADG

Turns MPC drum and keygroup programs (`.xpm`) into racks for Ableton Live 12 (`.adg`).

XPM2ADG is free. If it saves you time, you can support it on [Ko-fi](https://ko-fi.com/xpm2adg). Nothing is locked.

## What it does

- **Drum programs** become a Drum Rack with a Simpler per pad: samples, layers, tuning, volume, pan, velocity, envelopes, filters, choke groups and loops with Warp.
- **Keygroup programs** become an Instrument Rack with Sampler: key and velocity zones, root notes, envelopes, filters, LFOs, the modulation wheel, mono and polyphony.
- **Insert effects** are replaced by stock Live devices with settings matched to the MPC.
- **Whole expansions at once.** Choose a folder and every program in it is converted. Samples are copied and shared between the kits of an expansion, and your original files are not changed.
- **A log** lists only what failed or sounds different from the MPC.

It aims for the same character, not a bit-for-bit copy. Converted kits are quieter than on the MPC on purpose, to leave headroom.

## What you need

- A Mac with Apple Silicon and macOS 13 or later
- Ableton Live 12. It was made and tested with **Live 12.4.17 Suite**. Keygroups need Sampler, and some effects use devices that only come with Suite, a few of them Max for Live. Other editions and older 12 versions are untested.
- MPC programs with their WAV files in the same folder

## Install

1. Download the zip, unzip it and move the app to your Applications folder.
2. Open it. The app is not signed by Apple, so macOS blocks it the first time.
3. Open **System Settings > Privacy & Security**, scroll down and click **Open Anyway**. You only do this once.

## Use

1. Click **Add expansion folders…** or **Add XPMs…**, or drop them on the window.
2. Choose an output folder. It must be outside your original kits.
3. Click **Convert**. macOS may ask for access to the folders.
4. Drag the `.adg` files into Live. Keep the `Samples` folder next to them, because the racks use the WAVs in it.

You can cancel at any time. To go on later, start again and choose **Skip** for the kits that are already there.

The app is in Korean on a Korean Mac and in English everywhere else. The button at the bottom switches the language.

## What it does not convert

- Programs saved in the new format of MPC 3
- Plugin, MIDI, clip and audio programs
- XYFX, and a few settings that Live has no counterpart for. The log names them.
- Kits whose WAV files are missing. If only some are missing, those pads stay empty.

In the author's library of about 3,300 programs, about 3,200 were converted. The rest were other program types, empty programs, or kits without their samples.

## Check it yourself

The whole source is in [`source`](source). The app on the Releases page is built from it by GitHub, not on the author's computer: the [Build](../../actions) log shows every step, and `SHA256.txt` has the checksum of the zip.

To build it on your own Mac you need Python 3.12:

```sh
cd source
python3.12 -m venv ../.venv
../.venv/bin/python -m pip install -r requirements.txt
QT_QPA_PLATFORM=offscreen ../.venv/bin/python -m unittest
sh build.sh
```

The device templates in `templates.gz` and `effects.gz` are Live's own default devices without any preset or pack content. `prepare_templates.py` shows how they were made.

## Problems and ideas

Please [open an issue](../../issues) and add what the log says. The log is in the `XPM2ADG Logs` folder, next to the app or in the output folder. **Issues are public and the log contains your folder paths and kit names**, so take out what you do not want to show.

## Legal

XPM2ADG is an independent project. It is not affiliated with or endorsed by Ableton AG, Akai Professional or inMusic. Ableton and Live are trademarks of Ableton AG. Akai Professional and MPC are trademarks of inMusic Brands.

The app comes as is, without any warranty. Please keep a backup of anything important.

No samples, kits or presets come with the app. Converted kits contain the samples of the original kits, so check the license of the samples before you share them.

The app sends nothing over the internet. It contains Qt for Python (LGPL 3), Python, PyObjC and the PyInstaller bootloader. Their licenses are in `LICENSES.txt` and in the app under **About > Licenses**.
