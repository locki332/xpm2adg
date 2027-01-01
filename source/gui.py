import os
import subprocess
import sys
import time
from pathlib import Path
from PySide6.QtCore import QCoreApplication, QLocale, QThread, Signal, QUrl, Qt, Slot, QSettings
from PySide6.QtGui import QDesktopServices, QIcon, QPalette
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QDialog, QDoubleSpinBox, QFileDialog, QHBoxLayout, QLabel,
    QAbstractItemView, QHeaderView, QSplitter, QStyle, QTreeWidget, QTreeWidgetItem,
    QPlainTextEdit, QProgressBar, QPushButton, QVBoxLayout, QWidget,
)
from convert import build
from engine import Pending
from engine import Empty
from lang import tr
import lang
from layout import Skipped
from preview import INFO
from runlog import RunLog

VERSION = '2.5'
DONATE = 'https://ko-fi.com/xpm2adg'
ISSUES = 'https://github.com/locki332/xpm2adg/issues'
LICENSES = Path(__file__).with_name('LICENSES.txt')


def first_language(preferences):
    """What the user chose with the button, or Korean on a Korean system and English everywhere else."""
    chosen = preferences.value('language', '', type=str)
    if chosen:
        return chosen
    if sys.platform == 'darwin':  # Qt follows the shell and the languages of the bundle instead
        from Foundation import NSLocale
        languages = list(NSLocale.preferredLanguages())
    else:
        languages = QLocale.system().uiLanguages()
    return 'ko' if languages and languages[0].startswith('ko') else 'en'


def is_xpm(path):
    # A Mac leaves a hidden ._name beside every file it copies to a drive of another system.
    return path.suffix.lower() == '.xpm' and not path.name.startswith('._') and path.is_file()


def centre(window):
    """Put a window in the middle of the main screen, whatever its size and scaling, and no larger than it."""
    area = QApplication.primaryScreen().availableGeometry()
    window.resize(window.size().boundedTo(area.size()))
    place = window.rect()
    place.moveCenter(area.center())
    window.move(place.topLeft())


def select_expansions(parent):
    if sys.platform == 'darwin':
        from AppKit import NSOpenPanel, NSModalResponseOK
        panel = NSOpenPanel.openPanel()
        panel.setCanChooseFiles_(False)
        panel.setCanChooseDirectories_(True)
        panel.setAllowsMultipleSelection_(True)
        panel.setPrompt_(tr('폴더 선택'))
        panel.setMessage_(tr('익스팬션 폴더를 선택해 줘. ⌘ 또는 Shift로 여러 팩을 고를 수 있어.'))
        if panel.runModal() == NSModalResponseOK:
            return [Path(str(url.path())) for url in panel.URLs()]
        return []
    folder = QFileDialog.getExistingDirectory(parent, tr('익스팬션 폴더 선택'))
    return [Path(folder)] if folder else []


class ConflictDialog(QDialog):
    def __init__(self, parent, source, target):
        super().__init__(parent)
        self.setWindowTitle(tr('기존 결과 확인'))
        self.setMinimumWidth(460)
        self.setMaximumWidth(640)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 22, 24, 22)
        layout.setSpacing(14)
        layout.addWidget(QLabel(tr('<b>이 킷의 변환 결과가 이미 있어.</b>')))
        detail = QLabel(tr(f'입력   {source.name}\n저장   {target}'))
        detail.setTextFormat(Qt.PlainText)
        detail.setWordWrap(True)
        detail.setTextInteractionFlags(Qt.TextSelectableByMouse)
        layout.addWidget(detail)
        note = QLabel(tr('덮어쓰면 이 킷의 ADG와 CSV를 교체해. 공유 WAV는 유지해. '
                      '건너뛰면 기존 결과를 그대로 유지해.'))
        note.setWordWrap(True)
        layout.addWidget(note)
        self.all = QCheckBox(tr('전체 적용 (이번 작업의 남은 중복 킷)'))
        layout.addWidget(self.all)
        buttons = QHBoxLayout()
        buttons.addStretch()
        self.replace = QPushButton(tr('덮어쓰기'))
        self.skip = QPushButton(tr('건너뛰기'))
        self.replace.setAutoDefault(False)
        self.skip.setDefault(True)
        self.skip.setFocus()
        self.replace.clicked.connect(self.accept)
        self.skip.clicked.connect(self.reject)
        buttons.addWidget(self.replace)
        buttons.addWidget(self.skip)
        layout.addLayout(buttons)


