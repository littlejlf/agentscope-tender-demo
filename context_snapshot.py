"""将显式开启的调试上下文写入本地证据目录。"""

from datetime import datetime, timezone
import json
import re


class ContextSnapshot:
    """保存 SDK 边界的内容，不采集认证头、环境或上游异常正文。"""

    def __init__(self, directory, key, log):
        self.directory = directory
        self.key = key
        self.log = log
        self.available = True

    def save(self, filename, **data):
        if not self.available:
            return
        try:
            self.directory.mkdir(exist_ok=True, mode=0o700)
            content = json.dumps(
                dict(timestamp=datetime.now(timezone.utc).isoformat(), **data),
                ensure_ascii=False, indent=2, default=lambda value: value.model_dump()
                if hasattr(value, "model_dump") else f"<{type(value).__name__}>",
            )
            if self.key:
                content = content.replace(json.dumps(self.key, ensure_ascii=False)[1:-1], "[REDACTED]")
            content = re.sub(r"(?i)\b(?:sk-[a-z0-9_.-]{12,}|Bearer +[a-z0-9_.=/-]{12,})", "[REDACTED]", content)
            with (self.directory / filename).open("x", encoding="utf-8") as stream:
                stream.write(content)
        except (OSError, ValueError, TypeError, RecursionError) as error:
            self.available = False
            self.log(2, "本地调试快照写入失败，审查继续，请检查输出权限和磁盘空间",
                     "snapshot.failed", "WARN", error_type=type(error).__name__)
