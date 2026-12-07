"""CRILAYLA codec for CRI CPK payloads.

Faithful port of CriPakTools' `DecompressCRILAYLA` / `get_next_bits`, plus a
matching compressor derived from the same algorithm.

Block layout (little-endian header):
  +0x00  "CRILAYLA"            8 bytes
  +0x08  u32 uncompressed_size            (= file length - 0x100)
  +0x0C  u32 stream_length                (length of the bit stream)
  +0x10  bit stream                       (read BACKWARDS, MSB-first)
  +0x10 + stream_length  0x100 bytes      (= first 0x100 bytes of the file)

Decoder walks the bit stream from its END towards the front and writes the
output from the END of the buffer towards the front.  Reversing both makes the
format a plain LZ77 stream over `reverse(file[0x100:])`:

  flag 0 -> literal: 8 bits
  flag 1 -> back-ref: 13 bits (dist-3) + VLE length (dist >= 3)
"""
import struct

VLE_LENS = (2, 3, 5, 8)
HEAD = 0x100


# --------------------------------------------------------------------------- #
#  decoding
# --------------------------------------------------------------------------- #
class _Bits:
    """Mirror of CriPakTools' get_next_bits: bytes backwards, bits MSB-first."""

    def __init__(self, block, end):
        self.b = block
        self.off = end
        self.pool = 0
        self.left = 0

    def get(self, count):
        out = 0
        produced = 0
        while produced < count:
            if self.left == 0:
                self.pool = self.b[self.off]
                self.left = 8
                self.off -= 1
            take = min(self.left, count - produced)
            out = (out << take) | ((self.pool >> (self.left - take)) & ((1 << take) - 1))
            self.left -= take
            produced += take
        return out


def is_crilayla(block):
    return block[:8] == b'CRILAYLA'


def decompress(block):
    """block must start at the CRILAYLA magic and cover the whole block."""
    if not is_crilayla(block):
        raise ValueError('missing CRILAYLA magic')
    usize, _stream_len = struct.unpack_from('<II', block, 8)
    hdr_off = len(block) - HEAD - 0x10

    result = bytearray(usize + HEAD)
    result[0:HEAD] = block[0x10 + hdr_off:0x10 + hdr_off + HEAD]

    bits = _Bits(block, len(block) - HEAD - 1)
    output_end = HEAD + usize - 1
    written = 0

    while written < usize:
        if bits.get(1) > 0:
            backref = output_end - written + bits.get(13) + 3
            length = 3
            level = 0
            while level < len(VLE_LENS):
                v = bits.get(VLE_LENS[level])
                length += v
                if v != (1 << VLE_LENS[level]) - 1:
                    break
                level += 1
            if level == len(VLE_LENS):
                while True:
                    v = bits.get(8)
                    length += v
                    if v != 255:
                        break
            for _ in range(length):
                result[output_end - written] = result[backref]
                backref -= 1
                written += 1
        else:
            result[output_end - written] = bits.get(8)
            written += 1

    return bytes(result)


def block_len_at(data, pos):
    """Length of the CRILAYLA block starting at pos."""
    stream_len = struct.unpack_from('<I', data, pos + 12)[0]
    return 0x10 + stream_len + HEAD


# --------------------------------------------------------------------------- #
#  encoding
# --------------------------------------------------------------------------- #
class _Packer:
    def __init__(self):
        self.bits = bytearray()

    def put(self, value, count):
        for i in range(count - 1, -1, -1):
            self.bits.append((value >> i) & 1)

    def bytes(self):
        n = len(self.bits)
        nbytes = (n + 7) // 8
        out = bytearray(nbytes)
        for i in range(n):
            g, p = divmod(i, 8)
            if self.bits[i]:
                out[nbytes - 1 - g] |= 1 << (7 - p)
        return bytes(out)


MAX_DIST = 8194          # (1 << 13) - 1 + 3
MAX_MATCH = 0x1000       # search cap; the VLE escape handles any length
MIN_MATCH = 3
CANDIDATES = 192


def _find_match(src, pos, index, n, candidates=CANDIDATES, max_match=MAX_MATCH):
    best_len = 0
    best_dist = 0
    key = src[pos:pos + 3]
    cands = index.get(key)
    if cands:
        maxl = min(n - pos, max_match)
        # the decoder resolves a back-ref as `written - dist - 3`, so the
        # source must sit at least 3 bytes behind the cursor (and never more
        # than the cursor itself)
        max_dist = min(MAX_DIST, pos - MIN_MATCH)
        for c in cands[-candidates:]:
            dist = pos - c
            if dist < MIN_MATCH or dist > max_dist:
                continue
            l = 0
            while l < maxl and src[c + l] == src[pos + l]:
                l += 1
            if l > best_len:
                best_len = l
                best_dist = dist
                if l == maxl:
                    break
    return best_len, best_dist


