"""审查结果交付检查与有限补交；不生成或修改模型的审查结论。"""

import json
from review_contract import validate_report


def inspect_delivery(path):
    """区分缺失、不可读、JSON错误和结构错误，诊断不携带原文。"""
    if not path.exists():
        return "missing", None
    try:
        value = json.loads(path.read_text(encoding="utf-8-sig"))
    except (UnicodeError, json.JSONDecodeError):
        return "invalid_json", None
    except OSError:
        return "unreadable", None
    try:
        validate_report(value)
    except ValueError:
        return "invalid_schema", None
    return "valid", value


def preserve_review_content(original, repaired):
    """格式修复不得增删审查记录或改写现有事实；无法证明保留时拒绝修复。"""
    from collections import Counter

    def values(value):
        if isinstance(value, dict):
            return [leaf for key, item in value.items() if key not in {"kind", "component"} for leaf in values(item)]
        if isinstance(value, list):
            return [leaf for item in value for leaf in values(item)]
        return [] if value in (None, "") else [json.dumps(value, ensure_ascii=False, sort_keys=True)]

    if not isinstance(original, dict):
        raise ValueError("原报告不是对象，无法验证事实保留")
    for name in ("differences", "pending", "exclusions", "attachment_mapping", "coverage"):
        before, after = original.get(name, []), repaired.get(name, [])
        if not isinstance(before, list) or not isinstance(after, list) or len(before) != len(after):
            raise ValueError("格式修复改变审查记录数量或无法验证原数组")
        for old, new in zip(before, after):
            if not isinstance(old, dict) or not isinstance(new, dict):
                raise ValueError("原记录结构不支持安全格式修复")
            if Counter(values(old)) != Counter(values(new)):
                raise ValueError("格式修复改写了审查内容")
            for key in ("id", "description", "clause", "template_quote", "contract_quote", "template_location", "contract_location"):
                if key in old and old[key] != new.get(key):
                    raise ValueError("格式修复改变已有编号、结论或来源证据")
            for key in ("kind", "component"):
                if old.get(key) != new.get(key):
                    raise ValueError("格式修复不能新增或改变分类")
    if original.get("status") in {"complete", "partial"} and original["status"] != repaired["status"]:
        raise ValueError("格式修复改变报告完成状态")
    if original.get("status") not in {"complete", "partial"} and repaired["status"] != "partial":
        raise ValueError("未知完成状态只能保守标为partial")


async def ensure_delivery(invoke, task, out, log, retries=2, repair=None):
    """审查Agent只执行一次；后续仅无工具格式修复，每次一次模型请求。"""
    response = await invoke(task)
    (out / "agent-final-1.json").write_text(
        json.dumps(response.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
    path = out / "comparison.json"
    for attempt in range(retries + 1):
        state, report = inspect_delivery(path)
        if path.is_file():
            with (out / f"comparison.attempt-{attempt + 1}.json").open("xb") as snapshot:
                snapshot.write(path.read_bytes())
        hint = ""
        original = None
        if state == "invalid_schema":
            original = json.loads(path.read_text(encoding="utf-8-sig"))
            try:
                validate_report(original)
            except ValueError as error:
                hint = str(error)
        log(2, "已检查代理交付文件", "delivery.checked", delivery_state=state, attempt=attempt + 1, validation_hint=hint)
        if state == "valid":
            return state, report
        # 文件缺失/JSON不可读时无法证明审查内容完整，禁止回到原Agent重新审查。
        if attempt == retries or repair is None or original is None:
            log(2, "停止格式补交：缺少可验证原报告或修复次数已用完，未重新审查", "format_repair.unavailable", delivery_state=state)
            return state, None
        log(2, "仅请求修正JSON结构，不读取原件或执行工具", "format_repair.requested", attempt=attempt + 1)
        fixed = await repair(original, hint)
        try:
            validate_report(fixed)
            preserve_review_content(original, fixed)
        except (ValueError, TypeError):
            # 仅留本地候选，不接受删除差异、改写引文等以格式修复为名的语义变化。
            (out / f"format-repair-rejected-{attempt + 1}.json").write_text(
                json.dumps(fixed, ensure_ascii=False, indent=2), encoding="utf-8")
            log(2, "格式修复被拒绝：结构仍无效或审查内容发生变化，原报告保留", "format_repair.rejected", attempt=attempt + 1)
            if attempt + 1 == retries:
                return state, None
            continue
        temporary = out / "comparison.format.tmp"
        temporary.write_text(json.dumps(fixed, ensure_ascii=False, indent=2), encoding="utf-8")
        temporary.replace(path)
        log(2, "格式修复已保存，已有审查记录未改写", "format_repair.completed", attempt=attempt + 1)
    return state, None
