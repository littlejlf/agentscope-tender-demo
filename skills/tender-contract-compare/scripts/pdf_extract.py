"""提取原 PDF 的指定物理页，保留表格与下划线证据，排除确认的重复水印。"""

from argparse import ArgumentParser
from collections import Counter, defaultdict, deque
from dataclasses import dataclass
from html import escape
from hashlib import sha256
import json
from math import ceil
from pathlib import Path
import re
from statistics import median
import sys
from time import monotonic
from uuid import uuid4

import pymupdf


@dataclass(frozen=True)
class Segment:
    left: float
    right: float
    y: float
    width: float
    kind: str
    source_ids: tuple[int, ...]

    def points(self):
        return [round(value, 2) for value in (self.left, self.y, self.right, self.y)]


def page_numbers(value, count):
    """将从 1 起算的单页和闭区间展开为原文件顺序。"""
    selected = set()
    for item in value.split(","):
        parts = item.strip().split("-")
        if not 1 <= len(parts) <= 2 or not all(p.isdecimal() for p in parts):
            raise ValueError("页码采用 50-61 或 12,50-61 格式")
        a, b = int(parts[0]), int(parts[-1])
        if not 1 <= a <= b <= count:
            raise ValueError("页码超出输入 PDF 的实际范围")
        selected.update(range(a, b + 1))
    return sorted(selected)


def lines(page):
    blocks = page.get_text("rawdict", flags=pymupdf.TEXTFLAGS_TEXT)["blocks"]
    return [line for block in blocks for line in block["lines"] if line["spans"]]


def line_text(line):
    return "".join(c["c"] for span in line["spans"] for c in span["chars"])


def watermark_key(line):
    """斜排、半透明、重复文字先作为候选，最终还需要确认其版面位置。"""
    spans = line["spans"]
    if abs(line["dir"][1]) < .25 or any(span.get("alpha", 255) >= 230 for span in spans):
        return None
    text = line_text(line).strip()
    if len(text) < 4:
        return None
    style = tuple((span["font"], round(span["size"], 1), span["color"], span["alpha"])
                  for span in spans)
    return text, tuple(round(x, 4) for x in line["dir"]), style


def distance(a, b):
    return max(abs(x - y) for x, y in zip(a, b))


def find_watermarks(document):
    """以跨页重复、方向、透明度及位置共同核实可排除的水印。"""
    samples = defaultdict(list)
    for page in document:
        for line in lines(page):
            key = watermark_key(line)
            if key:
                samples[key].append((page.number + 1, tuple(line["bbox"])))
    threshold = max(3, ceil(len(document) * .8))
    confirmed = {}
    for key, sample in samples.items():
        if len({n for n, _ in sample}) < threshold:
            continue
        position = tuple(median(a) for a in zip(*(box for _, box in sample)))
        agreeing = {n for n, box in sample if distance(box, position) <= 2}
        if len(agreeing) >= threshold:
            confirmed[key] = position
    return confirmed


def is_watermark(line, confirmed):
    key = watermark_key(line)
    return key in confirmed and distance(line["bbox"], confirmed[key]) <= 2


def center(c):
    a, b, d, e = c["bbox"]
    return (a + d) / 2, (b + e) / 2


def chars_text(chars):
    return "".join(c["c"] for c in chars)


def horizontal_rows(page_lines):
    """按原坐标把同一基线的字形合到一行，保留可回读的文字区间。"""
    groups = []
    for line in sorted(page_lines, key=lambda p: p["spans"][0]["origin"][1]):
        chars = [c for span in line["spans"] for c in span["chars"]]
        if not chars:
            continue
        baseline = median(c["origin"][1] for c in chars)
        if groups and abs(groups[-1][0] - baseline) < .7:
            groups[-1][1].extend(chars)
        else:
            groups.append((baseline, chars))
    return [(base, sorted(chars, key=lambda c: center(c)[0])) for base, chars in groups]


