"""离线评分：人工核定语义对应，代码验证完整性并计算指标；不调用模型。"""

import argparse
from hashlib import sha256
import json
from pathlib import Path
import sys
from time import monotonic
from uuid import uuid4

from review_contract import validate_report


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def indexed(rows):
    """禁止重复或空编号，避免集合去重掩盖计分错误。"""
    result = {}
    for row in rows:
        ident = row.get("id")
        if not isinstance(ident, str) or not ident.strip() or ident in result:
            raise ValueError("答案编号缺失或重复")
        result[ident] = row
    return result


def score(report, answer, adjudication):
    """人工对应须覆盖每条预测；一项答案最多命中一次，待核命中仍算漏报。"""
    validate_report(report)
    truth = indexed(answer["expected_differences"])
    predictions = indexed(report["differences"])
    pending = indexed(report["pending"])
    if not truth or answer.get("expected_difference_count", len(truth)) != len(truth):
        raise ValueError("标准答案数量无效")
    for name in ("matches", "false_positives", "false_negatives", "duplicates", "pending_matches"):
        if not isinstance(adjudication.get(name), list):
            raise ValueError("判分数组缺失")
    used_predictions, matched, waiting = set(), set(), set()
    errors = []

    def consume(row):
        ident = row.get("prediction_id")
        if ident not in predictions or ident in used_predictions or not row.get("reason", "").strip():
            raise ValueError("预测判分重复、编号无效或缺少依据")
        used_predictions.add(ident)
        return ident

    def error(kind, pred=None, expected=None, reason="", **extra):
        # 正文证据只写入隔离评分文件，绝不输出到控制台。
        errors.append({"error_type": kind, "project": answer.get("project"),
                       "prediction_id": pred, "answer_id": expected,
                       "prediction": predictions.get(pred), "expected": truth.get(expected),
                       "reason": reason, "cause": "未确认", **extra})

    for row in adjudication["matches"]:
        consume(row)
        ident = row.get("answer_id")
        if ident not in truth or ident in matched:
            raise ValueError("答案命中重复或编号无效")
        matched.add(ident)
    for row in adjudication["false_positives"]:
        ident = consume(row)
        error("false_positive", pred=ident, reason=row["reason"])
    for row in adjudication["duplicates"]:
        ident = consume(row)
        target = row.get("duplicate_of")
        if target == ident or target not in {m["prediction_id"] for m in adjudication["matches"]}:
            raise ValueError("重复项必须指向已正确命中的预测")
        error("duplicate", pred=ident, reason=row["reason"], duplicate_of=target)
    if used_predictions != set(predictions):
        raise ValueError("仍有预测未完成人工判分")
    seen_pending = set()
    for row in adjudication["pending_matches"]:
        ident, expected = row.get("pending_id"), row.get("answer_id")
        if ident not in pending or ident in seen_pending or expected not in truth or expected in waiting or expected in matched:
            raise ValueError("待核对应重复或编号无效")
        if not row.get("reason", "").strip():
            raise ValueError("待核对应缺少依据")
        seen_pending.add(ident)
        waiting.add(expected)
        error("pending_hit", expected=expected, reason=row["reason"], pending=pending[ident])
    missing = set(truth) - matched
    declared_missing = adjudication["false_negatives"]
    if len(set(declared_missing)) != len(declared_missing) or set(declared_missing) != missing:
        raise ValueError("漏报清单与未命中答案不一致")
    for ident in sorted(missing):
        error("false_negative", expected=ident, reason="真实差异未进入已确认差异清单",
              pending_hit=ident in waiting)
    tp, fp, fn = len(matched), len(predictions) - len(matched), len(missing)
    # 无预测时查准率没有分母，使用null；有真值但全部漏报时F1为0。
    precision = tp / (tp + fp) if tp + fp else None
    recall = tp / (tp + fn)
    f1 = 2 * tp / (2 * tp + fp + fn)
    return {"tp": tp, "fp": fp, "fn": fn, "precision": precision, "recall": recall,
            "f1": f1, "duplicates": len(adjudication["duplicates"]), "pending_hits": len(waiting),
            "pending_total": len(pending), "report_status": report["status"],
            "project": answer.get("project"), "scoring_basis": "人工核定对应；重复报告计入FP；待核命中计入FN"}, errors


