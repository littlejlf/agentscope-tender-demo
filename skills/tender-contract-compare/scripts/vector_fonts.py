"""使用本机字体的数学轮廓恢复 PDF 字符，不读取页面像素。"""

from functools import lru_cache
from pathlib import Path
import os

from fontTools.pens.basePen import BasePen
from fontTools.ttLib import TTFont, TTLibError
import numpy as np
from scipy.spatial import KDTree
from scipy.spatial.distance import cdist

DEFAULT_WINDOWS_FONTS = (
    "simfang.ttf",
    "simsun.ttc",
    "simhei.ttf",
    "simkai.ttf",
    "STFANGSO.TTF",
    "STSONG.TTF",
    "STKAITI.TTF",
    "STZHONGS.TTF",
    "times.ttf",
    "timesbd.ttf",
    "arial.ttf",
    "arialbd.ttf",
    "msyh.ttc",
    "Deng.ttf",
    "SIMLI.TTF",
    "SIMYOU.TTF",
    "simsunb.ttf",
)


def default_font_paths():
    """Windows 可用系统字体，其他宿主用入口参数传入具备授权的匹配字体。"""
    windows = os.environ.get("WINDIR")
    if not windows:
        return []
    root = Path(windows) / "Fonts"
    return [root / name for name in DEFAULT_WINDOWS_FONTS if (root / name).is_file()]


class GlyphPen(BasePen):
    def __init__(self, glyphs):
        super().__init__(glyphs)
        self.contours = []

    def _moveTo(self, p):
        self.contours.append([])
        self.p = p

    def _lineTo(self, p):
        self.contours[-1].append((self.p, p))
        self.p = p

    def _qCurveToOne(self, c, p):
        self.contours[-1].append((self.p, c, p))
        self.p = p

    def _curveToOne(self, c1, c2, p):
        self.contours[-1].append((self.p, c1, c2, p))
        self.p = p

    def _closePath(self):
        pass


T = np.linspace(0, 1, 7)[1:, None]
W2 = np.column_stack(((1 - T) ** 2, 2 * T * (1 - T), T * T))
W3 = np.column_stack(((1 - T) ** 3, 3 * (1 - T) ** 2 * T, 3 * (1 - T) * T * T, T**3))


def sample(contours):
    out = []
    for contour in contours:
        if not contour:
            continue
        n = len(contour)
        arr = np.empty((n, 7, 2))
        arr[:, 0] = [seg[0] for seg in contour]
        for size, W in [(2, None), (3, W2), (4, W3)]:
            ids = [i for i, seg in enumerate(contour) if len(seg) == size]
            if not ids:
                continue
            pts = np.array([contour[i] for i in ids])
            if size == 2:
                arr[ids, 1:] = pts[:, 0, None, :] * (1 - T) + pts[:, 1, None, :] * T
            else:
                arr[ids, 1:] = W @ pts
        points = arr.reshape(-1, 2)
        if not np.array_equal(points[0], points[-1]):
            points = np.vstack((points, points[0]))
        out.append(points)
    return out


def canonical(sampled):
    if not sampled:
        return [], 0, None, None
    points = np.concatenate(sampled)
    low, high = points.min(axis=0), points.max(axis=0)
    scale = max(high - low)
    if not scale:
        return [], 0, low, high
    return (
        [(p - low) / scale for p in sampled],
        (high - low)[0] / max((high - low)[1], 0.001),
        low,
        high,
    )


def evenly(c, n):
    distance = np.r_[0, np.cumsum(np.linalg.norm(np.diff(c, axis=0), axis=1))]
    a = np.arange(n) * distance[-1] / n
    return np.column_stack([np.interp(a, distance, c[:, k]) for k in (0, 1)]), distance[
        -1
    ]