def drawable_segments(drawings):
    """将实际横向描边和长薄填充对象转成原 PDF 坐标。"""
    segments = []
    for path in drawings:
        width = path.get("width") or 0
        for item in path["items"]:
            if item[0] == "l" and "s" in path["type"] and path.get("stroke_opacity", 1) > .05:
                _, (x0, y0), (x1, y1) = item
                if abs(y0 - y1) <= .13 and abs(x0 - x1) >= 3.5:
                    segments.append(Segment(min(x0, x1), max(x0, x1), (y0 + y1) / 2,
                                            width, "stroke", (path["seqno"],)))
            if item[0] == "re" and "f" in path["type"] and path.get("fill_opacity", 1) > .05:
                _, (x0, y0, x1, y1), _ = item
                if .03 <= y1 - y0 <= 1.8 and x1 - x0 >= 3.5:
                    segments.append(Segment(x0, x1, (y0 + y1) / 2,
                                            y1 - y0, "rect", (path["seqno"],)))
    return segments


def overlap(a, b, c, d):
    return min(b, d) - max(a, c)


@dataclass(frozen=True)
class GridTable:
    bbox: tuple[float, float, float, float]
    cells: list[tuple[float, float, float, float]]


def axis_lines(drawings):
    """重建只有绘图路径的网格，包括原生表格工具未返回的稀疏表格。"""
    horizontal, vertical = [], []
    for shape in drawings:
        if "s" not in shape["type"] or shape.get("stroke_opacity", 1) < .1:
            continue
        for item in shape["items"]:
            if item[0] == "l":
                pairs = [item[1:]]
            elif item[0] == "re":
                _, (a, b, c, d), _ = item
                corners = [(a, b), (c, b), (c, d), (a, d), (a, b)]
                pairs = list(zip(corners, corners[1:]))
            else:
                continue
            for (a, b), (c, d) in pairs:
                if abs(b - d) <= .13 and abs(a - c) >= 8:
                    horizontal.append((round((b + d) / 2, 2), min(a, c), max(a, c)))
                if abs(a - c) <= .13 and abs(b - d) >= 8:
                    vertical.append((round((a + c) / 2, 2), min(b, d), max(b, d)))
    return sorted(set(horizontal)), sorted(set(vertical))


def fallback_tables(drawings):
    horizontal, vertical = axis_lines(drawings)
    n = len(horizontal)
    all_lines = horizontal + vertical
    adj = [set() for _ in all_lines]
    for i, (y, left, right) in enumerate(horizontal):
        for j, (x, top, bottom) in enumerate(vertical, n):
            if left - .9 <= x <= right + .9 and top - .9 <= y <= bottom + .9:
                adj[i].add(j)
                adj[j].add(i)
    # 连接不到两个交点的线段无法独自承担网格的一边。
    leaves = deque(i for i, links in enumerate(adj) if len(links) < 2)
    while leaves:
        i = leaves.popleft()
        for j in tuple(adj[i]):
            adj[j].discard(i)
            if len(adj[j]) == 1:
                leaves.append(j)
        adj[i].clear()
    remaining = {i for i, links in enumerate(adj) if links}
    output = []
    while remaining:
        queue = [remaining.pop()]
        group = []
        while queue:
            i = queue.pop()
            group.append(i)
            additions = adj[i] & remaining
            remaining.difference_update(additions)
            queue.extend(additions)
        hs = [all_lines[i] for i in group if i < n]
        vs = [all_lines[i] for i in group if i >= n]
        ys, xs = sorted({s[0] for s in hs}), sorted({s[0] for s in vs})
        if len(xs) < 2 or len(ys) < 2 or max(len(xs), len(ys)) < 3:
            continue
        boxes = set()
        for yl, yh in zip(ys, ys[1:]):
            y = (yl + yh) / 2
            relevant_x = sorted({x for x, l, h in vs if l <= y <= h})
            for xl, xh in zip(xs, xs[1:]):
                x = (xl + xh) / 2
                relevant_y = sorted({y0 for y0, l, h in hs if l <= x <= h})
                left = [p for p in relevant_x if p < x]
                right = [p for p in relevant_x if p > x]
                top = [p for p in relevant_y if p < y]
                bottom = [p for p in relevant_y if p > y]
                if left and right and top and bottom:
                    boxes.add((left[-1], top[-1], right[0], bottom[0]))
        if len(boxes) >= 2:
            output.append(GridTable((xs[0], ys[0], xs[-1], ys[-1]), sorted(boxes)))
    return output


