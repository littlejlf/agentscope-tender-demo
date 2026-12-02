"""运行 AgentScope Python 工具，避免大量输出阻塞子进程。"""

import asyncio
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

from agentscope.tool import ToolResponse


async def execute_python_code(code: str, timeout: float = 300, **kwargs) -> ToolResponse:
    """执行 Python 代码并返回退出码、标准输出和标准错误。

    Args:
        code (str): 待执行的 Python 代码。
        timeout (float): 最长运行秒数，默认 300 秒。
    """
    with TemporaryDirectory() as directory:
        root = Path(directory)
        script = root / "tool.py"
        script.write_text(code, encoding="utf-8")
        env = {**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}
        # 输出直接写入临时文件，子进程无需等待管道被读取即可结束。
        with (root / "stdout").open("w+b") as stdout, (root / "stderr").open("w+b") as stderr:
            process = await asyncio.create_subprocess_exec(
                sys.executable, "-u", str(script), stdout=stdout, stderr=stderr, env=env,
            )
            timed_out = False
            try:
                await asyncio.wait_for(process.wait(), timeout=timeout)
            except TimeoutError:
                timed_out = True
            finally:
                # 超时或调用取消时回收进程，保留退出前已经写出的内容。
                if process.returncode is None:
                    try:
                        process.kill()
                    except ProcessLookupError:
                        pass
                    await process.wait()

            stdout.seek(0)
            stderr.seek(0)
            output = stdout.read().decode("utf-8", errors="replace")
            errors = stderr.read().decode("utf-8", errors="replace")
        code = process.returncode
        if timed_out:
            code = -1
            errors += f"\nTimeoutError: The code execution exceeded the timeout of {timeout} seconds."
        return ToolResponse(content=[{
            "type": "text",
            "text": f"<returncode>{code}</returncode><stdout>{output}</stdout><stderr>{errors}</stderr>",
        }])
