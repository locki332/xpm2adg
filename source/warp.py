"""Conservative loop recognition and REX-aware Simpler warp markers."""
import re
import struct
import xml.etree.ElementTree as ET

DRUM = re.compile(r'\b(?:drums?|drmbreak|breaks?|beats?|percs?|percussion|hats?|hi[ -]?hats?|shakers?|kicks?|snares?|claps?|cymbals?|toms?|tops?)\b',re.I)


def wave_hints(path, chunks=None):
    bpm = rex = 0
    slice_count = phrase_count = 0
    length = path.stat().st_size
    with path.open('rb') as f:
        f.seek(12)
        while True:
            header = f.read(8)
            if len(header) < 8:
                break
            tag, size = struct.unpack('<4sI', header)
            if tag == b'data':
                break
            pos = f.tell()
            if chunks is not None and tag in (b'slic', b'phrs'):
                # phrs uses a 16-bit count. Bound reads even for corrupt files.
                limit = 6 + 14*65535 if tag == b'slic' else 10 + 4*65535
                if tag in chunks or size > limit or pos + size > length:
                    chunks[tag] = b''
                else:
                    chunks[tag] = f.read(size)
                    f.seek(pos)
            if pos + size > length:
                return bpm, 0
            if tag == b'meta' and size == 4:
                bpm = int.from_bytes(f.read(4), 'little') / 1000
            elif tag == b'phrs' and size >= 10:
                data = f.read(10)
                count = int.from_bytes(data[4:6], 'little')
                if len(data) == 10 and size >= 10 + 4 * count:
                    phrase_count = count
                    rex = int.from_bytes(data[6:10], 'little') / 100
            elif tag == b'slic' and size >= 6:
                data = f.read(6)
                count = int.from_bytes(data[2:6], 'little')
                if len(data) == 6 and size >= 6 + 14 * count:
                    slice_count = count
            f.seek(pos + size + size % 2)
    return bpm, rex if slice_count and slice_count == phrase_count else 0


def classify(path, seconds, mpc_bpm, hints=None):
    name = path.stem.replace('_', ' ')
    meta, rex = wave_hints(path) if hints is None else hints
    try:
        mpc = float(mpc_bpm or 0)
    except ValueError:
        mpc = 0
    bpm = next((v for v in (rex, meta, mpc) if 30 <= v <= 300), 0)
    if not bpm:
        return 'Off', '', 'NoTempo'
    if abs(bpm-round(bpm)) < 0.005:
        bpm = round(bpm)
    beats = seconds*bpm/60
    if beats < 1.98:
        return 'Off', '', 'Short'
    if rex and 30 <= rex <= 300:
        reason = 'REX'
    elif (re.search(r'\b(?:loops?|lps?)\b', name, re.I)
          and abs(beats - round(beats/2)*2) <= 0.05):
        reason = 'LoopName+BeatLength'
    else:
        return 'Off', '', 'Unconfirmed'
    return ('Beats' if DRUM.search(name) else 'Complex'), bpm, reason


# One-hit drum names, including Akai abbreviations.
DRUM_HIT = re.compile(r'\b(?:snr|kik|snaps?|rides?|crash|rims?|scratch(?:es)?)\b', re.I)


def detect(path, seconds, mpc_bpm, hints=None, cents=0):
    hints = wave_hints(path) if hints is None else hints
    mode, bpm, reason = classify(path, seconds, mpc_bpm, hints)
    if mode == 'Off':
        return tempo_fallback(path, seconds, mpc_bpm, hints, reason, cents)
    return mode, bpm, reason


def is_phrase(path, seconds, mpc_bpm):
    """A non-drum loop of four bars or more (0.5 beat tolerance)."""
    mode, bpm, _ = detect(path, seconds, mpc_bpm)
    return mode == 'Complex' and seconds * float(bpm) / 60 >= 15.5


