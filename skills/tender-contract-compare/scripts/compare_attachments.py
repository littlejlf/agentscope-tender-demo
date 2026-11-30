"""比较合同模板范围内的附件清单与附件表格字段。"""

import argparse
from collections import Counter
import json
from pathlib import Path
import re
import sys
from time import monotonic
from uuid import uuid4

from compare_units import write_result


def normalized(parts):
    """合并同一字段的段落和折行，仅消除排版空白。"""
    return re.sub(r"\s+", "", "".join(parts))


def title_key(title):
    return re.sub(r"^附件[一二三四五六七八九十百\d]+[：:、]?", "", normalized([title]))


def checked_side(side):
    """验证物理范围及来源，范围外附件留在排除清单。"""
    scope = side["scope"]
    if (not isinstance(scope["start"], int) or not isinstance(scope["end"], int)
            or scope["start"] > scope["end"] or not scope.get("source")
            or not isinstance(scope.get("complete"), bool)):
        raise ValueError("合同模板来源或范围声明不完整")
    included, outside = {}, []
    for item in side["attachments"]:
        if not isinstance(item["position"], int):
            raise ValueError("附件位置必须是页号或段落号")
        if not scope["start"] <= item["position"] <= scope["end"]:
            outside.append({"title": item["title"], "position": item["position"]})
            continue
        if not item["key"] or item["key"] in included:
            raise ValueError("范围内附件角色重复，请先核实分册、同名附件及身份")
        if not item.get("identity_evidence"):
            raise ValueError("附件缺少名称与角色的对应证据")
        tables = {}
        for table in item["tables"]:
            if not table["key"] or table["key"] in tables or not table.get("location"):
                raise ValueError("附件内表格身份重复或来源不完整")
            if not isinstance(table.get("complete"), bool):
                raise ValueError("表格字段覆盖状态未声明")
            for field in table["fields"]:
                if (not field.get("location") or not isinstance(field.get("parts"), list)
                        or not field["parts"] or not all(isinstance(p, str) for p in field["parts"])
                        or not normalized(field["parts"])):
                    raise ValueError("表格字段缺少原文、同格段落或来源")
            tables[table["key"]] = table
        included[item["key"]] = item
    return scope, included, outside


def fields(table):
    """按字段名保留重复项数量，值格不会进入比较输入。"""
    result = {}
    for field in table["fields"]:
        name = normalized(field["parts"])
        result.setdefault(name, []).append(field)
    return result


def compare(payload):
    """在已核实的附件角色映射内比较清单和字段名。"""
    left_scope, left, left_outside = checked_side(payload["template"])
    right_scope, right, right_outside = checked_side(payload["contract"])
    result = {"status": "complete", "counts": {"template": len(left), "contract": len(right),
              "delta": len(right) - len(left)}, "added": [], "missing": [], "matched": [],
              "pending": [], "out_of_scope": {"template": left_outside, "contract": right_outside}}
    for key in dict.fromkeys((*left, *right)):
        a, b = left.get(key), right.get(key)
        if a is None or b is None:
            item = b or a
            # 缺少正文覆盖时无法确认单侧附件属于新增或缺失。
            destination = ("added" if a is None else "missing")
            record = {"key": key, "title": item["title"], "position": item["position"],
                      "body_status": item.get("body_status", "已提供正文证据")}
            absent_scope = left_scope if a is None else right_scope
            if absent_scope["complete"]:
                result[destination].append(record)
            else:
                result["pending"].append({**record, "reason": "另一侧合同模板范围尚未读取完整",
                                           "proposed": destination})
            continue
        matched = {"key": key, "template_title": a["title"], "contract_title": b["title"],
                   "template_position": a["position"], "contract_position": b["position"],
                   "title_changed": title_key(a["title"]) != title_key(b["title"]),
                   "identity_evidence": [a["identity_evidence"], b["identity_evidence"]], "tables": []}
        at, bt = ({t["key"]: t for t in item["tables"]} for item in (a, b))
        for table_key in dict.fromkeys((*at, *bt)):
            one, two = at.get(table_key), bt.get(table_key)
            evidence = {"key": table_key, "template_location": one["location"] if one else None,
                        "contract_location": two["location"] if two else None}
            if one is None or two is None:
                result["pending"].append({**evidence, "attachment": key,
                                           "reason": "已配对附件的表格缺少对应，需核实表格身份及字段范围"})
                continue
            if not one["complete"] or not two["complete"] or not one["fields"] or not two["fields"]:
                result["pending"].append({**evidence, "attachment": key,
                                           "reason": "字段范围未确认完整，无法判定字段缺失或相同"})
                continue
            af, bf = fields(one), fields(two)
            ac, bc = Counter({k: len(v) for k, v in af.items()}), Counter({k: len(v) for k, v in bf.items()})
            removed = [{"name": name, "count": count, "evidence": af[name]}
                       for name, count in (ac - bc).items()]
            added = [{"name": name, "count": count, "evidence": bf[name]}
                     for name, count in (bc - ac).items()]
            matched["tables"].append({**evidence, "status": "changed" if removed or added else "unchanged",
                                      "template_fields": list(af), "contract_fields": list(bf),
                                      "removed_fields": removed, "added_fields": added})
        result["matched"].append(matched)
    if result["pending"] or not left_scope["complete"] or not right_scope["complete"]:
        result["status"] = "partial"
    result["table_changed_count"] = sum(table["status"] == "changed"
                                      for item in result["matched"] for table in item["tables"])
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    trace, started = uuid4().hex[:12], monotonic()
    stage = 1

    def log(message, event, level="INFO"):
        print(f"[步骤 {stage}/3] {message} | level={level} event={event} trace={trace} "
              f"elapsed_ms={int((monotonic() - started) * 1000)}", file=sys.stderr)

    log("已收到附件清单与字段比较请求", "attachments.accepted")
    try:
        if args.output.exists():
            raise ValueError("输出路径已存在，请使用新路径")
        payload = json.loads(args.input.read_text(encoding="utf-8-sig"))
        stage = 2
        result = compare(payload)
        log(f"已完成合同范围内附件和字段比较 | matched={len(result['matched'])} "
            f"added={len(result['added'])} missing={len(result['missing'])} "
            f"field_tables_changed={result['table_changed_count']} pending={len(result['pending'])}",
            "attachments.compared")
        stage = 3
        write_result(args.output, result)
        log("已写出附件清单差异及表格字段结果", "attachments.written")
    except (KeyError, TypeError, ValueError, OSError) as error:
        log(f"输入或输出校验失败，请核对范围、附件身份、字段证据和输出路径 | "
            f"error_type={type(error).__name__}", "attachments.failed", "ERROR")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
