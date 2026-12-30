"""Read MPC RIFF data and reverse uncompressed frames without re-encoding."""
from dataclasses import dataclass
from array import array
import audioop  # in Python up to 3.12
import math
import struct


@dataclass(frozen=True)
class Audio:
    tag: int
    channels: int
    rate: int
    stride: int
    bits: int
    offset: int
    frames: int


def read_audio(path):
    # Some MPC RIFF sizes understate the file length. Validate the data chunk
    # against physical EOF instead of dropping the final frames.
    length = path.stat().st_size
    with path.open('rb') as stream:
        header = stream.read(12)
        if header[:4] != b'RIFF' or header[8:] != b'WAVE':
            raise ValueError(f'RIFF WAV 헤더 오류 · {path.name}')
        fmt = None
        while stream.tell() + 8 <= length:
            key, size = struct.unpack('<4sI', stream.read(8))
            offset = stream.tell()
            if offset + size > length:
                raise ValueError(f'WAV 길이 불일치 · {path.name}')
            if key == b'fmt ' and size >= 16:
                fmt = struct.unpack('<HHIIHH', stream.read(16))
            elif key == b'data' and fmt:
                tag, channels, rate, _, stride, bits = fmt
                if not ((tag == 1 and bits in (8, 16, 24, 32)) or (tag == 3 and bits == 32)):
                    raise ValueError(f'WAV 형식 {tag} ({bits}비트) 미지원 · {path.name}')
                if not channels or not rate or stride != channels * (bits // 8) or not size or size % stride:
                    raise ValueError(f'WAV 프레임 정보 오류 · {path.name}')
                return Audio(tag, channels, rate, stride, bits, offset, size // stride)
            stream.seek(offset + size + size % 2)
    raise ValueError(f'WAV 형식 또는 오디오 데이터 없음 · {path.name}')


def header(info, frames):
    """Everything of a WAV in front of its audio data."""
    size = info.stride
    fmt = struct.pack('<HHIIHH', info.tag, info.channels, info.rate, info.rate * size, size, info.bits)
    extra = b''
    if info.tag == 3:
        fmt += b'\0\0'
        extra = struct.pack('<4sII', b'fact', 4, frames)
    chunks = struct.pack('<4sI', b'fmt ', len(fmt)) + fmt + extra + struct.pack('<4sI', b'data', frames * size)
    pad = b'\0' if frames * size % 2 else b''
    return struct.pack('<4sI4s', b'RIFF', 4+len(chunks)+frames*size+len(pad), b'WAVE') + chunks, pad


def delay_pcm(source, target, start, delay):
    """A copy with delay silent frames in front of frame start."""
    info = read_audio(source)
    size = info.stride
    head, pad = header(info, info.frames + delay)
    with source.open('rb') as stream, target.open('xb') as dest:
        stream.seek(info.offset)
        data = stream.read(info.frames * size)
        if len(data) != info.frames * size:
            raise IOError(f'WAV 읽기 실패 · {source.name}')
        silence = (b'\x80' if info.bits == 8 else b'\0') * (delay * size)
        dest.write(head + data[:start * size] + silence + data[start * size:] + pad)


def reverse_pcm(source, target):
    info = read_audio(source)
    frames, size = info.frames, info.stride
    head, pad = header(info, frames)
    with source.open('rb') as stream, target.open('xb') as dest:
        dest.write(head)
        while frames:
            count = min(65536, frames)
            frames -= count
            stream.seek(info.offset + frames * size)
            block = stream.read(count * size)
            if len(block) != count * size:
                raise IOError(f'WAV 읽기 실패 · {source.name}')
            result = bytearray(len(block))
            for i in range(size):
                result[i::size] = block[i::size][::-1]
            dest.write(result)
        dest.write(pad)


def peak_db(path, audio, start, end):
    """Highest sample between two frames in dBFS, -inf for silence."""
    with path.open('rb') as stream:
        stream.seek(audio.offset + start * audio.stride)
        data = stream.read((end - start + 1) * audio.stride)
    data = data[:len(data) // (audio.bits // 8) * (audio.bits // 8)]
    if not data:
        return -math.inf
    if audio.tag == 3:
        values = array('f', data)
        low, high, full = min(values), max(values), 1
    else:
        if audio.bits == 8:  # stored without a sign
            data = audioop.bias(data, 1, -128)
        low, high = audioop.minmax(data, audio.bits // 8)
        full = 2 ** (audio.bits - 1)
        if audio.bits == 24:
            low, high, full = low >> 8, high >> 8, 32768  # the top 16 bits are precise enough
    peak = max(high, -low) / full
    return 20 * math.log10(peak) if peak > 0 else -math.inf
