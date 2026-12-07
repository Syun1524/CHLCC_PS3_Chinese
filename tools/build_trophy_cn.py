#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""build_trophy_cn.py - one-shot trophy localisation builder.

Given a charset that is the ORIGINAL Japanese charset with extra CJK glyphs
appended (e.g. Charset_jp_append.utf8), this produces everything the trophy
screen needs in a single run:

    1. <out-dir>/TROP.SFM            translated SFM with every glyph the stock
                                     font tables cannot map rewritten to the PUA
                                     codepoint U+E000+cell
    2. <out-dir>/EBOOT_patched.ELF   EBOOT.ELF with the PUA back door patched in
                                     (THRESHOLD derived from the charset)
    3. <out-dir>/TROPHY_cn.TRP       TROPHY.TRP with TROP.SFM replaced
    4. <out-dir>/12.bin, 25.bin      regenerated font atlases   (--no-atlas off)
    5. <out-dir>/TROP.cells.txt      char -> cell report

Why the charset MUST be "Japanese charset + appended CJK"
---------------------------------------------------------
EBOOT.ELF maps a character to an atlas cell through a HARD-CODED dictionary
(halfwidth @0x1CFCC8, fullwidth @0x1CFD76).  The renderer then turns that cell
number straight into atlas coordinates:

        row = cell >> 6 ;  col = cell & 63 ;  y = row * 32 ;  x = col * 32

so the atlas has to be laid out in dictionary/cell order.  A charset that was
re-ordered instead of appended (charset_cn_long.utf8 diverges from the Japanese
charset at index 518) renders garbage from index 518 onwards.  Only a charset
whose prefix is byte-identical to the original Japanese charset keeps cells
0..2367 correct; everything appended after that is reached through the PUA back
door, which is exactly what this tool arranges.

Usage
-----
  python build_trophy_cn.py --charset Charset_jp_append.utf8 --sfm TROP_cn_raw.SFM

  python build_trophy_cn.py --charset Charset_jp_append.utf8 --sfm TROP_cn_raw.SFM \
         --out-dir _cn --surface-height 2560
