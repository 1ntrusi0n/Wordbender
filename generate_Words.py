#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Generate character combinations, fixed-text masks, and word substitutions.

Run: python generate_combinations.py
Python 3.8+; standard library only; no network access required.

Output: UTF-8 text files beside this script, one result per line. Existing
files are never overwritten. Results are streamed, not printed to the terminal.

Character menu:
  1 uppercase ASCII; 2 lowercase ASCII; 3 digits; 4 ASCII punctuation;
  5 accent/international characters; 6 all five groups.
Option 5 includes non-ASCII Unicode letters, marks (including vowel marks),
numbers, punctuation and symbols. Coverage follows the local Python Unicode
database. Spaces, controls, formatting characters, surrogates, private-use
characters and unassigned code points are excluded from generated pools.

Substitution mode combines the original character and every enabled replacement
independently at EACH position. Repeated letters need not change together.
Substitutions are single Unicode code points, not multi-character spellings.
Optional accent variants are precomposed letters sharing a canonical base;
this is not transliteration or an unlimited combining-mark/emoji generator.
Generated length counts code points, not necessarily visible characters.

Sources for the editable single-character rules and Unicode behavior:
https://github.com/dropbox/zxcvbn/blob/master/src/matching.coffee (L33T_TABLE)
https://github.com/hashcat/hashcat/blob/master/rules/leetspeak.rule
https://github.com/veronicalynn0528/leetspeak-rules (h -> #)
https://docs.python.org/3/library/unicodedata.html
https://www.unicode.org/reports/tr44/
"""

import itertools
import re
import shutil
import string
import sys
import unicodedata
from functools import lru_cache
from pathlib import Path
from typing import Callable, Dict, Optional, Sequence, TextIO, Tuple

LARGE_FILE_BYTES = 100 * 1024 * 1024  # Ask before creating >= 100 MiB.
SINGLE_CHARACTER_CHUNK = 64 * 1024

MENU = {
    "1": ("Uppercase (A-Z)", "upper"),
    "2": ("Lowercase (a-z)", "lower"),
    "3": ("Numbers (0-9)", "numbers"),
    "4": ("Special characters (ASCII punctuation)", "special"),
    "5": ("Accent / international characters", "international"),
    "6": ("All of the above", "all"),
}
ASCII_GROUPS = {
    "1": string.ascii_uppercase,
    "2": string.ascii_lowercase,
    "3": string.digits,
    "4": string.punctuation,
}

# Editable rules: lowercase source letter -> single-character replacements.
# Both uppercase and lowercase source letters use the same replacements.
# The original character is ALWAYS included automatically.
# There is no universal/exhaustive standard for leetspeak; this is a practical
# table of common digit/symbol substitutions. Letters absent here stay unchanged
# unless you enable case/accent variants. Add more single-character rules here.
SUBSTITUTIONS = {
    "a": ("@", "4"),
    "b": ("8", "6"),
    "c": ("(", "{", "[", "<"),
    "e": ("3",),
    "g": ("6", "9"),
    "h": ("#",),
    "i": ("1", "!", "|"),
    "l": ("1", "|", "7"),
    "o": ("0",),
    "q": ("9",),
    "s": ("$", "5"),
    "t": ("+", "7"),
    "x": ("%",),
    "z": ("2",),
}


def unique_characters(text: str) -> str:
    """Deduplicate code points while keeping their original order."""
    return "".join(dict.fromkeys(text))


@lru_cache(maxsize=1)
def international_characters() -> str:
    """Return all non-ASCII letters, marks, numbers, punctuation and symbols."""
    return "".join(
        chr(code_point)
        for code_point in range(128, 0x110000)
        if unicodedata.category(chr(code_point))[0] in "LMNPS"
    )


def canonical_base(character: str) -> str:
    """Find a letter's canonical base without removing unrelated letters.

    For example: a-acute -> a; Greek alpha with tonos -> Greek alpha.
    A character without a letter-plus-marks decomposition is left unchanged.
    This deliberately does not transliterate across scripts.
    """
    decomposed = unicodedata.normalize("NFD", character)
    if (
        unicodedata.category(decomposed[0]).startswith("L")
        and all(unicodedata.category(c).startswith("M") for c in decomposed[1:])
    ):
        return decomposed[0]
    return character


@lru_cache(maxsize=1)
def accented_variants() -> Dict[str, str]:
    """Index precomposed accented letters by their canonical base, case intact.

    Scan Python's local Unicode database, not a short manually typed list.
    Only single-code-point letters whose NFD form is one base letter followed
    by one or more marks are included. Arbitrarily stacked marks are not.
    """
    groups = {}  # type: Dict[str, list]
    for character in international_characters():
        if not unicodedata.category(character).startswith("L"):
            continue
        decomposed = unicodedata.normalize("NFD", character)
        if (
            len(decomposed) > 1
            and unicodedata.category(decomposed[0]).startswith("L")
            and all(unicodedata.category(c).startswith("M") for c in decomposed[1:])
        ):
            groups.setdefault(decomposed[0], []).append(character)
    return {base: "".join(values) for base, values in groups.items()}


def build_substitution_pools(
    word: str, include_case: bool = False, include_accents: bool = False
) -> Tuple[str, ...]:
    """Build one deduplicated replacement pool per original code point.

    Keeping the original character first puts the unchanged word on line one.
    Single-code-point replacements mean distinct products are distinct strings,
    so deduplication does not require remembering the whole output file.
    """
    if not word or not word.isprintable():
        raise ValueError("Enter nonempty printable text without line breaks or controls.")
    accent_map = accented_variants() if include_accents else {}
    cached_pools = {}  # type: Dict[str, str]

    for original in dict.fromkeys(word):
        choices = [original]
        case_forms = [original]
        if include_case:
            # Skip expansions like sharp-s -> SS: this mode replaces characters,
            # not whole strings, and keeps output length in code points fixed.
            for variant in (original.lower(), original.upper()):
                if len(variant) == 1:
                    case_forms.append(variant)
                    choices.append(variant)

        source = canonical_base(original).lower()
        replacements = SUBSTITUTIONS.get(source, ())
        for replacement in replacements:
            if (
                not isinstance(replacement, str)
                or len(replacement) != 1
                or unicodedata.category(replacement)[0] not in "LMNPS"
            ):
                raise ValueError(
                    f"Invalid rule for {source!r}: use single-character "
                    "letters, numbers, punctuation, symbols or marks."
                )
            choices.append(replacement)

        if include_accents:
            for form in case_forms:
                base = canonical_base(form)
                if unicodedata.category(base).startswith("L"):
                    choices.append(base)
                    choices.extend(accent_map.get(base, ""))

        cached_pools[original] = unique_characters("".join(choices))

    return tuple(cached_pools[c] for c in word)


def choose_mode() -> Optional[str]:
    print("\n=== Character combination generator ===")
    print("1) Combinations only")
    print("2) Fixed text + combinations          (dog01, dog0!, ...)")
    print("3) Combinations + fixed text          (01dog, 0!dog, ...)")
    print("4) Fixed prefix + combinations + fixed suffix")
    print("5) Word substitutions                (Password, P@ssword, ...)")
    print("0) Exit")
    while True:
        answer = input("Select a mode: ").strip().lower()
        if answer in {"0", "q", "quit", "exit"}:
            return None
        if answer in {"1", "2", "3", "4", "5"}:
            return answer
        print("Choose 1-5, or 0 to exit.")


def ask_fixed_text(prompt: str) -> str:
    """Accept literal text, preserving case and spaces but rejecting controls."""
    while True:
        text = input(prompt)
        if text and text.isprintable():
            return text
        print("Enter printable text without tabs, line breaks or control characters.")


def ask_yes_no(prompt: str, default: bool = False) -> bool:
    ending = " [Y/n]: " if default else " [y/N]: "
    while True:
        answer = input(prompt + ending).strip().lower()
        if not answer:
            return default
        if answer in {"y", "yes"}:
            return True
        if answer in {"n", "no"}:
            return False
        print("Enter y or n.")


def choose_characters() -> Optional[Tuple[str, str]]:
    print("\n=== Character types ===")
    for key, (label, _) in MENU.items():
        print(f"{key}) {label}")
    print("0) Return to main menu")
    print("Choose multiple types using commas or spaces, e.g., 1,3 or 2,4.")

    while True:
        answer = input("Select types: ").strip()
        if answer == "0":
            return None
        choices = set(answer.replace(",", " ").split())
        if not choices or not choices.issubset(MENU):
            print("Choose 1-6 separated by commas/spaces, or 0 to go back.")
            continue
        if "6" in choices:
            ordered = ["1", "2", "3", "4", "5"]
            filename_tag = "all"
        else:
            ordered = sorted(choices, key=int)
            filename_tag = "_".join(MENU[key][1] for key in ordered)

        parts = []
        for key in ordered:
            if key == "5":
                print("Loading accent / international characters...")
                parts.append(international_characters())
            else:
                parts.append(ASCII_GROUPS[key])
        characters = unique_characters("".join(parts))
        print("Selected: " + "; ".join(MENU[key][0] for key in ordered))
        print(f"Unique characters per generated position: {len(characters):,}")
        if "5" in ordered:
            print(f"Unicode database: {unicodedata.unidata_version}")
            print("International includes non-ASCII letters, vowel/combining marks,")
            print("numbers, punctuation and symbols across all supported scripts.")
            print("No spaces, controls, private-use or unassigned characters.")
            print("Length counts code points; marks may attach to nearby characters.")
        return characters, filename_tag


def ask_length() -> int:
    while True:
        try:
            length = int(input("Number of generated characters (0 to return to menu): "))
            if length >= 0:
                return length
        except ValueError:
            pass
        print("Enter a whole number of 1 or greater, or 0 to go back.")


def filename_part(text: str) -> str:
    """Sanitize only the filename label, never the actual generated text."""
    return re.sub(r"[^A-Za-z0-9_-]+", "_", text).strip("_-")[:30] or "text"


def estimate_output(
    characters: str,
    length: int,
    prefix: str = "",
    suffix: str = "",
    max_bytes: Optional[int] = None,
) -> Optional[Tuple[int, int]]:
    """Return (line count, exact UTF-8 bytes), stopping at a disk-space limit.

    Include the fixed text and one LF newline per line. Iterate rather than
    calculating an enormous power for an accidentally enormous input length.
    """
    if not characters or length < 0:
        raise ValueError("A nonempty character pool and nonnegative length are required.")
    pool_size = len(characters)
    pool_bytes = len(characters.encode("utf-8"))
    fixed_bytes = len(prefix.encode("utf-8")) + len(suffix.encode("utf-8")) + 1
    if pool_size == 1:
        size = fixed_bytes + length * pool_bytes
        return None if max_bytes is not None and size > max_bytes else (1, size)

    total, generated_bytes, size = 1, 0, fixed_bytes
    if max_bytes is not None and size > max_bytes:
        return None
    for _ in range(length):
        generated_bytes = generated_bytes * pool_size + total * pool_bytes
        total *= pool_size
        size = total * fixed_bytes + generated_bytes
        if max_bytes is not None and size > max_bytes:
            return None
    return total, size


def estimate_substitutions(
    pools: Sequence[str], max_bytes: Optional[int] = None
) -> Optional[Tuple[int, int]]:
    """Count lines and exact UTF-8 bytes without enumerating word variants."""
    total, text_bytes = 1, 0
    if max_bytes is not None and max_bytes < 1:
        return None
    for pool in pools:
        if not pool:
            raise ValueError("Every word position needs at least one character.")
        # Each existing partial line occurs len(pool) times. Each character
        # in the new pool occurs once for every previous partial line.
        text_bytes = text_bytes * len(pool) + total * len(pool.encode("utf-8"))
        total *= len(pool)
        if max_bytes is not None and text_bytes + total > max_bytes:
            return None
    return total, text_bytes + total  # One single-byte LF per line.


def write_results(
    output_file: TextIO, characters: str, length: int, prefix: str, suffix: str
) -> None:
    """Stream combinations rather than storing the complete result list."""
    if len(characters) == 1:
        output_file.write(prefix)
        full_chunks, remainder = divmod(length, SINGLE_CHARACTER_CHUNK)
        if full_chunks:
            chunk = characters * SINGLE_CHARACTER_CHUNK
            for _ in range(full_chunks):
                output_file.write(chunk)
        output_file.write(characters * remainder)
        output_file.write(suffix + "\n")
        return
    for combination in itertools.product(characters, repeat=length):
        output_file.write(prefix + "".join(combination) + suffix + "\n")


def write_substitutions(output_file: TextIO, pools: Sequence[str]) -> None:
    """Generate every independent choice, including the unmodified word first."""
    for combination in itertools.product(*pools):
        output_file.write("".join(combination) + "\n")


def save_generated_file(
    stem: str,
    estimator: Callable[[int], Optional[Tuple[int, int]]],
    writer: Callable[[TextIO], None],
    output_dir: Optional[Path] = None,
) -> Optional[Path]:
    """Check disk space, confirm large output, then exclusively create a file.

    output_dir is injectable for testing; interactive runs always use the
    script's directory. An interrupted file is retained with a clear warning.
    Disk checks cannot account for other programs filling the disk afterwards.
    """
    directory = Path(output_dir) if output_dir is not None else Path(__file__).resolve().parent
    free_bytes = shutil.disk_usage(directory).free
    estimate = estimator(free_bytes)
    if estimate is None:
        print("Not enough free disk space for every result with these settings.")
        print(f"Available space: {free_bytes:,} bytes. Choose a shorter length or fewer options.")
        return None

    total, estimated_bytes = estimate
    print(f"Will generate {total:,} lines ({estimated_bytes:,} UTF-8 bytes).")
    if estimated_bytes >= LARGE_FILE_BYTES:
        print(f"This file will be about {estimated_bytes / 1024**3:,.2f} GiB.")
        answer = input("Large files can take a long time. Type YES to continue: ")
        if answer.strip().upper() != "YES":
            print("Cancelled.")
            return None
        # Recheck in case available space changed during confirmation.
        if estimated_bytes > shutil.disk_usage(directory).free:
            print("Available disk space changed; there is no longer enough space.")
            return None

    file_number = 0
    while True:
        name = f"{stem}.txt" if file_number == 0 else f"{stem}_{file_number}.txt"
        output_path = directory / name
        try:
            # Exclusive creation also protects against a file appearing after
            # we picked its name. LF ensures the byte estimate matches Windows.
            output_file = output_path.open("x", encoding="utf-8", newline="\n")
            break
        except FileExistsError:
            file_number += 1

    try:
        with output_file:
            print(f"Saving to: {output_path}")
            writer(output_file)
    except (OSError, UnicodeError, KeyboardInterrupt, MemoryError):
        print(f"\nGeneration stopped. This file may be incomplete: {output_path}")
        raise
    print(f"Saved {total:,} results to: {output_path}")
    return output_path


def generate_file(
    characters: str,
    filename_tag: str,
    length: int,
    prefix: str = "",
    suffix: str = "",
    output_dir: Optional[Path] = None,
) -> Optional[Path]:
    """Save ordinary combinations or a fixed-prefix/suffix mask."""
    if prefix and suffix:
        stem = f"mask_{filename_part(prefix)}_to_{filename_part(suffix)}"
    elif prefix:
        stem = f"mask_{filename_part(prefix)}"
    elif suffix:
        stem = f"mask_before_{filename_part(suffix)}"
    else:
        stem = "combinations"
    stem += f"_{filename_tag}_{length}"
    if prefix or suffix:
        print(f"Pattern: {prefix!r} + [{length} generated characters] + {suffix!r}")
    return save_generated_file(
        stem,
        lambda free: estimate_output(characters, length, prefix, suffix, free),
        lambda out: write_results(out, characters, length, prefix, suffix),
        output_dir,
    )


def generate_substitution_file(
    word: str,
    include_case: bool = False,
    include_accents: bool = False,
    output_dir: Optional[Path] = None,
) -> Optional[Path]:
    """Save every word variant using the enabled single-character rules."""
    if include_accents:
        print("Loading precomposed accented letter variants...")
    pools = build_substitution_pools(word, include_case, include_accents)
    changeable = sum(len(pool) > 1 for pool in pools)
    print(f"Positions with alternatives: {changeable} of {len(word)}")
    print("Each position varies independently. The unchanged word is always included.")
    stem = f"substitutions_{filename_part(word)}"
    if include_case:
        stem += "_case"
    if include_accents:
        stem += "_accents"
    return save_generated_file(
        stem,
        lambda free: estimate_substitutions(pools, free),
        lambda out: write_substitutions(out, pools),
        output_dir,
    )


def main() -> None:
    while True:
        mode = choose_mode()
        if mode is None:
            return
        try:
            if mode == "5":
                word = ask_fixed_text("Word or text to substitute (e.g., Password): ")
                print("Common letter-to-number/symbol substitutions are included automatically.")
                print("Replacements are single characters; unsupported letters stay unchanged.")
                include_case = ask_yes_no("Also include uppercase/lowercase variants?")
                include_accents = ask_yes_no("Also include precomposed accented-letter variants?")
                result = generate_substitution_file(word, include_case, include_accents)
            else:
                prefix = suffix = ""
                if mode in {"2", "4"}:
                    prefix = ask_fixed_text("Fixed text BEFORE the generated characters (e.g., dog): ")
                if mode in {"3", "4"}:
                    suffix = ask_fixed_text("Fixed text AFTER the generated characters: ")
                selection = choose_characters()
                if selection is None:
                    continue
                characters, filename_tag = selection
                length = ask_length()
                if length == 0:
                    continue
                result = generate_file(characters, filename_tag, length, prefix, suffix)
        except (OSError, UnicodeError, ValueError) as error:
            print(f"Could not finish: {error}")
            continue
        if result is None:
            continue
        if not ask_yes_no("Generate another list?"):
            return


if __name__ == "__main__":
    # Escaping unsupported terminal glyphs does not change UTF-8 file output.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="backslashreplace")
    try:
        main()
    except (KeyboardInterrupt, EOFError):
        print("\nStopped. Any output already written may be incomplete.")
    except MemoryError:
        print("\nNot enough memory for these settings. Choose fewer options or shorter text.")