def tech(paths):
    p, ratio, low, high = canonical(sample(paths))
    if not p:
        return None
    all_points = []
    all_weights = []
    contours = []
    for c in p:
        w = np.linalg.norm(np.diff(c, axis=0), axis=1)
        length = w.sum()
        if length < 0.014:
            continue
        mid = (c[:-1] + c[1:]) * 0.5
        all_points.append(mid)
        all_weights.append(w)
        contours.append((length, c.min(axis=0), c.max(axis=0), w @ mid / length, c))
    if not contours:
        return None
    points = np.concatenate(all_points)
    weights = np.concatenate(all_weights)
    total = weights.sum()
    v = np.pi * points[:, :, None] * np.arange(1, 6)
    a, b = np.cos(v[:, 0]), np.cos(v[:, 1])
    ca = (weights * a.T) @ b / total
    vector = np.r_[
        np.arctan(ratio) * 0.8,
        weights @ a / total,
        weights @ b / total,
        ca.ravel(),
        total * 0.05,
    ]
    return vector, contours, low, high


def fine(data):
    outlines = []
    for length, lo, hi, cent, points in data[1]:
        samples, _ = evenly(points, max(14, int(length * 50)))
        outlines.append((samples, length, lo, hi, cent))
    coordinates = np.concatenate([c[0] for c in outlines])
    return outlines, coordinates


def cost(a, b):
    a_paths, ap = a
    b_paths, bp = b
    cd = cdist(ap, bp, "sqeuclidean")
    d = (np.sqrt(cd.min(axis=0)).mean() + np.sqrt(cd.min(axis=1)).mean()) * 0.5
    if len(a_paths) == len(b_paths) and len(a_paths) > 1:
        ax = np.asarray([np.r_[p[2], p[3], p[4], p[1] * 0.16] for p in a_paths])
        bx = np.asarray([np.r_[p[2], p[3], p[4], p[1] * 0.16] for p in b_paths])
        cm = cdist(ax, bx)
        d += (cm.min(axis=0).mean() + cm.min(axis=1).mean()) * 0.028
    else:
        d += abs(len(a_paths) - len(b_paths)) * 0.005
    return d


def cmap_chars():
    chars = (
        set(range(33, 127))
        | set(range(0x2000, 0x2070))
        | set(range(0x2150, 0x2190))
        | set(range(0x2460, 0x2500))
        | set(range(0x25A0, 0x2600))
        | set(range(0x3000, 0x3040))
        | set(range(0xFF00, 0xFFEF))
    )
    for high in range(0xB0, 0xF8):
        for low in range(0xA1, 0xFF):
            try:
                chars.add(ord(bytes((high, low)).decode("gb2312")))
            except UnicodeError:
                pass
    chars.update(
        map(ord, "□□兹闽浙赣鄞婺黔滇衢甬郴漯禹骏燊喆嵊邳睢澧鑫凇泾璟漳闸晖隧勘砼硂")
    )
    return chars


def outline_key(frame, g):
    """将原曲线变换到阅读坐标并消除平移。"""
    box, seq, d = g
    rx, ry = box[0], box[1]

    def transform(pt):
        x, y = frame.forward(*pt)
        return (round((x - rx) / 0.06), round((ry - y) / 0.06))

    contours = []
    current = []
    for item in d["items"]:
        if item[0] in ("l", "c"):
            points = tuple(transform(p) for p in item[1:])
            if current and current[-1][-1] != points[0]:
                contours.append(tuple(current))
                current = []
            current.append(points)
        elif item[0] == "re":
            if current:
                contours.append(tuple(current))
                current = []
            _, (x0, y0, x1, y1), _ = item
            points = [
                transform(q) for q in ((x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0))
            ]
            contours.append(tuple(zip(points, points[1:])))
        elif item[0] == "qu":
            if current:
                contours.append(tuple(current))
                current = []
            _, bounds = item
            points = [transform(bounds[j]) for j in (0, 1, 3, 2, 0)]
            contours.append(tuple(zip(points, points[1:])))
    if current:
        contours.append(tuple(current))
    return tuple(contours)


