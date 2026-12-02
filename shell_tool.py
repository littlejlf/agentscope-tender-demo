"""为 AgentScope Shell 工具设置本项目的默认时限。"""

from agentscope.tool import ToolResponse, execute_shell_command as sdk_execute_shell_command

from execution_trace import DEFAULT_SHELL_TIMEOUT_SECONDS


async def execute_shell_command(command: str, timeout: float = DEFAULT_SHELL_TIMEOUT_SECONDS) -> ToolResponse:
    """执行 Shell 命令，返回退出码、标准输出与标准错误。

    Args:
        command (str): 要执行的 Shell 命令。
        timeout (float): 最长等待秒数，默认 100 秒。
    """
    return await sdk_execute_shell_command(command=command, timeout=timeout)
