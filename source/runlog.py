"""One text file per conversion run, kept next to the app."""
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path

from lang import tr

FOLDER = 'XPM2ADG Logs'
NOT_DRUM = ' · XML Drum만 지원'


def line(state, name, info):
    """What the user needs to read about one kit; empty when it converted without problems."""
    if state == '성공':
        return info
    if state == '취소':
        return tr(f'[취소] {tr(info)}')
    if state in ('보류', '실패') and not info.endswith(NOT_DRUM):
        return f"[{tr(state)}] {tr(name) if name == '작업' else name} · {tr(info)}"
    return ''


def app_folder():
    """Folder that holds the .app, or None in development and when macOS runs a hidden copy of it."""
    path = Path(sys.executable).resolve()
    if not getattr(sys, 'frozen', False) or 'AppTranslocation' in path.parts:
        return None
    bundle = next((p for p in path.parents if p.suffix == '.app'), path)
    return bundle.parent


class RunLog:
    def __init__(self, version, output, folder=None):
        self.version, self.output = version, output
        self.started, self.entries, self.path = datetime.now(), [], None
        for parent in (folder or app_folder(), output):  # the app's folder may be read-only
            if parent is None:
                continue
            try:
                (Path(parent) / FOLDER).mkdir(exist_ok=True)
                name = self.started.strftime('%Y-%m-%d %H.%M.%S')
                for number in range(1, 100):
                    path = Path(parent) / FOLDER / (name + (f' ({number})' if number > 1 else '') + '.txt')
                    try:
                        path.open('x').close()
                    except FileExistsError:
                        continue
                    self.path = path
                    return
            except OSError:
                continue

    def add(self, state, name, info, folder=''):
        if folder and state in ('보류', '실패'):
            name = f'{folder}/{name}'  # many packs hold a Program 001
        self.entries.append((state, name, info))
        # Keep what is known so far in case the app is closed or the disk is unplugged.
        text = line(state, name, info)
        if text:
            self.write(lambda: self.path.open('a', encoding='utf-8'), text + '\n')
        return text

    def write(self, opener, text):
        if self.path:
            try:
                with opener() as file:
                    file.write(text)
            except OSError:
                self.path = None

    def finish(self):
        self.write(lambda: self.path.open('w', encoding='utf-8'), self.text())
        return self.path

    def summary(self):
        """Closing lines: what was passed over, or that nothing needs a look."""
        other = Counter(info[:-len(NOT_DRUM)] for _, _, info in self.entries if info.endswith(NOT_DRUM))
        lines = []
        if not any(line(*entry) for entry in self.entries):
            lines.append(tr('문제 없음'))
        empty = sum(state == '넘어감' for state, _, _ in self.entries)
        if empty:
            lines.append(tr(f'샘플이 없는 빈 프로그램이라서 넘어감 · {empty}개'))
        if other:
            lines.append(tr('드럼이나 키그룹이 아니라서 넘어감 · ') + ', '.join(tr(f'{kind} {number}개') for kind, number in other.most_common()))
        return lines

    def text(self):
        counts = Counter(state for state, _, _ in self.entries)
        return '\n'.join([f'XPM2ADG {self.version} · {self.started:%Y-%m-%d %H:%M:%S}', tr(f'저장  {self.output}'),
                          tr('결과  ') + '  '.join(f'{tr(state)} {number}' for state, number in counts.items()), '',
                          *filter(None, (line(*entry) for entry in self.entries)), *self.summary()]) + '\n'
