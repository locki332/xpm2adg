"""Sound previews for Live's browser.

Checked in Live 12.4.17: a rack gets a preview only inside a Pack. Live takes a folder for a Pack when it is added with
'Ableton Folder Info/Properties.cfg' inside, and then plays 'Ableton Folder Info/Previews/<path of the rack>.adg.wav' (or .mp3, .ogg).
Only the info folder at the top of the added folder counts. Every expansion has its own, so each one is a Pack by itself.
"""
from array import array
import audioop  # in Python up to 3.12
import math
import os
from pathlib import Path
import shutil
import struct
import uuid

from reverse_pcm import read_audio

INFO = 'Ableton Folder Info'
VENDOR = 'XPM2ADG'
KINDS = ('.wav', '.mp3', '.ogg')
RATE, WIDTH = 44100, 4
HEADROOM = 16  # the sum of the voices stays below full scale
PEAK = .5
MOST_PADS = 16
FADE = .06


def of_others(folder):
    """Whether folder has Live data that did not come from here."""
    info = folder / INFO
    settings = info / 'Properties.cfg'
    if settings.exists():
        return f'"{VENDOR}"' not in settings.read_text(encoding='utf-8', errors='replace')
    return (folder / 'Ableton Project Info').exists() or info.exists() and any(item.name not in ('Previews', '.DS_Store') for item in info.iterdir())


def pack_folder(root):
    """The preview folder of root, which becomes a Pack. None for a folder with other Live data: a User Library, a project, a real Pack."""
    info = root / INFO
    settings = info / 'Properties.cfg'
    if of_others(root) or of_others(root.parent):
        return None
    if settings.exists():
        return info / 'Previews'
    info.mkdir(parents=True, exist_ok=True)
    name = (root.name or VENDOR).replace('\\', ' ').replace('"', "'")
    # Live tells Packs apart by this ID, so every folder has its own.
    settings.write_bytes((f'Ableton#04I\n\nFolderConfigData\n{{\n  String PackUniqueID = "xpm2adg.{uuid.uuid4()}";\n  String PackDisplayName = "{name}";\n'
                        f'  String PackVendor = "{VENDOR}";\n  Int PackMinorVersion = 0;\n  Int PackMajorVersion = 1;\n  Int PackRevision = 1;\n}}\n').encode())
    return info / 'Previews'


def mpc_preview(source):
    """The preview that came with the kit: '[Previews]/Kit.xpm.wav' next to the kit or one folder up."""
    for folder in (source.parent / '[Previews]', source.parent.parent / '[Previews]', source.parent):
        try:
            files = sorted(folder.iterdir())
        except OSError:
            continue
        for file in files:
            if file.suffix.lower() not in KINDS or file.stem.strip().casefold() != source.name.casefold() or not file.is_file():
                continue
            try:
                if file.suffix.lower() == '.wav':
                    read_audio(file)
                elif not file.stat().st_size:
                    continue
            except ValueError:
                continue
            return file
    return None


