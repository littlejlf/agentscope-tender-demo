"""在已对齐的合同单元内校验下划线和已核实空栏的排除范围，并比对固定文字。"""

from argparse import ArgumentParser
from dataclasses import dataclass
from difflib import SequenceMatcher
import json
from pathlib import Path
import sys
from time import monotonic
from traceback import extract_tb
from uuid import uuid4


COMPONENTS = {"专用条款", "通用条款", "协议书", "附件"}


class InputError(ValueError):
    """携带不包含合同原文的校验说明。"""


@dataclass(frozen=True)
class Exclusion:
    template_range: tuple[int, int]
    contract_range: tuple[int, int] | None


def checked_range(entry, side, content):
    """按本侧原文验证字符区间和引文，防止上游修改造成坐标漂移。"""
    interval = entry.get(f"{side}_range")
    quote = entry.get(f"{side}_quote")
    if (
        not isinstance(interval, list)
        or len(interval) != 2
        or not all(type(position) is int for position in interval)
    ):
        raise InputError(f"{side} 范围必须是两个整数")
    start, end = interval
    if not 0 <= start <= end <= len(content):
        raise InputError(f"{side} 范围超出单元原文")
    if not isinstance(quote, str) or quote != content[start:end]:
        raise InputError(f"{side} 的引文回读不一致")
    return start, end


def ordered_ranges(current, previous):
    if previous is None:
        return True
    # 同一零长度位置的重复标记无法区分为独立字段。
    return previous[1] <= current[0] and not previous[0] == previous[1] == current[0] == current[1]


def validate_unit(unit, used_ids):
    """确认只有证据完整、双方配对且区间有序的字段进入比较。"""
    if not isinstance(unit, dict):
        raise InputError("单元须为 JSON 对象")
    identifier = unit.get("id")
    if not isinstance(identifier, str) or not identifier.strip() or identifier in used_ids:
        raise InputError("单元编号缺失或重复")
    used_ids.add(identifier)
    component = unit.get("component")
    if not isinstance(component, str) or component not in COMPONENTS:
        raise InputError("组成须使用四类合同名称之一")
    if "template" not in unit or "contract" not in unit:
        raise InputError("须显式声明 template 和 contract")
    template, contract = unit["template"], unit["contract"]
    if template is None and contract is None:
        raise InputError("双方原文不能同时缺失")
    if any(x is not None and not isinstance(x, str) for x in (template, contract)):
        raise InputError("双方原文须为字符串或 null")
    entries = unit.get("exclusions", [])
    if not isinstance(entries, list):
        raise InputError("排除范围须为数组")
    if entries and template is None:
        raise InputError("新增单元没有模板侧排除依据")

    exclusions = []
    seen = set()
    previous_template = previous_contract = None
    for index, entry in enumerate(entries, start=1):
        try:
            if not isinstance(entry, dict):
                raise InputError("排除范围须为 JSON 对象")
            slot_id = entry.get("id")
            evidence = entry.get("evidence")
            if not isinstance(slot_id, str) or not slot_id.strip() or slot_id in seen:
                raise InputError("排除编号缺失或重复")
            if not isinstance(evidence, str) or not evidence.strip():
                raise InputError("缺少已核实的模板来源证据")
            start_end = checked_range(entry, "template", template)
            # 确认整段删除时，仍可按模板证据从删除明细中排除已核实的模板范围。
            if contract is None:
                if "contract_range" not in entry or "contract_quote" not in entry or (
                    entry["contract_range"] is not None or entry["contract_quote"] is not None
                ):
                    raise InputError("删除单元的合同范围和引文须显式设置为 null")
                other_start_end = None
            else:
                other_start_end = checked_range(entry, "contract", contract)
            if not ordered_ranges(start_end, previous_template) or (
                other_start_end is not None
                and not ordered_ranges(other_start_end, previous_contract)
            ):
                raise InputError("排除范围重叠、顺序不一致或重复占位")
            seen.add(slot_id)
            exclusions.append(Exclusion(start_end, other_start_end))
            previous_template, previous_contract = start_end, other_start_end
        except InputError as error:
            raise InputError(f"第 {index} 个排除范围：{error}") from error
    return exclusions


def changes_between(template, contract, template_range, contract_range):
    """输出固定区间中实际出现的替换、删除或增加及原文坐标。"""
    ta, tb = template_range
    ca, cb = contract_range
    before, after = template[ta:tb], contract[ca:cb]
    matcher = SequenceMatcher(None, before, after, autojunk=False)
    changes = []
    for action, i, j, k, m in matcher.get_opcodes():
        if action == "equal":
            continue
        changes.append({
            "type": action,
            "template_range": [ta + i, ta + j],
            "contract_range": [ca + k, ca + m],
            "template_text": before[i:j],
            "contract_text": after[k:m],
        })
    return changes


