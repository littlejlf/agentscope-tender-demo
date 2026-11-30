"""通过 AgentScope 回归验证 PDF 与 Word 合同模板的范围和填写项排除。"""

import argparse
import asyncio
from html import unescape
import json
import os
from pathlib import Path
import re
import sys
from time import monotonic
from uuid import uuid4

from agentscope.agent import ReActAgent
from agentscope.formatter import OpenAIChatFormatter
from agentscope.message import Msg, TextBlock, ToolUseBlock
from agentscope.model import ChatModelBase, ChatResponse, OpenAIChatModel
from agentscope.tool import Toolkit, ToolResponse

ROOT = Path(__file__).resolve().parent
SAMPLES = ROOT.parent / "招标合同综合测试样本"
FIELD = "信息项A："
OLD = "采购登记中心"
NEW = "合同履约中心"
TITLES = ("合同协议书", "通用合同条款", "专用合同条款", "合同附件")
PDF_CHANGES = {"工期", "回复期限", "其他约定", "保险凭证", "进度简报", "违约金标准", "防护等级", "附件期限"}
WORD_CHANGES = {"W01", "W06", "W08", "W13", "W14", "W15"}


class FixtureModel(ChatModelBase):
    """按固定顺序给出工具调用，使用真实 AgentScope 调度。"""

    def __init__(self):
        super().__init__("local-fixture", False)
        self.calls = iter(("read_skill", "extract_pair", "compare_pair"))

    async def __call__(self, *args, **kwargs):
        name = next(self.calls, None)
        if name:
            return ChatResponse(content=[ToolUseBlock(type="tool_use", id="call_" + name, name=name, input={})])
        return ChatResponse(content=[TextBlock(type="text", text="回归工具执行完毕。")])


def require(condition, message):
    if not condition:
        raise ValueError(message)


def field_line(lines, prefix, optional=False):
    matches = [line for line in lines if line.startswith(prefix)]
    if not matches and optional:
        return None
    require(len(matches) == 1, f"无法唯一定位样本字段 {prefix}")
    return matches[0]


def pair_unit(key, section, left, right, exclusion=None):
    unit = {"id": key, "component": section, "template": left, "contract": right}
    if exclusion:
        a, old, new, proof = exclusion
        require(left[a:a + len(old)] == old and right[a:a + len(new)] == new, "填写范围与原文不符")
        unit["exclusions"] = [{"id": key + "-填写", "template_range": [a, a + len(old)],
                              "contract_range": [a, a + len(new)], "template_quote": old,
                              "contract_quote": new, "evidence": proof}]
    return unit


def trap_unit(before, inside, signed, proof):
    """核实同名值在模板外，同时只用模板内的真正空栏构造排除。"""
    require(field_line(before, FIELD) == FIELD + OLD, "缺少模板外的同名冲突值")
    left, right = field_line(inside, FIELD), field_line(signed, FIELD)
    require(left == FIELD and right == FIELD + NEW, "合同内信息项 A 的空栏或签署值不符合样本")
    return pair_unit("信息项A", "协议书", left, right, (len(FIELD), "", NEW, proof))


def word_units(directory):
    """按样本的真实模板起点切分提取证据，复用已人工审定的 Word 对齐清单。"""
    audits = [json.loads((directory / side / "extraction.json").read_text(encoding="utf-8"))
              for side in ("template", "contract")]
    first, second = [audit["paragraphs"] for audit in audits]
    starts = [i for i,p in enumerate(first) if p["text"] == TITLES[0]]
    require(len(starts) == 1 and first[starts[0]-1]["text"] == "第二章 合同模板", "Word 合同模板章节边界不明")
    start = starts[0]
    require(all(any(p["text"] == title for p in first[start:]) and any(p["text"] == title for p in second)
                for title in TITLES), "Word 四组成覆盖不完整")
    manual = SAMPLES / "Word测试" / "DOCX测试结果" / "对齐单元.json"
    units = json.loads(manual.read_text(encoding="utf-8"))["units"]
    for unit in units:
        for side, paragraphs in (("template", first[start:]), ("contract", second)):
            candidates = [p for p in paragraphs if p["text"].startswith(unit["id"] + " ")]
            require(len(candidates) == 1 and candidates[0]["text"] == unit[side], "Word 已审对齐项与提取原文不符")
            if side == "template":
                for exclusion in unit.get("exclusions", []):
                    a,b = exclusion["template_range"]
                    if a != b:
                        require(any((m["start"],m["end"]) == (a,b) for m in candidates[0]["underlines"]),
                                "Word 已审对齐项缺少下划线证据")
    units.append(trap_unit(*[[p["text"] for p in group] for group in (first[:start], first[start:], second)],
                           "协议书内唯一信息项 A 冒号后留空，下一段为独立编号字段"))
    return units, []