def stereo(voice, cents, seconds):
    """A voice as 32-bit stereo at RATE, as long as it sounds, at most seconds."""
    audio = read_audio(voice['file'])
    ratio = 2 ** (cents / 1200)
    need = math.ceil(seconds * audio.rate * ratio) + 2
    start, end, loop = voice['start'], voice['end'], voice.get('loop')
    last = loop[1] if loop else end
    with voice['file'].open('rb') as stream:
        stream.seek(audio.offset + start * audio.stride)
        data = stream.read(min(need, last - start + 1) * audio.stride)
        if loop and need > last - start + 1:
            stream.seek(audio.offset + loop[0] * audio.stride)
            again = stream.read((loop[1] - loop[0] + 1) * audio.stride)
            missing = (need - (last - start + 1)) * audio.stride
            data += (again * (missing // len(again) + 1))[:missing]
    if audio.tag == 3:
        data = array('h', (round(32767 * max(-1, min(1, value))) if value == value else 0 for value in array('f', data))).tobytes()
    elif audio.bits == 8:  # stored without a sign
        data = audioop.lin2lin(audioop.bias(data, 1, -128), 1, 2)
    else:
        data = audioop.lin2lin(data, audio.bits // 8, 2)
    if audio.channels == 1:
        data = audioop.tostereo(data, 2, 1, 1)
    elif audio.channels != 2:
        samples = array('h', data)
        pair = array('h', bytes(len(samples) // audio.channels * 4))
        pair[::2], pair[1::2] = samples[::audio.channels], samples[1::audio.channels]
        data = pair.tobytes()
    data = audioop.ratecv(data, 2, 2, round(audio.rate * ratio), RATE, None)[0][:round(seconds * RATE) * 4]
    gain, pan = 10 ** (voice['gain'] / 20) / HEADROOM, voice['pan']
    data = audioop.lin2lin(data, 2, WIDTH)
    left = audioop.tostereo(audioop.tomono(data, WIDTH, 1, 0), WIDTH, gain * min(1, 1 - pan), 0)
    right = audioop.tostereo(audioop.tomono(data, WIDTH, 0, 1), WIDTH, 0, gain * min(1, 1 + pan))
    return audioop.add(left, right, WIDTH)


def faded(data):
    """The last FADE seconds go down to silence, in small steps."""
    frame, step = 2 * WIDTH, 64
    frames = len(data) // frame
    length = min(round(FADE * RATE), frames)
    parts = [data[:(frames - length) * frame]]
    for n in range(0, length, step):
        a = (frames - length + n) * frame
        parts.append(audioop.mul(data[a:a + step * frame], WIDTH, max(0, 1 - (n + step) / length)))
    return b''.join(parts)


def mix(events):
    """events are (seconds, voice, cents, longest); a 16-bit stereo WAV, or None for silence."""
    events = [event for event in events if event[1]['gain'] > -math.inf]
    top = max((voice['gain'] for _, voice, _, _ in events), default=0)
    frame, mixed = 2 * WIDTH, bytearray()
    for at, voice, cents, longest in events:
        data = faded(stereo({**voice, 'gain': voice['gain'] - top}, cents, longest))
        first = round(at * RATE) * frame
        mixed.extend(bytes(max(0, first + len(data) - len(mixed))))
        mixed[first:first + len(data)] = audioop.add(bytes(mixed[first:first + len(data)]), data, WIDTH)
    loudest = audioop.max(bytes(mixed), WIDTH) if mixed else 0
    if not loudest:
        return None
    data = audioop.lin2lin(audioop.mul(bytes(mixed), WIDTH, PEAK * 2 ** 31 / loudest), WIDTH, 2)
    return struct.pack('<4sI4s4sIHHIIHH4sI', b'RIFF', 36 + len(data), b'WAVE', b'fmt ', 16, 1, 2, RATE, 4 * RATE, 4, 16, b'data', len(data)) + data


def drum_events(voices):
    """One pad after the other. Loops and other long sounds get more time."""
    pads = {}
    for voice in voices:
        pads.setdefault(voice['pad'], []).append(voice)
    at, events = 0, []
    for pad in list(pads.values())[:MOST_PADS]:
        step = 1 if max(voice['seconds'] for voice in pad) > 1.5 else .25
        events += [(at, voice, voice['cents'], step + .5) for voice in pad]
        at += step
    return events


def key_events(voices):
    """A note near middle C, its fifth and its octave, as far as the instrument has them."""
    loud = [voice for voice in voices if voice['vel'][0] <= 100 <= voice['vel'][1]] or voices
    keys = sorted({key for voice in loud for key in range(voice['keys'][0], voice['keys'][1] + 1)})
    if not keys:
        return []
    first = min(keys, key=lambda key: abs(key - 60))
    notes = [key for key in (first, first + 7, first + 12) if key in keys]
    events = []
    for n, key in enumerate(notes):
        turns = set()
        for voice in loud:
            if not voice['keys'][0] <= key <= voice['keys'][1] or voice['turn'] in turns:
                continue
            if voice['turn'] is not None:  # layers in turn: only the first one sounds
                turns.add(voice['turn'])
            events.append((.5 * n, voice, 100 * (key - voice['root']) + voice['cents'], 2 if n == len(notes) - 1 else .7))
    return events


def add(source, root, adg, events):
    """Puts the preview of a finished rack in place: adg is its path in root, the folder of the expansion. Returns what went wrong, if anything: the rack is fine without it."""
    try:
        folder = pack_folder(root)
        if folder is None:
            return ''
        base = folder / adg
        if base.parent.resolve() != base.parent:
            raise OSError(f'링크 보호 · {base.parent}')
        found = mpc_preview(source)
        data = None if found else mix(events())
        if not found and not data:
            return ''
        base.parent.mkdir(parents=True, exist_ok=True)
        target = base.with_name(base.name + (found.suffix.lower() if found else '.wav'))
        fresh = base.with_name(f'.{uuid.uuid4().hex}.tmp')
        try:
            if found:
                shutil.copyfile(found, fresh)
            else:
                fresh.write_bytes(data)
            # An older preview may have another format, and Live keeps its analysis next to it.
            for kind in KINDS:
                for old in (base.with_name(base.name + kind), base.with_name(base.name + kind + '.asd')):
                    old.unlink(missing_ok=True)
            os.replace(fresh, target)
        finally:
            fresh.unlink(missing_ok=True)
    except Exception as exc:
        return str(exc) or type(exc).__name__
    return ''
