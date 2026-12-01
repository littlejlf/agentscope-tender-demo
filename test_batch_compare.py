"""批量入口调度、独立输出及失败日志测试；不调用模型接口。"""

from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
from threading import Barrier, Lock
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import batch_compare as batch


def args_for(root):
    samples=root/'test-materials';skill=root/'skill';skill.mkdir();(skill/'SKILL.md').write_text('规则',encoding='utf-8')
    python=root/'python.exe';python.write_bytes(b'not-executed')
    for job in batch.catalog(samples):
        for key in ('template','contract'):
            job[key].parent.mkdir(parents=True,exist_ok=True);job[key].write_bytes(b'synthetic')
    return SimpleNamespace(samples=samples,skill=skill,python=python,out=root/'output',jobs=None,
                           include_old_docx=False,concurrency=2,max_iters=600,timeout=3600,
                           list_only=False,model='deepseek-v4.1-flash')


class BatchTests(unittest.TestCase):
    def test_remaining_selection_and_command(self):
        jobs=batch.select_jobs(Path('samples'))
        self.assertEqual([j['id'] for j in jobs],['old-doc','old-pdf','tong-docx','tong-doc','tong-pdf'])
        with tempfile.TemporaryDirectory() as tmp:
            args=args_for(Path(tmp));commands=[batch.command(j,args,args.out/j['id']) for j in jobs]
            self.assertEqual(len({cmd[cmd.index('--out')+1] for cmd in commands}),5)
            self.assertTrue(all(cmd[cmd.index('--max-iters')+1]=='600' for cmd in commands))
            self.assertNotIn('答案',str(commands));self.assertNotIn('海淀区D地块',str(commands))

    def test_preview_without_key_and_missing_key_rejected(self):
        with tempfile.TemporaryDirectory() as tmp,patch.dict(os.environ,{},clear=True),patch.object(batch,'get_api_key',return_value=''):
            args=args_for(Path(tmp));args.list_only=True;logs=io.StringIO()
            with redirect_stdout(logs):
                self.assertEqual(batch.run(args),0)
                args.list_only=False
                self.assertEqual(batch.run(args),1)
            self.assertFalse(args.out.exists())
            self.assertIn('batch.preview',logs.getvalue());self.assertIn('batch.failed',logs.getvalue())

    def test_concurrency_limit_and_failed_job_summary(self):
        with tempfile.TemporaryDirectory() as tmp,patch.dict(os.environ,{'DASHSCOPE_API_KEY':'DO_NOT_LOG_THIS'}):
            args=args_for(Path(tmp));gate=Barrier(2);lock=Lock();active=0;maximum=0;started=0
            def fake_job(job,options,stop,log):
                nonlocal active,maximum,started
                with lock:
                    active+=1;maximum=max(maximum,active);started+=1;index=started
                if index<=2:gate.wait(timeout=3)
                with lock:active-=1
                return {'id':job['id'],'state':'failed' if job['id']=='old-doc' else 'delivered'}
            logs=io.StringIO()
            with patch.object(batch,'run_job',side_effect=fake_job),redirect_stdout(logs):
                self.assertEqual(batch.run(args),1)
            result=json.loads((args.out/'batch-summary.json').read_text(encoding='utf-8'))
            self.assertEqual((result['delivered'],result['not_delivered']),(4,1));self.assertEqual(maximum,2)
            self.assertNotIn('DO_NOT_LOG_THIS',logs.getvalue())

    def test_parent_timeout_keeps_log_and_stops_child(self):
        with tempfile.TemporaryDirectory() as tmp:
            args=args_for(Path(tmp));args.out.mkdir();args.timeout=1;job=batch.select_jobs(args.samples)[0]
            class FakeProcess:
                returncode=None
                def poll(self):return self.returncode
            process=FakeProcess()
            def stop(child):child.returncode=-9
            with patch.object(batch.subprocess,'Popen',return_value=process),patch.object(batch,'stop_process',side_effect=stop),patch.object(batch,'monotonic',side_effect=[0,122,123]):
                result=batch.run_job(job,args,batch.Event(),lambda *a,**k:None)
            self.assertEqual(result['state'],'timeout');self.assertEqual(process.returncode,-9)
            self.assertTrue(Path(result['console_log']).exists())

    def test_zero_exit_without_report_is_not_success(self):
        with tempfile.TemporaryDirectory() as tmp:
            args=args_for(Path(tmp));args.out.mkdir();job=batch.select_jobs(args.samples)[0]
            class FakeProcess:
                returncode=0
                def poll(self):return 0
            with patch.object(batch.subprocess,'Popen',return_value=FakeProcess()):
                result=batch.run_job(job,args,batch.Event(),lambda *a,**k:None)
            self.assertEqual(result['state'],'failed');self.assertIn('safe_stack',result)

    def test_partial_report_is_delivered_not_accuracy_verified(self):
        with tempfile.TemporaryDirectory() as tmp:
            args=args_for(Path(tmp));args.out.mkdir();job=batch.select_jobs(args.samples)[0]
            class FakeProcess:
                returncode=0
                def poll(self):return 0
            def spawn(argv,**kwargs):
                dest=Path(argv[argv.index('--out')+1]);dest.mkdir()
                (dest/'comparison.json').write_text(json.dumps({'schema_version':'1.0','status':'partial',
                    'differences':[],'pending':[],'exclusions':[],'coverage':[],'attachment_mapping':[]}),encoding='utf-8')
                return FakeProcess()
            with patch.object(batch.subprocess,'Popen',side_effect=spawn):
                result=batch.run_job(job,args,batch.Event(),lambda *a,**k:None)
            self.assertEqual((result['state'],result['report_status']),('delivered','partial'))
            self.assertFalse(result['semantic_accuracy_verified'])


if __name__=='__main__':unittest.main()
