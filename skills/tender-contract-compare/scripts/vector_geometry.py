"""从 PDF 矢量绘图指令定位字形行和填写线。"""

from bisect import bisect_left
from collections import Counter
from dataclasses import dataclass
from statistics import median


def roundbox(p):
    return tuple(round(float(x), 3) for x in p)


def col(c):
    if c is None:
        return "-"
    return "".join(str(round(max(0, min(1, v)))) for v in c)


def resolve_line(x1, y1, x2, y2, width, color, seq, origin, dashes=None):
    if abs(y1 - y2) <= 0.08 and abs(x1 - x2) >= 1.0:
        return [
            0,
            *roundbox((min(x1, x2), max(x1, x2), (y1 + y2) / 2, width)),
            color,
            seq,
            origin,
            dashes,
        ]
    if abs(x1 - x2) <= 0.08 and abs(y1 - y2) >= 1.0:
        return [
            1,
            *roundbox((min(y1, y2), max(y1, y2), (x1 + x2) / 2, width)),
            color,
            seq,
            origin,
            dashes,
        ]
    return None


def drawing_lines(paths):
    """读取实线描边及细长填充，保持原始绘制序号以便去重和回查。"""
    strokes = []
    for d in paths:
        kind = d["type"]
        s = d["seqno"]
        x1, y1, x2, y2 = d["rect"]
        w, h = x2 - x1, y2 - y1
        if "f" in kind:
            color = col(d.get("fill"))
            if color not in ("111", "-") and d.get("fill_opacity", 1) > 0.05:
                if h <= 2.5 and w >= 1 or w <= 2.5 and h >= 1:
                    if len(d["items"]) == 1 and d["items"][0][0] == "re":
                        if w >= h:
                            strokes.append(
                                [
                                    0,
                                    *roundbox((x1, x2, (y1 + y2) / 2, h)),
                                    color,
                                    s,
                                    "rect",
                                    None,
                                ]
                            )
                        else:
                            strokes.append(
                                [
                                    1,
                                    *roundbox((y1, y2, (x1 + x2) / 2, w)),
                                    color,
                                    s,
                                    "rect",
                                    None,
                                ]
                            )
                    elif w >= 3 * h and h > 0 and h <= 2.5:
                        strokes.append(
                            [
                                0,
                                *roundbox((x1, x2, (y1 + y2) / 2, h)),
                                color,
                                s,
                                "flat",
                                None,
                            ]
                        )
                    elif h >= 3 * w and w > 0 and w <= 2.5:
                        strokes.append(
                            [
                                1,
                                *roundbox((y1, y2, (x1 + x2) / 2, w)),
                                color,
                                s,
                                "flat",
                                None,
                            ]
                        )
        if "s" not in kind or d.get("stroke_opacity", 1) <= 0.05:
            continue
        color = col(d.get("color"))
        if color in ("111", "-"):
            continue
        width = d.get("width", 0)
        dashes = d.get("dashes")
        for item in d["items"]:
            if item[0] == "l":
                (_, a, b) = item
                line = resolve_line(*a, *b, width, color, s, "line", dashes)
                if line:
                    strokes.append(line)
            if item[0] == "re":
                _, (a, b, c, e), _ = item
                for px, py, qx, qy in (
                    (a, b, c, b),
                    (a, e, c, e),
                    (a, b, a, e),
                    (c, b, c, e),
                ):
                    line = resolve_line(
                        px, py, qx, qy, width, color, s, "border", dashes
                    )
                    if line:
                        strokes.append(line)
    return strokes


@dataclass(frozen=True)
class ReadingFrame:
    """将推断出的阅读方向与 PDF 原坐标相互转换。"""

    rotation: int = 0

    def forward(self, x, y):
        return ((x, y), (-y, x), (-x, -y), (y, -x))[self.rotation]

    def inverse(self, x, y):
        return ((x, y), (y, -x), (-x, -y), (-y, x))[self.rotation]

    def box(self, bounds):
        x0, y0, x1, y1 = bounds
        first, last = self.forward(x0, y0), self.forward(x1, y1)
        return (
            min(first[0], last[0]),
            min(first[1], last[1]),
            max(first[0], last[0]),
            max(first[1], last[1]),
        )


