"""Pick the converter from the program type stored in the XPM."""
from pathlib import Path
import xml.etree.ElementTree as ET

import engine
import keygroup


def is_keygroup(source):
    try:
        program = ET.parse(source).getroot().find('Program')
    except ET.ParseError:
        return False  # engine.build explains damaged and compressed files
    return program is not None and program.get('type') == 'Keygroup'


def build(source, output, separate=False, auto_warp=True, **options):
    """Phrase separation and automatic Warp only concern drum kits."""
    if is_keygroup(Path(source)):
        return keygroup.build(source, output, **options)
    return engine.build(source, output, separate=separate, auto_warp=auto_warp, **options)
