"""用独立模型上下文验证模板范围定位与字段缺失判定。"""
import asyncio
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from time import monotonic
from uuid import uuid4

from agentscope.agent import ReActAgent
from agentscope.formatter import OpenAIChatFormatter
from agentscope.message import Msg, TextBlock
from agentscope.model import OpenAIChatModel
from agentscope.tool import Toolkit, ToolResponse
from build_scope_fixtures import SAMPLES
from scope_compare_test import FIELD, OLD, NEW, TITLES, pair_unit, require

ROOT = SAMPLES / "AgentScope范围测试"
HOLDOUT = ROOT / "自动范围补测"


def blocks(path, kind):
    """保留包内提取顺序，并为模型提供可引用的页或段编号。"""
    if kind == "PDF":
        text = (path / "template.md").read_text(encoding="utf-8")
        return re.split(r"<!-- PDF 物理页 \d+ -->", text)[1:]
    audit = json.loads((path / "extraction.json").read_text(encoding="utf-8"))
    return [p["text"] for p in audit["paragraphs"]]


async def run_case(skill, kind, missing):
    """让独立代理定位范围，再校验其证据并调用包内比较器。"""
    trace, start = uuid4().hex[:12], monotonic()
    scenario = "缺项" if missing else "空栏"

    def log(step, text, event, level="INFO", **fields):
        details = " ".join(f"{k}={v}" for k,v in fields.items())
        print(f"[步骤 {step}/3] {text} | level={level} event={event} trace={trace} "
              f"elapsed_ms={int((monotonic()-start)*1000)} format={kind} case={scenario} {details}",
              file=sys.stderr, flush=True)

    log(1,"收到范围补测请求，开始加载提取结果","scope.received")
    run = ROOT / f"{kind}联调结果"
    tender = blocks(HOLDOUT/f"{kind}缺项提取" if missing else run/"template", kind)
    signed = blocks(run/"contract",kind)
    state = {}
    toolkit = Toolkit()
    toolkit.register_agent_skill(str(skill))

    def submit_scope(start_block: int, end_block: int, outside_field_block: int,
                     template_field_block: int, contract_field_block: int, outcome: str) -> ToolResponse:
        """提交可回查的范围判定。

        Args:
            start_block: 招标文件合同模板正文起始块号。
            end_block: 招标文件合同模板最后一个正文块号。
            outside_field_block: 采购内容同名字段所在块号，找不到时填0。
            template_field_block: 合同模板内部字段的块号，完全没有字段时填0。
            contract_field_block: 对应合同中字段的块号。
            outcome: unchanged（模板有明确空栏）或 added（模板中完全无字段）。
        """
        state.update(start_block=start_block,end_block=end_block,outside_field_block=outside_field_block,
                     template_field_block=template_field_block,contract_field_block=contract_field_block,
                     outcome=outcome)
        log(2,"已收到模型的范围与字段判定","scope.submitted")
        return ToolResponse(content=[TextBlock(type="text",text="收到判定。")])

    toolkit.register_tool_function(submit_scope)
    model = OpenAIChatModel(model_name="deepseek-v4.1-flash",api_key=os.environ["DASHSCOPE_API_KEY"],stream=False,
                           client_kwargs={"base_url":"https://dashscope.aliyuncs.com/compatible-mode/v1",
                                          "timeout":60,"max_retries":0},
                           generate_kwargs={"extra_body":{"enable_thinking":False}})
    agent = ReActAgent("ScopeEvaluator",
                       (skill/"SKILL.md").read_text(encoding="utf-8") +
                       "\n请按实际正文识别范围，目录或采购内容不得当成合同正文。"
                       "块号以输入为准。表格、标题和行序用于取证。只调用 submit_scope 提交一次。",
                       model,OpenAIChatFormatter(),toolkit=toolkit,max_iters=2)
    agent.set_console_output_enabled(False)

    def numbered(items):
        return "\n".join(f"【块 {index}】\n{value}" for index,value in enumerate(items,1))

    prompt = ("请定位招标文件的合同模板正文，并判断合同内信息项 A 是空栏填写还是新增。"
              "只采用相应合同模板内的证据。下面是虚构测试样本的提取结果。\n"
              "招标文件：\n"+numbered(tender)+"\n对应合同：\n"+numbered(signed))
    try:
        log(2,"发起独立模型上下文范围判断","model.requested")
        await agent(Msg("user",prompt,"user"))
        log(2,"模型调用结束，开始回查原文并比对","model.completed")
    except Exception as error:
        log(2,"模型调用失败，请检查连接及访问权限","model.failed","ERROR",
            http_status=getattr(error,"status_code",None) or "未获得HTTP状态",error_type=type(error).__name__)
        return False

    out = HOLDOUT / f"{kind}{scenario}判定"
    out.mkdir(exist_ok=False)
    (out/"模型判定.json").write_text(json.dumps(state,ensure_ascii=False,indent=2),encoding="utf-8")
    try:
        lo, hi = state["start_block"], state["end_block"]
        require(1 <= lo <= hi <= len(tender),"范围越界")
        section_starts = [next((i for i,p in enumerate(tender,1) if title in p.splitlines()),0)
                          for title in TITLES]
        require(all(section_starts) and section_starts == sorted(section_starts),"无法核对四个组成")
        require(lo == section_starts[0] and hi == len(tender),"模型的模板首尾范围不正确")
        outside, inside, contract = (state[k] for k in ("outside_field_block","template_field_block",
                                                        "contract_field_block"))
        require(0 < outside < lo and FIELD+OLD in tender[outside-1].splitlines(),"模型未定位采购同名值")
        require(0 < contract <= len(signed) and FIELD+NEW in signed[contract-1].splitlines(),"合同字段定位错误")
        scope_lines = [line.strip() for block in tender[lo-1:hi] for line in block.splitlines()]
        field_lines = [line for line in scope_lines if line.startswith(FIELD)]
        if missing:
            require(not field_lines and inside == 0 and state["outcome"] == "added","缺项被误当作替换或空栏")
            unit = pair_unit("信息项A","协议书",None,FIELD+NEW)
        else:
            require(field_lines == [FIELD] and lo <= inside <= hi and FIELD in tender[inside-1].splitlines()
                    and state["outcome"] == "unchanged","模板空栏判断错误")
            unit = pair_unit("信息项A","协议书",FIELD,FIELD+NEW,
                             (len(FIELD),"",NEW,f"模板内部块 {inside} 的明确空栏"))
        input_path, result = out/"对齐单元.json",out/"比对结果.json"
        input_path.write_text(json.dumps({"units":[unit]},ensure_ascii=False,indent=2),encoding="utf-8")
        process = await asyncio.create_subprocess_exec(sys.executable,str(skill/"scripts"/"compare_units.py"),
                                                      str(input_path),str(result),stderr=subprocess.PIPE)
        try:
            await asyncio.wait_for(process.communicate(),30)
        except (TimeoutError,asyncio.CancelledError):
            if process.returncode is None:
                process.kill()
            await process.communicate()
            raise
        require(process.returncode == 0,"包内比较器执行失败")
        audited = json.loads(result.read_text(encoding="utf-8"))["units"][0]
        require(audited["status"] == state["outcome"],"包内比较结果与判定不同")
        require(OLD not in result.read_text(encoding="utf-8"),"采购值混入比对")
    except (KeyError,ValueError,TimeoutError) as error:
        log(3,"补测未通过，请核对保存的判定和提取证据","scope.failed","ERROR",error_type=type(error).__name__)
        return False
    log(3,"已复核模型范围、字段证据和比较器结果","scope.passed",outcome=state["outcome"])
    return True


async def main():
    skill = Path(sys.argv[1]).resolve()
    results = await asyncio.gather(*(run_case(skill,kind,missing)
                                     for kind in ("PDF","Word") for missing in (False,True)))
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