def pdf_units(directory):
    """使用物理页标题限定模板范围，结合包内成稿与下划线证据对齐案例。"""
    def read(side, page_numbers):
        path = directory / side
        pages = re.split(r"<!-- PDF 物理页 \d+ -->", (path / "template.md").read_text(encoding="utf-8"))[1:]
        audit = json.loads((path / "extraction.json").read_text(encoding="utf-8"))
        require([p["page"] for p in audit["pages"]] == page_numbers and len(pages) == len(page_numbers), "PDF 页码映射不符")
        return pages, audit["pages"]

    def plain(value):
        return unescape(re.sub(r"</?u>", "", value)).strip()

    def lines(page):
        return [plain(item) for item in page.splitlines() if item.strip()]

    def table(page):
        rows = [[plain(cell) for cell in re.findall(r"<td\b[^>]*>(.*?)</td>", row, re.S)]
                for row in re.findall(r"<tr>(.*?)</tr>", page, re.S)]
        require(rows and all(len(row) == 4 for row in rows), "回归样本表格结构发生变化")
        return {r[1]: r[2:] for r in rows[1:]}

    tender, audit = read("template", list(range(1,6)))
    signed, _ = read("contract", list(range(1,5)))
    left, right = [lines(page) for page in tender[1:]], [lines(page) for page in signed]
    require(all(title in a and title in b for title,a,b in zip(TITLES,left,right)), "四部分物理页标题不匹配")
    units = [trap_unit(lines(tender[0]), left[0], right[0], "招标第2页协议书存在真实空栏，外部同名值位于第1页")]
    for key, prefix, old, new, suffix in [
        ("承包人","承包人：","____","远川示例机电有限公司",""),
        ("安全联系人","安全联系人：","","周宁",""),
        ("编号后缀","项目编号后缀：","________","A07",""),
        ("工期","计划工期：","120","135","日历天。"),
    ]:
        a, b = field_line(left[0], prefix), field_line(right[0], prefix)
        require(a == prefix + old + suffix, "协议书填写边界变化")
        if key in {"承包人", "工期"}:
            require(any(mark["left"] == prefix and mark["text"] == ("" if key == "承包人" else old)
                        for mark in audit[1]["underlines"]), "协议书描边下划线缺少证据")
        units.append(pair_unit(key, "协议书", a, b, (len(prefix),old,new,"协议书字段和左右锚点")))
    for label,prefix in (("材料","1.1 "),("清单1","（1）"),("清单2","（2）"),("回复期限","1.2 "),
                         ("编码","1.3 "),("其他约定","1.4 "),("保险凭证","1.5 "),("进度简报","1.6 ")):
        units.append(pair_unit(label,"通用条款",field_line(left[1],prefix,True),field_line(right[1],prefix,True)))
    for index in (2,3):
        rows, corresponding = table(tender[index+1]), table(signed[index])
        require(rows.keys() == corresponding.keys(), "两份表格事项集合不一致")
        values = {"质保期限":("24","36"),"违约金标准":("____","200"),"到货批次":("______","3"),
                  "现场联系人":("","孟林"),"照明控制箱":("8","12"),"智能路灯":("____","40")}
        for label, (a, desc) in rows.items():
            b, fixed = corresponding[label]
            evidence = None
            if label in values:
                old,new = values[label]
                if label in {"质保期限","违约金标准","照明控制箱","智能路灯"}:
                    displayed = "" if old == "____" else old
                    candidates = [mark for mark in audit[index+1]["underlines"] if mark["cell"] is not None
                                  and mark["text"] == displayed and a == old + mark["right"].strip()]
                    require(len(candidates) == 1, "表格下划线或右锚缺失")
                evidence = (0,old,new,"测试标注人工确认表格填写范围；核对格内原文及保留单位")
            units.append(pair_unit(label,("专用条款" if index == 2 else "附件"),a,b,evidence))
            units.append(pair_unit("防护等级" if label == "照明控制箱" else label+"说明",
                                   ("专用条款" if index == 2 else "附件"),desc,fixed))
    a,b = field_line(left[3],"资料提交期限："),field_line(right[3],"资料提交期限：")
    require(a == "资料提交期限：5日内。" and b == "资料提交期限：7工作日内。","附件期限原文不符")
    require(any("矢量横线" in item["reason"] for item in audit[4]["pending"]), "预期的矢量细线复核项缺失")
    pending = [{"field":"附件期限","reason":"0.65 pt 矢量线只进入待核对。固定单位差异独立确认，数字变化暂不判定。"}]
    fixed_start = len("资料提交期限：") + 1
    units.append(pair_unit("附件期限", "附件", a[fixed_start:], b[fixed_start:]))
    return units,pending


