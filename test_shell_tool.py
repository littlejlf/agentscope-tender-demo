"""验证 Shell 的输出采集、解码及超时收尾。"""

import asyncio
import os
from pathlib import Path
import shlex
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from execution_trace import tool_failure_code
from shell_tool import decode_output, execute_shell_command


def python_command(script, source):
    script.write_text(source, encoding='utf-8')
    arguments = [sys.executable, str(script)]
    return subprocess.list2cmdline(arguments) if os.name == 'nt' else shlex.join(arguments)


class ShellToolTests(unittest.IsolatedAsyncioTestCase):
    def test_bom_windows_encoding_and_unrecognized_bytes(self):
        self.assertEqual(decode_output('路径'.encode('utf-16'), ()), '路径')
        self.assertEqual(decode_output('path\\文件'.encode('utf-16-le'), ()), 'path\\文件')
        self.assertEqual(decode_output('新建文件夹'.encode('gbk'), ('cp936',)), '新建文件夹')
        self.assertEqual(decode_output(b'\xff', ()), '\ufffd')

    async def test_large_stdout_and_stderr_preserve_exit_code_and_chinese(self):
        with TemporaryDirectory() as tmp:
            command = python_command(Path(tmp)/'fixture.py', """import sys
sys.stdout.buffer.write(('新建目录\\n' * 28000).encode('gbk'))
sys.stderr.buffer.write(('错误详情\\n' * 24000).encode('gbk'))
sys.exit(7)
""")
            with patch('shell_tool.local_output_encodings', return_value=('cp936',)):
                result = await execute_shell_command(command, timeout=5)
        text = result.content[0]['text']
        self.assertEqual(text, '<returncode>7</returncode><stdout>' + '新建目录\n' * 28000 +
                         '</stdout><stderr>' + '错误详情\n' * 24000 + '</stderr>')

    async def test_timeout_preserves_partial_output_and_stops_child(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            marker = root/'child-still-running'
            command = python_command(root/'fixture.py', f"""import sys, time
from pathlib import Path
sys.stdout.buffer.write('中文路径'.encode('gbk'))
sys.stdout.buffer.flush()
time.sleep(2)
Path({str(marker)!r}).touch()
""")
            with patch('shell_tool.local_output_encodings', return_value=('cp936',)):
                result = await asyncio.wait_for(execute_shell_command(command, timeout=0.6), timeout=5)
            text = result.content[0]['text']
            self.assertIn('<stdout>中文路径</stdout>', text)
            self.assertEqual(tool_failure_code(text, -1), 'reported_timeout')
            self.assertNotIn('CleanupWarning:', text)
            await asyncio.sleep(1.6)
            self.assertFalse(marker.exists())

    async def test_cancellation_stops_started_child(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            started, finished = root/'started', root/'finished'
            command = python_command(root/'fixture.py', f"""import time
from pathlib import Path
Path({str(started)!r}).touch()
time.sleep(2)
Path({str(finished)!r}).touch()
""")
            task = asyncio.create_task(execute_shell_command(command))
            try:
                async with asyncio.timeout(3):
                    while not started.exists():
                        await asyncio.sleep(0.02)
            finally:
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await asyncio.wait_for(task, timeout=5)
            await asyncio.sleep(2)
            self.assertFalse(finished.exists())