def grid_edge(segment, cells):
    return any(min(abs(segment.y - b), abs(segment.y - d)) < .67
               and overlap(segment.left, segment.right, a, c) > .85 * min(segment.right - segment.left, c - a)
               for a, b, c, d in cells)


def merge_segments(segments):
    """合并同一基线上的相接片段，以及同一位置的重复描边。"""
    merged = []
    for line in sorted(segments, key=lambda s: (s.y, s.left)):
        merged_index = None
        for i in range(len(merged) - 1, -1, -1):
            old = merged[i]
            if line.y - old.y > .8:
                break
            join = abs(line.y - old.y) <= .25 and overlap(line.left, line.right, old.left, old.right) >= -.27
            same_span = max(abs(line.left - old.left), abs(line.right - old.right)) <= .65
            same_stroke = abs(line.y - old.y) <= min(.8, (line.width + old.width) / 2 + .07)
            if join or same_span and same_stroke:
                outer = line if line.kind == "stroke" else old
                merged[i] = Segment(min(line.left, old.left), max(line.right, old.right),
                                    outer.y, max(line.width, old.width), outer.kind,
                                    old.source_ids + line.source_ids)
                merged_index = i
                break
        if merged_index is None:
            merged.append(line)
    return merged


def choose_row(segment, rows):
    """以基线距离约束下划线归属，远离文本的横线交由上游复核。"""
    candidates = []
    for i, (base, chars) in enumerate(rows):
        if not any(c["c"].strip() for c in chars) or not -1 <= segment.y - base <= 3.8:
            continue
        gap = max(center(chars[0])[0] - segment.right, segment.left - center(chars[-1])[0], 0)
        if gap <= 22:
            candidates.append((abs(segment.y - base - 1.44) + gap * .05, i))
    return min(candidates)[1] if candidates else None


def containing_region(x, y, regions):
    return next((i for i, (a, b, c, d) in enumerate(regions)
                 if a <= x < c and b <= y < d), None)


def mark_underlines(rows, segments, cells):
    """在同行或同一单元格内回读下划线字符和两侧锚点。"""
    output = []
    pending = []
    claimed = set()
    for s in sorted(segments, key=lambda t: (t.y, t.left)):
        row_index = choose_row(s, rows)
        if row_index is None:
            pending.append({"points": s.points(), "reason": "横线缺少可靠文字基线"})
            continue
        base, chars = rows[row_index]
        cell = containing_region((s.left + s.right) / 2, s.y, cells)
        if cell is not None and (s.left < cells[cell][0] - .8 or s.right > cells[cell][2] + .8):
            pending.append({"points": s.points(), "reason": "横线跨越单元格边界"})
            continue
        in_row = [j for j, c in enumerate(chars) if containing_region(*center(c), cells) == cell]
        covered = [j for j in in_row if s.left + .13 <= center(chars[j])[0] <= s.right - .13]
        visible = [j for j in covered if chars[j]["c"].strip()]
        if visible:
            start, end = visible[0], visible[-1] + 1
        elif covered:
            start, end = covered[0], covered[-1] + 1
        else:
            start = end = next((j for j in in_row if center(chars[j])[0] >= s.right - .1),
                               in_row[-1] + 1 if in_row else len(chars))
        content = chars_text(chars[start:end]) if visible else ""
        kind = "带字" if visible else "空白"
        if content and set(content) == {"_"}:
            kind = "空白"
        if visible and content in ("。", "，", "；") and len([j for j in covered if j < start]) >= 3:
            start = covered[0]
            kind = "空白与标点"
        used = {(row_index, j) for j in range(start, end)}
        if used & claimed:
            pending.append({"points": s.points(), "reason": "已有相同或重叠的文字区间"})
            continue
        claimed.update(used)
        before = chars_text([chars[j] for j in in_row if j < start]).rstrip()
        after = chars_text([chars[j] for j in in_row if j >= end]).lstrip()
        output.append({"row": row_index, "start": start, "end": end, "cell": cell,
                       "points": s.points(), "source_ids": s.source_ids, "kind": kind,
                       "text": content, "left": before, "right": after})
    return output, pending