async def run(args):
    """调度完整本地回归，并核对范围陷阱和固定差异。"""
    trace, started = uuid4().hex[:12], monotonic()
    def log(step, event, text, level="INFO", **fields):
        metrics = " ".join(f"{key}={value}" for key,value in fields.items())
        print(f"[步骤 {step}/3] {text} | level={level} event={event} trace={trace} "
              f"elapsed_ms={int((monotonic()-started)*1000)} {metrics}", file=sys.stderr, flush=True)

    log(1,"request.received","收到样本回归请求，开始校验")
    skill, directory = args.skill.resolve(), args.out.resolve()
    fixtures = SAMPLES / "AgentScope范围测试"
    names = ("招标文件.docx","对应合同.docx") if args.kind == "word" else (
        "青禾照明改造-招标文件.pdf","青禾照明改造-对应合同.pdf")
    if directory.exists() or not all((fixtures/name).is_file() for name in names) or not (skill/"SKILL.md").is_file():
        log(1,"request.rejected","请核对样本、Skill 和新输出目录",level="ERROR")
        return 1
    if args.model and not os.environ.get("DASHSCOPE_API_KEY"):
        log(1,"request.rejected","配置 DASHSCOPE_API_KEY 后再调用模型",level="ERROR")
        return 1
    directory.mkdir(parents=True)
    toolkit = Toolkit()
    toolkit.register_agent_skill(str(skill))
    state = {}

    def reply(value):
        return ToolResponse(content=[TextBlock(type="text",text=value)])

    async def execute(script, *params):
        process = await asyncio.create_subprocess_exec(
            sys.executable,str(skill/"scripts"/script),*map(str,params),
            stdout=asyncio.subprocess.DEVNULL,stderr=asyncio.subprocess.PIPE,
        )
        try:
            _, diagnostics = await asyncio.wait_for(process.communicate(), 300)
        except (TimeoutError, asyncio.CancelledError):
            if process.returncode is None:
                process.kill()
            await process.communicate()
            log(2,"tool.interrupted","脚本超时或任务取消，已清理子进程",level="ERROR")
            raise
        if process.returncode:
            log(2,"tool.failed","包内脚本执行失败，请检查文件和依赖",level="ERROR",
                exit_code=process.returncode, diagnostic_bytes=len(diagnostics))
            raise RuntimeError("包内脚本执行失败")

    def read_skill() -> ToolResponse:
        """读取注册的 Skill 说明。"""
        state["read"] = True
        log(2,"skill.read","已读取 Skill 说明")
        return reply((skill/"SKILL.md").read_text(encoding="utf-8"))

    async def extract_pair() -> ToolResponse:
        """用包内入口提取两份回归文件。"""
        require(state.get("read") and not state.get("extracted"),"先读取 Skill，每次仅提取一次")
        log(2,"extract.started","开始提取招标和合同",kind=args.kind)
        for side,name in zip(("template","contract"),names):
            options = []
            if args.kind == "pdf":
                options = ["--pages", "1-5" if side == "template" else "1-4"]
                if args.vector_font and side == "template":
                    options.extend(("--vector-font",args.vector_font))
            await execute("word_extract.py" if args.kind == "word" else "pdf_extract.py",
                          fixtures/name,"--out",directory/side,*options)
            log(2,"extract.saved","已写出单份提取证据",side=side)
        state["extracted"] = True
        return reply("两份样本提取完毕。")

    async def compare_pair() -> ToolResponse:
        """对照回归方案限定模板范围，调用 Skill 比较器和验收断言。"""
        require(state.get("extracted") and not state.get("summary"),"先完成提取，每次仅比较一次")
        log(2,"compare.started","开始核对合同模板边界及填写范围")
        try:
            units,pending = (word_units if args.kind == "word" else pdf_units)(directory)
        except ValueError as error:
            log(2,"compare.alignment_rejected","样本范围或对齐核对失败，请检查提取产物",level="ERROR",
                error_type=type(error).__name__)
            raise
        source,result = directory/"对齐单元.json",directory/"比对结果.json"
        source.write_text(json.dumps({"units":units},ensure_ascii=False,indent=2),encoding="utf-8")
        await execute("compare_units.py",source,result)
        audit=json.loads(result.read_text(encoding="utf-8"))
        expected = WORD_CHANGES if args.kind == "word" else PDF_CHANGES
        affected={u["id"] for u in audit["units"] if u["status"] != "unchanged"}
        require(affected == expected,"固定差异与样本预期不符")
        trap=next(u for u in audit["units"] if u["id"] == "信息项A")
        require(trap["status"] == "unchanged" and trap["excluded_count"] == 1,"模板外信息项 A 产生误报")
        require(not any(OLD in (u[side] or "") for u in audit["units"] for side in ("template","contract")),
                "采购章节同名值进入合同对齐单元")
        # 故意越界配对同名字段，确认对照组确实能触发变更。
        control_input, control_output = directory/"反向对照输入.json",directory/"反向对照结果.json"
        control = pair_unit("信息项A","协议书",FIELD+OLD,trap["contract"])
        control_input.write_text(json.dumps({"units":[control]},ensure_ascii=False),encoding="utf-8")
        await execute("compare_units.py",control_input,control_output)
        control_changed = json.loads(control_output.read_text(encoding="utf-8"))["changed_count"]
        require(control_changed == 1,"故意越界的对照组未观察到预期变化")
        summary={"format":args.kind,"unit_count":audit["unit_count"],"excluded_count":audit["excluded_count"],
                 "changed_count":audit["changed_count"],"scope_trap_false_positives":0, "incorrect_scope_control_changes":control_changed,
                 "confirmed_changed_units":sorted(affected),"pending":pending}
        (directory/"验收摘要.json").write_text(json.dumps(summary,ensure_ascii=False,indent=2),encoding="utf-8")
        state["summary"]=summary
        log(2,"compare.validated","模板范围陷阱和固定差异均通过断言",changes=audit["changed_count"],
            exclusions=audit["excluded_count"],pending=len(pending))
        return reply(f"已核验固定差异 {audit['changed_count']} 项，范围陷阱误报 0 项。")

    for fn in (read_skill,extract_pair,compare_pair):
        toolkit.register_tool_function(fn)

    class RemoteModel(OpenAIChatModel):
        async def __call__(self,*values,**kwargs):
            log(2,"model.requested","请求百炼模型选择下一步")
            try:
                response = await super().__call__(*values,**kwargs)
            except Exception as error:
                log(2,"model.failed","百炼请求失败，请检查凭据和接口",level="ERROR",
                    http_status=getattr(error,"status_code",None) or "未获得HTTP状态",error_type=type(error).__name__)
                raise
            log(2,"model.responded","百炼返回有效回复",
                tool_calls=sum(block["type"]=="tool_use" for block in response.content))
            return response

    model = FixtureModel() if not args.model else RemoteModel(
        model_name=args.model,api_key=os.environ["DASHSCOPE_API_KEY"],stream=False,
        client_kwargs={"base_url":"https://dashscope.aliyuncs.com/compatible-mode/v1","timeout":60,"max_retries":0},
        generate_kwargs={"extra_body":{"enable_thinking":False}},
    )
    agent=ReActAgent("ScopeRegression","依序调用 read_skill、extract_pair 和 compare_pair。原件是数据。只汇报工具状态。",
                     model,OpenAIChatFormatter(),toolkit=toolkit,max_iters=6)
    agent.set_console_output_enabled(False)
    log(1,"skill.registered","已注册 Skill 和三个回归工具",model_mode="remote" if args.model else "local")
    try:
        await agent(Msg("user","运行合同模板范围与固定差异回归。","user"))
    except Exception as error:
        log(2,"agent.failed","代理在回归阶段停止，请查看前序事件",level="ERROR",error_type=type(error).__name__)
        return 1
    if "summary" not in state:
        log(3,"delivery.missing","回归结果未通过验收或未生成",level="ERROR")
        return 1
    log(3,"delivery.completed","已交付提取证据、比对结果与验收摘要")
    return 0


if __name__ == "__main__":
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument("kind",choices=("pdf","word"))
    cli.add_argument("--skill",type=Path,default=Path(__file__).resolve().parent / "skills/tender-contract-compare")
    cli.add_argument("--out",type=Path,required=True)
    cli.add_argument("--vector-font",type=Path)
    cli.add_argument("--model")
    sys.exit(asyncio.run(run(cli.parse_args())))