def _lz77(src, candidates=CANDIDATES, max_match=MAX_MATCH, lazy=True):
    n = len(src)
    ops = []
    index = {}
    pos = 0
    while pos < n:
        best_len, best_dist = 0, 0
        if pos >= MIN_MATCH:
            best_len, best_dist = _find_match(src, pos, index, n, candidates, max_match)
        if best_len >= MIN_MATCH:
            if lazy and pos + 1 < n:
                nl, nd = _find_match(src, pos + 1, index, n, candidates, max_match)
                if nl > best_len:
                    ops.append((0, src[pos], 0))
                    if pos + 3 <= n:
                        index.setdefault(src[pos:pos + 3], []).append(pos)
                    pos += 1
                    continue
            ops.append((1, best_dist, best_len))
            for i in range(pos, pos + best_len):
                if i + 3 <= n:
                    index.setdefault(src[i:i + 3], []).append(i)
            pos += best_len
        else:
            ops.append((0, src[pos], 0))
            if pos + 3 <= n:
                index.setdefault(src[pos:pos + 3], []).append(pos)
            pos += 1
    return ops


def _emit_length(pk, length):
    """Encode (length - 3) with the 2/3/5/8 VLE + 255-escape."""
    rem = length - MIN_MATCH
    for i, width in enumerate(VLE_LENS):
        top = (1 << width) - 1
        if rem < top or i == len(VLE_LENS) - 1:
            if i == len(VLE_LENS) - 1 and rem >= top:
                pk.put(top, width)
                rem -= top
                while rem >= 255:
                    pk.put(255, 8)
                    rem -= 255
                pk.put(rem, 8)
            else:
                pk.put(rem, width)
            return
        pk.put(top, width)
        rem -= top


def compress(data, head_len=HEAD, **kw):
    """Build a complete CRILAYLA block for `data`."""
    if len(data) < head_len:
        raise ValueError('input shorter than the literal header')
    head = data[:head_len]
    body = data[head_len:]
    usize = len(body)
    src = body[::-1]

    pk = _Packer()
    for op in _lz77(src, **kw):
        if op[0] == 0:
            pk.put(0, 1)
            pk.put(op[1], 8)
        else:
            _, dist, length = op
            pk.put(1, 1)
            pk.put(dist - 3, 13)
            _emit_length(pk, length)

    stream = pk.bytes()
    return (b'CRILAYLA' + struct.pack('<II', usize, len(stream))
            + stream + head)


def pad_block(block, target_len):
    """Grow `block` to exactly `target_len` by zero padding the front of the
    bit stream.  The decoder never reads those bytes, so the result decodes
    identically while keeping the on-disk size (and every CPK offset) intact."""
    if len(block) > target_len:
        raise ValueError(f'block is {len(block)} bytes, cannot fit {target_len}')
    pad = target_len - len(block)
    if pad == 0:
        return block
    usize = struct.unpack_from('<I', block, 8)[0]
    stream_len = struct.unpack_from('<I', block, 12)[0]
    stream = block[0x10:0x10 + stream_len]
    head = block[0x10 + stream_len:]
    return (b'CRILAYLA' + struct.pack('<II', usize, stream_len + pad)
            + b'\x00' * pad + stream + head)


# --------------------------------------------------------------------------- #
if __name__ == '__main__':
    import os
    import sys
    B = r'e:\Committee of Zero\chlcc_debug'

    if len(sys.argv) > 1 and sys.argv[1] == 'roundtrip':
        for name in ('_system.scr', '_system_3840.scr', '_Startup.scr', 'ZZZ.scr'):
            p = os.path.join(B, '_scr', name)
            if not os.path.exists(p):
                continue
            raw = open(p, 'rb').read()
            blk = compress(raw)
            back = decompress(blk)
            ok = back == raw
            print(f'{name:20s} {len(raw):7d} -> {len(blk):7d} '
                  f'({100 * len(blk) / len(raw):5.1f}%)  {"OK" if ok else "FAIL"}')
        sys.exit(0)

    data = open(os.path.join(B, 'SCRIPT.CPK'), 'rb').read()
    pos = int(sys.argv[1], 0) if len(sys.argv) > 1 else 0x4800
    n = block_len_at(data, pos)
    blk = data[pos:pos + n]
    print(f'block @{pos:#x} len={n}')
    orig = open(os.path.join(B, '_scr', '_system.scr'), 'rb').read()
    dec = decompress(blk)
    print(f'decompressed {len(dec)} bytes; expected {len(orig)}')
    print('MATCH' if dec == orig else 'MISMATCH')