def run(args):
    """先冻结输入摘要，再生成待判分文件或最终指标；任何未判分记录均阻止计分。"""
    trace, started = uuid4().hex[:12], monotonic()

    def log(message, event, **fields):
        level = "ERROR" if event.endswith(("rejected", "failed")) else "INFO"
        print(f"{message} | level={level} event={event} trace={trace} elapsed_ms={int((monotonic()-started)*1000)} "
              + " ".join(f"{k}={v}" for k, v in fields.items()), flush=True)

    stage = "校验输入"
    try:
        log("[步骤 1/3] 收到离线评分请求", "evaluation.received")
        # 独立目录防止覆盖人工判分或历史证据。
        if args.out.exists():
            raise ValueError("评分输出目录已存在，请使用新目录")
        report, answer = read_json(args.report), read_json(args.answer)
        validate_report(report)
        indexed(answer["expected_differences"])
        provenance = {"trace": trace, "report_sha256": digest(args.report), "answer_sha256": digest(args.answer)}
        if args.run:
            provenance["review_trace"] = read_json(args.run).get("trace")
        stage = "核定对应"
        if not args.adjudication:
            args.out.mkdir(parents=True)
            draft = {**provenance, "matches": [], "false_positives": [], "false_negatives": [],
                     "duplicates": [], "pending_matches": [],
                     "unreviewed_prediction_ids": [p["id"] for p in report["differences"]],
                     "available_answer_ids": [p["id"] for p in answer["expected_differences"]]}
            (args.out / "adjudication.draft.json").write_text(json.dumps(draft, ensure_ascii=False, indent=2), encoding="utf-8")
            log("[步骤 2/3 待人工核定] 已生成判分草稿，尚未计算指标", "evaluation.awaiting_adjudication")
            return 2
        adjudication = read_json(args.adjudication)
        for key in ("report_sha256", "answer_sha256"):
            if adjudication.get(key) != provenance[key]:
                raise ValueError("判分依据与当前文件摘要不一致，请重新生成草稿")
        if adjudication.get("unreviewed_prediction_ids"):
            raise ValueError("仍有未核定预测，完成判分后清空待核定编号")
        metrics, errors = score(report, answer, adjudication)
        log("[步骤 2/3 成功] 人工判分完整性校验通过", "evaluation.validated", tp=metrics["tp"], fp=metrics["fp"], fn=metrics["fn"])
        stage = "保存评分"
        args.out.mkdir(parents=True)
        metrics.update(provenance)
        metrics["adjudication_sha256"] = digest(args.adjudication)
        metrics["format"] = args.format
        (args.out / "metrics.json").write_text(json.dumps(metrics, ensure_ascii=False, indent=2), encoding="utf-8")
        for error in errors:
            error.update(provenance)
            error["format"] = args.format
        (args.out / "errors.jsonl").write_text("".join(json.dumps(e, ensure_ascii=False)+"\n" for e in errors), encoding="utf-8")
        lines = ["# 比对评分", "", "```json", json.dumps(metrics, ensure_ascii=False, indent=2), "```", "", "# 错误案例", ""]
        for i, error in enumerate(errors, 1):
            lines += [f"## 案例 {i}：{error['error_type']}", "", "```json", json.dumps(error, ensure_ascii=False, indent=2), "```", ""]
        (args.out / "review.md").write_text("\n".join(lines), encoding="utf-8")
        log("[步骤 3/3 成功] 指标与错误案例已保存", "evaluation.completed", errors=len(errors))
        return 0
    except (OSError, ValueError, KeyError, TypeError) as exc:
        # 只打印异常类型和位置，避免JSON错误或文件内容泄漏到日志。
        import traceback
        frames = traceback.extract_tb(exc.__traceback__)
        log(f"[评分失败] 停止于{stage}；请检查输入结构、文件摘要、编号对应和输出目录", "evaluation.rejected",
            error_type=type(exc).__name__, safe_stack="/".join(f"{Path(f.filename).name}:{f.lineno}:{f.name}" for f in frames))
        return 1

    except Exception as exc:
        import traceback
        frames = traceback.extract_tb(exc.__traceback__)
        log(f"[评分异常] 停止于{stage}；原因尚未确认，请按安全定位栈排查", "evaluation.failed",
            error_type=type(exc).__name__, safe_stack="/".join(f"{Path(f.filename).name}:{f.lineno}:{f.name}" for f in frames))
        return 1


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--answer", type=Path, required=True)
    parser.add_argument("--adjudication", type=Path)
    parser.add_argument("--run", type=Path, help="对应比对运行的run.json，仅记录trace")
    parser.add_argument("--format", choices=("docx", "doc", "pdf"))
    parser.add_argument("--out", type=Path, required=True)
    sys.exit(run(parser.parse_args()))
