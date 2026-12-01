"""审查调用计时及脱敏元数据。"""

from collections import defaultdict
from contextlib import contextmanager
from contextvars import ContextVar
import re


_STAGE = ContextVar('review_stage', default='review')
_SCRIPT = re.compile(r'(?<![\w.\-])(?:pdf_extract\.py|word_extract\.py|review_materials\.py|word_convert\.ps1)(?![\w.\-])', re.I)
_FILE_LABELS = {'SKILL.md', '全文.md', '目录.md', '目录.json', '协议书重点.md',
                'template.md', 'extraction.json', 'comparison.json', 'materials-state.json', 'reverse_checks.json'}
_CHILD_EVENTS = {
    'pdf.accepted', 'pdf.validated', 'pdf.vector_started', 'pdf.vector_index_progress', 'pdf.vector_indexed',
    'pdf.vector_page_progress', 'pdf.vector_unavailable', 'pdf.extracted', 'pdf.cancelled', 'output.written',
    'word.accepted', 'word.read_started', 'word.conversion_started', 'word.converted', 'word.conversion_verified',
    'word.extracted', 'word.output_written', 'word.failed', 'word.unavailable', 'word.timeout',
    'materials.received', 'materials.scope_adjusted', 'materials.written', 'materials.searched', 'materials.failed',
}
_CHILD_LINE = re.compile(r'(?m)(?:^|(?<=<stdout>)|(?<=<stderr>))\[步骤 [0-9]+/[0-9]+\] [^\r\n]*? '
                         r'\| level=(INFO|WARN|ERROR) event=([a-z_.]+) trace=([a-f0-9]{12}) '
                         r'elapsed_ms=([0-9]{1,10})(?=\s|$|</(?:stdout|stderr)>)')


@contextmanager
def trace_stage(stage):
    """按异步调用链关联阶段。"""
    token = _STAGE.set(stage)
    try:
        yield
    finally:
        _STAGE.reset(token)


def current_stage():
    return _STAGE.get()


def prompt_stats(messages):
    """统计格式化消息文字规模，包含历史与工具回填。"""
    if not isinstance(messages, list):
        return {'message_count': 0, 'prompt_chars': 0}
    totals = defaultdict(int)
    roles = {'system', 'developer', 'user', 'assistant', 'tool'}
    for message in messages:
        if not isinstance(message, dict):
            continue
        role, content = message.get('role'), message.get('content')
        role = role if isinstance(role, str) and role in roles else 'other'
        if isinstance(content, str):
            totals[role] += len(content)
        elif isinstance(content, list):
            totals[role] += sum(len(block['text']) for block in content
                                if isinstance(block, dict) and isinstance(block.get('text'), str))
    return {'message_count': len(messages), 'prompt_chars': sum(totals.values()),
            **{f'{role}_chars': size for role, size in totals.items()}}


def tool_metadata(name, inputs):
    """仅发出固定标签。代码中的脚本引用只是待执行路径的线索。"""
    if not isinstance(inputs, dict):
        return {}
    if name in ('view_text_file', 'write_text_file'):
        path = inputs.get('file_path')
        basename = path.replace('\\', '/').rsplit('/', 1)[-1] if isinstance(path, str) else ''
        return {'file_label': basename if basename in _FILE_LABELS else 'other_file'}
    field = {'execute_python_code': 'code', 'execute_shell_command': 'command'}.get(name)
    text = inputs.get(field)
    if not isinstance(text, str):
        return {}
    found = sorted({match.group().lower() for match in _SCRIPT.finditer(text)})
    if not found:
        return {'operation_hint': 'inline_python' if field == 'code' else 'shell'}
    result = {'script_hints': ','.join(found)}
    if 'review_materials.py' in found:
        builds = bool(re.search(r'(?<![\w-])--extraction(?![\w-])', text))
        searches = bool(re.search(r'(?<![\w-])--search(?![\w-])', text))
        if builds != searches:
            result['operation_hint'] = 'materials.search' if searches else 'materials.build'
    return result


def child_timings(text):
    """识别包内 CLI 输出的事件信号，只读取白名单事件和计时字段。"""
    for match in _CHILD_LINE.finditer(text):
        level, event, child_trace, elapsed = match.groups()
        if event in _CHILD_EVENTS:
            yield {'child_event': event, 'child_level': level, 'child_trace': child_trace,
                   'child_elapsed_ms': int(elapsed)}
