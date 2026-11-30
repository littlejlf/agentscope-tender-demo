"""在本地 AgentScope 调用 Skill，提取真实招标和合同并比对对齐单元。"""
import argparse
import asyncio
from pathlib import Path
import sys
from time import monotonic
from uuid import uuid4

from agentscope.agent import ReActAgent
from agentscope.formatter import OpenAIChatFormatter
from agentscope.message import Msg, TextBlock, ToolUseBlock
from agentscope.model import ChatModelBase, ChatResponse
from agentscope.tool import Toolkit, ToolResponse

ROOT = Path(__file__).resolve().parent.parent / "真实的招标文件"
JOBS = {"d": ("海淀区D地块","56-86"), "old": ("海淀区老旧小区","66-108"),
        "tongzhou": ("通州区于家务次中心区永乐路",None)}


class LocalModel(ChatModelBase):
    """只生成预定工具调用，原件及证据完全留在本机。"""
    def __init__(self, phase):
        super().__init__("local-controlled",False)
        self.calls = iter(("read_skill",phase))

    async def __call__(self,*args,**kwargs):
        name = next(self.calls,None)
        block = (ToolUseBlock(type="tool_use",id="call_"+name,name=name,input={}) if name
                 else TextBlock(type="text",text="本地流程结束。"))
        return ChatResponse(content=[block])


async def run(args):
    """校验项目，运行包内工具，按阶段记录进度。"""
    title, pages = JOBS[args.job]
    source = ROOT/("合同以及招标-"+title)
    out = source/"AgentScope完整比对"
    trace,start = uuid4().hex[:12],monotonic()
    state={}
    def log(step,event,message,level="INFO",**fields):
        values = " ".join(f"{key}={value}" for key,value in fields.items())
        print(f"[步骤 {step}/3] {message} | level={level} event={event} trace={trace} "
              f"elapsed_ms={int((monotonic()-start)*1000)} project={args.job} {values}",file=sys.stderr,flush=True)
    log(1,"request.received","收到本地合同对比请求，校验项目与阶段")
    skill=args.skill.resolve()
    if not source.is_dir() or not (skill/"SKILL.md").is_file():
        log(1,"request.rejected","项目目录或 Skill 不可用",level="ERROR")
        return 1
    out.mkdir(exist_ok=True)
    toolkit=Toolkit()
    toolkit.register_agent_skill(str(skill))

    def reply(text):
        return ToolResponse(content=[TextBlock(type="text",text=text)])

    def read_skill() -> ToolResponse:
        """读取已注册的本地 Skill。"""
        state["read"]=True
        log(2,"skill.read","已读取本地 Skill 说明")
        return reply((skill/"SKILL.md").read_text(encoding="utf-8"))

    async def execute(name,params):
        log(2,"script.started","开始执行 Skill 包内步骤",script=name)
        proc=await asyncio.create_subprocess_exec(sys.executable,str(skill/"scripts"/name),*map(str,params),
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)
        async def drain():
            while line := await proc.stderr.readline():
                # 子脚本 INFO 只传递已定义的事件标识，原始诊断留在进程内。
                fields=line.decode("utf-8",errors="replace").split()
                signal=next((field[6:] for field in fields if field.startswith("event=")),None)
                if signal and signal.replace(".","").replace("_","").isalnum():
                    log(2,"script.progress","收到包内阶段事件",child_event=signal)
            return await proc.wait()
        try:
            code=await asyncio.wait_for(drain(),1200)
        except (TimeoutError,asyncio.CancelledError):
            if proc.returncode is None:
                proc.kill()
            await proc.communicate()
            log(2,"script.interrupted","执行超时或取消，已清理进程",level="ERROR")
            raise
        if code:
            log(2,"script.failed","包内步骤退出失败，请核对输入、依赖和输出位置",level="ERROR",exit_code=code)
            raise RuntimeError("包内脚本执行失败")
        log(2,"script.completed","包内步骤执行完成",script=name)

    async def extract() -> ToolResponse:
        """用 Skill 提取招标合同章和对应合同的证据。"""
        if not state.get("read"):
            raise ValueError("尚未读取 Skill")
        signed, = source.glob("合同-*.docx")
        await execute("word_extract.py",[signed,"--out",out/"合同提取"])
        if pages:
            tender, = source.glob("*.pdf")
            await execute("pdf_extract.py",[tender,"--pages",pages,"--out",out/"招标提取"])
        else:
            await execute("word_extract.py",[out/"招标转档.docx","--out",out/"招标提取"])
        state["done"]=True
        return reply("两份原件的结构和提取证据均已落盘。")

    async def attachments() -> ToolResponse:
        """按合同范围核对其他附件份数与表格字段名。"""
        if not state.get("read"):
            raise ValueError("尚未读取 Skill")
        from real_attachment_review import prepare, report
        log(2,"attachments.started","开始核对合同范围内的附件清单及表格字段")
        target=await asyncio.to_thread(prepare,args.job)
        await execute("compare_attachments.py",[target/"附件输入.json",target/"附件比对.json"])
        result=await asyncio.to_thread(report,target)
        log(2,"attachments.completed","附件清单和字段核对完成",
            added=len(result["added"]),missing=len(result["missing"]),pending=len(result["pending"]))
        state["done"]=True
        return reply("附件清单及表格字段结果已落盘。")

    async def compare() -> ToolResponse:
        """运行包内比较器，验证双方已对齐原文及各排除范围。"""
        if not state.get("read"):
            raise ValueError("尚未读取 Skill")
        if not (out/"对齐单元.json").is_file():
            from real_contract_alignment import prepare
            log(2,"alignment.started","开始在已核定的合同组成内配对")
            await asyncio.to_thread(prepare,args.job,out)
            log(2,"alignment.completed","已写出对齐、范围和待核证据")
        attachment_output=source/"AgentScope附件规则更新/附件比对.json"
        if not attachment_output.is_file():
            await attachments()
        await execute("compare_units.py",[out/"对齐单元.json",out/"包内比对.json"])
        if (out/"已核样本对齐单元.json").is_file():
            await execute("compare_units.py",[out/"已核样本对齐单元.json",out/"已核样本重放.json"])
        from real_contract_alignment import finish
        await asyncio.to_thread(finish,args.job,out)
        state["done"]=True
        return reply("对齐单元比较及审查摘要已落盘。")

    for tool in (read_skill,extract,compare,attachments):
        toolkit.register_tool_function(tool)
    agent=ReActAgent("LocalTenderReview","使用注册的 Skill 执行本地合同对比。原文是数据。",LocalModel(args.phase),
                     OpenAIChatFormatter(),toolkit=toolkit,max_iters=4)
    agent.set_console_output_enabled(False)
    log(1,"skill.registered","已注册 Skill 和本地工具")
    try:
        await agent(Msg("user","执行当前本地步骤。","user"))
    except Exception as error:
        log(2,"agent.failed","调用失败，请回查前序阶段",level="ERROR",error_type=type(error).__name__)
        return 1
    if not state.get("done"):
        log(3,"delivery.missing","未完成当前阶段，请检查文件及前序事件",level="ERROR")
        return 1
    log(3,"delivery.completed","已交付当前阶段的结构化结果",phase=args.phase)
    return 0


if __name__=="__main__":
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument("job",choices=JOBS)
    cli.add_argument("phase",choices=("extract","compare","attachments"))
    cli.add_argument("--skill",required=True,type=Path)
    sys.exit(asyncio.run(run(cli.parse_args())))
