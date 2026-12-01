"""读取环境变量或本地Python常量配置；不输出凭据、不执行配置代码。"""

import ast
import os
from pathlib import Path


def get_api_key(local_file=None):
    """环境变量优先，否则读取项目local_credentials.py中的密钥常量。"""
    configured = os.environ.get("DASHSCOPE_API_KEY", "").strip()
    if configured:
        return configured
    path = Path(local_file) if local_file else Path(__file__).resolve().with_name("local_credentials.py")
    if not path.is_file():
        return ""
    try:
        tree = ast.parse(path.read_text(encoding="utf-8-sig"))
        for node in tree.body:
            if isinstance(node, ast.Assign) and any(isinstance(target, ast.Name) and target.id == "DASHSCOPE_API_KEY" for target in node.targets):
                value = ast.literal_eval(node.value)
                if isinstance(value, str) and value.strip():
                    return value.strip()
                break
    except (OSError, SyntaxError, ValueError, TypeError):
        raise ValueError("本地密钥配置无法读取，请核对字符串常量格式") from None
    raise ValueError("本地密钥配置缺少有效字符串常量")