def tempo_fallback(path, seconds, mpc_bpm, hints, reason, cents=0):
    """Loops the name rule misses: MPC Warp on, or a named BPM with whole bars."""
    name = path.stem.replace('_', ' ')
    # Hits and effects stay unwarped, unless MPC Warp holds the length of a
    # transposed sample: unwarped it would play faster or slower.
    if re.search(r'\b(hits?|s?fx)\b', name, re.I) and not (cents and float(mpc_bpm or 0)):
        return 'Off', '', reason
    mode = 'Beats' if DRUM.search(name) else 'Complex'
    mpc = float(mpc_bpm or 0)
    drum = DRUM.search(name) or DRUM_HIT.search(name)
    if 30 <= mpc <= 300 and not (drum and seconds*mpc/60 < 3.95):
        return mode, round(mpc) if abs(mpc-round(mpc)) < 0.005 else mpc, 'MPCWarp'
    bpm = hints[0]
    if 30 <= bpm <= 300 and re.search(rf'(?<!\d){round(bpm)}(?!\d)', name):
        beats = seconds*bpm/60
        if beats >= 3.95 and abs(beats - round(beats/4)*4) <= 0.05:
            return mode, round(bpm) if abs(bpm-round(bpm)) < 0.005 else bpm, 'BPMName+BeatLength'
    return 'Off', '', reason


def sample_tune(path):
    """Tuning in cents that Akai stores after the loops of the smpl chunk."""
    with path.open('rb') as f:
        f.seek(12)
        while True:
            header = f.read(8)
            if len(header) < 8:
                return 0
            tag, size = struct.unpack('<4sI', header)
            pos = f.tell()
            if tag == b'smpl':
                data = f.read(min(size, 4096))
                if len(data) < 36:
                    return 0
                root, loops = struct.unpack_from('<I', data, 12)[0], struct.unpack_from('<I', data, 28)[0]
                extra = data[36 + 24*loops:]
                if len(extra) < 5 or extra[1] or extra[0] not in (1, 2, 3) or extra[2] != root:
                    return 0
                semitones, cents = struct.unpack_from('<bb', extra, 3)
                return 100*semitones + cents if abs(semitones) <= 36 and abs(cents) <= 99 else 0
            f.seek(pos + size + size % 2)


def rex_points(chunks, frames, rate):
    """Map source frames to phrase beats for the verified MPC 4/4 layout."""
    slices, phrase = chunks.get(b'slic', b''), chunks.get(b'phrs', b'')
    if len(slices) < 6 or len(phrase) < 10:
        return None, 'MissingOrTruncated'
    sv, count = struct.unpack_from('<HI', slices)
    pv, bars, events, tempo = struct.unpack_from('<HHHI', phrase)
    if (sv != 1 or pv != 1 or not bars or not 3000 <= tempo <= 30000
            or not count or count != events or len(slices) != 6 + count*14
            or len(phrase) != 10 + events*4):
        return None, 'InvalidHeader'
    points = []
    end, previous = 0, -1
    for i in range(count):
        start, stop = struct.unpack_from('<II', slices, 6 + i*14)
        tick, = struct.unpack_from('<I', phrase, 10 + i*4)
        if start != end or not start < stop <= frames:
            return None, 'InvalidSlice'
        if (i == 0 and tick != 0) or not previous < tick < bars*3840:
            return None, 'InvalidTick'
        points.append((start/rate, tick/960))
        end, previous = stop, tick
    if end != frames:
        return None, 'IncompleteAudio'
    points.append((frames/rate, bars*4))
    # Extend the final segment past EOF by 1/32 beat, as in the tested rack.
    sec, beat = points[-2]
    points.append((frames/rate + (frames/rate-sec)/(bars*4-beat)/32, bars*4+1/32))
    return points, ''


def apply_warp(part, mode, bpm, duration, points=None):
    props = part.find('SampleWarpProperties')
    props.find('WarpMode').set('Value', '0' if mode == 'Beats' else '4')
    props.find('IsWarped').set('Value', 'true')
    markers = props.find('WarpMarkers')
    markers.clear()
    # Match the Live reference preset, with a guard marker 1/32 beat past EOF.
    if points is None:
        beats = duration * bpm / 60
        points = ((0,0),(duration,beats),(duration+60/(32*bpm),beats+1/32))
    for idx, (sec, beat) in enumerate(points):
        ET.SubElement(markers, 'WarpMarker', Id=str(idx), SecTime=str(sec), BeatTime=str(beat))