def reading_frame(drawings):
    """用顺序绘制的相邻常规字形投票，识别整页四分之一圈旋转。"""
    boxes = [
        box
        for box, _, _ in glyph_data(ReadingFrame(), drawings)
        if 5 <= min(box[2] - box[0], box[3] - box[1])
        and max(box[2] - box[0], box[3] - box[1]) <= 22
    ]
    votes = [0, 0, 0, 0]
    for a, b in zip(boxes, boxes[1:]):
        dx = (b[0] + b[2] - a[0] - a[2]) / 2
        dy = (b[1] + b[3] - a[1] - a[3]) / 2
        for direction, (advance, offset) in enumerate(
            ((dx, dy), (-dy, dx), (-dx, dy), (dy, dx))
        ):
            if 4 <= advance <= 30 and abs(offset) <= min(3, advance * 0.28):
                votes[direction] += 1
    best = max(range(4), key=votes.__getitem__)
    return ReadingFrame(best if votes[best] >= max(6, 2 * votes[0]) else 0)


def line_records(frame, drawings):
    shapes = {d["seqno"]: d for d in drawings if "s" in d["type"]}
    horizontal, vertical = [], []
    for direction, a, b, baseline, width, color, seq, kind, dashes in drawing_lines(
        drawings
    ):
        if kind == "line" and seq in shapes and len(shapes[seq]["items"]) != 1:
            continue
        first, last = (
            ((a, baseline), (b, baseline))
            if direction == 0
            else ((baseline, a), (baseline, b))
        )
        line = resolve_line(
            *frame.forward(*first),
            *frame.forward(*last),
            width,
            color,
            seq,
            kind,
            dashes,
        )
        axis, start, end, y, *_ = line
        entry = {
            "a": round(start, 2),
            "b": round(end, 2),
            "y": round(y, 2),
            "width": width,
            "color": color,
            "seq": seq,
            "kind": kind,
        }
        if axis == 0:
            horizontal.append(entry)
        elif kind in ("line", "border") and end - start >= 6:
            vertical.append(entry)
    return horizontal, vertical


def glyph_data(frame, drawings):
    """筛选常见正文尺寸的填充轮廓，剔除可判定的细线和大型图形。"""
    glyphs = []
    for d in drawings:
        if (
            "f" not in d["type"]
            or not d.get("fill")
            or col(d["fill"]) == "111"
            or d.get("fill_opacity", 1) < 0.5
        ):
            continue
        x1, y1, x2, y2 = d["rect"]
        w, h = x2 - x1, y2 - y1
        if min(w, h) < 0.28 or max(w, h) > 39:
            continue
        items = d["items"]
        rect = len(items) == 1 and items[0][0] == "re"
        if rect and (min(w, h) < 0.58 or min(w, h) * 9 < max(w, h)):
            continue
        if len(items) == 1 and items[0][0] != "re":
            continue
        box = frame.box(d["rect"])
        glyphs.append([tuple(round(v, 3) for v in box), d["seqno"], d])
    return glyphs


def group_rows(glyphs):
    """用常规字形建立行和基线，再纳入附近的低矮标点。"""
    rows = []
    for g in sorted(glyphs, key=lambda g: (round(g[0][1] + g[0][3], 1), g[0][0])):
        x1, y1, x2, y2 = g[0]
        if y2 - y1 < 4.1:
            continue
        mid = (y1 + y2) / 2
        candidates = [
            r for r in rows[-4:] if abs(r[0] - mid) <= max(3.0, 0.22 * (y2 - y1))
        ]
        if candidates:
            r = min(candidates, key=lambda r: abs(r[0] - mid))
            n = len(r[1])
            r[0] = (r[0] * n + mid) / (n + 1)
            r[1].append(g)
        else:
            rows.append([mid, [g]])
    rows.sort(key=lambda r: r[0])
    mids = [r[0] for r in rows]
    for g in glyphs:
        x1, y1, x2, y2 = g[0]
        if y2 - y1 >= 4.1:
            continue
        mid = (y1 + y2) / 2
        i = bisect_left(mids, mid)
        candidates = []
        for j in range(max(0, i - 2), min(i + 2, len(rows))):
            rm = rows[j][0]
            if abs(rm - mid) > 8.0:
                continue
            gap = min(max(t[0][0] - x2, x1 - t[0][2], 0) for t in rows[j][1])
            if gap < 18:
                candidates.append((abs(rm - mid) + gap * 0.17, j))
        if candidates:
            rows[min(candidates)[1]][1].append(g)
    result = []
    for mid, gs in rows:
        gs.sort(key=lambda g: (g[0][0], g[0][1]))
        keep = []
        for g in gs:
            if keep and max(abs(x - y) for x, y in zip(g[0], keep[-1][0])) < 0.35:
                continue
            keep.append(g)
        all_y2 = [g[0][3] for g in keep if g[0][3] - g[0][1] >= 4.1]
        result.append(
            {"y": round(mid, 3), "bottom": round(median(all_y2), 3), "gs": keep}
        )
    # 大字号顿号等较矮，形状会落到同行文字的下半区；将纯小字形行归回基线相同的正文。
    discarded = set()
    for i, r in enumerate(result):
        heights = [g[0][3] - g[0][1] for g in r["gs"]]
        if max(heights) > 5.3:
            continue
        eligible = []
        for j in range(max(0, i - 2), min(len(result), i + 3)):
            if j == i:
                continue
            host = result[j]
            hs = median(g[0][3] - g[0][1] for g in host["gs"])
            if hs < 9.5 or max(heights) > 0.53 * hs:
                continue
            if (
                abs(r["bottom"] - host["bottom"]) > hs * 0.33
                or abs(r["y"] - host["y"]) > hs * 0.52
            ):
                continue
            if any(
                min(max(t[0][0] - g[0][2], g[0][0] - t[0][2], 0) for t in host["gs"])
                > 6.5
                for g in r["gs"]
            ):
                continue
            eligible.append((abs(r["bottom"] - host["bottom"]), j))
        if eligible:
            host = result[min(eligible)[1]]
            host["gs"] = sorted(host["gs"] + r["gs"], key=lambda g: (g[0][0], g[0][1]))
            discarded.add(i)
    return [r for i, r in enumerate(result) if i not in discarded]


