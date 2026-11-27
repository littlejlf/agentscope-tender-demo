# AgentScope 招标合同 Skill 示例

在 Python 3.12 和 AgentScope 1.0.18 上运行。示例通过 Toolkit.register_agent_skill 注册整个目录，ReActAgent 自动注入 Skill 元数据。两个工具分别读取已注册的 SKILL.md、运行固定的包内 PDF 入口。PDF、物理页范围和输出目录由调用方指定。提取在本地进行，模型只收到 Skill 说明及状态和计数。

从此目录在 PowerShell 运行。

```powershell
$skill = Join-Path $HOME '.codex/skills/tender-contract-compare'
py -3.12 -m venv .venv
$python = '.\.venv\Scripts\python.exe'
& $python -m pip install -r requirements.txt -r "$skill/scripts/requirements.txt"
$pdf = '../真实的招标文件/Skill独立复测-水印与表格/样页-原第9至12页.pdf'
& $python demo.py --skill $skill --pdf $pdf --pages 1-4 --out output-water --check-water-sample
```

默认用本地固定模型回包驱动真实 ReAct 工具循环，无需 API 密钥。断言覆盖 4 页、8 条水印、4 个表格、17 条下划线、1 个待核对项及年份右侧的“年”。产物是 output-water 内的 template.md 和 extraction.json。再次运行时指定新输出目录。自定义 PDF 时省略 --check-water-sample。需要真实联调时，先在当前进程配置 DASHSCOPE_API_KEY，再运行下方命令。本示例覆盖模板提取，合同对齐与差异由 Skill 的后续流程处理。

## 百炼真实联调

```powershell
& $python demo.py --skill $skill --pdf $pdf --pages 1-4 --out output-deepseek --check-water-sample --model deepseek-v4.1-flash
```

默认服务地址为 https://dashscope.aliyuncs.com/compatible-mode/v1，可通过 --base-url 指定其他百炼部署地址。本次联调模型依次请求读取 Skill、执行本地提取，并返回总结。样本回归通过，本地与远程模式的两项产物逐字节一致。测试覆盖提取工具调用与结果落盘。

## 控制台日志

| 步骤 | 级别和节点 | 字段和排查方式 |
| --- | --- | --- |
| 1 | INFO 请求接收、Skill 注册，错误时记录拒绝 | 通用字段 event、trace、elapsed_ms。检查 Skill 名称、输入是否存在以及输出目录是否已占用。 |
| 2 | INFO 代理启动、模型请求和回包、说明读取、脚本执行及完成。失败时记录拒绝、失败、超时或取消 | model_mode、status、数量、tool_calls。模型失败补充 http_status 与 error_type。脚本失败补充 exit_code、diagnostic_bytes。检查 PDF 页码、依赖和超时。远程模式故障请检查模型配置及连接。 |
| 3 | INFO 样本核对和交付。错误时记录核对失败、缺失产物 | 汇总 status、pages、watermarks_removed、tables、underlines、pending。partial 表示仍有待核对项。 |

日志仅输出状态和计数，不输出密钥、提示词或 PDF 正文。按 trace 关联三个步骤。磁盘中的模板和 JSON 保留文本与坐标证据。
