"""One content index per output pack. Publish new audio only with its first kit."""
import hashlib
from pathlib import Path
import shutil

from reverse_pcm import delay_pcm, reverse_pcm


def digest_file(path):
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda: stream.read(1048576), b''):
            digest.update(chunk)
    return digest.hexdigest()


class KitSamples:
    def __init__(self, pack, stage, catalogs):
        self.pack = pack
        self.stage = stage
        self.catalog = self.index(catalogs)
        self.new = {}
        self.used = {}
        self.inputs = {}

    def index(self, catalogs):
        # On a new run rebuild from real files, never stale reports. Leave
        # pre-1.6 kit-specific subfolders and unrelated files alone.
        for item in self.pack.audio_dirs:
            folder = self.pack.output / item
            if folder.resolve() != folder or folder.is_symlink():
                raise FileExistsError(f'링크 보호 · {folder}')
        if self.pack.root not in catalogs:
            index = {}
            for item in self.pack.audio_dirs:
                folder = self.pack.output / item
                if not folder.exists():
                    continue
                for path in sorted(folder.iterdir()):
                    if path.suffix.lower() != '.wav' or path.name.startswith('._'):
                        continue
                    if path.is_symlink():
                        raise FileExistsError(f'링크 보호 · {path}')
                    if path.is_file():
                        index.setdefault(digest_file(path), item / path.name)
            catalogs[self.pack.root] = index
        return catalogs[self.pack.root]

    def add(self, source, reverse, phrase, late=None):
        """late is (start, delay) in frames, for a layer that starts later than the others."""
        key = (source, reverse, late)
        if key in self.inputs:
            return self.inputs[key]
        name = source.name
        if reverse:
            name = source.stem + ' [Reverse].wav'
            temp = self.stage / '.reversed.wav'
            reverse_pcm(source, temp)
        elif late:
            name = f'{source.stem} [Late {late[1]}].wav'
            temp = self.stage / '.late.wav'
            delay_pcm(source, temp, *late)
        else:
            temp = source
        digest = digest_file(temp)
        if digest in self.used:
            relative, target = self.used[digest]
        elif digest in self.catalog:
            relative = self.catalog[digest]
            target = self.pack.output / relative
            if target.is_symlink() or target.resolve() != target or digest_file(target) != digest:
                raise FileExistsError(f'공유 WAV 변경 감지 · {relative}')
        else:
            folder = self.pack.loops if phrase else self.pack.shots
            relative = folder / name
            suffix = 0
            while any((root / relative).exists() or (root / relative).is_symlink()
                      for root in (self.stage, self.pack.output)):
                # Same name with different contents must never replace old audio.
                suffix += 1
                tag = digest[:12] if suffix == 1 else f'{digest[:12]}-{suffix}'
                relative = folder / f'{Path(name).stem} [{tag}].wav'
            target = self.stage / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            if temp != source:
                temp.rename(target)
            else:
                shutil.copy2(source, target)
            if digest_file(target) != digest:
                raise IOError(f'WAV 복사 검증 실패 · {relative}')
            self.new[digest] = relative
        if temp != source:
            temp.unlink(missing_ok=True)
        self.used[digest] = (relative, target)
        self.inputs[key] = relative, target, digest
        return self.inputs[key]

    def publish(self):
        self.pack.publish(self.stage)
        self.catalog.update(self.new)