class AboutDialog(QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle(tr('XPM2ADG 정보'))
        self.setFixedWidth(520)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 22, 24, 22)
        layout.setSpacing(16)
        text = QLabel(tr(f'<b>XPM2ADG {VERSION}</b><br>MPC의 드럼, 키그룹 프로그램을 Ableton Live용 랙으로 바꿔 주는 무료 앱.<br><br>'
                         '개인이 만든 앱이고 Ableton AG, Akai Professional, inMusic과 관련이 없어. Ableton과 Live는 Ableton AG의 상표, Akai Professional과 MPC는 inMusic Brands의 상표야.<br><br>'
                         '아무 보증 없이 있는 그대로 제공해. 원본 파일은 바꾸지 않지만 중요한 파일은 미리 백업해 줘. 변환한 킷에는 원본 샘플이 들어가니까 나눠 줘도 되는지는 샘플의 사용권을 확인해 줘.<br><br>'
                         '로그 파일에는 폴더 경로와 킷 이름이 들어 있어. 앱이 인터넷으로 보내는 정보는 없어.'))
        text.setTextFormat(Qt.RichText)
        text.setWordWrap(True)
        layout.addWidget(text)
        buttons = QHBoxLayout()
        licenses = QPushButton(tr('라이선스 보기'))
        licenses.setAutoDefault(False)
        licenses.clicked.connect(lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(LICENSES))))
        close = QPushButton(tr('닫기'))
        close.setDefault(True)
        close.clicked.connect(self.accept)
        buttons.addWidget(licenses)
        buttons.addStretch()
        buttons.addWidget(close)
        layout.addLayout(buttons)


ETA_AFTER = 60  # seconds before the first estimate
KIT_WORK = 30_000_000  # what a kit costs besides its samples, in bytes of samples (timed on 144 kits, 2026-12-30)


def kit_work(paths):
    """Share of the work per kit: the WAVs of its folder spread over the kits in it. Opens no file."""
    folders = {}
    for path in paths:
        folders[path.parent] = folders.get(path.parent, 0) + 1
    size = {}
    for folder, kits in folders.items():
        total = 0
        try:
            with os.scandir(folder) as items:
                total = sum(item.stat().st_size for item in items if item.name.lower().endswith('.wav'))
        except OSError:
            pass  # the kits of this folder will say what is wrong
        size[folder] = KIT_WORK + total / kits
    return [size[path.parent] for path in paths]


def stay_awake():
    """Keep an idle Mac from sleeping; the screen may still turn off. Returns the process to end afterwards."""
    if sys.platform != 'darwin':
        return None
    try:  # -w: also ends by itself if this app is closed or crashes
        return subprocess.Popen(['/usr/bin/caffeinate', '-i', '-m', '-w', str(os.getpid())])
    except OSError:
        return None


def windows_full_speed():
    import ctypes
    kernel = ctypes.windll.kernel32
    state = kernel.SetThreadExecutionState
    state.argtypes, state.restype = [ctypes.c_uint32], ctypes.c_uint32
    kernel.GetCurrentProcess.restype = ctypes.c_void_p
    kernel.SetProcessInformation.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32]

    def throttling(mask):
        # ProcessPowerThrottling, version 1: execution speed under our control (mask 1) and off, or left to Windows (0).
        setting = (ctypes.c_uint32 * 3)(1, mask, 0)
        kernel.SetProcessInformation(kernel.GetCurrentProcess(), 4, setting, ctypes.sizeof(setting))
    try:
        state(0x80000001)  # continuous, system required: the screen may still turn off
        throttling(1)
    except (AttributeError, OSError):  # an older Windows
        pass

    def relax():
        state(0x80000000)
        try:
            throttling(0)
        except (AttributeError, OSError):
            pass
    return relax