def raw_spans(segments, verticals):
    """排除网格交线，合并相接的矩形及位于同处的重复描边。"""
    strokes = []
    flats = []
    exclusions = Counter()
    for l in segments:
        a, b, y, w, t = l["a"], l["b"], l["y"], l["width"], l["kind"]
        if t in ("line", "border"):
            junctions = [
                v
                for v in verticals
                if a - 1.2 <= v["y"] <= b + 1.2 and v["a"] - 1 <= y <= v["b"] + 1
            ]
            if any(
                abs(v["y"] - a) < 1.2 or abs(v["y"] - b) < 1.2 for v in junctions
            ) and (w in (0.5, 0.75, 1.0, 1.05) or t == "border"):
                exclusions["grid"] += 1
                continue
            if b - a >= 12 and len(junctions) >= 2 and w not in (0.525, 0.7, 0.6):
                exclusions["grid"] += 1
                continue
            if b - a < 2 and w not in (0.525, 0.7, 0.6):
                exclusions["short_stroke"] += 1
                continue
            l["grid_hint"] = bool(junctions)
            strokes.append(l)
        elif t == "rect" and w <= 0.65:
            flats.append(l)
        elif t == "flat" or t == "rect":
            if b - a >= 12 and w <= 2.3:
                flats.append(l)
            else:
                exclusions["glyph_like"] += 1
    # 逐个下划线字符的窄矩形在横向连续出现，按实际相接区间合并。
    combined = []
    for l in sorted(flats, key=lambda q: (q["y"], q["a"])):
        matches = [
            g
            for g in reversed(combined[-20:])
            if abs(l["y"] - g["y"]) < 0.22
            and l["a"] <= g["b"] + 0.32
            and l["b"] >= g["a"] - 0.32
        ]
        if matches:
            g = matches[0]
            g["a"] = min(g["a"], l["a"])
            g["b"] = max(g["b"], l["b"])
            g["parts"].append(l)
        else:
            combined.append({**l, "parts": [l]})
    strokes = [{**l, "parts": [l]} for l in strokes]
    for flat in combined:
        joined = [
            l
            for l in strokes
            if abs(l["y"] - flat["y"]) <= 0.33
            and l["a"] <= flat["b"] + 0.23
            and l["b"] >= flat["a"] - 0.23
        ]
        if joined:
            l = max(
                joined, key=lambda l: min(l["b"], flat["b"]) - max(l["a"], flat["a"])
            )
            # 同一个填空线的矩形与描边共有坐标，避免重复计数。
            if flat["a"] >= l["a"] - 1 and flat["b"] <= l["b"] + 1:
                l["parts"].extend(flat["parts"])
                l["a"] = min(l["a"], flat["a"])
                l["b"] = max(l["b"], flat["b"])
                continue
        strokes.append(flat)
    merged = []
    for l in sorted(strokes, key=lambda l: (l["y"], l["a"])):
        duplicates = [
            old
            for old in merged[-30:]
            if abs(old["y"] - l["y"])
            <= min(0.8, (old["width"] + l["width"]) / 2 + 0.08)
            and abs(old["a"] - l["a"]) < 0.65
            and abs(old["b"] - l["b"]) < 0.65
            and (old["kind"] in ("line", "border")) != (l["kind"] in ("line", "border"))
        ]
        if duplicates:
            old = duplicates[0]
            if l["kind"] in ("line", "border"):
                old["kind"] = l["kind"]
                old["y"] = l["y"]
                old["width"] = l["width"]
                old["color"] = l["color"]
            old["parts"].extend(l["parts"])
            old["a"] = min(old["a"], l["a"])
            old["b"] = max(old["b"], l["b"])
        else:
            merged.append(l)
    return sorted(merged, key=lambda l: (l["y"], l["a"])), exclusions