def add_literal_underlines(rows, cells, marks, pending):
    """登记文字层里的占位符，保留原字符和所在正文行或单元格。"""
    drawn_by_row = defaultdict(list)
    for mark in marks:
        drawn_by_row[mark["row"]].append(mark)
    for i, (baseline, chars) in enumerate(rows):
        text = chars_text(chars)
        if "_" not in text and "＿" not in text:
            continue
        regions = [containing_region(*center(char), cells) for char in chars]
        for match in re.finditer(r"[_＿]{2,}", text):
            start, end = match.span()
            region = regions[start]
            if any(r != region for r in regions[start:end]):
                continue
            # 同基线有机会拼接远处的文字，避免把相隔较远的字符当成同一占位。
            if any(chars[j + 1]["bbox"][0] - chars[j]["bbox"][2] > 2
                   for j in range(start, end - 1)):
                continue
            left = chars_text([c for j, c in enumerate(chars[:start]) if regions[j] == region]).rstrip()
            right = chars_text([c for j, c in enumerate(chars[end:], end) if regions[j] == region]).lstrip()
            anchored = left.endswith(("：", ":")) or (region is not None and not left)
            ascii_suffix = bool(re.match(r"[A-Za-z0-9_]", text[end:]))
            # A__B、__init__ 等标识符不构成填写线。字段后的 ASCII 单位留待核实。
            if re.search(r"[A-Za-z0-9_]$", text[:start]) or (ascii_suffix and not anchored):
                continue
            overlapping = [m for m in drawn_by_row[i] if m["cell"] == region
                           and max(m["start"], start) < min(m["end"], end)]
            if overlapping:
                for mark in overlapping:
                    if (mark["start"], mark["end"]) == (start, end):
                        mark["literal_placeholder"] = True
                continue
            item = {"row": i, "start": start, "end": end, "cell": region,
                    "points": [round(value, 2) for value in
                               (chars[start]["bbox"][0], baseline, chars[end - 1]["bbox"][2], baseline)],
                    "source_ids": [], "source": "literal_underscore", "literal_placeholder": True,
                    "kind": "空白", "text": match[0], "left": left, "right": right}
            if not anchored or ascii_suffix:
                item["requires_review"] = True
                pending.append({"row": i + 1, "points": item["points"],
                                "reason": "连续下划线的字段锚点或右侧边界不明确，须核对填写用途"})
            marks.append(item)


def markup(indices, chars, marks):
    """渲染各字符边界的填写线，保留共享同一插入位置的多条空线。"""
    edits = defaultdict(list)
    for mark in marks:
        if not mark.get("literal_placeholder"):
            edits[mark["start"]].append(mark)
    chunks = []
    skip_until = 0
    for j in indices:
        for mark in edits[j]:
            if mark["kind"] == "空白":
                chunks.append("____")
            elif j >= skip_until:
                if mark["kind"] == "空白与标点":
                    chunks.append("____")
                chunks.append(f"<u>{escape(mark['text'])}</u>")
                skip_until = mark["end"]
        if j >= skip_until:
            chunks.append(escape(chars[j]["c"]))
    last = indices[-1] + 1 if indices else len(chars)
    chunks.extend("____" for _ in edits[last])
    return "".join(chunks).strip()


def table_markup(table, cell_rows):
    """用实际网格的格框保留 colspan、rowspan 和跨行文字。"""
    cells = set(b for b in table.cells if b)
    xs = sorted(set(round(x, 2) for a, _, c, _ in cells for x in (a, c)))
    ys = sorted(set(round(y, 2) for _, b, _, d in cells for y in (b, d)))
    grid = {}
    for cell in cells:
        l, t, r, b = (round(x, 2) for x in cell)
        i, j = ys.index(t), xs.index(l)
        grid[i, j] = (ys.index(b) - i, xs.index(r) - j, "<br>".join(cell_rows[cell]))
    occupied = set()
    output = ["<table>"]
    for i in range(len(ys) - 1):
        output.append("<tr>")
        for j in range(len(xs) - 1):
            if (i, j) in occupied:
                continue
            dy, dx, text = grid.get((i, j), (1, 1, ""))
            occupied.update((y, x) for y in range(i, i + dy) for x in range(j, j + dx))
            output.append(f'<td rowspan="{dy}" colspan="{dx}">{text}</td>')
        output.append("</tr>")
    return "\n".join(output + ["</table>"])