def full_speed():
    """Keep macOS from slowing the app down while its window is covered (App Nap: a third of the speed, 2026-12-30).

    Windows is told the same, and not to sleep. Returns what ends that again, to be called in the same thread.
    """
    if sys.platform == 'win32':
        return windows_full_speed()
    if sys.platform != 'darwin':
        return lambda: None
    try:
        from Foundation import NSActivityUserInitiatedAllowingIdleSystemSleep, NSProcessInfo
        info = NSProcessInfo.processInfo()
        activity = info.beginActivityWithOptions_reason_(NSActivityUserInitiatedAllowingIdleSystemSleep, 'Converting')
    except Exception:  # slower, but it still converts
        return lambda: None
    return lambda: info.endActivity_(activity)


def duration(seconds):
    minutes = max(1, round(seconds / 60))
    if minutes >= 20:  # nobody needs the exact minutes of a long run
        step = 10 if minutes >= 120 else 5
        minutes = step * round(minutes / step)
    if minutes < 60:
        return tr(f'{minutes}분')
    return tr(f'{minutes // 60}시간') + (tr(f' {minutes % 60}분') if minutes % 60 else '')


class Job(QThread):
    conflict = Signal(object, object)
    percent = Signal(int)
    message = Signal(str)
    status = Signal(str)

    def __init__(self, sources, output, separate, level):
        super().__init__()
        self.sources, self.output = sources, output
        self.options = dict(separate=separate, level=level)
        self.result = None
        self.batch_choice = None
        self.choice = False
        self.cancelled = False
        self.waited = 0  # seconds spent on questions to the user

    def cancel(self):
        """Stop after the kit in progress, so no half-written kit is left."""
        self.cancelled = True

    def decide(self, source, target):
        if self.batch_choice is not None:
            return self.batch_choice
        self.choice = False
        asked = time.monotonic()
        self.conflict.emit(source, target)
        self.waited += time.monotonic() - asked
        return self.choice

    def remaining(self, started, done, left):
        """Time left as text; empty while there is too little to go by."""
        spent = time.monotonic() - started - self.waited
        return tr(f'약 {duration(spent * left / done)} 남음') if spent >= ETA_AFTER and done and left else ''

    def run(self):
        awake, relax = stay_awake(), full_speed()
        try:
            self.convert_all()
        finally:
            relax()
            if awake:
                awake.terminate()
                awake.wait()

    def convert_all(self):
        counts, stopped = dict.fromkeys(['성공', '보류', '실패'], 0), False
        previews = False
        log = RunLog(VERSION, self.output)
        try:
            paths = {}
            catalogs = {}
            for src in self.sources:
                candidates = sorted(p for p in src.rglob('*') if p.suffix.lower() == '.xpm') if src.is_dir() else [src]
                for path in candidates:
                    if is_xpm(path):
                        paths.setdefault(path.resolve(), src if src.is_dir() else None)
            if not paths:
                raise ValueError('선택한 위치에 XPM 파일이 없어')
            total = len(paths)
            work = kit_work(paths)
            whole, done, started = sum(work), 0, time.monotonic()
            for i, (path, expansion) in enumerate(paths.items()):
                if self.cancelled:
                    self.message.emit(log.add('취소', '작업', f'{total}개 중 {i}개까지 하고 멈춤'))
                    stopped = True
                    break
                left = self.remaining(started, done, whole - done)
                self.status.emit(f'{i+1} / {total}    ' + (f'{left} · {path.name}' if left else tr(f'남은 시간 계산 중 · {path.name}') if i or sys.platform != 'darwin' else tr(f'{path.name} · 폴더 접근 요청이 뜨면 확인해 줘')))
                done += work[i]
                try:
                    dest, info = build(path, self.output, expansion=expansion, catalogs=catalogs, on_conflict=self.decide, **self.options,
                                       progress=lambda n: self.percent.emit((100*i+n)//total))
                    previews = previews or ((self.output / expansion.name if expansion else self.output) / INFO / 'Previews').is_dir()
                    self.result = dest.parent if total == 1 else (self.output / expansion.name if expansion and len(self.sources) == 1 else self.output)
                    state = '성공'
                except Skipped as exc:
                    state, info = '건너뜀', str(exc)
                    counts.setdefault(state, 0)
                except Empty as exc:
                    state, info = '넘어감', str(exc)
                    counts.setdefault(state, 0)
                except (Pending, FileExistsError) as exc:
                    state, info = '보류', str(exc)
                except Exception as exc:
                    state, info = '실패', str(exc) or type(exc).__name__
                counts[state] += 1
                text = log.add(state, path.name, info, path.parent.name)
                if text:
                    self.message.emit(text)
                self.percent.emit(100*(i+1)//total)
        except Exception as exc:
            counts['실패'] += 1
            self.message.emit(log.add('실패', '작업', str(exc)))
        for text in log.summary():
            self.message.emit(text)
        if previews:
            self.message.emit(tr('프리뷰를 들으려면 저장 폴더 안의 팩 폴더들을 Live 브라우저의 Places에 끌어다 놓아 줘. 이미 추가했으면 Live를 다시 열어 줘.'))
        saved = log.finish()
        self.message.emit(tr(f'로그 저장 · {saved}') if saved else tr('로그 파일을 저장하지 못했어.'))
        self.status.emit((tr('취소함    ') if stopped else '') + '    '.join(f'{tr(k)} {v}' for k, v in counts.items()))


class SourceList(QTreeWidget):
    remove_requested = Signal()

    def __init__(self):
        super().__init__()
        self.setDragDropMode(QAbstractItemView.DropOnly)
        self.setAcceptDrops(True)
        self.setDropIndicatorShown(False)

    def dragEnterEvent(self, event):
        self.window().dragEnterEvent(event)

    def dragMoveEvent(self, event):
        self.window().dragEnterEvent(event)

    def dropEvent(self, event):
        self.window().dropEvent(event)

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key_Delete, Qt.Key_Backspace):
            if not event.isAutoRepeat():
                self.remove_requested.emit()
            event.accept()
            return
        super().keyPressEvent(event)


class Window(QWidget):
    def __init__(self, preferences=None):
        super().__init__()
        self.preferences = preferences if preferences is not None else QSettings('XPM2ADG','XPM2ADG')
        self.setWindowTitle(f'XPM2ADG {VERSION}')
        self.setAcceptDrops(True)
        self.resize(1010, 580)
        self.sources = []
        self.output = self.job = None
        outer = QHBoxLayout(self)
        outer.setContentsMargins(26, 24, 22, 24)
        split = QSplitter(Qt.Horizontal)
        split.setChildrenCollapsible(False)
        split.setHandleWidth(1)
        outer.addWidget(split)
        main = QWidget()
        main.setMinimumWidth(540)
        split.addWidget(main)
        layout = QVBoxLayout(main)
        layout.setContentsMargins(0, 0, 20, 0)
        layout.setSpacing(13)
        banner = QLabel('<span style="font-size:24pt"><b>XPM2ADG</b></span>　 MPC Drum · Keygroup → Ableton Live')
        top = QHBoxLayout()
        top.addWidget(banner)
        top.addStretch()
        self.donate_btn = QPushButton(tr('☕ 후원하기'))
        self.donate_btn.setToolTip(tr('브라우저에서 Ko-fi 페이지를 열어'))
        self.donate_btn.setAutoDefault(False)
        self.donate_btn.clicked.connect(self.donate)
        top.addWidget(self.donate_btn)
        layout.addLayout(top)
        self.settings = QWidget()
        form = QVBoxLayout(self.settings)
        form.setContentsMargins(0, 0, 0, 0)
        form.setSpacing(12)
        row = QHBoxLayout()
        form.addLayout(row)
        for title, slot in [(tr('XPM 추가…'), self.files), (tr('익스팬션 폴더 추가 (여러 개 가능)…'), self.folder)]:
            btn = QPushButton(title)
            btn.clicked.connect(slot)
            row.addWidget(btn)
        self.input_label = QLabel(tr('XPM 파일이나 폴더를 여기에 놓아도 돼'))
        self.input_label.setTextFormat(Qt.PlainText)
        self.input_label.setWordWrap(True)
        form.addWidget(self.input_label)
        save = QPushButton(tr('저장 폴더 선택…'))
        save.clicked.connect(self.save)
        form.addWidget(save)
        self.location = QLabel(tr('한 익스팬션의 킷들은 같은 WAV를 함께 써.'))
        self.location.setWordWrap(True)
        self.location.setTextFormat(Qt.PlainText)
        form.addWidget(self.location)
        saved = self.preferences.value('outputFolder', '', type=str)
        if saved:
            self.output = Path(saved)
            self.show_location()
        opts = QHBoxLayout()
        self.separate = QCheckBox(tr('긴 구절을 랙에서 분리 (드럼 제외, 4마디 이상)'))
        self.separate.setChecked(False)
        opts.addWidget(self.separate)
        opts.addStretch()
        opts.addWidget(QLabel(tr('가장 큰 소리 피크')))
        self.level = QDoubleSpinBox()
        self.level.setRange(-36, 0)
        self.level.setDecimals(1)
        self.level.setValue(-6)
        self.level.setSuffix(' dB')
        opts.addWidget(self.level)
        form.addLayout(opts)
        warp_opts = QHBoxLayout()
        self.warp = QCheckBox(tr('루프 자동 Warp'))
        self.warp.setChecked(True)
        warp_opts.addWidget(self.warp)
        warp_opts.addStretch()
        form.addLayout(warp_opts)
        layout.addWidget(self.settings)
        hint = QLabel(tr('자동 Warp는 드럼 루프에 Beats, 그 외 루프에 Complex를 적용해. REX는 슬라이스별로 맞춰.\nXPM과 같은 폴더의 WAV를 사용해. MPC 3에서 새로 저장한 XPM은 아직 변환하지 못해.'))
        hint.setWordWrap(True)
        layout.addWidget(hint)
        self.status = QLabel(tr('대기 중'))
        self.status.setWordWrap(True)
        self.bar = QProgressBar()
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setPlaceholderText(tr('실패하거나 MPC와 달라진 부분만 여기에 표시돼.'))
        for item in (self.status, self.bar, self.log):
            layout.addWidget(item)
        actions = QHBoxLayout()
        self.open_btn = QPushButton(tr('결과 폴더 열기'))
        self.open_btn.clicked.connect(self.reveal)
        self.open_btn.setEnabled(False)
        self.start = QPushButton(tr('변환 시작'))
        self.start.setDefault(True)
        self.start.clicked.connect(self.convert)
        self.start.setEnabled(False)
        self.cancel_btn = QPushButton(tr('변환 취소'))
        self.cancel_btn.setToolTip(tr('하던 킷까지만 끝내고 멈춰. 다시 돌릴 때 건너뛰기를 고르면 이어서 할 수 있어.'))
        self.cancel_btn.setEnabled(False)
        self.cancel_btn.clicked.connect(self.cancel)
        actions.addWidget(self.open_btn)
        actions.addWidget(self.cancel_btn)
        actions.addWidget(self.start)
        layout.addLayout(actions)
        place = f'<a href="{ISSUES}">GitHub Issues</a>' if ISSUES else 'GitHub Issues'
        self.contact = QLabel(tr(f'건의 · 문의　{place}'))
        self.contact.setToolTip(tr('GitHub에 글을 남겨 줘. 로그 내용을 같이 적어 주면 좋아. 누구나 볼 수 있는 곳이니 폴더 경로는 지우고 올려 줘.'))
        self.contact.setTextInteractionFlags(Qt.TextBrowserInteraction)
        self.contact.setOpenExternalLinks(True)
        foot = QHBoxLayout()
        foot.addWidget(self.contact)
        foot.addStretch()
        self.language_btn = QPushButton('English' if lang.language == 'ko' else '한국어')
        self.about_btn = QPushButton(tr('정보'))
        for button, slot in ((self.language_btn, self.switch_language), (self.about_btn, lambda: AboutDialog(self).exec())):
            button.setFlat(True)
            button.setAutoDefault(False)
            button.clicked.connect(slot)
            foot.addWidget(button)
        layout.addLayout(foot)

        panel = QWidget()
        panel.setMinimumWidth(205)
        split.addWidget(panel)
        side = QVBoxLayout(panel)
        side.setContentsMargins(18, 0, 0, 0)
        side.setSpacing(13)
        heading = QHBoxLayout()
        self.source_title = QLabel(tr('<b>선택한 익스팬션</b>'))
        self.source_title.setMinimumHeight(banner.sizeHint().height())
        self.source_title.setStyleSheet('font-size: 15px;')
        self.source_count = QLabel(tr('0개'))
        heading.addWidget(self.source_title)
        heading.addStretch()
        heading.addWidget(self.source_count)
        side.addLayout(heading)
        self.source_list = SourceList()
        table = self.source_list
        table.setAccessibleName(tr('변환할 폴더와 XPM 목록'))
        table.setHeaderLabels([tr('번호'), tr('이름')])
        table.headerItem().setTextAlignment(0, Qt.AlignCenter)
        table.header().setMinimumHeight(25)
        table.setRootIsDecorated(False)
        table.setItemsExpandable(False)
        table.setUniformRowHeights(True)
        table.setAlternatingRowColors(True)
        table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        table.setSelectionBehavior(QAbstractItemView.SelectRows)
        table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        table.setStyleSheet('QTreeWidget::item { height: 29px; }')
        table.header().setSectionsMovable(False)
        table.header().setSectionResizeMode(0, QHeaderView.Fixed)
        table.setColumnWidth(0, 44)
        table.header().setStretchLastSection(True)
        side.addWidget(table, 1)
        self.empty_list = QLabel(tr('폴더나 XPM을 여기에 놓아 줘.'), table.viewport())
        self.empty_list.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.empty_list.setForegroundRole(QPalette.PlaceholderText)
        self.empty_list.adjustSize()
        self.empty_list.move(12, 14)
        self.remove_btn = QPushButton(tr('선택 항목 빼기'))
        self.remove_btn.setToolTip(tr('⌘ 또는 Shift로 여러 행 선택 · Delete로 목록에서만 빼기'))
        self.remove_btn.setEnabled(False)
        self.remove_btn.clicked.connect(self.remove_sources)
        table.remove_requested.connect(self.remove_sources)
        table.itemSelectionChanged.connect(self.update_remove)
        side.addWidget(self.remove_btn)
        split.setSizes([688, 273])

    def show_sources(self):
        table = self.source_list
        table.clear()
        self.empty_list.setVisible(not self.sources)
        folder = self.style().standardIcon(QStyle.SP_DirIcon)
        file = self.style().standardIcon(QStyle.SP_FileIcon)
        folders = 0
        for number, path in enumerate(self.sources, 1):
            is_folder = path.is_dir()
            folders += is_folder
            row = QTreeWidgetItem([str(number), path.name or str(path)])
            row.setTextAlignment(0, Qt.AlignCenter)
            row.setForeground(0, table.palette().placeholderText())
            row.setIcon(1, folder if is_folder else file)
            row.setToolTip(1, str(path))
            table.addTopLevelItem(row)
        total = len(self.sources)
        title = tr('익스팬션') if folders == total else tr('폴더와 XPM') if folders else 'XPM'
        self.source_title.setText(tr(f'<b>선택한 {title}</b>'))
        self.source_count.setText(tr(f'{total}개'))
        label = tr('XPM 파일이나 폴더를 여기에 놓아도 돼')
        if total:
            label = self.input_label.fontMetrics().elidedText(self.sources[0].name, Qt.ElideMiddle, 290)
            if total > 1:
                label += tr(f' 외 {total-1}개')
            elif folders:
                label += tr('  →  Drums, Instruments / 원본 하위 폴더 / 이름.adg')
        self.input_label.setText(label)
        self.input_label.setToolTip('\n'.join(map(str, self.sources)))
        self.update_remove()
        self.update_ready()

    def choose(self, paths):
        if not paths or not self.settings.isEnabled():
            return
        seen = {p.resolve() for p in self.sources}
        added = []
        for path in map(Path, paths):
            key = path.resolve()
            if key not in seen:
                seen.add(key)
                added.append(path)
        if added:
            first = len(self.sources)
            self.sources.extend(added)
            self.show_sources()
            self.source_list.scrollToItem(self.source_list.topLevelItem(first))

    def update_remove(self):
        self.remove_btn.setEnabled(self.settings.isEnabled() and bool(self.source_list.selectedItems()))

    def remove_sources(self):
        if not self.remove_btn.isEnabled():
            return
        table = self.source_list
        removed = {table.indexOfTopLevelItem(item) for item in table.selectedItems()}
        scroll = table.verticalScrollBar().value()
        self.sources = [p for i,p in enumerate(self.sources) if i not in removed]
        self.show_sources()
        table.verticalScrollBar().setValue(scroll)

    def files(self):
        self.choose(QFileDialog.getOpenFileNames(self, tr('MPC 프로그램 선택'), '', 'XPM (*.xpm *.XPM)')[0])

    def folder(self):
        self.choose(select_expansions(self))

    def show_location(self):
        if self.output.is_dir():
            self.location.setText(tr(f'저장 위치 (자동 기억)  {self.output}'))
        else:
            self.location.setText(tr(f'저장 위치 연결 필요  {self.output}'))

    def update_ready(self):
        if self.output:
            self.show_location()
        available = bool(self.output and self.output.is_dir())
        self.start.setEnabled(available and bool(self.sources))
        if self.output and not available:
            self.status.setText(tr('저장 장치를 연결하고 폴더를 다시 선택해 줘.'))
        elif not available:
            self.status.setText(tr('저장 폴더를 선택하면 변환을 시작할 수 있어.'))
        else:
            self.status.setText(tr('변환 준비 완료') if self.sources else tr('XPM이나 익스팬션 폴더를 선택해 줘.'))

    def save(self):
        path = QFileDialog.getExistingDirectory(self, tr('저장 폴더 선택'),
                                                str(self.output) if self.output and self.output.is_dir() else '')
        if path:
            self.output = Path(path)
            self.preferences.setValue('outputFolder', path)
            self.preferences.sync()
            self.update_ready()
            if self.preferences.status() != QSettings.NoError:
                self.status.setText(tr('이번에는 이 위치에 저장하지만 다음 실행을 위해 기억하지 못했어.'))

    def dragEnterEvent(self, event):
        if (self.settings.isEnabled() and event.possibleActions() & Qt.CopyAction
                and any(u.isLocalFile() for u in event.mimeData().urls())):
            event.setDropAction(Qt.CopyAction)
            event.accept()
        else:
            event.ignore()

    def dropEvent(self, event):
        if not self.settings.isEnabled() or not event.possibleActions() & Qt.CopyAction:
            event.ignore()
            return
        paths = [Path(u.toLocalFile()) for u in event.mimeData().urls() if u.isLocalFile()]
        valid = [p for p in paths if p.is_dir() or is_xpm(p)]
        if not valid:
            event.ignore()
            return
        self.choose(valid)
        event.setDropAction(Qt.CopyAction)
        event.accept()

    def convert(self):
        if not self.output or not self.output.is_dir():
            self.update_ready()
            return
        self.settings.setEnabled(False)
        self.update_remove()
        self.start.setEnabled(False)
        self.language_btn.setEnabled(False)
        self.open_btn.setEnabled(False)
        self.log.clear()
        self.bar.setValue(0)
        self.status.setText(tr('XPM 확인 중…'))
        self.job = Job(list(self.sources), self.output, self.separate.isChecked(), self.level.value())
        self.job.options.update(auto_warp=self.warp.isChecked())
        # Pause only the worker while the GUI thread presents the modal choice.
        self.job.conflict.connect(self.ask_conflict, Qt.BlockingQueuedConnection)
        self.job.status.connect(self.status.setText)
        self.job.message.connect(self.log.appendPlainText)
        self.job.percent.connect(self.bar.setValue)
        self.job.finished.connect(self.done)
        self.cancel_btn.setEnabled(True)
        self.job.start()

    def cancel(self):
        self.job.cancel()
        self.cancel_btn.setEnabled(False)
        self.cancel_btn.setText(tr('멈추는 중…'))

    @Slot(object, object)
    def ask_conflict(self, source, target):
        dialog = ConflictDialog(self, source, target)
        self.status.setText(tr('기존 결과 확인 중…'))
        try:
            self.job.choice = dialog.exec() == QDialog.Accepted
            if dialog.all.isChecked():
                self.job.batch_choice = self.job.choice
        finally:
            dialog.deleteLater()
            self.status.setText(tr('변환 중…'))

    def done(self):
        self.cancel_btn.setEnabled(False)
        self.cancel_btn.setText(tr('변환 취소'))
        self.settings.setEnabled(True)
        self.language_btn.setEnabled(True)
        self.update_remove()
        self.start.setEnabled(True)
        self.open_btn.setEnabled(bool(self.job.result))

    def switch_language(self):
        """Build the window again in the other language, with the same folders and settings."""
        if self.job and self.job.isRunning():
            return
        name = 'en' if lang.language == 'ko' else 'ko'
        lang.use(name)
        self.preferences.setValue('language', name)
        self.preferences.sync()
        window = Window(self.preferences)
        window.output = self.output
        window.choose(self.sources)
        for box in ('separate', 'warp'):
            getattr(window, box).setChecked(getattr(self, box).isChecked())
        window.level.setValue(self.level.value())
        window.update_ready()
        window.setGeometry(self.geometry())
        window.show()
        QApplication.instance().window = window  # keeps the new window alive
        self.close()
        self.deleteLater()

    def donate(self):
        if not QDesktopServices.openUrl(QUrl(DONATE)):
            self.log.appendPlainText(tr(f'브라우저를 열지 못했어 · {DONATE}'))

    def reveal(self):
        if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.job.result))):
            self.log.appendPlainText(tr(f'폴더 열기 실패 · {self.job.result}'))

    def closeEvent(self, event):
        if self.job and self.job.isRunning():
            self.log.appendPlainText(tr('변환이 끝나거나 취소하면 창을 닫을 수 있어.'))
            event.ignore()


def convert_only(source, output):
    """'XPM2ADG 2.2.app/Contents/MacOS/XPM2ADG 2.2' --convert SOURCE OUTPUT: no window, keeps existing results."""
    app = QCoreApplication(sys.argv)
    lang.use(first_language(QSettings('XPM2ADG', 'XPM2ADG')))
    job = Job([Path(source)], Path(output), False, -6)
    job.batch_choice = False
    job.message.connect(print)
    job.status.connect(print)
    job.finished.connect(app.quit)
    job.start()
    return app.exec()


if __name__ == '__main__':
    if len(sys.argv) == 4 and sys.argv[1] == '--convert':
        sys.exit(convert_only(*sys.argv[2:]))
    app = QApplication(sys.argv)
    app.setApplicationName('XPM2ADG')
    if sys.platform == 'win32':  # the Mac takes it from the app
        app.setWindowIcon(QIcon(str(Path(__file__).with_name('XPM2ADG.ico'))))
    app.preferences = QSettings('XPM2ADG', 'XPM2ADG')
    lang.use(first_language(app.preferences))
    app.window = Window(app.preferences)
    centre(app.window)
    app.window.show()
    sys.exit(app.exec())