def compare_unit(unit, exclusions):
    """配对排除范围是比较边界，固定内容的匹配不会跨越该边界。"""
    template, contract = unit["template"], unit["contract"]
    result = {name: unit[name] for name in ("id", "component", "template", "contract")}
    result["excluded_count"] = len(exclusions)
    if template is None:
        result["status"] = "added"
        result["changes"] = [{
            "type": "insert",
            "template_range": None,
            "contract_range": [0, len(contract)],
            "template_text": "",
            "contract_text": contract,
        }]
        return result

    if contract is None:
        cursor = 0
        changes = []
        end = Exclusion((len(template), len(template)), None)
        for item in [*exclusions, end]:
            start, stop = item.template_range
            if cursor < start:
                changes.append({
                    "type": "delete",
                    "template_range": [cursor, start],
                    "contract_range": None,
                    "template_text": template[cursor:start],
                    "contract_text": "",
                })
            cursor = stop
        result["status"] = "deleted" if changes else "unchanged"
        result["changes"] = changes
        return result

    changes = []
    template_at = contract_at = 0
    end = Exclusion((len(template), len(template)), (len(contract), len(contract)))
    for item in [*exclusions, end]:
        changes.extend(changes_between(
            template,
            contract,
            (template_at, item.template_range[0]),
            (contract_at, item.contract_range[0]),
        ))
        template_at = item.template_range[1]
        contract_at = item.contract_range[1]
    result["status"] = "modified" if changes else "unchanged"
    result["changes"] = changes
    return result


def write_result(path, payload):
    """独占创建结果路径，写入失败时撤销本次创建的文件。"""
    text = json.dumps(payload, ensure_ascii=False, indent=2)
    created = False
    try:
        with path.open("x", encoding="utf-8") as stream:
            created = True
            stream.write(text + "\n")
    except BaseException:
        if created:
            path.unlink(missing_ok=True)
        raise


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path, help="已对齐的 JSON 输入")
    parser.add_argument("output", type=Path, help="新的 JSON 结果路径")
    args = parser.parse_args()
    trace = uuid4().hex[:12]
    entered = monotonic()

    def log(stage, message, event, **fields):
        elapsed = round((monotonic() - entered) * 1000)
        values = " ".join(f"{k}={v}" for k, v in fields.items())
        print(f"[步骤 {stage}/3] {message} | event={event} trace={trace} elapsed_ms={elapsed} {values}".rstrip(),
              file=sys.stderr)

    stage = 1
    log(stage, "已接收比对输入，开始校验", "input.accepted")
    try:
        payload = json.loads(args.input.read_text(encoding="utf-8-sig"))
        units = payload.get("units") if isinstance(payload, dict) else None
        if not isinstance(units, list):
            raise InputError("输入须包含 units 数组")
        prepared = []
        ids = set()
        for index, unit in enumerate(units, start=1):
            try:
                prepared.append((unit, validate_unit(unit, ids)))
            except InputError as error:
                raise InputError(f"第 {index} 个单元：{error}") from error
        excluded_count = sum(len(ranges) for _, ranges in prepared)
        log(stage, "输入校验通过", "input.validated", units=len(units), exclusions=excluded_count)

        stage = 2
        results = [compare_unit(unit, ranges) for unit, ranges in prepared]
        changed_count = sum(row["status"] != "unchanged" for row in results)
        log(stage, "固定文字比对完成", "comparison.completed", changed=changed_count)
        stage = 3
        write_result(args.output, {
            "unit_count": len(results),
            "changed_count": changed_count,
            "excluded_count": excluded_count,
            "units": results,
        })
        log(stage, "结果已写入文件", "output.written", units=len(results))
    except InputError as error:
        log(stage, f"输入被拒绝。{error}，请核对原文和来源映射", "error", status="invalid_input")
        return 2
    except json.JSONDecodeError as error:
        log(stage, f"输入 JSON 格式错误，请核对第 {error.lineno} 行第 {error.colno} 列", "error",
            status="invalid_json")
        return 2
    except UnicodeError:
        log(stage, "输入内容无法按 UTF-8 解码，请核对文件编码", "error", status="invalid_encoding")
        return 2
    except FileExistsError:
        log(stage, "结果路径已存在，请选择新的输出路径", "error", status="output_exists")
        return 2
    except OSError as error:
        log(stage, "文件操作失败，请核对路径、访问权限及磁盘空间", "error", errno=error.errno)
        return 2
    except Exception as error:
        frames = "/".join(f"{frame.name}:{frame.lineno}" for frame in extract_tb(error.__traceback__))
        log(stage, "发生意外异常，请根据停止阶段与调用栈排查", "error",
            status=type(error).__name__, stack=frames)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