"""
import argparse
import hashlib
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import trophy_convert as tc          # noqa: E402
import trp as trplib                 # noqa: E402

CHLCC = r'e:\Committee of Zero\mgsfontgen\chlcc'

DEFAULT_ELF      = os.path.join(CHLCC, 'EBOOT.ELF')
DEFAULT_CHARSET  = os.path.join(CHLCC, 'Charset_jp_append.utf8')
DEFAULT_JP_CS    = os.path.join(CHLCC, 'Charset.utf8')
DEFAULT_COMPOUND = os.path.join(CHLCC, 'CompoundCharacters.tbl')
DEFAULT_FONT     = os.path.join(CHLCC, 'DFFPOPMix-W5.ttf')
DEFAULT_TRP      = (r'E:\BaiduNetdiskDownload\Chaos;HEAd NoAH'
                    r'\Chaos;Head Love Chu Chu! (Japan)'
                    r'\Chaos;Head Love Chu Chu! (Japan)\PS3_GAME'
                    r'\TROPDIR\NPWR03263_00\TROPHY.TRP')

PATCH_PY = os.path.join(HERE, '_eboot_patch.py')
GEN_PY   = os.path.join(HERE, 'generate_font_assets.py')

COLUMNS = 64          # atlas columns, hard-coded in EBOOT.ELF:0x5CABC
CELL_PX = 32          # cell size in pixels
ATLAS_W = 2048        # atlas width in pixels (64 * 32)


def md5(path):
    h = hashlib.md5()
    with open(path, 'rb') as f:
        for blk in iter(lambda: f.read(1 << 20), b''):
            h.update(blk)
    return h.hexdigest().upper()


def human(n):
    return f'{n:,}'


def rule(title):
    print(f'\n{"=" * 66}\n  {title}\n{"=" * 66}')


# --------------------------------------------------------------------------
def check_prefix(charset, jp_charset_path):
    """The charset must START with the untouched Japanese charset."""
    if not os.path.isfile(jp_charset_path):
        print(f'  (no reference Japanese charset at {jp_charset_path}, '
              f'skipping prefix check)')
        return None
    jp = tc.load_charset(jp_charset_path)
    n = min(len(jp), len(charset))
    div = next((i for i in range(n) if charset[i] != jp[i]), None)
    if div is not None:
        print(f'  !! DIVERGES from the Japanese charset at index {div}')
        print(f'     jp [{div}] = U+{jp[div]:04X}    '
              f'charset [{div}] = U+{charset[div]:04X}')
        print('     The atlas is laid out in cell order, so every cell from '
              f'{div} on would render the wrong glyph.')
        return div
    if len(charset) < len(jp):
        print(f'  !! charset ({len(charset)}) is SHORTER than the Japanese '
              f'charset ({len(jp)})')
        return len(charset)
    print(f'  OK - first {len(jp)} chars are byte-identical to the Japanese '
          f'charset ({len(jp)} chars)')
    print(f'  OK - {len(charset) - len(jp)} chars appended after it')
    return None


# --------------------------------------------------------------------------
def build_sfm(args, charset, threshold, cell_of, out_dir):
    rule('1/4  convert TROP.SFM  (real CJK -> PUA)')

    raw = open(args.sfm, 'rb').read()
    try:
        text = raw.decode('utf-8')
    except UnicodeDecodeError:
        raise SystemExit('!! input SFM is not valid UTF-8')

    converted, alloc, spans = tc.convert(text, charset, cell_of, threshold)

    problems = tc.self_test(converted, text, cell_of, alloc, spans)
    if problems:
        print(f'  !! SELF-TEST FAILED ({len(problems)})', file=sys.stderr)
        for p in problems[:20]:
            print('     ' + p, file=sys.stderr)
        raise SystemExit(3)

    floor = threshold - 0xE000
    cells = sorted(c for c, _ in alloc.assigned.values())

    print(f'  input           : {args.sfm}')
    print(f'                    {human(len(raw))} bytes, '
          f'{human(len(text))} chars')
    print(f'  text elements   : {len(spans)}')
    print(f'  glyphs via PUA  : {len(alloc.assigned)} distinct')
    print(f'    reused cells  : {len(alloc.assigned) - len(alloc.newly_added)}'
          f'  (already in the charset, cell >= {floor})')
    print(f'    NEW cells     : {len(alloc.newly_added)}')
    print('  self-test       : OK (markup untouched, stock chars untouched, '
          'unmappable chars routed to PUA)')

    if not cells:
        print('\n  no character needed a PUA codepoint - the SFM is already '
              'fully renderable')

    if alloc.newly_added:
        print(f'\n  !! {len(alloc.newly_added)} char(s) are NOT in the charset.')
        print('     Append them to the charset and re-run:')
        print(f'       {"".join(alloc.newly_added)}')
        print(f'     (also written to {out_dir}/TROP.add.utf8)')
        raise SystemExit(4)

    bad = [c for c in cells if c < floor]
    if bad:
        raise SystemExit(f'!! {len(bad)} cell(s) below the PUA floor {floor}: '
                         f'{bad[:10]}')

    sfm_out = args.sfm_out or os.path.join(out_dir, 'TROP.SFM')
    with open(sfm_out, 'wb') as f:
        f.write(converted.encode('utf-8'))
    tc.write_report(os.path.join(out_dir, 'TROP.cells.txt'), alloc, threshold)

    rows_lo, rows_hi = cells[0] // COLUMNS, cells[-1] // COLUMNS
    rows_total = max(rows_hi + 1, -(-len(charset) // COLUMNS))
    atlas_h = rows_total * CELL_PX

    print(f'\n  cell range      : {cells[0]} .. {cells[-1]}')
    print(f'  atlas rows used : {rows_lo} .. {rows_hi}')
    print(f'  atlas height    : {atlas_h} px  '
          f'({rows_total} rows x {COLUMNS} = {human(rows_total * COLUMNS)} chars)')
    if atlas_h > args.surface_height:
        print(f'  !! atlas height {atlas_h} px EXCEEDS the font surface height '
              f'{args.surface_height} px')
        print(f'     enlarge _system.scr (CreateAlphaSurface ids 78/79) or trim '
              f'the charset')
    else:
        print(f'  surface height  : {args.surface_height} px  -> '
              f'{args.surface_height - atlas_h} px head room  OK')

    print(f'\n  written {sfm_out}  ({human(os.path.getsize(sfm_out))} bytes)')
    print(f'  written {os.path.join(out_dir, "TROP.cells.txt")}')
    return sfm_out, alloc


# --------------------------------------------------------------------------
def build_elf(args, charset, out_dir):
    rule('2/4  patch EBOOT.ELF  (PUA back door)')
    elf_out = args.elf_out or os.path.join(out_dir, 'EBOOT_patched.ELF')

    cmd = [sys.executable, PATCH_PY,
           '--charset', charset,
           '--in', args.elf,
           '--out', elf_out]
    print(f'  $ {" ".join(cmd)}\n')
    rc = subprocess.run(cmd).returncode
    if rc != 0:
        raise SystemExit(f'!! _eboot_patch.py failed (exit {rc})')

    print(f'\n  written {elf_out}  ({human(os.path.getsize(elf_out))} bytes)'
          f'  md5 {md5(elf_out)}')
    return elf_out


# --------------------------------------------------------------------------
def build_trp(args, sfm_path, out_dir):
    rule('3/4  repack TROPHY.TRP  (replace TROP.SFM)')
    trp_out = args.trp_out or os.path.join(out_dir, 'TROPHY_cn.TRP')

    original = open(args.trp, 'rb').read()
    new_sfm = open(sfm_path, 'rb').read()

    _, entries = trplib.parse(original)
    old = next((e for e in entries if e['name'] == 'TROP.SFM'), None)
    if old is None:
        raise SystemExit('!! TROP.SFM not found in the archive')

    blob = trplib.build_set(original, 'TROP.SFM', new_sfm)
    with open(trp_out, 'wb') as f:
        f.write(blob)

    _, after = trplib.parse(blob)
    got = next(e for e in after if e['name'] == 'TROP.SFM')
    if got['size'] != len(new_sfm):
        raise SystemExit('!! round-trip size mismatch')

    print(f'  source TRP      : {args.trp}')
    print(f'                    {human(len(original))} bytes, '
          f'{len(entries)} entries')
    print(f'  old TROP.SFM    : offset {old["offset"]:#x}  '
          f'size {old["size"]:#x} ({human(old["size"])})')
    print(f'  new TROP.SFM    : offset {got["offset"]:#x}  '
          f'size {got["size"]:#x} ({human(got["size"])})')
    print(f'  entries kept    : {len(after)}  '
          f'(every other entry untouched, payload appended 16-aligned)')
    print(f'\n  written {trp_out}  ({human(len(blob))} bytes)'
          f'  md5 {md5(trp_out)}')
    return trp_out


# --------------------------------------------------------------------------
def build_atlas(args, charset, out_dir):
    rule('4/4  generate font atlas  (12.bin / 25.bin)')

    if not os.path.isfile(GEN_PY):
        print(f'  (no {GEN_PY}, skipping)')
        return None

    charset_size = max(5440, len(charset))
    cmd = [sys.executable, GEN_PY,
           '--charset', charset,
           '--compound', args.compound,
           '--font', args.font,
           '--out-dir', out_dir,
           '--charset-size', str(charset_size)]
    print(f'  $ {" ".join(cmd)}\n')
    rc = subprocess.run(cmd).returncode
    if rc != 0:
        print(f'  !! generate_font_assets.py failed (exit {rc})')
        return None

    out = []
    for name in ('12.bin', '25.bin'):
        p = os.path.join(out_dir, name)
        if os.path.isfile(p):
            out.append(p)
            print(f'\n  written {p}  ({human(os.path.getsize(p))} bytes)'
                  f'  md5 {md5(p)}')
    return out


# --------------------------------------------------------------------------
def main(argv=None):
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--charset', default=DEFAULT_CHARSET,
                    help='charset the atlas is built from; must be the Japanese '
                         'charset with extra CJK appended (drives THRESHOLD)')
    ap.add_argument('--sfm', required=True,
                    help='translated TROP.SFM (UTF-8, real CJK codepoints)')
    ap.add_argument('--trp', default=DEFAULT_TRP, help='source TROPHY.TRP')
    ap.add_argument('--elf', default=DEFAULT_ELF, help='pristine EBOOT.ELF')
    ap.add_argument('--jp-charset', default=DEFAULT_JP_CS,
                    help='reference Japanese charset for the prefix check')
    ap.add_argument('--compound', default=DEFAULT_COMPOUND)
    ap.add_argument('--font', default=DEFAULT_FONT)
    ap.add_argument('--out-dir', default='.')
    ap.add_argument('--surface-height', type=int, default=2560,
                    help='font surface height in _system.scr (CreateAlphaSurface)')
    ap.add_argument('--sfm-out', default=None)
    ap.add_argument('--elf-out', default=None)
    ap.add_argument('--trp-out', default=None)
    ap.add_argument('--no-elf', action='store_true')
    ap.add_argument('--no-trp', action='store_true')
    ap.add_argument('--no-atlas', action='store_true')
    args = ap.parse_args(argv)

    out_dir = args.out_dir
    os.makedirs(out_dir, exist_ok=True)

    rule('0/4  load charset and font tables')
    charset = tc.load_charset(args.charset)
    threshold, pua_last = tc.pua_threshold(charset)
    floor = threshold - 0xE000

    elf_data = tc.load_elf(args.elf)
    hw = tc.read_u16_table(elf_data, tc.HW_TABLE_VA)
    fw = tc.read_u16_table(elf_data, tc.FW_TABLE_VA)
    cell_of = tc.build_mapper(hw, fw)

    print(f'  charset         : {args.charset}')
    print(f'                    {human(len(charset))} chars')
    print(f'  halfwidth table : {len(hw)} entries')
    print(f'  fullwidth table : {len(fw)} entries')
    print(f'  PUA chars       : {len([c for c in charset if 0xE000 <= c <= 0xF8FF])}'
          f'  (highest index {pua_last})')
    print(f'  THRESHOLD       : 0x{threshold:04X}  ->  floor cell {floor}')
    print('  prefix check    :')
    div = check_prefix(charset, args.jp_charset)
    if div is not None:
        print('\n!! refusing to continue: the charset is not a superset-by-append '
              'of the Japanese charset.')
        print('   Rebuild it as Charset.utf8 + appended CJK and try again.')
        return 1

    if floor < len(charset):
        print(f'\n  note: floor {floor} < charset length {len(charset)}; the last '
              f'{len(charset) - floor} char(s) are reachable through PUA')

    sfm_path, alloc = build_sfm(args, charset, threshold, cell_of, out_dir)

    elf_out = None
    if args.no_elf:
        rule('2/4  patch EBOOT.ELF  -- SKIPPED (--no-elf)')
    else:
        elf_out = build_elf(args, args.charset, out_dir)

    trp_out = None
    if args.no_trp:
        rule('3/4  repack TROPHY.TRP  -- SKIPPED (--no-trp)')
    else:
        trp_out = build_trp(args, sfm_path, out_dir)

    atlas = None
    if args.no_atlas:
        rule('4/4  generate font atlas  -- SKIPPED (--no-atlas)')
    else:
        atlas = build_atlas(args, args.charset, out_dir)

    rule('SUMMARY')
    print(f'  charset        : {args.charset}')
    print(f'  THRESHOLD      : 0x{threshold:04X}   floor cell {floor}')
    print(f'  glyphs via PUA : {len(alloc.assigned)} '
          f'({len(alloc.newly_added)} newly allocated)')
    rows = -(-len(charset) // COLUMNS)
    print(f'  atlas geometry : {ATLAS_W} x {rows * CELL_PX} px '
          f'({rows} rows, {human(rows * COLUMNS)} chars)')
    print(f'  surface height : {args.surface_height} px  '
          f'({"OK" if rows * CELL_PX <= args.surface_height else "TOO SMALL"})')
    print()
    for label, p in (('TROP.SFM', sfm_path), ('EBOOT_patched.ELF', elf_out),
                     ('TROPHY_cn.TRP', trp_out),
                     ('12.bin', atlas[0] if atlas else None),
                     ('25.bin', atlas[1] if atlas and len(atlas) > 1 else None)):
        if p and os.path.isfile(p):
            print(f'  {label:<18}: {p}  ({human(os.path.getsize(p))} bytes)  '
                  f'md5 {md5(p)}')
    print('\n  next steps:')
    print('    1. resign EBOOT_patched.ELF -> EBOOT.BIN (TrueAncestor SELF Resigner)')
    print('    2. replace 12.bin / 25.bin inside SYSTEM.CPK')
    print('    3. deploy SCRIPT.CPK with the enlarged font surface (H=2560)')
    print('    4. copy TROPHY_cn.TRP to PS3_GAME/TROPDIR/NPWR03263_00/TROPHY.TRP')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
