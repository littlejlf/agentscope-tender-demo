"""宿主侧 DOC 到 DOCX 转换。Skill 只负责读取已经转换的 DOCX。"""

import os
from pathlib import Path
import re
import shutil
import subprocess
import sys


class DocConversionError(ValueError):
    """转换后端提供的脱敏诊断。"""


def convert_doc(source, temporary, soffice=None, timeout=180, converter='auto'):
    """在宿主临时目录转换当前 DOC，返回转换文件和转换后端。"""
    source = Path(source).resolve()
    if source.suffix.lower() != '.doc' or not source.is_file():
        raise DocConversionError('请提供存在的旧版DOC原件')
    temporary = Path(temporary).resolve()
    temporary.mkdir(parents=True, exist_ok=True)
    executable = soffice or os.environ.get('TENDER_SOFFICE') or shutil.which('soffice')
    if not executable and sys.platform == 'win32':
        for root in (os.environ.get('ProgramFiles'), os.environ.get('ProgramFiles(x86)')):
            if root:
                candidate = Path(root) / 'LibreOffice/program/soffice.com'
                if candidate.is_file():
                    executable = str(candidate)
                    break
    target = temporary / (source.stem + '.docx')
    if target.exists() or target.resolve() == source.resolve():
        raise ValueError('转换目标必须是新的临时文件')
    if executable and converter != 'word-com':
        profile = (temporary / 'profile').as_uri()
        result = subprocess.run(
            [executable, f'-env:UserInstallation={profile}', '--headless',
             '--convert-to', 'docx:Office Open XML Text', '--outdir', str(temporary), str(source)],
            capture_output=True, timeout=timeout,
        )
        backend = 'libreoffice'
    elif converter != 'libreoffice' and sys.platform == 'win32':
        shell = shutil.which('pwsh') or shutil.which('powershell')
        if not shell:
            raise FileNotFoundError('无可用DOC转换器：需要LibreOffice或Windows Word与PowerShell')
        helper = Path(__file__).with_name('word_convert.ps1')
        owner = temporary / 'word-owner.json'
        options = {'capture_output': True, 'creationflags': subprocess.CREATE_NO_WINDOW}
        arguments = [shell, '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-File', str(helper)]
        try:
            result = subprocess.run(
                [*arguments, '-Source', str(source), '-Destination', str(target), '-OwnerFile', str(owner),
                 '-LockTimeoutSeconds', str(min(86400, timeout))],
                timeout=timeout, **options,
            )
        finally:
            if owner.exists():
                cleanup = subprocess.run([*arguments, '-OwnerFile', str(owner), '-Cleanup'], timeout=20, **options)
                if cleanup.returncode:
                    raise DocConversionError('本轮Word实例清理失败，请按进程所有者记录排查')
        backend = 'word-com'
    else:
        raise FileNotFoundError('无可用DOC转换器：请安装LibreOffice或Windows Word')
    if result.returncode or not target.is_file():
        safe = re.search(rb'word_com_failed stage=([a-z]+) hresult=(-?\d+) type=([A-Za-z]+) line=(\d+)', result.stderr or b'')
        if safe:
            raise DocConversionError('Word转换失败，请检查本机Word状态 | ' + safe.group().decode('ascii'))
        raise DocConversionError(f'转换器未生成有效DOCX，请核对文件及转换器安装 backend={backend}')
    return target, backend
