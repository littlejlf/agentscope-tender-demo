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


async def ensure_delivery(invoke, task, out, log, retries=2):
    """同一Agent上下文补交最多两次；调用方用总超时包住整个流程。"""
    for attempt in range(retries + 1):
        response = await invoke(task)
        # 最后回复可能含合同引文，仅落到本次本地输出目录，不打印到控制台。
        (out / f"agent-final-{attempt + 1}.json").write_text(
            json.dumps(response.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
        state, report = inspect_delivery(out / "comparison.json")
        path = out / "comparison.json"
        if path.is_file():
            # 每次交付独立快照，避免补交覆盖结构失败现场；正文仅保存在本地文件。
            with (out / f"comparison.attempt-{attempt + 1}.json").open("xb") as snapshot:
                snapshot.write(path.read_bytes())
        hint = ""
        if state == "invalid_schema":
            try:
                validate_report(json.loads(path.read_text(encoding="utf-8-sig")))
            except ValueError as error:
                # validate_report的消息均为代码内固定诊断，不含原文或模型字段值。
                hint = str(error)
        log(2, "已检查代理交付文件", "delivery.checked", delivery_state=state, attempt=attempt + 1, validation_hint=hint)
        if state == "valid":
            return state, report
        if attempt < retries:
            log(2, "报告未通过检查，要求原代理基于已有上下文补交", "delivery.retry", delivery_state=state, retry=attempt + 1)
            task = ("上次回复后最终报告未通过交付检查，状态=" + state + "，格式诊断=" + hint + "。"
                    "请基于当前上下文和输出目录已有材料继续，不必重做已完成的提取。"
                    "按既定1.0结构用内置工具写入comparison.json并回读验证。"
                    "未完成部分如实记入pending、coverage并标partial，不得伪造完成或准确率。")
    return state, None