class Matcher:
    """按字体轮廓索引解码矢量字形，最相似字符与次选均可供复核。"""

    def __init__(self, font_paths, on_index):
        self.fdata = {}
        self.skipped_fonts = 0
        self.fonts = []
        vectors, indices = [], []
        characters = cmap_chars()
        for path in font_paths:
            try:
                font = TTFont(path, fontNumber=0)
                cmap, glyphs = font.getBestCmap(), font.getGlyphSet()
                if not cmap:
                    font.close()
                    self.skipped_fonts += 1
                    continue
            except (OSError, TTLibError, KeyError):
                self.skipped_fonts += 1
                continue
            index = len(self.fdata)
            self.fonts.append(font)
            self.fdata[str(path)] = cmap, glyphs
            count = 0
            for cp in sorted(cmap.keys() & characters):
                pen = GlyphPen(glyphs)
                try:
                    glyphs[cmap[cp]].draw(pen)
                except (KeyError, ValueError, TTLibError):
                    continue
                shape = tech(pen.contours)
                if shape is None:
                    continue
                vectors.append(shape[0])
                indices.append((index, cp, len(shape[1])))
                count += 1
            on_index(index + 1, count)
        self.files = list(self.fdata)
        self.indexed_glyphs = len(indices)
        self.trees = {}
        if not indices:
            return
        vectors, indices = np.asarray(vectors), np.asarray(indices)
        self.cps = indices[:, 1]
        self.font_ids = indices[:, 0]
        for n in np.unique(indices[:, 2]):
            ids = np.where(indices[:, 2] == n)[0]
            self.trees[n] = KDTree(vectors[ids], leafsize=32), ids

    @lru_cache(maxsize=6000)
    def glyph_fine(self, row):
        by_code, glyphs = self.fdata[self.files[self.font_ids[row]]]
        pen = GlyphPen(glyphs)
        glyphs[by_code[self.cps[row]]].draw(pen)
        return fine(tech(pen.contours))

    @lru_cache(maxsize=14000)
    def decode(self, key, size_class):
        if not key:
            return [(1.0, "□", "")]
        data = tech(key)
        if not data:
            return [(1.0, "□", "")]
        contour_count = len(data[1])
        vector = data[0]
        shape = fine(data)
        ranks = {}

        def add(c, k):
            if c not in self.trees:
                return
            tr, ids = self.trees[c]
            dd, hh = tr.query(vector, k=min(k, len(ids)))
            for row in ids[np.atleast_1d(hh)]:
                cp = self.cps[row]
                char = chr(cp)
                if size_class == 0 and "\u4e00" <= char <= "\u9fff":
                    continue
                if char in ("〇", "○", "。") and size_class > 1:
                    continue
                score = float(cost(shape, self.glyph_fine(int(row))))
                name = Path(self.files[self.font_ids[row]]).name
                if score < ranks.get(char, (5, ""))[0]:
                    ranks[char] = (score, name)

        add(contour_count, 12 if size_class > 0 else 26)
        if not ranks or min(s for s, _ in ranks.values()) > 0.014:
            add(contour_count, 24 if size_class > 0 else 42)
            add(contour_count - 1, 5)
            add(contour_count + 1, 5)
        return sorted((s, c, f) for c, (s, f) in ranks.items())[:5] or [(1.0, "□", "")]


def glyph_char(r):
    x0, y0, x1, y1, gap, cp, alternatives = r
    height = y1 - y0
    width = x1 - x0
    first = alternatives[0][0]
    if first > 0.075:
        return "□"
    if cp in "丶飞〽" and height < 3.6 and width < 4.6 and gap > -0.9:
        return "、"
    if cp in "，,‚’" and height < 4.0 and gap > -0.9:
        return "，"
    if cp in "○〇。◦" and height < 3.2 and width < 3.2 and gap > -1.2:
        return "。"
    if cp in "○〇◦ｍ⁃囗oO" and height < 2.0 and width < 2.5 and gap > -1.7:
        return "."
    if (
        cp in "￣_＿—―"
        and 7.2 < width < 14
        and -8 < gap < -2
        and height < 2.4
        and any(a[1] == "一" for a in alternatives)
    ):
        return "一"
    if cp in "⒉⑴" and height > 4:
        return "2" if cp == "⒉" else cp
    return cp.translate(str.maketrans("０１２３４５６７８９", "0123456789"))