def body_markup(rows, tables, cells, marks, standalone=()):
    lines_out = []
    cell_rows = defaultdict(list)
    for i, (y, cs) in enumerate(rows):
        by_cell = defaultdict(list)
        for j, c in enumerate(cs):
            by_cell[containing_region(*center(c), cells)].append(j)
        for region, indices in by_cell.items():
            row_marks = [m for m in marks if m["row"] == i and m["cell"] == region]
            body = markup(indices, cs, row_marks)
            if not body:
                continue
            if region is None:
                lines_out.append((y, body))
            else:
                cell_rows[cells[region]].append((y, body))
    for y, region, body in standalone:
        if region is None:
            lines_out.append((y, body))
        else:
            cell_rows[cells[region]].append((y, body))
    rendered_cells = defaultdict(list, {cell: [entry[1] for entry in sorted(items)]
                                        for cell, items in cell_rows.items()})
    for table in tables:
        lines_out.append((table.bbox[1], table_markup(table, rendered_cells)))
    return "\n".join(text for _, text in sorted(lines_out, key=lambda entry: entry[0]))


def extract_page(page, confirmed, vector_matcher):
    """从一页提取可见正文和需继续核对的版面证据。"""
    raw = lines(page)
    body = [line for line in raw if not is_watermark(line, confirmed)]
    n = page.number + 1
    # 页脚仅在数字与物理页号码相符且位于页底时排除。
    body = [line for line in body if not (line_text(line).strip() in {str(n - 1), str(n)}
                                         and line["bbox"][1] > page.rect.height - 65)]
    upright = [line for line in body if abs(line["dir"][1]) < .2 and line["dir"][0] > .0]
    rows = horizontal_rows(upright)
    drawings = page.get_cdrawings()
    tables = (page.find_tables().tables or fallback_tables(drawings)) if drawings else []
    cells = sorted({b for table in tables for b in table.cells if b})
    if not any(chars_text(cs).strip() for _, cs in rows) and drawings and vector_matcher:
        recovered = extract_vector_page(page, drawings, tables, vector_matcher)
        if recovered is not None:
            recovered[1]["watermark_removed"] = len(raw) - sum(not is_watermark(line, confirmed) for line in raw)
            return recovered
    raw_segments = drawable_segments(drawings)
    candidates = [s for s in raw_segments if not grid_edge(s, cells)]
    marks, pending = mark_underlines(rows, merge_segments(candidates), cells)
    add_literal_underlines(rows, cells, marks, pending)
    marks.sort(key=lambda item: item["row"])
    if any(line_text(p).strip() for p in body if p not in upright):
        pending.append({"reason": "有未知斜排或旋转文字，须核对其正文归属"})
    if not any(chars_text(cs).strip() for _, cs in rows):
        pending.append({"reason": "无可用正文文字层，须继续核对矢量字形或位图范围"})
    if any(a.type[1] == "Underline" for a in page.annots() or ()):
        pending.append({"reason": "存在原 PDF 下划线批注，须核对批注覆盖的字符"})
    for i, item in enumerate(marks, 1):
        k = item["row"]
        item["id"] = f"P{n:03d}-{i:02d}"
        item["above"] = chars_text(rows[k - 1][1]).strip() if k else ""
        item["below"] = chars_text(rows[k + 1][1]).strip() if k + 1 < len(rows) else ""
        item["cell"] = cells[item["cell"]] if item["cell"] is not None else None
        if item["kind"] == "空白与标点":
            pending.append({"id": item["id"], "reason": "末尾标点和填写线同区，须单独确认标点范围"})
    # 元数据使用原坐标格框。渲染时沿用内部的格序号。
    render_marks = [{**m, "cell": cells.index(m["cell"]) if m["cell"] is not None else None} for m in marks]
    return body_markup(rows, tables, cells, render_marks), {
        "page": n,
        "watermark_removed": len(raw) - sum(not is_watermark(line, confirmed) for line in raw),
        "tables": len(tables),
        "grid_segments": len(raw_segments) - len(candidates),
        "underlines": marks,
        "pending": pending,
    }


