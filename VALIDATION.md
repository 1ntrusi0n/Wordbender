# Wordbender 0.3.0 validation

Release checks run on Windows 10 x64 (build 19045), with Python 3.15.1,
PySide6 6.12.0, and PyInstaller 6.22.3.

## Updates, progress estimates, and About

The 0.3.0 suite passed **224 tests in 90.553 seconds**. New coverage checks release
versions and assets, HTTPS download restrictions, checksums, unsafe ZIP paths,
extraction limits, canceled downloads, staging cleanup, preferences, update-button
visibility, job locks, shutdown, and speed/time estimates.

Real Windows PowerShell helper tests replace managed application files while
preserving unrelated wordlists, wait for the parent process to exit, refuse an
uncommitted update, reject a mismatched manifest, and restore the old files after
a simulated copy failure. These fixtures use isolated temporary installations.

An anonymous download of the public **0.2.0** release was checked against both
GitHub's asset digest and `SHA256SUMS.txt`, validated, extracted, and cleaned up.
No installed application was changed by that download check.

The About dialog includes the checked update preference and linked Icons8 logo
credit. New UI captures cover the Update button and active job progress at narrow
and normal sizes (560 × 500, 700 × 600, and 1140 × 860). Held-worker captures use
illustrative rates, not benchmark data.

The Windows 0.3.0 executable passed **13 native smoke checks**, with **8 output
files** verified after process exit. Checks ran from a separate extracted folder
with only Windows system directories on PATH. The packaged helper, update
preference, Icons8 credit, narrow header, rate formatter, and existing wordlist
tools passed; runtime source hashes and executable version metadata matched.

The sections below retain the earlier release validation records.

## Combine Wordlists update

The 0.2.0 release suite passed **193 tests in 29.223 seconds**. New coverage includes
all Unique/Sorted combinations, stable Unicode casefold sorting, exact byte
deduplication, whitespace and blank entries, BOMs, invalid UTF-8, long entries,
input/output aliases, changed files, SQLite cancellation, output failures,
temporary-file cleanup, Save As, navigation locks, and worker shutdown.

The fourth tab was rendered and inspected at **1140 × 860**, **700 × 600**, and
**560 × 500** logical pixels. Navigation wraps below 800 pixels, settings scroll,
and the job footer remains accessible. These captures use Qt's offscreen
platform and installed Segoe UI fonts.

A synthetic merge of **400,000 input entries** produced **300,000 unique, sorted
entries** in **4.392 seconds**, including output verification. Every output line
was checked, and no temporary files remained. This is a small synthetic check;
it does not establish performance for multi-gigabyte inputs.

The rebuilt Windows executable passed **12 native smoke checks**, with **8
output files** verified after process exit. The run used only Windows system
directories on PATH and exercised the new merge worker, its SQLite dependency,
and narrow-window controls. Bundled runtime source hashes matched the checkout.

The following sections retain the original 0.1.0 validation record.

## Automated checks

The renamed checkout passed the original **114 tests** before feature work.
The final suite passed **162 tests in 23.688 seconds**:

~~~powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
~~~

Coverage includes ordered multi-keyword recipes, exact input/suffix deduplication,
overlapping mutations, optional controls, Unicode byte/length calculations,
length filtering, caps across keyword boundaries and both generation modes,
safe saving/cancellation, read-only searches, cleanup replacement, GUI worker
lifecycle, keyboard navigation, preferences, icons, and packaging assumptions.
Small enumerated outputs are compared with algebraic counts and byte estimates.

## Interface inspection

All three tools were rendered and inspected at **100%, 125%, 150%, and 200%**
scale, with additional **700 × 600 logical-pixel** windows at 100% and 200%.
Captures cover optional suffix/limit controls, exact counts and bytes, a huge
capped search space, validation errors, long paths, previews, About, and active
jobs with accessible Cancel controls. Settings and previews stack in narrower
windows; settings scroll independently of job controls.

These scale checks use Qt's offscreen platform with the installed Windows
Segoe UI and Consolas fonts loaded explicitly. Active-job screenshots use
clearly named held-worker fixtures for stable rendering; their synthetic
progress and throughput values are not performance measurements. Real worker
responsiveness and native Windows executable checks are recorded separately.

Keyboard tests verify arrow navigation between tools, Tab leaving keywords
without inserting an invalid tab, and Space opening About. The dialog's
credit, version, icon, and repository link are checked. Visual review caught and
fixed a Qt stylesheet issue that collapsed number-input editors.
Native Windows captures also verified long, wrapped saved-file paths and fully
visible action buttons at 1140 × 860 and 700 × 600 logical pixels after layout
settled.

Reproduce a scale capture with:

~~~powershell
.\.venv\Scripts\python.exe tests\capture_ui.py --scale 1.5 --extra-states --output artifacts\ui-150
~~~

