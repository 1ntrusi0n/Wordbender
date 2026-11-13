"""Keep Qt's supported dependency hook, with only this app's image/platform plugins.

PNG decoding is built into QtGui. Excluding unused PDF/SVG/TIFF/WebP plugins
avoids pulling unrelated Qt modules and their native codec stacks into the app.
"""
from pathlib import Path

from PyInstaller.utils.hooks.qt import add_qt6_dependencies

hiddenimports, binaries, datas = add_qt6_dependencies(__file__)
allowed = {
    "platforms": {"qwindows.dll", "qoffscreen.dll", "qminimal.dll"},
    "imageformats": {"qgif.dll", "qico.dll", "qjpeg.dll"},
    "iconengines": set(),
    "platforminputcontexts": set(),  # Native Windows input is provided by qwindows.
}
binaries = [
    (source, destination) for source, destination in binaries
    if Path(source).parent.name not in allowed
    or Path(source).name.lower() in allowed[Path(source).parent.name]
]
