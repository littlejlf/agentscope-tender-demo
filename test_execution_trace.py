"""用 SDK 文件工具和受控模型响应验证调用关联及脱敏。"""

import asyncio
from contextlib import redirect_stderr
import io
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import autonomous_compare
from execution_trace import child_timings, current_stage, tool_metadata, trace_stage, tool_failure_code
from structured_workflow import empty_report


class ExecutionTraceTests(unittest.TestCase):
    def test_metadata_keeps_only_known_labels(self):
        self.assertEqual(tool_metadata('execute_python_code', {'code': 'args = ["/private/review_materials.py", "--search", "secret"]'}),
                         {'script_hints': 'review_materials.py', 'operation_hint': 'materials.search', 'tool_timeout_ms': 300000})
        self.assertEqual(tool_metadata('view_text_file', {'file_path': r'C:\private\秘密.docx'}),
                         {'file_label': 'other_file', 'read_scope': 'whole_file'})
        child = ('<stderr>[步骤 1/1] 原文禁止进入日志 | level=INFO event=materials.searched '
                 'trace=0123456789ab elapsed_ms=42 query=secret</stderr>')
        self.assertEqual(list(child_timings(child)), [{'child_event': 'materials.searched', 'child_level': 'INFO',
                                                     'child_trace': '0123456789ab', 'child_elapsed_ms': 42}])

    def test_shell_default_timeout_matches_tool_trace(self):
        from agentscope.tool import ToolResponse
        from unittest.mock import AsyncMock
        from shell_tool import execute_shell_command

        result = ToolResponse(content=[])
        with patch('shell_tool.sdk_execute_shell_command', new=AsyncMock(return_value=result)) as sdk:
            self.assertIs(asyncio.run(execute_shell_command('dir')), result)
            sdk.assert_awaited_once_with(command='dir', timeout=100)
            self.assertEqual(tool_metadata('execute_shell_command', {'command': 'dir'})['tool_timeout_ms'], 100000)
            asyncio.run(execute_shell_command('dir', timeout=15))
            sdk.assert_awaited_with(command='dir', timeout=15)
            self.assertEqual(tool_metadata('execute_shell_command',
                                           {'command': 'dir', 'timeout': 15})['tool_timeout_ms'], 15000)

    def test_failure_details_use_safe_categories_and_distinguish_deadline(self):
        from agentscope.tool import ToolResponse

        prefix = '<returncode>-1</returncode><stdout>private-output</stdout><stderr>'
        timeout_text = prefix + 'TimeoutError: The command execution exceeded the timeout of 1 seconds.</stderr>'
        self.assertEqual(tool_failure_code(timeout_text, -1), 'reported_timeout')
        self.assertEqual(tool_failure_code(prefix + 'private failure</stderr>', 1), 'nonzero_exit')
        self.assertIsNone(tool_failure_code('Error: private output', 0))
        records = []

        async def execute_shell_command(command: str, timeout: float = 300) -> ToolResponse:
            """返回受控的 SDK 结果。"""
            await asyncio.sleep(0.03)
            if 'decode' in command:
                raise UnicodeDecodeError('utf-8', b'\xff', 0, 1, 'private-error')
            return ToolResponse(content=[{'type': 'text', 'text': timeout_text}])

        async def run(snapshot):
            with patch.object(autonomous_compare, 'execute_shell_command', execute_shell_command):
                toolkit = autonomous_compare.builtin_toolkit(skill, log, snapshot=snapshot)
                for command in ('python private-script decode > private-file fixture-key', 'type private-file'):
                    call = {'type': 'tool_use', 'id': 'fixture', 'name': 'execute_shell_command',
                            'input': {'command': command, 'timeout': 0.01}}
                    async for _ in await toolkit.call_tool_function(call):
                        pass

        skill = Path(__file__).resolve().parent / 'skills/tender-contract-compare'
        from context_snapshot import ContextSnapshot

        def log(*args, **fields):
            records.append((args, fields))

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            asyncio.run(run(ContextSnapshot(root / 'debug-context', 'fixture-key', log)))
            events = {args[2]: fields for args, fields in records if args[2] != 'tool.started'}
            snapshot_ref = events['tool.failed']['snapshot_ref']
            request = json.loads((root / (snapshot_ref + '-request.json')).read_text(encoding='utf-8'))
            self.assertEqual(request['call']['input']['command'],
                             'python private-script decode > private-file [REDACTED]')
        failure = events['tool.failed']
        self.assertEqual(failure['failure_code'], 'output_decode_error')
        self.assertTrue(failure['deadline_reached'])
        self.assertEqual(failure['tool_timeout_ms'], 10)
        self.assertEqual(failure['shell_hints'], 'python')
        self.assertTrue(failure['shell_redirect_hint'])
        self.assertEqual(events['tool.timeout']['failure_code'], 'reported_timeout')
        self.assertNotIn('private-', repr(records))
        self.assertNotIn('fixture-key', repr(records))

    def test_stage_timing_tracks_success_tool_link_and_timeout_without_payloads(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / 'test-private.txt'
            source.write_text('private-contract-text', encoding='utf-8')
            args = SimpleNamespace(template=source, contract=source, out=root / 'out',
                                   skill=Path(__file__).resolve().parent / 'skills/tender-contract-compare',
                                   max_iters=1, timeout=10, debug_snapshot=True, model='fixture-model', base_url='https://example.invalid')
            usage = SimpleNamespace(input_tokens=10, output_tokens=5)

            class Model:
                def __init__(self, **_):
                    async def close():
                        pass
                    self.client = SimpleNamespace(close=close)

                async def __call__(self, messages, tools=None):
                    if tools is None:
                        raise TimeoutError('private-api-error')
                    call = {'type': 'tool_use', 'id': 'private-upstream-id', 'name': 'view_text_file',
                            'input': {'file_path': str(source)}}
                    return SimpleNamespace(content=[call], usage=usage)

            class Agent:
                def __init__(self, model, toolkit, **_):
                    self.model = model
                    self.toolkit = toolkit

                def set_console_output_enabled(self, *_):
                    pass

                async def __call__(self, *_):
                    result = await self.model([{'role': 'user', 'content': 'private-prompt private-api-key'}], tools=[])
                    async for _ in await self.toolkit.call_tool_function(result.content[0]):
                        pass
                    # 验证模型超时日志保留可读报告，同时不回显异常中的上游内容。
                    (args.out / 'comparison.json').write_text(json.dumps(empty_report()), encoding='utf-8')
                    try:
                        await self.model(messages=[], tools=None, _trace_purpose='format_repair')
                    except TimeoutError:
                        pass
                    return SimpleNamespace(to_dict=lambda: {})

            console = io.StringIO()
            with (patch.object(autonomous_compare, 'get_api_key', return_value='private-api-key'),
                  patch.object(autonomous_compare, 'OpenAIChatModel', Model),
                  patch.object(autonomous_compare, 'ReActAgent', Agent), redirect_stderr(console)):
                self.assertEqual(asyncio.run(autonomous_compare.run(args)), 0)

            trace_text = (args.out / 'execution-trace.jsonl').read_text(encoding='utf-8')
            events = {record['event']: record for record in map(json.loads, trace_text.splitlines())}
            self.assertEqual(events['model.responded']['input_tokens'], 10)
            self.assertEqual(events['tool.completed']['model_request'], 1)
            self.assertEqual(events['tool.completed']['file_label'], 'other_file')
            self.assertGreater(events['tool.completed']['result_chars'], 0)
            self.assertEqual(events['model.timeout']['purpose'], 'format_repair')
            aggregate = json.loads((args.out / 'run.json').read_text(encoding='utf-8'))
            self.assertEqual(aggregate['model_requests'], 2)
            self.assertEqual(aggregate['call_timing_by_stage']['review']['model_format_repair']['calls'], 1)
            for value in ('private-prompt', 'private-contract-text', 'private-api-key', 'private-api-error',
                          'private-upstream-id', 'test-private.txt'):
                self.assertNotIn(value, trace_text + console.getvalue())

            snapshots = args.out / 'debug-context'
            def read_snapshot(name):
                return json.loads((snapshots / name).read_text(encoding='utf-8'))

            request = read_snapshot('model-000001-request.json')
            self.assertEqual(request['messages'][0]['content'], 'private-prompt [REDACTED]')
            self.assertEqual(read_snapshot('model-000002-response.json')['status'], 'timeout')
            self.assertNotIn('private-api-error', str(read_snapshot('model-000002-response.json')))
            tool = read_snapshot('tool-000001-request.json')
            self.assertEqual(tool['model_request'], 1)
            self.assertEqual(tool['call']['input']['file_path'], str(source))
            self.assertIn('private-contract-text', str(read_snapshot('tool-000001-result-0001.json')))
            self.assertEqual(read_snapshot('tool-000001-status.json')['status'], 'success')

    def test_structured_context_keeps_only_same_component_tool_history(self):
        from agentscope.model import ChatResponse

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / 'source.pdf'
            source.write_bytes(b'fixture')
            snippets = {
                stage: root / f'{stage}.md'
                for stage in ('prepare', 'agreement', 'general', 'special', 'attachments')
            }
            for stage, path in snippets.items():
                path.write_text(f'fixture-tool-text-{stage}', encoding='utf-8')
            args = SimpleNamespace(
                template=source, contract=source, out=root / 'out',
                skill=Path(__file__).resolve().parent / 'skills/tender-contract-compare',
                max_iters=20, timeout=30, model='fixture-model',
                base_url='https://example.invalid', structured_review=True, debug_snapshot=False,
            )
            requests = {}

            class Model:
                stream = False

                def __init__(self, **_):
                    async def close():
                        pass
                    self.client = SimpleNamespace(close=close)

                async def __call__(self, messages, **_):
                    stage = current_stage()
                    stage_requests = requests.setdefault(stage, [])
                    stage_requests.append(json.dumps(messages, ensure_ascii=False))
                    if stage in snippets and len(stage_requests) == 1:
                        return ChatResponse(content=[{
                            'type': 'tool_use', 'id': f'call-{stage}', 'name': 'view_text_file',
                            'input': {'file_path': str(snippets[stage])},
                        }])
                    return ChatResponse(content=[{'type': 'text', 'text': '测试完成'}])

            async def workflow(invoke, task, args, *_):
                with trace_stage('prepare'):
                    await invoke(task)
                for stage in ('agreement', 'general', 'special', 'attachments'):
                    with trace_stage(stage):
                        await invoke(f'初审-{stage}')
                    with trace_stage(stage + '-reverse'):
                        response = await invoke(f'反查-{stage}')
                (args.out / 'comparison.json').write_text(
                    json.dumps(empty_report()), encoding='utf-8',
                )
                return response

            console = io.StringIO()
            with (patch.object(autonomous_compare, 'get_api_key', return_value='fixture-key'),
                  patch.object(autonomous_compare, 'OpenAIChatModel', Model),
                  patch('structured_workflow.review', workflow), redirect_stderr(console)):
                self.assertEqual(asyncio.run(autonomous_compare.run(args)), 0)

            for stage in snippets:
                self.assertNotIn('fixture-tool-text-', requests[stage][0])
                self.assertIn(f'fixture-tool-text-{stage}', requests[stage][1])
                if stage == 'prepare':
                    continue
                reverse = requests[f'{stage}-reverse'][0]
                self.assertIn(f'fixture-tool-text-{stage}', reverse)
                self.assertNotIn('fixture-tool-text-prepare', reverse)
                self.assertIn(str(source.name), requests[stage][0])
                self.assertIn(f'初审-{stage}', reverse)
            records = [json.loads(line) for line in
                       (args.out / 'execution-trace.jsonl').read_text(encoding='utf-8').splitlines()]
            contexts = [row['context'] for row in records if row['event'] == 'structured.context_started']
            self.assertEqual(contexts, list(snippets))
            self.assertNotIn('fixture-tool-text-', json.dumps(records) + console.getvalue())
