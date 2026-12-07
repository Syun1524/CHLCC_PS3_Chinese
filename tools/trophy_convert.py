#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""trophy_convert.py - localise TROP.SFM trophy text into the game font.

Background
----------
The PS3 font-codepoint mapper at EBOOT.ELF:0x5E200 translates a UTF-16 string
into a string of "font codepoints".  The renderer then derives the atlas cell as

        font_cell = font_codepoint - 0x8000

and looks the glyph up in a 64-column x 32-pixel grid.  Two lookup tables drive
the translation:

        halfwidth  @0x1CFCC8    86 entries -> codepoint = index + 0x8000
        fullwidth  @0x1CFD76  2212 entries -> codepoint = index + 0x807F

A character that is in NEITHER table is written as codepoint 0x8000, i.e. cell 0
(the glyph for '_').  So any character the tables do not know is unrenderable.

EBOOT_patched.ELF (see _eboot_patch.py) adds one case: a character that is in
neither table AND whose codepoint is >= THRESHOLD is written as

        codepoint = ch - 0x6000     =>     font_cell = ch - 0xE000

THRESHOLD is derived from the charset, not hard-coded:

        THRESHOLD = 0xE000 + (highest charset index holding a PUA char) + 1

This tool rewrites every character inside the SFM's *text elements* that the
stock tables cannot map into a PUA codepoint U+E000+cell, where `cell` is a
freshly allocated atlas cell at or above the threshold.  Characters the stock
tables already know (ASCII, kana, punctuation, and every CJK glyph already
listed in the fullwidth table) are left completely untouched, so untranslated
Japanese text keeps rendering exactly as before.

Only the four text-bearing elements are touched:

        <title-name>  <title-detail>  <name>  <detail>

Everything else - the signature comment, the XML tags, attribute values,
indentation and line endings - is preserved byte for byte.  In particular the
markup characters '<', '>', '"', '=' and newline are NEVER rewritten (the stock
font tables cannot map them either, which is fine because they are not drawn).

What it emits
-------------
  <out>                the converted SFM (same XML, only text bodies change)
  <out>.add.utf8       the extra characters to APPEND to the font charset
  <out>.cells.txt      human-readable char -> cell report

Usage
-----
  python trophy_convert.py TROP.SFM --charset Charset.utf8 --out TROP_cn.SFM

