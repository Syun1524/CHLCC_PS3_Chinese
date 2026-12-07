#!/usr/bin/env python3
"""gen_font.py

Generate bitmap font PNG files similar to MgsFontGenDX behavior.

Features:
- Fixed 64 columns per row (ColumnCount = 64).
- Uses fixed cell sizes: normal 48x48, outline 57x57 (matches C# defaults).
- Renders two PNGs per batch: <out_base>_A.png and font-outline_A.png.
- Produces widths.bin with one byte per character using the same formula
  (ceil(widthIncludingTrailingWhitespace / 1.5) + 1) clamped to [0,255].

Dependencies: Pillow (pip install pillow)
"""

import argparse
import math
import os
import sys
import unicodedata
from PIL import Image, ImageDraw, ImageFont

COLUMN_COUNT = 64
NORMAL_CELL_W = 48
NORMAL_CELL_H = 48
OUTLINE_CELL_W = 57
OUTLINE_CELL_H = 57
GAME_WIDTH_MULTIPLIER = 1.5
DEFAULT_CHARSET_SIZE = 5440


def find_windows_font(family):
	fonts_dir = os.path.join(os.environ.get("WINDIR", "C:\\Windows"), "Fonts")
	if not os.path.isdir(fonts_dir):
		return None
	name = family.lower()
	for fn in os.listdir(fonts_dir):
		if name in fn.lower():
			return os.path.join(fonts_dir, fn)
	return None


def parse_compound_table(path):
	if not path:
		return {}
	table = {}
	with open(path, "r", encoding="utf-8") as f:
		for line in f:
			line = line.strip()
			if not line or line.startswith("#") or "=" not in line:
				continue
			left, right = line.split("=", 1)
			left = left.strip()
			right = right.strip()
			if left.lower().startswith("u+"):
				left = left[2:]
			try:
				if left.lower().startswith("0x"):
					code = int(left, 16)
				elif all(c in "0123456789abcdefABCDEF" for c in left):
					code = int(left, 16)
				else:
					code = int(left, 10)
				table[code] = right
			except Exception:
				continue
	return table


def is_private_use(ch):
	return unicodedata.category(ch) == "Co"


def measure_text(font, text):
	# Use textbbox for accurate measurement
	img = Image.new("RGBA", (1, 1))
	draw = ImageDraw.Draw(img)
	bbox = draw.textbbox((0, 0), text, font=font)
	return bbox[2] - bbox[0], bbox[3] - bbox[1]


def measure_including_trailing(font, text):
	# Measure width including trailing whitespace by appending a space
	w, h = measure_text(font, text)
	w2, h2 = measure_text(font, text + " ")
	# If adding a space increases width, consider that as trailing-inclusive width
	return w2, max(h, h2)


def render_batch(batch_chars, compound, pil_font, draw_outline, baseline_x, baseline_y, out_base, suffix):
	# choose cell sizes based on outline flag
	cell_w = OUTLINE_CELL_W if draw_outline else NORMAL_CELL_W
	cell_h = OUTLINE_CELL_H if draw_outline else NORMAL_CELL_H

	columns = COLUMN_COUNT
	rows = math.ceil(len(batch_chars) / columns)

	bitmap_w = cell_w * columns
	bitmap_h = 4 * math.ceil(cell_h * rows / 4)

	img = Image.new("RGBA", (bitmap_w, bitmap_h), (0, 0, 0, 0))
	draw = ImageDraw.Draw(img)

	widths = bytearray()

	idx = 0
	for r in range(rows):
		for c in range(columns):
			if idx >= len(batch_chars):
				break
			ch = batch_chars[idx]
			if is_private_use(ch):
				mapped = compound.get(ord(ch), " ")
				render_str = mapped
			else:
				render_str = ch

			# measure including trailing whitespace similar to C# Layout.Metrics.WidthIncludingTrailingWhitespace
			measured_w, measured_h = measure_including_trailing(pil_font, render_str)

			# compute draw position: x = c*cell_w + baseline_x, y = row center + baseline_y
			x = c * cell_w + baseline_x
			y = r * cell_h + (cell_h - measured_h) // 2 + baseline_y

			# draw text in white
			draw.text((x, y), render_str, font=pil_font, fill=(255, 255, 255, 255))

			# width value uses effective measured width (including trailing whitespace)
			gw = math.ceil(measured_w / GAME_WIDTH_MULTIPLIER) + 1
			if gw < 0:
				gw = 0
			if gw > 255:
				gw = 255
			widths.append(gw)

			idx += 1

	filename = f"{out_base}_{suffix}.png" if not draw_outline else f"font-outline_{suffix}.png"
	# do not save here; return image and widths for caller to decide final scaling
	return widths, img


