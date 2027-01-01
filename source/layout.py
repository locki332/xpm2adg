"""Pack paths relative to a user-selected output folder."""
from pathlib import Path
import os
import shutil
import tempfile


class Skipped(Exception):
    """A user explicitly kept the previous kit."""



class Pack:
    def __init__(self, source, output, expansion, kit, on_conflict=None, kind='Drums'):
        base = Path()
        group = Path()
        origin = source.parent
        if expansion is not None:
            origin = Path(expansion).resolve(strict=True)
            base = Path(origin.name)
            group = source.parent.relative_to(origin)
            if group.parts and group.parts[0].casefold() == kind.casefold():
                group = Path(*group.parts[1:])
        self.output = output
        self.base = base
        self.root = output / base
        if self.root == origin or origin in self.root.parents or self.root in origin.parents:
            raise ValueError('원본과 별도인 저장 폴더를 선택해 줘')
        self.adg = base / kind / group / (kit + '.adg')
        self.report = base / ('Reports' if kind == 'Drums' else f'Reports/{kind}') / group / (kit + '.csv')
        self.shots = base / 'Samples' / ('One-Shots/Drums' if kind == 'Drums' else kind)
        self.loops = base / 'Samples' / 'Loops'
        self.audio_dirs = (self.shots, self.loops)
        self.items = (*self.audio_dirs, self.report, self.adg)
        self.legacy = (self.shots / group / kit, self.loops / group / kit)
        self.existing = self.snapshot()
        if self.existing:
            if on_conflict is None:
                raise FileExistsError(f'기존 결과 보호 · {self.adg}')
            if not on_conflict(source, output / self.adg):
                raise Skipped(str(self.adg))

    def snapshot(self):
        # Detect new or changed results between the choice and publication.
        found = {}
        for item in (*self.legacy, self.report, self.adg):
            target = self.output / item
            if target.resolve() != target or target.is_symlink():
                raise FileExistsError(f'링크 보호 · {item}')
            if not target.exists():
                continue
            is_folder = item in self.legacy
            if not (target.is_dir() if is_folder else target.is_file()):
                raise FileExistsError(f'경로 형식 충돌 · {item}')
            for path in [target] + (list(target.iterdir()) if is_folder else []):
                if path.is_symlink():
                    raise FileExistsError(f'링크 보호 · {path}')
                st = path.stat()
                found[path] = (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns)
        return found

    def reference(self, wav):
        return Path(os.path.relpath(wav, self.adg.parent))

    def publish(self, stage):
        # Only replace files emitted by this conversion. Keep unrelated files.
        if self.snapshot() != self.existing:
            raise FileExistsError(f'변환 중 저장 위치가 변경됨 · {self.adg}')
        backup = Path(tempfile.mkdtemp(dir=self.output, prefix='.xpm2adg-backup-'))
        moved, written, created = [], [], []
        try:
            for item in self.items:
                src = stage / item
                if not src.exists():
                    continue
                files = src.iterdir() if src.is_dir() else [src]
                for file in files:
                    target = self.output / file.relative_to(stage)
                    for parent in reversed(target.relative_to(self.output).parents):
                        folder = self.output / parent
                        if folder.is_symlink():
                            raise FileExistsError(f'링크 보호 · {folder}')
                        if not folder.exists():
                            folder.mkdir()
                            created.append(folder)
                    if item in self.audio_dirs and (target.exists() or target.is_symlink()):
                        raise FileExistsError(f'공유 WAV 보호 · {target}')
                    if target in self.existing:
                        if target.is_symlink() or not target.is_file():
                            raise FileExistsError(f'경로 보호 · {target}')
                        old = backup / str(len(moved))
                        target.rename(old)
                        moved.append((old, target))
                    try:
                        os.link(file, target)
                        written.append(target)
                    except FileExistsError:
                        raise
                    except OSError:
                        with file.open('rb') as reader, target.open('xb') as stream:
                            written.append(target)
                            shutil.copyfileobj(reader, stream)
                        shutil.copystat(file, target)
        except Exception:
            try:
                for path in reversed(written):
                    path.unlink(missing_ok=True)
                for old, target in reversed(moved):
                    if target.exists() or target.is_symlink():
                        raise FileExistsError(target)
                    old.rename(target)
                for directory in reversed(created):
                    try:
                        directory.rmdir()
                    except OSError:
                        pass
            except OSError as exc:
                raise IOError(f'복원 확인 필요 · 원본 백업 {backup}') from exc
            backup.rmdir()
            raise
        shutil.rmtree(backup, ignore_errors=True)
