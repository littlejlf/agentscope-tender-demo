"""分阶段使用原生工具审查材料；目录由模型确认，程序只核验范围与交付证据。"""

from hashlib import sha256
import importlib.util
import json
from pathlib import Path
from review_contract import validate_report
from review_delivery import inspect_delivery, preserve_review_content

PARTS = (('agreement','协议书'),('general','通用条款'),('special','专用条款'),('attachments','附件'))
REVERSE_KINDS={'clause_added','clause_deleted','attachment_added','attachment_missing'}


def material_reader(skill):
    spec=importlib.util.spec_from_file_location('_review_materials',skill/'scripts/review_materials.py')
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    return module


def dump(path,data):
    path.write_text(json.dumps(data,ensure_ascii=False,indent=2),encoding='utf-8')


def source_hash(source):
    if source.is_file():return sha256(source.read_bytes()).hexdigest()
    meta=source/'extraction.json'
    if not meta.is_file():raise ValueError('目录输入缺少原提取来源')
    return json.loads(meta.read_text(encoding='utf-8-sig')).get('source_sha256')


def validate_packages(args):
    """绑定双方原件、范围及MD摘要，禁止读取合同侧或探查目录来冒充模板。"""
    module=material_reader(args.skill);indices={}
    for role,source in (('template',args.template),('contract',args.contract)):
        folder=args.out/'materials'/role
        index=module.verify(folder)
        expected=source_hash(source)
        if not expected or not index['confirmed'] or index.get('source_sha256') != expected:
            raise ValueError('阅读材料未确认范围或未绑定正确原件')
        if source.is_file() and source.suffix.lower()=='.doc':
            from word_source import verify_conversion
            verify_conversion(source,folder/'raw/extraction.json',args.skill)
        indices[role]=index
    return module,indices


def validate_reverse(out, module, indices, before, after):
    """新增/删除必须留下真实检索回执；不把字符串命中自动判为同一条款。"""
    checks=json.loads((out/'reverse_checks.json').read_text(encoding='utf-8-sig'))
    rows=checks.get('checks')
    if not isinstance(rows,list):raise ValueError('反向核查记录缺失')
    by_id={x.get('id'):x for x in rows}
    if len(by_id)!=len(rows):raise ValueError('反向核查编号重复')
    originals={x['id']:x for x in before['differences'] if x['kind'] in REVERSE_KINDS}
    finals={x['id']:x for x in after['differences'] if x['kind'] in REVERSE_KINDS}
    for ident,record in {**originals,**finals}.items():
        check=by_id.get(ident,{})
        side='template' if record['kind'] in ('clause_added','attachment_added') else 'contract'
        component=record['component'];index=indices[side]
        targets={n['id'] for n in index['nodes'] if n['component']==component}
        if check.get('side')!=side or check.get('component')!=component or not check.get('reason'):
            raise ValueError('新增删除反向核查方向或依据缺失')
        if set(check.get('searched_nodes',[]))!=targets or not check.get('searches'):
            raise ValueError('新增删除未核查对方对应组成完整范围')
        if ident in finals:
            if check.get('decision')!='confirmed' or not targets or any(n['status']!='正文已提取' for n in index['nodes'] if n['id'] in targets):
                raise ValueError('范围不完整或未核实的新增删除不能作为确定差异')
        elif check.get('decision') not in ('withdrawn','unresolved'):
            raise ValueError('撤回或未解决的原候选缺少记录')
        for receipt in check['searches']:
            if receipt.get('component')!=component or receipt != module.search(out/'materials'/side,receipt.get('query',''),component):
                raise ValueError('反向检索回执与实际材料不符')