The cell assignment is deterministic: characters are numbered in order of first
appearance, so the same input always yields the same atlas layout.
"""
import argparse
import os
import re
import struct
import sys

DEFAULT_ELF = r'e:\Committee of Zero\mgsfontgen\chlcc\EBOOT.ELF'
DEFAULT_CHARSET = r'e:\Committee of Zero\mgsfontgen\chlcc\Charset.utf8'
HW_TABLE_VA = 0x1CFCC8
FW_TABLE_VA = 0x1CFD76

# the only elements whose text content is rendered by the trophy screen
TEXT_TAGS = ('title-name', 'title-detail', 'name', 'detail')
_TAG_RE = re.compile(r'<(%s)>(.*?)</\1>' % '|'.join(TEXT_TAGS), re.S)


# --------------------------------------------------------------------- ELF io
def load_elf(path):
    return open(path, 'rb').read()


def read_u16_table(data, va, va_base=0x10000, limit=16384):
    """Read a NUL-terminated big-endian u16 table located at virtual address va."""
    off = va - va_base
    out = []
    for i in range(limit):
        v = struct.unpack_from('>H', data, off + i * 2)[0]
        if v == 0:
            break
        out.append(v)
    return out


# ------------------------------------------------------------------- charset
def load_charset(path):
    """Read a charset file: one character per line, CR/LF ignored."""
    txt = open(path, 'rb').read().decode('utf-8')
    return [ord(c) for c in txt if c not in '\r\n']


def pua_threshold(charset):
    """THRESHOLD = 0xE000 + (highest PUA index) + 1, i.e. first free PUA slot.

    Must match _eboot_patch.py exactly.  Returns (threshold, highest_index).
    """
    idx = [i for i, cp in enumerate(charset) if 0xE000 <= cp <= 0xF8FF]
    if not idx:
        return 0xE000, -1
    return 0xE000 + max(idx) + 1, max(idx)


# ------------------------------------------------------------------ mapping
def build_mapper(hw, fw):
    """Return f(codepoint) -> atlas cell for the ORIGINAL 0x5E200, or None."""
    hw_set = {c: i for i, c in enumerate(hw)}
    fw_set = {c: i for i, c in enumerate(fw)}

    def cell_of(cp):
        i = hw_set.get(cp)
        if i is not None:
            return i
        j = fw_set.get(cp)
        if j is not None:
            return 0 if j == 0 else 0x7F + j
        return None
    return cell_of


# ------------------------------------------------------------------ convert
def iter_text_spans(text):
    """Yield (start, end) of every rendered text body in the SFM."""
    for m in _TAG_RE.finditer(text):
        yield m.start(2), m.end(2)


class Allocator:
    """Hands out atlas cells >= the PUA threshold, deterministically."""

    def __init__(self, charset, threshold):
        self.base = len(charset)
        self.floor = threshold - 0xE000        # first cell the PUA path reaches
        self.next_cell = self.base
        self.assigned = {}                     # codepoint -> (cell, pua)
        self.newly_added = []                  # chars to append to the charset
        self.cs_index = {}
        for i, cp in enumerate(charset):
            self.cs_index.setdefault(cp, i)

    def get(self, cp):
        """Return the PUA codepoint to use for cp, allocating if needed."""
        a = self.assigned.get(cp)
        if a is not None:
            return a[1]
        idx = self.cs_index.get(cp)
        if idx is not None and idx >= self.floor:
            # already drawn in the atlas at a PUA-addressable cell -> reuse it
            self.assigned[cp] = (idx, 0xE000 + idx)
            return 0xE000 + idx
        cell = self.next_cell
        self.next_cell += 1
        self.assigned[cp] = (cell, 0xE000 + cell)
        self.newly_added.append(chr(cp))
        return 0xE000 + cell


def convert(text, charset, cell_of, threshold):
    """Rewrite unmappable characters inside the text elements as PUA codepoints.

    Returns (new_text, allocator, spans).
    """
    spans = list(iter_text_spans(text))
    if not spans:
        return text, Allocator(charset, threshold), spans

    alloc = Allocator(charset, threshold)
    out = []
    prev = 0
    for s, e in spans:
        out.append(text[prev:s])               # markup, untouched
        body = text[s:e]
        out.append(''.join(
            chr(alloc.get(ord(ch))) if cell_of(ord(ch)) is None else ch
            for ch in body))
        prev = e
    out.append(text[prev:])
    return ''.join(out), alloc, spans


# --------------------------------------------------------------------- report
def write_report(path, alloc, threshold):
    with open(path, 'w', encoding='utf-8') as f:
        f.write('# trophy glyph allocation\n')
        f.write(f'# charset base size : {alloc.base}\n')
        f.write(f'# PUA threshold     : 0x{threshold:04X} '
                f'(cell {threshold - 0xE000})\n')
        f.write(f'# new glyphs        : {len(alloc.assigned)}\n')
        f.write('#\n# char\tcodepoint\tcell\trow\tcol\n')
        for cp, (cell, pua) in sorted(alloc.assigned.items(),
                                      key=lambda kv: kv[1][0]):
            f.write(f'{chr(cp)}\tU+{pua:04X}\t{cell}\t'
                    f'{cell // 64}\t{cell % 64}\n')


# ------------------------------------------------------------------ self-test
def self_test(converted, original, cell_of, alloc, spans):
    """Verify only text bodies changed, and each changed char routed correctly."""
    problems = []
    if len(converted) != len(original):
        problems.append(f'output character count {len(converted)} != '
                        f'input {len(original)}')
        return problems
    inside = bytearray(len(original))
    for s, e in spans:
        for i in range(s, e):
            inside[i] = 1
    for i, (a, b) in enumerate(zip(original, converted)):
        if not inside[i]:
            if a != b:
                problems.append(f'markup char at {i} changed: {a!r} -> {b!r}')
            continue
        ca = cell_of(ord(a))
        if ca is not None:
            if a != b:
                problems.append(f'stock char {a!r} rewritten to {b!r}')
        else:
            if not (0xE000 <= ord(b) <= 0xF8FF):
                problems.append(f'unmappable {a!r} not routed to PUA ({b!r})')
            else:
                want = alloc.assigned[ord(a)][0]
                if ord(b) - 0xE000 != want:
                    problems.append(f'{a!r} -> cell {ord(b) - 0xE000} != {want}')
    return problems


def main(argv=None):
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('sfm', help='input TROP.SFM (UTF-8)')
    ap.add_argument('--charset', default=DEFAULT_CHARSET,
                    help='font charset the atlas is built from')
    ap.add_argument('--elf', default=DEFAULT_ELF,
                    help='EBOOT.ELF to read the font tables from')
    ap.add_argument('--out', default=None, help='output SFM path')
    ap.add_argument('--quiet', action='store_true')
    args = ap.parse_args(argv)

    out_sfm = args.out or (os.path.splitext(args.sfm)[0] + '_cn.SFM')
    stem = os.path.splitext(out_sfm)[0]
    out_add = stem + '.add.utf8'
    out_rep = stem + '.cells.txt'

    charset = load_charset(args.charset)
    threshold, pua_last = pua_threshold(charset)
    elf = load_elf(args.elf)
    hw = read_u16_table(elf, HW_TABLE_VA)
    fw = read_u16_table(elf, FW_TABLE_VA)
    cell_of = build_mapper(hw, fw)

    raw = open(args.sfm, 'rb').read()
    try:
        text = raw.decode('utf-8')
    except UnicodeDecodeError:
        print('!! input is not valid UTF-8', file=sys.stderr)
        return 2

    converted, alloc, spans = convert(text, charset, cell_of, threshold)

    if not args.quiet:
        print(f'input            : {args.sfm}  ({len(raw)} bytes, {len(text)} chars)')
        print(f'charset          : {args.charset}  ({len(charset)} chars)')
        print(f'  halfwidth tbl  : {len(hw)} entries')
        print(f'  fullwidth tbl  : {len(fw)} entries')
        print(f'PUA threshold    : 0x{threshold:04X}  (highest PUA idx {pua_last})')
        print(f'text elements    : {len(spans)}')
        print(f'chars needing PUA: {len(alloc.assigned)} distinct '
              f'({len(alloc.newly_added)} new atlas cells)')

    problems = self_test(converted, text, cell_of, alloc, spans)
    if problems:
        print(f'!! SELF-TEST FAILED ({len(problems)})', file=sys.stderr)
        for p in problems[:20]:
            print('   ' + p, file=sys.stderr)
        return 3
    if not args.quiet:
        print('self-test        : OK (markup unchanged, stock chars unchanged, '
              'others routed to PUA)')

    open(out_sfm, 'wb').write(converted.encode('utf-8'))
    if alloc.newly_added:
        open(out_add, 'w', encoding='utf-8', newline='').write(
            ''.join(alloc.newly_added))
    write_report(out_rep, alloc, threshold)

    if not args.quiet:
        print(f'\nwritten {out_sfm}   '
              f'({len(converted.encode("utf-8"))} bytes)')
        if alloc.newly_added:
            print(f'written {out_add}   '
                  f'({len(alloc.newly_added)} chars to APPEND to the charset)')
        print(f'written {out_rep}')
        cells = sorted(c for c, _ in alloc.assigned.values())
        if cells:
            rows = cells[-1] // 64 + 1
            print(f'\ncell range used  : {cells[0]} .. {cells[-1]}')
            print(f'  atlas rows     : {cells[0] // 64} .. {cells[-1] // 64}')
            print(f'  atlas height   : {rows * 32} px  ({rows * 64} chars)')
            print(f'  atlas bytes    : {2048 * rows * 32}')
            print('\nfirst 20 glyphs:')
            for cp, (cell, pua) in list(sorted(alloc.assigned.items(),
                                               key=lambda kv: kv[1][0]))[:20]:
                print(f'    {chr(cp)}  U+{pua:04X}  cell {cell:5d}  '
                      f'(row {cell // 64}, col {cell % 64})')
        else:
            print('\nno character needed a new cell - every text char is already '
                  'renderable')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
