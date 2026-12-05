# Third-party notices

Wordbender's application logo is by [Icons8](https://icons8.com/).

Wordbender's Windows distribution includes the Python interpreter, PySide6,
Shiboken6, Qt libraries/plugins, and the PyInstaller bootloader. Their authors
retain their respective copyrights and licenses. The application metadata
does not change those licenses.

Full texts are in `THIRD_PARTY_NOTICES/` in the source checkout and
`_internal/THIRD_PARTY_NOTICES/` beside the packaged executable.
`sources.json` records each copied file's origin and SHA-256 checksum.

| Component | Version | License and source |
| --- | --- | --- |
| CPython | 3.15.1 | PSF License and included third-party notices: `Python-LICENSE.txt`. Source: https://www.python.org/downloads/release/python-3151/ |
| PySide6 / Shiboken6 | 6.12.0 | LGPL 3.0, GPL 2.0, or GPL 3.0 options as stated in the installed wheel metadata; commercial terms are an alternative. https://doc.qt.io/qtforpython-6/licenses.html |
| Qt Core, Gui, Widgets, Network and selected plugins | 6.12.0 | LGPL 3.0 / GPL alternatives and component-specific notices in `Qt/`. Tagged source: https://github.com/qt/qtbase/tree/v6.12.0 |
| PyInstaller bootloader | 6.22.3 | GPL 2.0-or-later with the bootloader distribution exception: `PyInstaller-COPYING.txt`. Source: https://github.com/pyinstaller/pyinstaller/tree/v6.22.3 |
| OpenSSL | 3.5.9 | Apache License 2.0: `OpenSSL-LICENSE.txt`. Source: https://github.com/openssl/openssl/tree/openssl-3.5.9 |
| Mesa llvmpipe / LLVM software renderer | Included with the Qt Windows wheel | Original Qt distribution attribution/license blocks: `Qt-llvmpipe-LICENSE.txt` and `Qt-llvm-LICENSE.txt`. https://doc.qt.io/qt-6.12/qt-attribution-llvmpipe.html |
| Microsoft Visual C++ runtime | Included with the Python/Qt Windows wheels | Microsoft Distributable Code notice and redistribution restrictions in `Python-LICENSE.txt`; the original runtime DLLs are distributed unchanged. |

The Qt/PySide runtime libraries are dynamically linked and remain separate in
the portable directory. Users may replace these libraries with compatible
modified versions; the application does not restrict reverse engineering for
debugging such modifications. The application source and build instructions
are available at https://github.com/1ntrusi0n/Wordbender.

Qt license texts include `Qt/LICENSES/LGPL-3.0-only.txt` and the accompanying
`Qt/LICENSES/GPL-3.0-only.txt`. PySide wheels also carry a commercial-license
notice, retained verbatim under each package directory. Retaining that notice
does not imply that this distribution grants a commercial Qt license.

The `Qt/` directory preserves upstream Qt Base attribution records and their
referenced license files, including copyright statements for embedded code
such as FreeType, HarfBuzz, libjpeg, libpng, PCRE2, zlib, and Unicode data.
This catalog also includes optional upstream components that may not be
compiled into the particular Windows wheel. Wordbender does not use Qt WebEngine
or Qt PDF; those modules and their plugins are excluded from the executable.

Normal builds use these checked-in texts. Maintainers can refresh them with
`python packaging/collect_notices.py` after reviewing any dependency update.