def vector_cell_context(cells, rows):
    """按恢复的阅读方向保存各个格子的文字，供同行和同列取证。"""
    context = defaultdict(list)
    for _, chars in rows:
        for char in chars:
            index = containing_region(*center(char), cells)
            if index is not None:
                context[index].append(char)
    return {index: chars_text(chars).strip() for index, chars in context.items()}


def neighboring_cells(cell, cells, table, y, x, context):
    """取同一表格同行左侧文字及同列上方的最近非空格。"""
    left, top, _, _ = cells[cell]
    allowed = set(table.cells)
    same_row = []
    preceding = []
    for index, box in enumerate(cells):
        a, b, c, d = box
        text = context.get(index)
        if box in allowed and text:
            if c <= left + .5 and b <= y < d:
                same_row.append((a, text))
            if d <= top + .5 and a <= x < c:
                preceding.append((d, text))
    return {"same_row_left": [text for _, text in sorted(same_row)],
            "nearest_above_in_column": max(preceding)[1] if preceding else ""}


def extract_vector_page(page, drawings, tables, get_matcher):
    """无可读文字层时补提矢量正文，几何判定与文字复核状态分别留证。"""
    from bisect import bisect_right
    from vector_geometry import glyph_data, ReadingFrame

    if not glyph_data(ReadingFrame(), drawings):
        return None
    matcher = get_matcher()
    if matcher is None:
        return None
    from vector_recover import recover_page

    frame, rows, spans, doubtful, excluded = recover_page(drawings, matcher)
    if not rows or not any(c["c"].strip("□ ") for _, chars in rows for c in chars):
        return None
    cells = sorted({frame.box(b) for table in tables for b in table.cells if b})
    render_tables = [GridTable(frame.box(table.bbox), [frame.box(b) for b in table.cells if b])
                     for table in tables]
    context = vector_cell_context(cells, rows) if cells else {}
    table_by_cell = {box: table for table in render_tables for box in table.cells}
    baselines = [baseline for baseline, _ in rows]
    marks, pending, standalone = [], [], []
    page_no = page.number + 1
    for span in spans:
        left, right, y = span["a"], span["b"], span["y"]
        points = [round(v, 2) for pt in (frame.inverse(left, y), frame.inverse(right, y)) for v in pt]
        if span["label"] == "待核对":
            pending.append({"points": points, "reason": "矢量横线缺少足够的下划线证据"})
            continue
        segment = Segment(left, right, y, span["width"], span["kind"], ())
        if grid_edge(segment, cells):
            continue
        row_index = span["row"] if span["baseline_gap"] is not None else None
        cell = containing_region((left + right) / 2, y, cells)
        if cell is not None and (left < cells[cell][0] - .8 or right > cells[cell][2] + .8):
            pending.append({"points": points, "reason": "矢量填写线跨越单元格边界"})
            continue
        chars = rows[row_index][1] if row_index is not None else []
        region = [i for i, c in enumerate(chars) if containing_region(*center(c), cells) == cell]
        within = [i for i in region if left <= center(chars[i])[0] <= right and chars[i]["c"].strip()]
        if span["label"] == "文本下划线" and not within:
            pending.append({"points": points, "reason": "矢量下划线的文字范围无法归入同行或同一单元格"})
            continue
        # 线段左端明显早于首个字形时，可能是空栏和固定单位共用同一条线。
        # 将重叠字符留在正文，同时保留其几何证据以便核对。
        mixed = bool(within) and (span["label"] == "空白下划线"
                                  or chars[within[0]]["bbox"][0] - left >= 12)
        if mixed:
            pending.append({"points": points, "reason": "矢量填写线同时跨过空栏和字形，须复核固定字符边界"})
        if within and not mixed:
            start, end = within[0], within[-1] + 1
        else:
            start = end = within[0] if mixed else next(
                (i for i in region if center(chars[i])[0] >= right),
                region[-1] + 1 if region else len(chars),
            )
        mark_id = f"P{page_no:03d}-{len(marks)+1:02d}"
        insertion = bisect_right(baselines, y)
        before_row, after_row = ((row_index-1, row_index+1) if row_index is not None
                                else (insertion-1, insertion))
        mark = {"id": mark_id, "row": row_index, "start": start, "end": end, "cell": cell,
                "points": points, "source_ids": sorted({q["seq"] for q in span["parts"]}),
                "kind": "带字" if end > start else "空白", "text": chars_text(chars[start:end]),
                "left": chars_text([chars[i] for i in region if i < start]).rstrip(),
                "right": chars_text([chars[i] for i in region if i >= end]).lstrip(),
                "above": chars_text(rows[before_row][1]).strip() if before_row >= 0 else "",
                "below": chars_text(rows[after_row][1]).strip() if after_row < len(rows) else "",
                "requires_review": True}
        if mixed:
            mark["overlapping_text"] = chars_text(chars[within[0]:within[-1] + 1])
        if cell is not None:
            table = table_by_cell[cells[cell]]
            mark["cell_context"] = neighboring_cells(cell, cells, table, y, (left + right) / 2, context)
        marks.append(mark)
        if not region:
            standalone.append((y, cell, "____"))
    # 轮廓对应的字符和边界来自推断，保留待核对状态。
    pending.append({"reason": "矢量恢复正文须核对字形与排除边界", "doubtful_glyphs": len(doubtful)})
    image_count = len(page.get_image_info())
    if image_count:
        pending.append({"reason": "此页还含位图区域，须核对覆盖范围", "image_count": image_count})
    if any(a.type[1] == "Underline" for a in page.annots() or ()):
        pending.append({"reason": "存在原 PDF 下划线批注，须核对批注覆盖的字符"})
    text = body_markup(rows, render_tables, cells, marks, standalone)
    for mark in marks:
        if mark["cell"] is not None:
            mark["cell"] = ReadingFrame((-frame.rotation) % 4).box(cells[mark["cell"]])
    return text, {"page": page_no, "source": "vector_outlines", "rotation_to_reading": frame.rotation * 90,
                  "watermark_removed": 0, "tables": len(tables), "grid_segments": excluded.get("grid", 0),
                  "underlines": marks, "pending": pending, "doubtful_glyphs": doubtful}


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("pdf", type=Path)
    parser.add_argument("--pages", required=True, help="物理页，如 50-61")
    parser.add_argument("--out", required=True, type=Path, help="新的输出目录")
    parser.add_argument("--vector-font", action="append", type=Path, help="可重复，指定本地 TTF、OTF 或 TTC")
    args = parser.parse_args()
    trace = uuid4().hex[:12]
    started = monotonic()

    def log(step, message, event, *, level="INFO", **fields):
        details = " ".join(f"{k}={v}" for k, v in fields.items())
        elapsed = round((monotonic() - started) * 1000)
        print(f"[步骤 {step}/3] {message} | level={level} event={event} trace={trace} elapsed_ms={elapsed} {details}".rstrip(),
              file=sys.stderr)

    stage = 1
    log(stage, "已接收 PDF 提取请求，开始核对原件与范围", "pdf.accepted")
    try:
        with pymupdf.open(args.pdf) as document:
            selected = page_numbers(args.pages, len(document))
            if args.out.exists():
                log(stage, "输出目录已存在，请改用新目录", "error", level="ERROR", status="output_exists")
                return 2
            confirmed = find_watermarks(document)
            log(stage, "已核实提取页码并完成水印筛查", "pdf.validated",
                pages=len(selected), watermark_patterns=len(confirmed))
            stage = 2
            vector_checked = False
            matcher = None

            def get_vector_matcher():
                nonlocal vector_checked, matcher
                if vector_checked:
                    return matcher
                vector_checked = True
                try:
                    from vector_fonts import Matcher, default_font_paths
                except ModuleNotFoundError as error:
                    package = error.name if error.name in {"fontTools", "numpy", "scipy"} else "unknown"
                    log(stage, "矢量恢复依赖不可用，保留待核对记录", "pdf.vector_unavailable", level="WARN", package=package)
                    return None
                fonts = args.vector_font or default_font_paths()
                if not fonts:
                    log(stage, "未找到可用的轮廓字体，请通过参数指定字体", "pdf.vector_unavailable", level="WARN", status="no_fonts")
                    return None
                log(stage, "正文缺少文字层，开始索引本地字体轮廓", "pdf.vector_started", fonts=len(fonts))
                indexed = Matcher(fonts, lambda count, glyphs: log(
                    stage, "已完成一个字体的轮廓索引", "pdf.vector_index_progress", font_count=count, glyphs=glyphs))
                log(stage, "字体轮廓索引结束", "pdf.vector_indexed", glyphs=indexed.indexed_glyphs,
                    skipped_fonts=indexed.skipped_fonts)
                if indexed.indexed_glyphs:
                    matcher = indexed
                else:
                    log(stage, "字体文件未产出可匹配字形", "pdf.vector_unavailable", level="WARN", status="no_glyphs")
                return matcher

            bodies, audits = [], []
            last_vector_update = monotonic()
            for index, page_no in enumerate(selected, 1):
                body, audit = extract_page(document[page_no - 1], confirmed, get_vector_matcher)
                if audit.get("source") == "vector_outlines" and (index == 1 or monotonic() - last_vector_update >= 15):
                    log(stage, "已恢复矢量页，继续处理选定范围", "pdf.vector_page_progress",
                        page=page_no, completed=index, pages=len(selected), found=len(audit["underlines"]))
                    last_vector_update = monotonic()
                bodies.append(f"<!-- PDF 物理页 {page_no} -->\n{body}")
                audits.append(audit)
            totals = Counter()
            for audit in audits:
                for mark in audit["underlines"]:
                    totals[mark["kind"]] += 1
            status = "partial" if any(a["pending"] for a in audits) else "complete"
            log(stage, "文字、表格和下划线提取完成", "pdf.extracted", status=status,
                underlines=sum(totals.values()),
                literal_placeholders=sum(m.get("literal_placeholder", False) for a in audits for m in a["underlines"]),
                vector_pages=sum(a.get("source") == "vector_outlines" for a in audits),
                watermark_removed=sum(a["watermark_removed"] for a in audits))
        stage = 3
        args.out.mkdir(exist_ok=False)
        try:
            (args.out / "template.md").write_text("\n\n".join(bodies) + "\n", encoding="utf-8")
            payload = {"status": status, "page_count": len(selected),
                       "source_sha256": sha256(args.pdf.read_bytes()).hexdigest(),
                       "source_path": str(args.pdf.resolve()),
                       "markdown_sha256": sha256((args.out / "template.md").read_bytes()).hexdigest(),
                       "watermark_patterns": len(confirmed), "underline_counts": dict(totals), "pages": audits}
            (args.out / "extraction.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
                                                       encoding="utf-8")
        except BaseException:
            for name in ("template.md", "extraction.json"):
                (args.out / name).unlink(missing_ok=True)
            args.out.rmdir()
            raise
        log(stage, "已写出正文与核对证据", "output.written", status=status)
    except KeyboardInterrupt:
        log(stage, "收到取消请求，提取已停止", "pdf.cancelled", level="WARN", status="cancelled")
        return 130
    except ValueError:
        log(stage, "输入数据无法处理，请核对 PDF 和物理页码参数", "error", level="ERROR", status="invalid_input")
        return 2
    except OSError as error:
        log(stage, "文件操作失败，请核对路径、访问权限和输出目录是否已存在", "error", level="ERROR", errno=error.errno)
        return 2
    except Exception as error:
        from traceback import extract_tb
        frames = "/".join(f"{frame.name}:{frame.lineno}" for frame in extract_tb(error.__traceback__))
        log(stage, "提取遇到意外异常，请按停止阶段和调用栈排查", "error", level="ERROR",
            status=type(error).__name__, stack=frames)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
