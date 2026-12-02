"""执行 Shell 命令并采集输出，兼容 Windows 本地编码。"""

import asyncio
from codecs import BOM_UTF16_BE, BOM_UTF16_LE, BOM_UTF32_BE, BOM_UTF32_LE
import locale
import os
import signal
from tempfile import TemporaryFile

from agentscope.tool import ToolResponse

from execution_trace import DEFAULT_SHELL_TIMEOUT_SECONDS


def local_output_encodings():
    """优先使用 Windows 当前控制台代码页，其次使用系统 OEM 和 ANSI 代码页。"""
    if os.name != "nt":
        return (locale.getpreferredencoding(False),)
    from ctypes import windll

    kernel = windll.kernel32
    return tuple(f"cp{number}" for number in
                 (kernel.GetConsoleOutputCP(), kernel.GetOEMCP(), kernel.GetACP()) if number)


def decode_output(data, local_encodings):
    """按输出标记或本地编码解码，部分字节损坏时仍能交付执行状态。"""
    if data.startswith((BOM_UTF32_BE, BOM_UTF32_LE)):
        return data.decode("utf-32", errors="replace")
    if data.startswith((BOM_UTF16_BE, BOM_UTF16_LE)):
        return data.decode("utf-16", errors="replace")

    # cmd /u 在重定向时可能输出无 BOM 的 UTF-16LE。ASCII 路径和命令提示会留下交替的空字节。
    sample = data[:1024]
    odd_nulls = sample[1::2].count(0)
    even_nulls = sample[::2].count(0)
    if odd_nulls + even_nulls > len(sample) // 8 and odd_nulls != even_nulls:
        encoding = "utf-16-le" if odd_nulls > even_nulls else "utf-16-be"
        try:
            return data.decode(encoding)
        except UnicodeError:
            pass
    for encoding in dict.fromkeys(("utf-8-sig", *local_encodings)):
        try:
            return data.decode(encoding)
        except (LookupError, UnicodeError):
            continue
    return data.decode("utf-8", errors="replace")


async def stop_shell(process):
    """超时或取消时回收本次启动的进程树及 Shell。"""
    if process.returncode is not None:
        return True
    if os.name == "nt":
        # 在父进程仍存活时要求 Windows 回收它的子进程，避免遗留程序继续占用输出文件。
        from subprocess import CREATE_NO_WINDOW

        taskkill = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "taskkill.exe")
        try:
            cleanup = await asyncio.create_subprocess_exec(
                taskkill, "/PID", str(process.pid), "/T", "/F",
                stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
                creationflags=CREATE_NO_WINDOW,
            )
        except OSError:
            tree_stopped = False
        else:
            try:
                tree_stopped = await asyncio.wait_for(cleanup.wait(), timeout=3) == 0
            except TimeoutError:
                if cleanup.returncode is None:
                    try:
                        cleanup.kill()
                    except ProcessLookupError:
                        pass
                    await cleanup.wait()
                tree_stopped = False
    else:
        try:
            os.killpg(process.pid, signal.SIGKILL)
            tree_stopped = True
        except ProcessLookupError:
            tree_stopped = process.returncode is not None
    if process.returncode is None:
        try:
            process.kill()
        except ProcessLookupError:
            pass
    await process.wait()
    return tree_stopped


async def execute_shell_command(command: str, timeout: float = DEFAULT_SHELL_TIMEOUT_SECONDS) -> ToolResponse:
    """执行 Shell 命令，返回退出码、标准输出与标准错误。

    Args:
        command (str): 要执行的 Shell 命令。
        timeout (float): 最长等待秒数，默认 100 秒。
    """
    process_options = {} if os.name == "nt" else {"start_new_session": True}
    # 用临时文件采集输出，Shell 运行期间不会因为宿主等待退出而填满输出管道。
    with TemporaryFile() as stdout, TemporaryFile() as stderr:
        process = await asyncio.create_subprocess_shell(
            command, stdout=stdout, stderr=stderr, **process_options,
        )
        timed_out, tree_stopped = False, True
        try:
            await asyncio.wait_for(process.wait(), timeout=timeout)
        except TimeoutError:
            timed_out = True
        finally:
            if process.returncode is None:
                tree_stopped = await stop_shell(process)

        stdout.seek(0)
        stderr.seek(0)
        encodings = local_output_encodings()
        output = decode_output(stdout.read(), encodings)
        errors = decode_output(stderr.read(), encodings)

    code = process.returncode
    if timed_out:
        code = -1
        errors += f"\nTimeoutError: The command execution exceeded the timeout of {timeout} seconds."
        if not tree_stopped:
            errors += "\nCleanupWarning: The shell exited, but descendant cleanup could not be confirmed."
    return ToolResponse(content=[{
        "type": "text",
        "text": f"<returncode>{code}</returncode><stdout>{output}</stdout><stderr>{errors}</stderr>",
    }])