## Bounded streaming benchmarks

Synthetic temporary files were tested with 4 MiB I/O chunks. Search rules use
256 KiB processing blocks. Each run verified output or unchanged source bytes
with SHA-256 and checked progress and line counts.

| Operation | Input | Seconds | MiB/s | Peak traced Python memory |
| --- | ---: | ---: | ---: | ---: |
| Remove prefix, mixed lines | 8 MiB | 0.4875 | 16.41 | 9.260 MiB |
| Remove prefix, mixed lines | 128 MiB | 5.9817 | 21.40 | 9.258 MiB |
| Remove prefix, retained single line | 32 MiB | 0.1702 | 187.97 | 9.258 MiB |
| Remove prefix, removed single line | 32 MiB | 0.1487 | 215.26 | 9.258 MiB |
| Search exact length, mixed lines | 64 MiB | 1.8207 | 35.15 | 8.268 MiB |
| Search exact length, mixed lines | 128 MiB | 3.2245 | 39.70 | 8.262 MiB |
| Search exact length, single line | 32 MiB | 0.0496 | 645.63 | 8.257 MiB |
| Search hash candidates, mixed lines | 64 MiB | 3.2059 | 19.96 | 8.279 MiB |
| Search hash candidates, mixed lines | 128 MiB | 5.6755 | 22.55 | 8.261 MiB |
| Search hash candidates, single line | 32 MiB | 0.0473 | 675.84 | 8.257 MiB |

The mixed prefix fixture removed 524,288 lines and retained 1,572,864 lines
from the 128 MiB input. Each 128 MiB search fixture matched 1,048,576 lines
and retained 1,572,864. The long-line fixtures had no terminating newline.

Memory values come from `tracemalloc`: they exclude untraced native allocations
and the operating system's file cache. These are bounded synthetic checks,
**not tests on files hundreds of gigabytes in size**. Throughput varies with
hardware, storage, file layout, rule, and background activity.

Reproduce them with:

~~~powershell
.\.venv\Scripts\python.exe tests\benchmark_filter.py
.\.venv\Scripts\python.exe tests\benchmark_rules.py --mode length
.\.venv\Scripts\python.exe tests\benchmark_rules.py --mode hash
~~~

## UI responsiveness during cleanup

A 10 ms Qt timer ran while the actual MainWindow cleanup action used its worker
thread. These additional runs did not use allocation tracing:

| Fixture | Maximum event-loop gap |
| --- | ---: |
| 128 MiB mixed LF/CRLF lines | 32.619 ms |
| 32 MiB unterminated line, retained | 25.730 ms |
| 32 MiB unterminated line, removed | 16.172 ms |
| 16 MiB of dense two-byte lines | 193.807 ms |

Output hashes/counts, restored controls, temporary-file cleanup, and closed
handles were verified. The dense-line case shows that responsiveness still
depends on entry layout; these figures do not promise a maximum delay for all
inputs or machines.

## Portable Windows package

The release candidate was built as an AMD64, windowed, one-folder application,
then extracted from its ZIP into a unique Windows temporary directory outside
the source checkout. It ran with a separate external working directory and
`PATH` containing only Windows and System32. Python/Qt environment overrides
were cleared.

The executable's smoke mode exercised real GUI previews and generation,
optional padding, multiple keywords, numeric/year/symbol suffixes, common
length/result limits, and Unicode file paths and entries. It also verified
read-only prefix/hash/length searches, successful removal, retained generation
partials, source-preserving cleanup cancellation, worker shutdown, and saved
output-directory preferences using an isolated INI file.

A parent PowerShell process verified the generated/filtered/partial files'
sizes and SHA-256 hashes after the executable exited. The runtime inspection
checked actual loaded module paths, rather than only DLL search settings:

- Python, PySide/Shiboken, Qt Core/Gui/Widgets, and `qwindows.dll` loaded from
  the extracted bundle.
- The loaded Visual C++ runtime DLLs (`MSVCP140`, `MSVCP140_1`, `MSVCP140_2`,
  `VCRUNTIME140`, and `VCRUNTIME140_1`) also loaded from the bundle.
- Windows operating-system libraries loaded from Windows directories.

PE resources identify Wordbender, version 0.1.0.0, and author 1ntrusi0n.
The executable's three icon frames retain the supplied 16, 48, and 64 pixel
PNG artwork byte-for-byte. The ZIP includes dependency notices and a build
manifest; `SHA256SUMS.txt` verifies the final archive.

## Scope and remaining environment checks

No suitable clean Windows VM was available. Host-based execution with Python
removed from `PATH` is useful package evidence, but it is **not clean-machine
validation**. Windows 11 and a clean Windows installation remain untested.

The original `G:\Coding\PassBuilder` workspace and its generated wordlists
were preserved. Work and build artifacts live in `G:\Coding\Wordbender`.
