# Wordbender

<img src="icons/icon64x64.png" alt="Wordbender padlock" width="64" height="64">

**Generate, vary, search, clean, and combine wordlists.** A Windows desktop application
built with Python and Qt6, with a warm olive-and-lime interface.

Created by **1ntrusi0n**.

## Download and run

1. Download **Wordbender-0.3.0-windows-x64.zip** from
   [GitHub Releases](https://github.com/1ntrusi0n/Wordbender/releases).
2. Extract the whole ZIP into a folder.
3. Double-click **Wordbender.exe** inside that folder.

Keep the executable and its bundled dependencies together. No separate Python
installation is needed. This is a portable Windows x64 distribution, without an
installer. Repository and release visibility are controlled by the repository owner.

All wordlist work happens locally. Wordbender does not upload entries or contact
the reference websites. About shows the version, author, and repository link.

Generated output initially goes to **Documents\Wordbender\output**, using the
Windows Documents location, including redirected folders. You can choose another
folder; Wordbender remembers that choice. Output is kept outside the application
bundle and remains after the application closes.

## Combinations

Select character groups and a generated length. Optional fixed prefix and suffix
text surround every combination. Groups include uppercase, lowercase, numbers,
symbols, and international Unicode characters.

The preview shows the first eight entries, the planned entry count, and the
exact UTF-8 file size. Long lengths can produce enormous outputs; the preview
calculates their size without enumerating the complete list.

## Word substitutions

Enter one keyword or phrase per line, up to **1,000 distinct keywords** and **128 Unicode
code points per entry**. Empty lines are ignored. Identical entries are removed
in their original order. Case and meaningful spaces are preserved.

Substitution rules vary letters with alternatives such as a → @, e → 3, and
s → $. Uppercase/lowercase and accent variants are optional. Case variations
operate on individual characters, rather than converting entire words.

**Before word** and **After word** both default to **0**. Increase either value to
add generated characters from the selected padding groups. For example, `Dog`
with case variants, two characters before and after, and all ASCII groups can
produce `#0d0g%X`. Set either side to zero to omit it.

### Optional suffix rules

Each option starts disabled:

- **Numbers:** an editable inclusive range, initially 0–99.
- **Years:** an editable inclusive range, initially the current year minus six
  through the current year. Years use four digits.
- **Symbols:** one selected character at a time, initially `!@#$?`.

The order is:

**padding before → substituted keyword → padding after →
optional number OR year → optional symbol**

Unsuffixed entries are included. Numbers and years are alternative suffixes;
they are not concatenated together. Identical suffix strings are removed.
The combined suffix catalog is limited to **10,000 choices**, including the
empty suffix.

Keywords are processed in input order; suffixes vary fastest within each
keyword's substitutions. Different keywords can produce identical mutated
entries. Wordbender counts and writes those repeated entries rather than
maintaining an unbounded global duplicate set.

### Optional output limits

Both generation tools support a final minimum length, maximum length, and maximum
entry count. These limits are off by default.

Length includes fixed text, generated padding, and suffixes. The maximum entry
count takes the first matching entries in generation order. Reaching that limit
finishes successfully; it is not cancellation. Counts and UTF-8 size estimates
reflect the limited output exactly. No output is generated when length limits
exclude every entry.

All lengths count Unicode code points, not bytes or grapheme clusters. Generator
text fields are limited to 128 code points; the generated combination length and
each padding length are limited to 128. Accent substitutions use precomposed
letters. Source words are not normalized.

## Saving and cancellation

Generation runs in the background. Existing files are never overwritten:
repeated runs receive numbered filenames. Output uses UTF-8, one entry per line,
with LF line endings.

Generation, search, cleanup, and combining show processing speed and estimated
time remaining. Estimates use the average rate so far; combining estimates the
current reading or writing phase. Startup and work with no measurable total
show an estimating message. Disk speed and entry sizes can change the estimate.

## Updates and About

Wordbender checks this repository's latest stable GitHub release in the background
when it opens. When a newer Windows release is available, **Update** appears in
the top right. Click it to download, verify, install, and restart automatically.
The button waits until any active wordlist job has finished. Download preparation
can be canceled; installation begins only after Wordbender closes.

In **About**, uncheck **Check for updates automatically** to opt out. The setting
is remembered, and disabling it stops startup network checks. A failed check does
not interrupt your work; its status appears in About. Checks use the public GitHub
API without an account or token. A connection failure or GitHub rate limit may
delay update availability until the next check.

Automatic replacement is supported by the portable Windows release in a writable
folder. The updater verifies SHA-256 checksums and the package layout, backs up
application files, and restores them if installation fails. It preserves unrelated
files and wordlist output. Source checkouts should be updated through Git and their
Python environment. Versions before **0.3.0** need one manual download to gain the
updater; subsequent compatible releases can be installed with **Update**.

The application logo is by [Icons8](https://icons8.com/), credited in About.

**Cancel** stops generation and keeps completed output lines in a clearly named
`.partial.txt` file. Closing the window cancels safely and waits for workers
to stop. **Open output folder** opens the last saved or partial file's folder.

Generation of 100 MiB or more requires confirmation. Available disk space is
checked during planning and again before writing. A write failure retains the
partial output, and the status identifies its location.

## Clean wordlist

Choose an existing wordlist and one matching rule:

| Rule | Matches |
| --- | --- |
| **Starts with a prefix** | Literal, case-sensitive text at the beginning of an entry, such as `$2a$08$`. |
| **Exact character count** | Entry length, excluding LF or CRLF. A count of 0 matches empty lines. |
| **Likely hash formats** | Selected whole-line hexadecimal or bcrypt formats. |

Prefix characters such as `$` are literal. Leading spaces matter, and an empty
prefix is rejected. Prefixes can contain up to 4,096 code points.

Exact length supports 0–1,000,000 code points. Spaces count. Each invalid UTF-8
byte counts as one character; retained bytes remain unchanged.

Hash candidate choices are:

| Format | Examples of algorithms using the shape |
| --- | --- |
| 32 hexadecimal characters | MD5, NTLM, other 128-bit digests |
| 40 hexadecimal characters | SHA-1, other 160-bit digests |
| 64 hexadecimal characters | SHA-256, other 256-bit digests |
| 128 hexadecimal characters | SHA-512, other 512-bit digests |
| 60-character bcrypt | `$2a$`, `$2b$`, `$2x$`, `$2y$`, with valid cost and alphabet |

Hexadecimal means `0–9`, `a–f`, and `A–F`. Format checks find candidates; they
cannot prove a value is a hash or distinguish algorithms sharing a shape.
An ordinary hexadecimal-looking word can match. Whitespace-wrapped hashes,
`username:hash` entries, and other encoded or salted formats may be missed.
Use the prefix rule for formats with a known marker.

### Search before removal, if desired

**Search matches** reads the file without changing it or creating temporary
output. It counts every match and shows the first **20 samples**, each limited to
**256 characters**, with original line numbers. Invalid UTF-8 bytes appear as
replacement characters in the preview. Canceled searches show partial results.

**Remove matches** scans the current file again and removes every matching
entry, including those beyond the preview. Searching first is optional.

Selecting a file does not scan or load it. Fixed-size binary reads, background
workers, and bounded previews keep memory independent of input file size, even
when a single entry is unusually long. Progress reports bytes, throughput, and
line counts. Actual throughput depends on the storage device and matching rule.

### Cleanup saves over the selected file

Cleanup writes retained entries to a temporary file in the same directory,
flushes and closes it, and replaces the original only after success.

**Allow free space up to the input file's size on the same drive.** Searching
does not need this temporary space. Canceling cleanup or closing the application
keeps the original intact and removes temporary output. No-match jobs leave
the original unchanged. Detected source changes stop the operation.

Retained entries preserve their order, original bytes, and line endings.
A UTF-8 BOM is preserved and ignored when matching the first entry. UTF-16/32
BOMs are rejected. Files should use LF or CRLF line endings.

## Combine Wordlists

Open **Combine Wordlists**, immediately after **Clean wordlist**, and use
**Add files…** to select two or more text files. You can add files from multiple
folders, remove selected files, or clear the list. Selecting files does not scan
their contents. Repeated selections of the same file are ignored.

Both options start checked:

- **Unique** removes identical entries across all selected files, keeping the
  first occurrence. Case and spaces matter: `Apple` and `apple` remain distinct.
- **Sorted** orders entries alphabetically without regard to case, preserving
  their original spelling. Entries with equal case-folded values keep their
  original order. Sorting uses Unicode case folding, not locale-specific rules.

Turn off **Sorted** to keep the displayed file order and the entries' original
order within each file. Turn off **Unique** to retain duplicate entries.

**Combine** opens Save As, initially suggesting `combined_wordlist.txt` in the
current output folder. An existing output requires the usual overwrite
confirmation. Inputs cannot be used as the output file and remain unchanged.

LF and CRLF inputs are accepted, including a final entry without a newline.
Spaces and empty entries are preserved. A UTF-8 BOM at the beginning of each
input is ignored; UTF-16/32 BOMs are rejected. Entry bytes, including invalid
UTF-8 bytes, are preserved. Output has no BOM and uses one LF after each entry.

Combining runs in the background with reading, ordering, and writing progress.
Sorting and deduplication use temporary disk storage; memory does not grow with
the number of entries, though a single long entry must fit in memory. Allow
space in the destination folder for temporary storage and the combined output.
The destination is published only after success. Canceling, closing the app, or
a detected error removes temporary work and leaves existing files unchanged.
**Open output folder** opens the completed file's location.

## Development and Windows builds

The release build uses **Python 3.15.1 x64**, **PySide6 6.12.0**, and
**PyInstaller 6.22.3**, with pinned build dependencies.

From the repository folder:

~~~powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-build.txt
.\.venv\Scripts\python.exe wordbender_gui.py
~~~

Alternatively, double-click **Wordbender.cmd** after setting up the environment.

Run tests and build the portable release:

~~~powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
.\build_windows.ps1
~~~

The build creates the portable ZIP and **SHA256SUMS.txt** under `dist`.
Environments, settings, build output, and generated wordlists are excluded from
Git. The original terminal interface is available with
`python generate_Words.py`.

Optional performance checks use synthetic temporary files:

~~~powershell
.\.venv\Scripts\python.exe tests\benchmark_filter.py
.\.venv\Scripts\python.exe tests\benchmark_rules.py --mode length
.\.venv\Scripts\python.exe tests\benchmark_rules.py --mode hash
~~~

See [VALIDATION.md](VALIDATION.md) for release checks and their limits, and
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) for bundled dependency notices.

## References

- [TheHackerWire wordlist generator](https://www.thehackerwire.com/hacking-tools/wordlist-generator):
  inspiration for keyword lists, optional suffixes, and output limits.
- [Python hexadecimal digest documentation](https://docs.python.org/3/library/hashlib.html)
- [Microsoft NTLM description](https://learn.microsoft.com/en-us/troubleshoot/windows-server/windows-security/ntlm-user-authentication)
- [libxcrypt bcrypt format](https://manpages.ubuntu.com/manpages/focal/man5/crypt.5.html)

Original substitution-rule source references remain in the command-line module.
