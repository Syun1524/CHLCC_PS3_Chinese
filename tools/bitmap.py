#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
批量把 8bpp 索引位图(.bin)导出为灰度PNG
头8字节: 宽(u16) 高(u16) 位深(u16) 版本(u16), 小端
之后: 宽*高 字节索引
用法: python gxt_batch_gray.py <目录> -o <输出目录>
"""
import struct, argparse
from pathlib import Path
from PIL import Image

def parse(path):
    data = path.read_bytes()
    if len(data) < 8:
        return None
    w, h, bpp, ver = struct.unpack_from("<HHHH", data, 0)
    if bpp != 8 or w == 0 or h == 0:
        return None
    need = w * h
    if len(data) - 8 < need:
        return None
    return w, h, ver, data[8:8+need]

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("directory")
    ap.add_argument("-o", "--outdir", default="out_png")
    args = ap.parse_args()

    src = Path(args.directory)
    out = Path(args.outdir); out.mkdir(parents=True, exist_ok=True)

    n = 0
    for f in sorted(src.glob("*.bin")):
        r = parse(f)
        if not r:
            print(f"[-] 跳过(非8bpp位图): {f.name}")
            continue
        w, h, ver, pix = r
        img = Image.new("P", (w, h))
        img.putdata(list(pix))
        img.putpalette([i for i in range(256) for _ in range(3)])  # 灰度
        img.save(out / (f.stem + ".png"))
        print(f"[+] {f.name}: {w}x{h} ver={ver} -> {f.stem}.png")
        n += 1
    print(f"\n[*] 完成, 共导出 {n} 张")

if __name__ == "__main__":
    main()