def choose_row(span, rows):
    target = span["y"]
    matches = []
    for i, r in enumerate(rows):
        delta = target - r["bottom"]
        if delta < -4 or delta > 12:
            continue
        left = min(g[0][0] for g in r["gs"])
        right = max(g[0][2] for g in r["gs"])
        distance = max(left - span["b"], span["a"] - right, 0)
        overlap = sum(
            1
            for g in r["gs"]
            if span["a"] - 0.4 <= (g[0][0] + g[0][2]) / 2 <= span["b"] + 0.4
            and g[0][3] - g[0][1] >= 2
        )
        if distance > 45 and abs(delta - 1) > 2.8:
            continue
        rank = abs(delta - 0.65) + min(distance * 0.058, 5) - min(overlap * 0.2, 1.7)
        matches.append((rank, i, delta, overlap, distance))
    return min(matches) if matches else None


def label(l, hit):
    # Word 导出的下划线线宽有稳定分组；较粗表格线仅在文字基线一致时作为候选。
    stroke = l["kind"] in ("line", "border")
    signature = stroke and l["width"] in (0.525, 0.7, 0.6)
    a, b = l["a"], l["b"]
    if hit is None:
        return (
            "待核对"
            if signature or len(l["parts"]) >= 2 or b - a >= 17 and not stroke
            else "排除"
        )
    _, i, delta, overlap, distance = hit
    dims = b - a
    if signature:
        if l.get("grid_hint") and delta > 5:
            return "待核对"
        if (-1.7 <= delta <= 4.9 and (distance < 32 or overlap)) or len(l["parts"]) > 1:
            return "文本下划线" if overlap else "空白下划线"
        return "待核对"
    if stroke:
        if l["width"] in (0.5, 0.75, 1.0, 1.05) and (l.get("grid_hint")):
            return "排除"
        return (
            "待核对"
            if (-1.1 <= delta <= 4.6 and (overlap or distance < 14) and dims >= 3.7)
            else "排除"
        )
    if len(l["parts"]) >= 2 or dims >= 12:
        if -1.7 <= delta <= 4.9 and (overlap or distance < 44):
            return "文本下划线" if overlap else "空白下划线"
        return "待核对"
    if dims >= 3.1 and -0.6 <= delta <= 3.9 and distance < 14:
        return "空白下划线" if l["width"] <= 0.32 and not overlap else "待核对"
    return "排除"


def candidates(frame, drawings):
    """返回带几何判定和阅读行定位的候选，保留不确定线段。"""
    rows = group_rows(glyph_data(frame, drawings))
    records, vs = line_records(frame, drawings)
    ranges, exclusions = raw_spans(records, vs)
    accepted = []
    for l in ranges:
        hit = choose_row(l, rows)
        typ = label(l, hit)
        if l["kind"] == "flat" and len(l["parts"]) == 1:
            same_shape = any(
                g[1] == l["seq"] and r["bottom"] - l["y"] > 2.8
                for r in rows
                for g in r["gs"]
            )
            if same_shape:
                typ = "排除"
        if (
            typ == "待核对"
            and l["width"] in (0.525, 0.6, 0.7)
            and hit is None
            and not l.get("grid_hint")
        ):
            typ = "空白下划线"
        if (
            typ == "待核对"
            and hit
            and hit[3] == 0
            and len(l["parts"]) > 1
            and all(t["kind"] in ("rect", "line") for t in l["parts"])
        ):
            typ = "空白下划线"
        if (
            typ == "待核对"
            and frame.rotation % 2
            and l["width"] == 0.45
            and hit
            and hit[3] == 0
        ):
            typ = "空白下划线"
        if typ == "排除":
            exclusions["shape_or_non_baseline"] += 1
            continue
        l["label"] = typ
        if hit:
            l["row"] = hit[1]
            l["baseline_gap"] = round(hit[2], 2)
            l["overlap"] = hit[3]
        else:
            nearby = [(abs(l["y"] - r["y"]), i) for i, r in enumerate(rows)]
            l["row"] = min(nearby)[1] if nearby else None
            l["baseline_gap"] = None
            l["overlap"] = 0
        accepted.append(l)
    return accepted, rows, exclusions