def main():
	p = argparse.ArgumentParser()
	p.add_argument("--charset", required=True)
	p.add_argument("--font", required=True, help="字体文件路径或 Windows 字体家族名")
	p.add_argument("--size", type=int, default=38)
	p.add_argument("--out-base", default="FONT")
	p.add_argument("--width", type=int, default=None, help="可选：总宽度。但脚本按 cellWidth*64 生成 PNG，传入值会被忽略或用于提示。")
	p.add_argument("--charset-size", type=int, default=DEFAULT_CHARSET_SIZE)
	p.add_argument("--compound", default=None)
	p.add_argument("--baseline-x", type=int, default=1)
	p.add_argument("--baseline-y", type=int, default=-7)
	args = p.parse_args()

	with open(args.charset, "r", encoding="utf-8") as f:
		charset = f.read()

	compound = parse_compound_table(args.compound)

	font_path = args.font
	if not os.path.isfile(font_path):
		fp = find_windows_font(args.font)
		if fp:
			font_path = fp
		else:
			print("找不到字体文件或匹配的系统字体，请传入字体文件路径。", file=sys.stderr)
			sys.exit(1)

	pil_font = ImageFont.truetype(font_path, args.size)

	batch_size = args.charset_size
	batch_count = math.ceil(len(charset) / batch_size) if batch_size > 0 else 1

	# Open widths.bin for writing sequentially like C#
	with open("widths.bin", "wb") as wf:
		for i in range(batch_count):
			start = i * batch_size
			batch = charset[start: start + batch_size]
			suffix = chr(ord('A') + i) if i < 26 else str(i)

			# normal font image
			widths, font_img = render_batch(batch, compound, pil_font, False, args.baseline_x, args.baseline_y, args.out_base, suffix)
			wf.write(widths)
			font_fname = f"{args.out_base}_{suffix}.png"
			# save original-size image (cellWidth * 64)
			font_img.save(font_fname, "PNG")
			# if user requested a specific output width, scale the PNG to that width while preserving aspect ratio
			if args.width is not None:
				try:
					new_w = int(args.width)
					if new_w > 0:
						new_h = int(font_img.height * (new_w / font_img.width))
						resized = font_img.resize((new_w, new_h), Image.LANCZOS)
						resized.save(font_fname, "PNG")
				except Exception:
					pass
			print(f"写入 {font_fname} ({len(batch)} 字符)")

			# outline image: baseline offset +4,+4
			widths_o, outline_img = render_batch(batch, compound, pil_font, True, args.baseline_x + 4, args.baseline_y + 4, args.out_base, suffix)
			outline_fname = f"font-outline_{suffix}.png"
			outline_img.save(outline_fname, "PNG")
			if args.width is not None:
				try:
					new_w = int(args.width)
					if new_w > 0:
						new_h = int(outline_img.height * (new_w / outline_img.width))
						resized_o = outline_img.resize((new_w, new_h), Image.LANCZOS)
						resized_o.save(outline_fname, "PNG")
				except Exception:
					pass
			print(f"写入 {outline_fname}")

	print("完成，widths.bin 已写入。")


if __name__ == '__main__':
	main()