async def _review(invoke, task, args, log, repair=None):
    """先确认独立目录，再逐组成审查，最后以反向检索审定新增删除；失败不重跑原审查。"""
    out=args.out;script=(args.skill/'scripts/review_materials.py').resolve()
    workflow={'status':'started','stages':[],'semantic_accuracy_verified':False}
    dump(out/'structured-run.json',workflow)
    async def load_report(path):
        """阶段格式错误仅尝试修复既有结构，不重新启动审查或读取原件。"""
        state,report=inspect_delivery(path)
        if state=='valid':return report
        if state!='invalid_schema' or repair is None:raise ValueError('阶段报告缺失、不可读或结构无效')
        original=json.loads(path.read_text(encoding='utf-8-sig'))
        path.with_name('comparison.format-original.json').write_bytes(path.read_bytes())
        for attempt in range(1,3):
            try:validate_report(original)
            except ValueError as error:hint=str(error)
            log(2,'仅修复阶段报告格式，不重审内容','format_repair.requested',attempt=attempt)
            fixed=await repair(original,hint)
            try:
                validate_report(fixed);preserve_review_content(original,fixed)
                dump(path,fixed);return fixed
            except ValueError:
                dump(path.with_name(f'format-repair-rejected-{attempt}.json'),fixed)
        raise ValueError('阶段格式修复未通过，保留原报告')
    async def stage(name,message):
        log(2,'开始结构化审查阶段','structured.stage_started',stage=name)
        workflow['active_stage']=name;dump(out/'structured-run.json',workflow)
        try:
            response=await invoke(message)
            dump(out/('stage-'+name+'-response.json'),response.to_dict())
            workflow['stages'].append(name);dump(out/'structured-run.json',workflow)
            log(2,'该阶段模型已返回，继续核验产物','structured.stage_returned',stage=name)
            return response
        except BaseException:
            workflow['status']='interrupted';dump(out/'structured-run.json',workflow)
            log(2,'结构化审查阶段中断，已写文件保留','structured.stage_interrupted','ERROR',stage=name)
            raise

    instructions=f'''{task}
本次先整理阅读材料，暂不提交最终差异。用原生工具执行包内脚本 {script}。
先以 --extraction 提取目录 --out 新候选目录 生成全文.md、目录.json候选；模板和合同各自生成，不强制配对。
核对原件目录及正文首尾后分别写scope JSON：{{"confirmed":true,"nodes":[{{"id":"agreement01","title":"原实际标题","component":"协议书","status":"正文已提取","start":"B000001","end":"B000020","expected_pages":[96,97,98]}}],"unavailable":[{{"component":"通用条款","status":"原件未附","reason":"原件核查依据"}}]}}。
以上仅示例，不可照抄页号或块号。四个组成必须分别有节点或缺口。PDF节点声明已核实的物理页范围；缺页先补取，无法补齐必须标提取不完整。通用和专用按实际小节建立连续叶子节点，保留level和original_number，不建立重叠的父范围。附件每份独立节点，即使只有标题也保留；协议书全文单列，不重复计附件。
用 --scope 范围JSON 重新从同一原提取目录整理到 {out/'materials/template'} 和 {out/'materials/contract'}（新目录）。这些目录必须有已确认的目录.json。
MD保留PDF物理页注解、Word段落及表格位置、全文行号；后续只需读这些MD及证据即可检索定位。正文不改写，非合同章节不能纳入范围。
回复前回读两个目录与全文，确认生成成功。'''
    await stage('prepare',instructions)
    module,indices=validate_packages(args)
    log(2,'双方阅读目录、来源和已声明页范围核验通过','structured.materials_validated',template_nodes=len(indices['template']['nodes']),contract_nodes=len(indices['contract']['nodes']))
    reports=[];parts=out/'review_sections';parts.mkdir()
    for key,component in PARTS:
        folder=parts/key;folder.mkdir()
        message=f'''本阶段只审查{component}，双方材料在{out/'materials'}，先读各自目录.md，再按目录读取该组成所有节点正文；自主确认对应关系。
协议书须全文审查，并回读协议书重点.md中的短说明、固定字段、清单项及前后文，不能因填写值跳过周围固定文字。
附件逐份核清单，每份少量内容或仅标题也单列，表格只比较字段名，非表格正文仅用于确认身份；保留原页号及MD行号。
未附正文或范围缺口写coverage，不虚构新增删除；遵守Skill全部填写及编号排除规则。
写出符合既定1.0结构的{folder/'comparison.json'}，五个数组均保留，differences只允许component={component}；编号以{key}-开头。
coverage至少一条明确component={component}，说明双方节点、范围和已完成/缺口。不要写总报告，完成后回读文件。'''
        await stage(key,message)
        part=await load_report(folder/'comparison.json')
        if any(x['component']!=component for x in part['differences']) or not any(x.get('component')==component for x in part['coverage']):raise ValueError('阶段报告混入其他组成或缺少覆盖说明')
        reports.append(part)
    merged={'schema_version':'1.0','status':'partial' if any(p['status']=='partial' for p in reports) or any(x.get('extraction_status')!='complete' or x['unavailable'] or any(n['status']!='正文已提取' for n in x['nodes']) for x in indices.values()) else 'complete'}
    for name in ('differences','pending','exclusions','attachment_mapping','coverage'):merged[name]=[x for p in reports for x in p[name]]
    validate_report(merged);dump(out/'comparison.before_reverse.json',merged);dump(out/'comparison.json',merged)
    candidates=[x['id'] for x in merged['differences'] if x['kind'] in REVERSE_KINDS]
    response=await stage('reverse',f'''四部分报告已按原记录合并为{out/'comparison.json'}。现在只回查新增、删除及附件增减候选，其他结论保留。需核查编号：{json.dumps(candidates)}。
新增检索模板侧；删除检索合同侧。用 {script} --package 对方materials目录 --component 对应组成 --search 原句或关键片段 --result 新回执JSON文件，再用原生文件工具读取回执；查询及证据不输出控制台。
在对方该组成完整范围反向检索、回读命中MD行号及上下文，检查改号、移位、同格换行。命中不自动等同同一条款，零命中也不证明不存在；须核实范围完整和语义对应。
范围未读齐不能给确定增删，改为具体coverage/pending缺口；原文已存在则撤回误报，在exclusions或映射记录依据。
保存reverse_checks.json，结构{{"checks":[{{"id":"原候选编号","side":"template或contract","component":"对应组成","searched_nodes":["该侧组成全部节点id"],"decision":"confirmed或withdrawn或unresolved","reason":"回读上下文依据","searches":[原脚本返回的完整JSON回执]}}]}}。
每个原增删候选及最终新增增删候选均须一条记录，保留真实回执，不编造命中。反向阶段不得创建无核查记录的新候选。
最后保存最终comparison.json并回读校验，其他组成及记录不能遗漏。''')
    final=await load_report(out/'comparison.json')
    module,indices=validate_packages(args);validate_reverse(out,module,indices,merged,final)
    if merged['status']=='partial' and final['status']=='complete':raise ValueError('原材料缺口未经补齐不能升级完整状态')
    workflow.update(status='completed',active_stage=None);dump(out/'structured-run.json',workflow)
    log(2,'分组成报告与新增删除检索证据已核验，语义准确性仍需复核','structured.completed',differences=len(final['differences']))
    return response


async def review(invoke, task, args, log, repair=None):
    """记录验证失败与取消的停止阶段，保留全部中间产物，不吞掉原始异常。"""
    try:
        return await _review(invoke,task,args,log,repair)
    except BaseException as error:
        import asyncio
        path=args.out/'structured-run.json'
        state=json.loads(path.read_text(encoding='utf-8')) if path.exists() else {}
        cancelled=isinstance(error,asyncio.CancelledError)
        state.update(status='cancelled' if cancelled else 'failed',error_type=type(error).__name__)
        dump(path,state)
        log(2,'结构化流程已中断，按当前阶段检查材料或交付证据','structured.cancelled' if cancelled else 'structured.failed','WARN' if cancelled else 'ERROR',stage=state.get('active_stage','unknown'),error_type=type(error).__name__)
        raise
