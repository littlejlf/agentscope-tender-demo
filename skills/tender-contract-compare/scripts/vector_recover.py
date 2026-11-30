"""将恢复的字形按阅读方向重建为可回查的正文行。"""

from vector_fonts import glyph_char, outline_key
from vector_geometry import candidates, reading_frame


def recover_page(drawings, matcher):
    """恢复阅读行及横线定位，同时保留原始路径序号和低确定性字形。"""
    frame = reading_frame(drawings)
    spans, layout, exclusions = candidates(frame, drawings)
    rows, doubtful = [], []
    for index, row in enumerate(layout):
        chars = []
        for glyph in row["gs"]:
            box, seq, _ = glyph
            x0, y0, x1, y1 = box
            size = max(x1 - x0, y1 - y0)
            ranks = matcher.decode(
                outline_key(frame, glyph), 0 if size < 3 else 1 if size < 6.3 else 2
            )
            score, proposed, _ = ranks[0]
            char = glyph_char((*box, y1 - row["bottom"], proposed, ranks))
            if (
                char == "□"
                or score > 0.022
                or (len(ranks) > 1 and ranks[1][0] - score < 0.003)
                or char != proposed
            ):
                doubtful.append(
                    {
                        "row": index,
                        "index": len(chars),
                        "source_id": seq,
                        "text": char,
                        "alternatives": [
                            {"text": c, "distance": round(s, 5)}
                            for s, c, _ in ranks[:3]
                        ],
                    }
                )
            # 还原明显的分栏间隔，空格在横线覆盖判断中不计作字形。
            if chars and x0 - chars[-1]["bbox"][2] >= 17:
                left = chars[-1]["bbox"][2]
                chars.append({"c": " ", "bbox": (left, y0, x0, y1)})
                if doubtful and doubtful[-1]["source_id"] == seq:
                    doubtful[-1]["index"] += 1
            chars.append({"c": char, "bbox": box})
        rows.append((row["bottom"], chars))
    return frame, rows, spans, doubtful, dict(exclusions)
