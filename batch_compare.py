"""独立进程批量审查剩余五组合同；只提供原件路径，不提供隔离答案。"""

import argparse
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
from datetime import datetime
import json
import os
from pathlib import Path
import subprocess
import sys
from threading import Event, Lock
from time import monotonic
from uuid import uuid4

from review_contract import validate_report
from credentials import get_api_key

ROOT = Path(__file__).resolve().parent
PRINT_LOCK = Lock()


def catalog(samples):
    """D地块不在批次中；已跑过的老旧小区DOCX仅在显式选择时加入。"""
    result = []
    for prefix, project, tender_ext in (("old", "海淀区老旧小区", "pdf"),
                                        ("tong", "通州区于家务次中心区永乐路", "doc")):
        for ext in ("docx", "doc", "pdf"):
            folder = samples / "盲测输入" / project
            result.append({"id": f"{prefix}-{ext}", "project": project, "format": ext,
                           "template": folder / f"招标文件.{tender_ext}", "contract": folder / f"施工合同.{ext}"})
    return result


def select_jobs(samples, names=None, include_old_docx=False):
    jobs = catalog(samples)
    if names:
        ids = names.split(",")
        if len(ids) != len(set(ids)) or set(ids) - {j["id"] for j in jobs}:
            raise ValueError("批次编号无效或重复")
        return [j for j in jobs if j["id"] in ids]
    return [j for j in jobs if include_old_docx or j["id"] != "old-docx"]


def command(job, args, destination):
    return [str(args.python), "-X", "utf8", str(ROOT / "autonomous_compare.py"),
            "--template", str(job["template"]), "--contract", str(job["contract"]),
            "--skill", str(args.skill), "--out", str(destination), "--model", args.model,
            "--http-transport", "sync-thread", "--max-iters", str(args.max_iters), "--timeout", str(args.timeout)]


def stop_process(process):
    """仅终止本批次创建的进程；Windows同时清理其工具子进程。"""
    if process.poll() is not None:
        return
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15)
    else:
        process.kill()
    process.wait(timeout=15)


def run_job(job, args, stop, log):
    """每组新建子进程和输出目录，失败保留日志及未通过校验的所有产物。"""
    started = monotonic()
    destination = args.out / job["id"]
    console = args.out / (job["id"] + ".console.log")
    result = {"id": job["id"], "project": job["project"], "format": job["format"],
              "output": str(destination), "console_log": str(console), "semantic_accuracy_verified": False}
    if stop.is_set():
        return {**result, "state": "cancelled", "elapsed_ms": 0}
    log("[步骤 2/3] 启动单组审查，使用独立进程与上下文", "batch.job_started", job=job["id"])
    process = None
    try:
        env = os.environ.copy()
        env["PYTHONUTF8"] = "1"
        with console.open("xb") as stream:
            process = subprocess.Popen(command(job, args, destination), cwd=ROOT, env=env,
                                       stdout=stream, stderr=subprocess.STDOUT)
            while process.poll() is None:
                if stop.is_set() or monotonic() - started > args.timeout + 120:
                    result["state"] = "cancelled" if stop.is_set() else "timeout"
                    stop_process(process)
                    break
                try:
                    process.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    continue
        result["exit_code"] = process.returncode
        if "state" not in result:
            result["state"] = "failed" if process.returncode else "delivered"
            if process.returncode == 0:
                # 子进程退出0与有可读交付分别检查；仍不替代语义评分。
                report = json.loads((destination / "comparison.json").read_text(encoding="utf-8-sig"))
                validate_report(report)
                result.update(report_status=report["status"], differences=len(report["differences"]), pending=len(report["pending"]))
        if (destination / "run.json").is_file():
            run = json.loads((destination / "run.json").read_text(encoding="utf-8-sig"))
            result["review_trace"] = run.get("trace")
    except Exception as error:
        result.update(state="failed", error_type=type(error).__name__)
        import traceback
        result["safe_stack"] = [{"file":Path(f.filename).name,"line":f.lineno,"function":f.name}
                                for f in traceback.extract_tb(error.__traceback__)]
        if process is not None and process.poll() is None:
            try:
                stop_process(process)
            except Exception as cleanup:
                result["cleanup_error_type"] = type(cleanup).__name__
    result["elapsed_ms"] = int((monotonic() - started)*1000)
    message = "报告已交付，准确性需离线评分" if result["state"] == "delivered" else "单组未交付，按该组日志核对停止阶段；已有文件保留"
    log("[步骤 2/3] " + message, "batch.job_completed", job=job["id"], state=result["state"],
        exit_code=result.get("exit_code", "未获得进程退出码"), job_elapsed_ms=result["elapsed_ms"])
    return result


