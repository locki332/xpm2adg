# PyInstaller build of the app: sh build.sh
import re
import sys
VERSION = re.search(r"VERSION = '(.+?)'", open('gui.py', encoding='utf-8').read())[1]
NAME = f'XPM2ADG {VERSION}'
# Parts of Qt that come along but are never used. Qt Virtual Keyboard is GPL only, so it must not be in the app.
UNUSED = re.compile(r'VirtualKeyboard|virtualkeyboard|QtPdf|qpdf|QtQml|QtQuick|QtSvg|qsvg|QtOpenGL|opengl32sw|Qt6(Pdf|Qml|Quick|Svg|OpenGL)|tuiotouch|qminimal|qoffscreen|[/\\]tls[/\\]|networkinformation')

a = Analysis(['gui.py'], datas=[('templates.gz', '.'), ('effects.gz', '.'), ('LICENSES.txt', '.')] + ([('icon/XPM2ADG.ico', '.')] if sys.platform == 'win32' else []),
             excludes=['PySide6.QtQml', 'PySide6.QtQuick', 'PySide6.QtPdf', 'PySide6.QtSvg', 'PySide6.QtOpenGL', 'tkinter', 'numpy'])
a.binaries = [item for item in a.binaries if not UNUSED.search(item[0]) and not UNUSED.search(str(item[1]))]
a.datas = [item for item in a.datas if not UNUSED.search(item[0]) and '/translations/' not in item[0].replace('\\', '/')]
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name=NAME, console=False, upx=False, icon='icon/XPM2ADG.ico' if sys.platform == 'win32' else None)
coll = COLLECT(exe, a.binaries, a.datas, name=NAME, upx=False)
if sys.platform == 'darwin':
    app = BUNDLE(coll, name=NAME + '.app', icon='icon/XPM2ADG.icns', bundle_identifier='local.xpm2adg.desktop', version=VERSION,
                 info_plist={'NSHighResolutionCapable': True, 'CFBundleDevelopmentRegion': 'en', 'CFBundleLocalizations': ['en', 'ko'],
                             'NSHumanReadableCopyright': 'Independent project, not affiliated with Ableton AG, Akai Professional or inMusic.'})
