#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""EBOOT.ELF (PS3 PPU, PowerPC64 BE) 全量分析：
1. 解析 ELF 段表，建立 虚拟地址 <-> 文件偏移 映射
2. 用 capstone 全量反汇编可执行段
3. 查找对关键地址的引用（bl 目标、lis/addi/lwz 常量对）

用法:
  python eboot_scan.py <EBOOT.ELF> [--xrefs 0x180b24,0x8b76e0] [--dump-fn 0x87f2c]
"""
import argparse
import struct
import sys
from collections import defaultdict

try:
    from capstone import Cs, CS_ARCH_PPC, CS_MODE_BIG_ENDIAN, CS_MODE_64
    from capstone.ppc import PPC_INS_BL, PPC_INS_B, PPC_INS_LIS, PPC_INS_ADDI, PPC_INS_ORI
except ImportError:
    print("need: pip install capstone")
    sys.exit(1)


class Elf:
    def __init__(self, path):
        self.path = path
        self.data = open(path, "rb").read()
        d = self.data
        assert d[:4] == b"\x7fELF", "not an ELF"
        self.is64 = d[4] == 2
        self.be = d[5] == 2
        (e_type, e_machine, e_version, e_entry, e_phoff, e_shoff,
         e_flags, e_ehsize, e_phentsize, e_phnum, e_shentsize, e_shnum,
         e_shstrndx) = struct.unpack_from(">HHIQQQIHHHHHH", d, 16)
        self.entry = e_entry
        self.machine = e_machine
        self.phdr = []
        for i in range(e_phnum):
            off = e_phoff + i * e_phentsize
            p_type, p_flags, p_offset, p_vaddr, p_paddr, p_filesz, p_memsz, p_align = \
                struct.unpack_from(">IIQQQQQQ", d, off)
            self.phdr.append(dict(type=p_type, flags=p_flags, offset=p_offset,
                                  vaddr=p_vaddr, paddr=p_paddr, filesz=p_filesz,
                                  memsz=p_memsz, align=p_align))
        self.shdr = []
        strtab = b""
        if e_shoff:
            for i in range(e_shnum):
                off = e_shoff + i * e_shentsize
                (sh_name, sh_type, sh_flags, sh_addr, sh_offset, sh_size,
                 sh_link, sh_info, sh_addralign, sh_entsize) = \
                    struct.unpack_from(">IIQQQQIIQQ", d, off)
                self.shdr.append(dict(name=sh_name, type=sh_type, flags=sh_flags,
                                      addr=sh_addr, offset=sh_offset, size=sh_size))
            # 读节名字符串表
            if e_shstrndx < e_shnum:
                st = self.shdr[e_shstrndx]
                strtab = d[st["offset"]:st["offset"] + st["size"]]
            for s in self.shdr:
                n = s["name"]
                if strtab and n < len(strtab):
                    end = strtab.find(b"\0", n)
                    s["sname"] = strtab[n:end].decode("latin1")
                else:
                    s["sname"] = ""

    def code_sections(self):
        """返回可执行的节 (SHF_EXECINSTR = 0x4)，按大小降序。"""
        out = [s for s in self.shdr
               if s["type"] == 1 and (s["flags"] & 0x4) and s["size"] > 0]
        out.sort(key=lambda s: -s["size"])
        return out

    def vaddr_to_off(self, va):
        for p in self.phdr:
            if p["type"] == 1 and p["vaddr"] <= va < p["vaddr"] + p["filesz"]:
                return p["offset"] + (va - p["vaddr"])
        return None

    def off_to_vaddr(self, off):
        for p in self.phdr:
            if p["type"] == 1 and p["offset"] <= off < p["offset"] + p["filesz"]:
                return p["vaddr"] + (off - p["offset"])
        return None

    def read_va(self, va, n):
        o = self.vaddr_to_off(va)
        if o is None:
            return None
        return self.data[o:o + n]

    def dump_segments(self):
        print(f"file size = {len(self.data)} = 0x{len(self.data):X}")
        print(f"entry = 0x{self.entry:X}  machine = {self.machine}  "
              f"{'ELF64' if self.is64 else 'ELF32'} {'BE' if self.be else 'LE'}")
        print("--- program headers (PT_LOAD only) ---")
        for i, p in enumerate(self.phdr):
            if p["type"] != 1:
                continue
            rx = "".join(c for c, b in zip("RWX", (4, 2, 1)) if p["flags"] & b)
            print(f"  [{i:2}] off=0x{p['offset']:08X} vaddr=0x{p['vaddr']:08X} "
                  f"filesz=0x{p['filesz']:08X} memsz=0x{p['memsz']:08X} {rx}  "
                  f"(vaddr-off = 0x{p['vaddr'] - p['offset']:X})")


def make_md():
    md = Cs(CS_ARCH_PPC, CS_MODE_BIG_ENDIAN | CS_MODE_64)
    md.detail = True
    return md


def iter_code(elf, md):
    """遍历所有可执行节，产出 (va, insn)。
    capstone 的 disasm 生成器遇到无法解码的字节会停止，这里在停点跳过
    4 字节后重新同步（批量 disasm 比逐条 disasm 快得多）。"""
    for s in elf.code_sections():
        seg = elf.data[s["offset"]:s["offset"] + s["size"]]
        off = 0
        n = len(seg)
        while off < n:
            last = None
            for insn in md.disasm(seg[off:], s["addr"] + off):
                yield insn.address, insn
                last = insn
            if last is None:
                off += 4
            else:
                off = last.address - s["addr"] + last.size


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("elf")
    ap.add_argument("--xrefs", default="", help="逗号分隔的地址，找谁引用了它们")
    ap.add_argument("--dump-fn", default="", help="反汇编某个地址起的函数")
    ap.add_argument("--dump-len", type=lambda s: int(s, 0), default=0x400)
    ap.add_argument("--find-const", default="", help="逗号分隔的常量，找 lis/addi 组合")
    ap.add_argument("--calls-to", default="", help="逗号分隔的函数地址，找 bl 到它们的调用点")
    args = ap.parse_args()

    elf = Elf(args.elf)
    elf.dump_segments()
    print("--- 可执行节 ---")
    for s in elf.code_sections():
        print(f"  {s['sname']:<18} addr=0x{s['addr']:08X} off=0x{s['offset']:08X} "
              f"size=0x{s['size']:08X}")
    md = make_md()

    # ---------- 1. bl 调用图 ----------
    callers = defaultdict(list)
    all_insns = []
    for va, insn in iter_code(elf, md):
        all_insns.append((va, insn))
        if insn.id in (PPC_INS_BL, PPC_INS_B) and insn.operands:
            op = insn.operands[0]
            if op.type == 2:  # IMM
                callers[op.imm & 0xFFFFFFFF].append((va, insn.id == PPC_INS_BL))

    print(f"\n--- 全量反汇编: {len(all_insns)} 条指令 ---")
    print(f"--- 不同调用目标: {len(callers)} 个 ---")

    if args.calls_to:
        print("\n=== calls-to ===")
        for t in args.calls_to.split(","):
            t = int(t, 0) & 0xFFFFFFFF
            cs = callers.get(t, [])
            print(f"  -> 0x{t:08X}: {len(cs)} 处")
            for va, is_bl in cs:
                print(f"      0x{va:08X}  {'bl' if is_bl else 'b '}")

    # ---------- 2. 常量引用 (lis + addi/ori) ----------
    if args.find_const or args.xrefs:
        targets = set()
        for s in (args.find_const + "," + args.xrefs).split(","):
            s = s.strip()
            if s:
                targets.add(int(s, 0) & 0xFFFFFFFF)

        print(f"\n=== 常量引用 (lis+addi/ori -> 目标) 目标数={len(targets)} ===")
        # 记录每条指令: 寄存器 -> 立即数
        hi = {}   # (reg) -> (value_hi, va)
        found = defaultdict(list)
        for va, insn in all_insns:
            m = insn.mnemonic
            if m == "lis" and len(insn.operands) == 2:
                rd, imm = insn.operands
                hi[rd.reg] = (imm.imm & 0xFFFF, va)
            elif m in ("addi", "addic", "ori", "addis", "subi") and len(insn.operands) == 3:
                rd, ra, imm = insn.operands
                if ra.reg in hi:
                    base = hi[ra.reg][0] << 16
                    if m == "ori":
                        val = base | (imm.imm & 0xFFFF)
                    else:
                        lo = imm.imm & 0xFFFF
                        if lo & 0x8000:
                            lo -= 0x10000
                        val = (base + lo) & 0xFFFFFFFF
                    if val in targets:
                        found[val].append((va, hi[ra.reg][1], m))
        for t in sorted(targets):
            lst = found.get(t, [])
            print(f"  -> 0x{t:08X}: {len(lst)} 处")
            for va, hva, m in lst:
                print(f"      0x{va:08X}  (lis@0x{hva:08X} + {m})")

    # ---------- 3. 反汇编指定函数 ----------
    if args.dump_fn:
        for s in args.dump_fn.split(","):
            start = int(s, 0) & 0xFFFFFFFF
            print(f"\n=== disasm 0x{start:08X} (+0x{args.dump_len:X}) ===")
            buf = elf.read_va(start, args.dump_len)
            if buf is None:
                print("  <无法读取>")
                continue
            for insn in md.disasm(buf, start):
                print(f"  0x{insn.address:08X}  {insn.bytes.hex():<8}  "
                      f"{insn.mnemonic:<10} {insn.op_str}")


if __name__ == "__main__":
    main()