def run(args):
    """预检后并发运行，逐组保留结果；Ctrl+C取消未开始任务并清理正在执行的进程。"""
    trace, started = uuid4().hex[:12], monotonic()

    def log(message, event, **fields):
        with PRINT_LOCK:
            level = "ERROR" if event == "batch.failed" or fields.get("state") in {"failed", "timeout"} else "INFO"
            print(f"{message} | level={level} event={event} trace={trace} elapsed_ms={int((monotonic()-started)*1000)} "
                  + " ".join(f"{k}={v}" for k,v in fields.items()), flush=True)

    log("[步骤 1/3] 收到批量审查请求，开始校验", "batch.received")
    try:
        # 子进程固定在项目根目录启动，先固定调用方的相对路径，避免结果写入两个位置。
        for name in ("samples", "skill", "python", "out"):
            setattr(args, name, getattr(args, name).resolve())
        jobs = select_jobs(args.samples, args.jobs, args.include_old_docx)
        if not 1 <= args.concurrency <= 4 or args.max_iters < 1 or args.timeout < 1:
            raise ValueError("运行上限无效")
        if not args.python.is_file() or not (args.skill / "SKILL.md").is_file():
            raise ValueError("解释器或Skill不存在")
        if any(not j[side].is_file() for j in jobs for side in ("template", "contract")):
            raise ValueError("批次原件缺失")
        if args.list_only:
            log("[预览完成] 未启动模型，不读取或输出凭据", "batch.preview", jobs=",".join(j["id"] for j in jobs),
                concurrency=args.concurrency, max_iters=args.max_iters, timeout=args.timeout)
            return 0
        if not get_api_key():
            raise ValueError("未提供环境变量或本地Python密钥配置")
        args.out.mkdir(parents=True, exist_ok=False)
    except (OSError, ValueError) as error:
        # 原因仅取本程序的固定校验文案；OS异常不回显完整参数或上游内容。
        reason = str(error) if type(error) is ValueError else "输出目录已存在或文件系统操作失败"
        log("[批次停止] 校验未通过：" + reason, "batch.failed", error_type=type(error).__name__)
        return 1
    log("[步骤 1/3 成功] 原件和运行配置已核对", "batch.validated", jobs=len(jobs), concurrency=args.concurrency, max_iters=args.max_iters)
    stop = Event()
    pool = ThreadPoolExecutor(max_workers=args.concurrency)
    futures = {pool.submit(run_job, job, args, stop, log): job for job in jobs}
    pending, results = set(futures), []
    try:
        while pending:
            done, pending = wait(pending, timeout=30, return_when=FIRST_COMPLETED)
            if not done:
                log("[步骤 2/3] 等待各组模型或工具执行，详细日志分别保留", "batch.waiting", remaining=len(pending))
            for future in done:
                results.append(future.result())
    except KeyboardInterrupt:
        log("[批次取消] 正在停止未开始任务并清理当前子进程", "batch.cancelled")
        stop.set()
        for future in pending:
            future.cancel()
    finally:
        pool.shutdown(wait=True, cancel_futures=True)
    recorded = {r["id"] for r in results}
    for future, job in futures.items():
        if job["id"] not in recorded:
            results.append({"id":job["id"], "state":"cancelled"} if future.cancelled() else future.result())
    results.sort(key=lambda r:r["id"])
    delivered = sum(r["state"] == "delivered" for r in results)
    summary = {"trace":trace,"max_iters":args.max_iters,"concurrency":args.concurrency,"jobs":results,
               "delivered":delivered,"not_delivered":len(jobs)-delivered,"semantic_accuracy_verified":False}
    try:
        (args.out/"batch-summary.json").write_text(json.dumps(summary,ensure_ascii=False,indent=2),encoding="utf-8")
    except OSError as error:
        log("[批次失败] 汇总文件未保存，原始分组产物保留，请核对磁盘和权限", "batch.failed", error_type=type(error).__name__)
        return 1
    log("[步骤 3/3] 批量执行结束并保存汇总；交付不等于内容正确", "batch.completed", delivered=delivered, not_delivered=len(jobs)-delivered)
    return 130 if stop.is_set() else (0 if delivered == len(jobs) else 1)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--samples",type=Path,default=ROOT/"test-materials")
    parser.add_argument("--skill",type=Path,default=ROOT/"skills/tender-contract-compare")
    parser.add_argument("--python",type=Path,default=Path(sys.executable))
    parser.add_argument("--out",type=Path,default=ROOT/("output-remaining-"+datetime.now().strftime("%Y%m%d-%H%M%S-%f")))
    parser.add_argument("--concurrency",type=int,default=2)
    parser.add_argument("--max-iters",type=int,default=600)
    parser.add_argument("--timeout",type=int,default=3600,help="每组Agent总超时秒数，外层另留120秒清理宽限")
    parser.add_argument("--model",default="deepseek-v4.1-flash")
    parser.add_argument("--include-old-docx",action="store_true")
    parser.add_argument("--jobs",help="逗号分隔：old-docx,old-doc,old-pdf,tong-docx,tong-doc,tong-pdf")
    parser.add_argument("--list-only",action="store_true",help="仅核对输入并列出批次，不启动模型")
    sys.exit(run(parser.parse_args()))
