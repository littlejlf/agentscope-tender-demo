"""在已核实的真实合同区间内生成可追溯的本地对齐、排除和差异输入。"""
import argparse
from collections import Counter
from dataclasses import dataclass
from difflib import SequenceMatcher
from html import unescape
import json
from pathlib import Path
import re

from real_contract_run import JOBS, ROOT

AGREEMENT, GENERAL, SPECIAL, APPENDIX = "协议书", "通用条款", "专用条款", "附件"
WORD_RANGES = {
    "d": {AGREEMENT:(40,141),GENERAL:(158,861),SPECIAL:(890,1260),APPENDIX:(1261,1470)},
    "old": {AGREEMENT:(22,101),GENERAL:(102,947),SPECIAL:(948,1433),APPENDIX:(1434,1627)},
    "tongzhou": {AGREEMENT:(34,111),GENERAL:(688,688),SPECIAL:(218,687),APPENDIX:(863,1650)},
}
PDF_RANGES = {"d":{AGREEMENT:(73,75),SPECIAL:(56,72),APPENDIX:(76,86)},
              "old":{AGREEMENT:(96,98),SPECIAL:(66,95),APPENDIX:(99,108)}}
DOC_RANGES = {AGREEMENT:(5330,5398),GENERAL:(4147,4855),SPECIAL:(4862,5318),APPENDIX:(5399,6179)}
FIELD = re.compile(r"(?:发包人|承包人|监理人|项目经理|法定代表人|法定注册地址|注册地址|通讯地址|通信地址|签约地点|联系电话|电话|传真|电子邮箱|开户银行|开户行|账号|帐号|邮政编码|编号|职称)(?:[（(]全称[）)])?[：:]$")
CLAUSE = re.compile(r"^\d+(?:[.．]\d+){1,5}(?![.．\d])")
CHAPTER = re.compile(r"^(?:第.{1,8}[章节部分]|[一二三四五六七八九十]+[、．]|[a-zA-Z][）)]|[（(][一二三四五六七八九十\d]+[）)]|(?:附件[一二三四五六七八九十\d]+[：:]))")
WRAP_END = "，。；！？：:！?）)；、"
HEADER = re.compile(r"^(?:第[四五六]章(?:工程量清单专用部分|合同条款专用部分)|第\d+页共\d+页)$")


@dataclass(frozen=True)
class Block:
    raw: str
    value: str
    location: str
    kind: str
    slots: tuple
    vector: bool = False


def normalized(text):
    return re.sub(r"\s+", "", text)


def make_block(text, where, kind, slots=(), vector=False):
    offsets = [0]
    for char in text:
        offsets.append(offsets[-1] + (not char.isspace()))
    mapped = [(offsets[a], offsets[b], proof, a != b and offsets[a] == offsets[b])
              for a,b,proof in slots]
    value = normalized(text)
    if not vector and re.fullmatch(FIELD, re.sub(r"^\d+(?:[.．]\d+)*[.、]?", "", value)):
        if not mapped:
            mapped.append((len(value),len(value),"字段名与同段冒号明确留空；合同值仅限同字段",False))
    return Block(text,value,where,kind,tuple(mapped),vector)


def word_blocks(audit, ranges, include_slots):
    sections = {}
    for name,(low,high) in ranges.items():
        items = []
        for paragraph in audit["paragraphs"][low-1:high]:
            index, text = paragraph["paragraph"],paragraph["text"]
            cell = paragraph["location"]
            where = f"Word 段落 {index}"
            if cell:
                where += f" / 表 {cell['table']} 行 {cell['row']} 列 {cell['column']}"
            marks = [(m["start"],m["end"],f"{where} {m['kind']}")
                     for m in paragraph["underlines"] if include_slots and not m.get("requires_review")]
            item = make_block(text,where,"单元格" if cell else "正文",marks)
            if item.value:
                items.append(item)
        sections[name] = items
    return sections


def pdf_blocks(audit, markup, ranges):
    chunks = re.split(r"<!-- PDF 物理页 (\d+) -->\s*\n",markup)
    pages = {int(chunks[i]):chunks[i+1] for i in range(1,len(chunks),2)}
    vectors = {page["page"] for page in audit["pages"] if page.get("source")=="vector_outlines"}
    sections = {}
    for name,(low,high) in ranges.items():
        items = []
        for page in range(low,high+1):
            for table_index,part in enumerate(re.split(r"(<table>.*?</table>)",pages[page],flags=re.S)):
                if table_index % 2:
                    for row_no,row in enumerate(re.findall(r"<tr>(.*?)</tr>",part,re.S),1):
                        for col_no,cell in enumerate(re.findall(r"<td[^>]*>(.*?)</td>",row,re.S),1):
                            location=f"PDF 第 {page} 页 / 表 {table_index//2+1} 行 {row_no} 第 {col_no} 个物理格"
                            item=pdf_block(cell,location,"单元格",page in vectors)
                            if item.value:
                                items.append(item)
                else:
                    page_items=[]
                    for line_no,line in enumerate(part.splitlines(),1):
                        item=pdf_block(line,f"PDF 第 {page} 页 / 文本块 {table_index//2+1} 行 {line_no}","正文",page in vectors)
                        if not item.value or HEADER.fullmatch(item.value) or re.fullmatch(r"[\d.-]+",item.value):
                            continue
                        # 只合并典型 PDF 断行，同页标题、列表和独立字段各保留边界。
                        prev=page_items[-1] if page_items else None
                        continues = (prev and len(prev.value)>=35 and prev.value[-1] not in WRAP_END
                                     and not CLAUSE.match(item.value) and not CHAPTER.match(item.value))
                        on_next_line = (prev and prev.value.endswith(("：", ":")) and
                                        re.fullmatch(r"[_＿]{2,}[。；]?",item.value))
                        if continues or on_next_line:
                            page_items[-1]=merge_blocks((prev,item))
                        else:
                            page_items.append(item)
                    items.extend(page_items)
        sections[name]=items
    return sections


def pdf_block(text, location, kind, vector):
    """把提取成稿中的下划线标记映射到可读文字偏移。"""
    pieces,slots,offset=[],[],0
    for part in re.split(r"(<u>.*?</u>|<br>)",text):
        if part=="<br>":
            pieces.append("\n")
            offset+=1
        elif part.startswith("<u>"):
            value=unescape(part[3:-4])
            slots.append((offset,offset+len(value),f"{location} 提取证据中的带字下划线"))
            pieces.append(value)
            offset+=len(value)
        else:
            value=unescape(part)
            for match in re.finditer(r"(?<![A-Za-z0-9_])[_＿]{2,}(?![A-Za-z0-9_])",value):
                slots.append((offset+match.start(),offset+match.end(),f"{location} 提取证据中的空白线或文字占位符"))
            pieces.append(value)
            offset+=len(value)
    return make_block("".join(pieces),location,kind,slots,vector)


def merge_blocks(items):
    first=items[0]
    cumulative=0
    slots=[]
    for item in items:
        slots.extend((a+cumulative,b+cumulative,proof,whitespace) for a,b,proof,whitespace in item.slots)
        cumulative+=len(item.value)
    return Block("\n".join(i.raw for i in items),"".join(i.value for i in items),
                 "；".join(i.location for i in items),first.kind,tuple(slots),any(i.vector for i in items))


def compare_score(a,b):
    if a.kind!=b.kind:
        return 0
    if a.value==b.value:
        return 1
    one,two=CLAUSE.match(a.value),CLAUSE.match(b.value)
    if one and two and one[0]!=two[0]:
        return 0
    if a.slots and not a.vector and exclusions(a,b):
        return .94
    if min(len(a.value),len(b.value))<4:
        return 0
    return SequenceMatcher(None,a.value,b.value,autojunk=False).ratio()


def gap_pairs(left,right):
    """在相邻精确锚点之间保守地补齐相似段落和换行。"""
    n,m=len(left),len(right)
    if not n or not m or n*m>6500:
        return [],left,right
    scores=[[0.0]*(m+1) for _ in range(n+1)]
    choices={}
    for i in range(1,n+1):
        for j in range(1,m+1):
            best=max((scores[i-1][j],1,0),(scores[i][j-1],0,1))
            for ni,nj in ((1,1),(1,2),(2,1)):
                if i<ni or j<nj:
                    continue
                xs,ys=left[i-ni:i],right[j-nj:j]
                if any(item.kind!="正文" for item in (*xs,*ys)) and (ni,nj)!=(1,1):
                    continue
                a,b=merge_blocks(xs),merge_blocks(ys)
                if (ni,nj)!=(1,1) and any(CLAUSE.match(item.value) or CHAPTER.match(item.value)
                                          for item in (*xs[1:],*ys[1:])):
                    continue
                score=compare_score(a,b)
                threshold=.90 if (ni,nj)!=(1,1) else .68
                if score>=threshold:
                    best=max(best,(scores[i-ni][j-nj]+score-.45-.11*(ni+nj-2),ni,nj))
            scores[i][j],ni,nj=best
            choices[i,j]=(ni,nj)
    matches,unmatched_left,unmatched_right=[],[],[]
    i,j=n,m
    while i or j:
        ni,nj=choices[i,j] if i and j else ((1,0) if i else (0,1))
        xs,ys=left[i-ni:i],right[j-nj:j]
        if ni and nj:
            matches.append((merge_blocks(xs),merge_blocks(ys)))
        else:
            unmatched_left.extend(xs)
            unmatched_right.extend(ys)
        i,j=i-ni,j-nj
    return matches[::-1],unmatched_left[::-1],unmatched_right[::-1]


def align(left,right):
    """分组成保持文档顺序，避免跨章采用同名字段作为基准。"""
    exact=SequenceMatcher(None,[(x.kind,x.value) for x in left],[(x.kind,x.value) for x in right],autojunk=False)
    results=[]
    for op,i,j,a,b in exact.get_opcodes():
        if op=="equal":
            results.extend((x,y) for x,y in zip(left[i:j],right[a:b]))
        else:
            matches,one,two=gap_pairs(left[i:j],right[a:b])
            results.extend(matches)
            results.extend((x,None) for x in one)
            results.extend((None,y) for y in two)
    return results


ATTACHMENT_KINDS = {
    "保修书":r"(?:房屋建筑|建筑|市政)?工程质量保修书|质量保修书格式",
    "廉政":r"(?:建设工程)?廉政责任书(?:格式)?",
    "工程一览":r"承包人承揽工程项目一览表",
    "承包人材料":r"承包人提供的材料(?:和工程设备)?一览表",
    "发包人材料":r"发包人提供的材料(?:和工程设备)?一览表",
    "预付款担保":r"预付款担保(?:格式)?",
    "履约担保":r"(?:承包人)?履约(?:担保(?:格式)?|保函)",
    "支付担保":r"(?:发包人)?支付(?:担保(?:格式)?|保函)",
    "施工单位授权":r"(?:北京市建设工程)?施工总承包单位法定代表人授权(?:书)?",
    "项目终身责任":r"(?:北京市建设工程)?施工总承包单位项目负责人工程质量终身责任承诺书",
    "安全生产协议":r"安全生产管理协议",
    "项目管理机构":r"项目管理机构人员情况一览表",
}


def attachment_sections(items):
    """按附件角色分段，避免在完全不同的附件中匹配同名责任、签章或表头。"""
    groups = {"附件前置内容":[]}
    current="附件前置内容"
    for item in items:
        stripped=re.sub(r"^附件[一二三四五六七八九十\d]+[：:]", "", item.value)
        stripped=re.sub(r"[（(][^）)]{1,40}[）)]$", "", stripped)
        key=next((label for label,pattern in ATTACHMENT_KINDS.items()
                  if item.kind=="正文" and re.fullmatch(pattern,stripped)),None)
        if key is None and item.kind=="正文" and re.match(r"^附件[一二三四五六七八九十\d]+[：:]", item.value):
            key=stripped
        if key:
            current=key
            groups.setdefault(current,[])
        groups[current].append(item)
    return groups


def attachment_pairs(left,right):
    a,b=attachment_sections(left),attachment_sections(right)
    pairs=[]
    for key in dict.fromkeys((*a,*b)):
        pairs.extend(align(a.get(key,[]), b.get(key,[])))
    return pairs, {key:{"模板块数":len(a.get(key,[])),"合同块数":len(b.get(key,[]))}
                   for key in dict.fromkeys((*a,*b))}


def exclusions(a,b):
    """仅在固定文字岛唯一定位且双方可回读时排除模板填写值。"""
    if not a.slots or a.vector or a.value==b.value:
        return []
    regions=[]
    for start,end,proof,empty in sorted(a.slots):
        if regions and start<=regions[-1][1]:
            old=regions.pop()
            regions.append((old[0],max(end,old[1]),old[2]+"；"+proof,False))
        else:
            regions.append((start,end,proof,empty))
    islands=[a.value[:regions[0][0]]]
    islands.extend(a.value[left[1]:right[0]] for left,right in zip(regions,regions[1:]))
    islands.append(a.value[regions[-1][1]:])
    if len("".join(islands))<3 or not b.value.startswith(islands[0]) or not b.value.endswith(islands[-1]):
        return []
    cursors=[len(islands[0])]
    limit=len(b.value)-len(islands[-1])
    for middle in islands[1:-1]:
        pos=b.value.find(middle,cursors[-1],limit)
        if not middle or pos<0 or b.value.find(middle,pos+1,limit)>=0:
            return []
        cursors.extend((pos,pos+len(middle)))
    cursors.append(limit)
    output=[]
    for index,((start,end,proof,_),(target_start,target_end)) in enumerate(
            zip(regions,zip(cursors[::2],cursors[1::2])),1):
        if target_start>target_end:
            return []
        original,signed=a.value[start:end],b.value[target_start:target_end]
        if original==signed:
            continue
        if len(signed)>100 or "。" in signed.rstrip("。"):
            return []
        output.append({"id":f"填项{index}","template_range":[start,end],"contract_range":[target_start,target_end],
                       "template_quote":original,"contract_quote":signed,"evidence":proof})
    return output


def load_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path,content):
    path.write_text(json.dumps(content,ensure_ascii=False,indent=2),encoding="utf-8")


def prepare(job,out):
    """为每个非空证据块登记比较或复核状态，保留双方来源和未覆盖原因。"""
    source=load_json(out/"招标提取/extraction.json")
    signed=load_json(out/"合同提取/extraction.json")
    if job=="tongzhou":
        left=word_blocks(source,DOC_RANGES,True)
        text = []
        for area in (GENERAL,SPECIAL,AGREEMENT,APPENDIX):
            text.extend((f"## {area}",""))
            for item in left[area]:
                text.extend((f"<!-- {item.location} -->",item.raw,""))
        (out/"招标提取/template.md").write_text("\n".join(text),encoding="utf-8")
    else:
        left=pdf_blocks(source,(out/"招标提取/template.md").read_text(encoding="utf-8"),PDF_RANGES[job])
    right=word_blocks(signed,WORD_RANGES[job],False)
    index,units,pending,coverage={},[],[],{}
    for name in (AGREEMENT,GENERAL,SPECIAL,APPENDIX):
        a,b=left.get(name,[]),right[name]
        details={"模板范围":(DOC_RANGES if job=="tongzhou" else PDF_RANGES[job]).get(name),
                 "合同段落范围":WORD_RANGES[job][name],"模板块数":len(a),"合同块数":len(b)}
        coverage[name]=details
        if name==GENERAL:
            details["状态"]="合同引用招标原文" if job=="tongzhou" else "招标未附通用条款原文"
            if job=="tongzhou":
                assert any("详见招标文件" in block.value for block in b)
            continue
        details["状态"]="已扫描全区间，部分配对需复核"
        count=Counter()
        pairs=align(a,b) if name!=APPENDIX else None
        if name==APPENDIX:
            pairs,details["附件分组"]=attachment_pairs(a,b)
        for pos,(p,q) in enumerate(pairs,1):
            key=f"{name}-{pos:04d}"
            def evidence(block):
                return ({"位置":block.location,"提取原文":block.raw,"类型":block.kind,"矢量恢复":block.vector,
                         "模板填写线候选":[{"区间":[s,e],"证据":reason} for s,e,reason,_ in block.slots]} if block else None)
            record={"id":key,"组成":name,"模板":evidence(p),"合同":evidence(q)}
            if p is None or q is None:
                count["未配对"]+=1
                pending.append({**record,"原因":"缺少可靠对应块，待核是否移位、合并、填空、缺失或新增"})
                continue
            if p.value!=q.value and (name==APPENDIX and len(p.value)<9 or p.kind=="单元格"):
                count["表格或附件短项待核"]+=1
                pending.append({**record,"原因":"短项或表格字段的行列对应需要核实"})
                continue
            unit={"id":key,"component":name,"template":p.value,"contract":q.value,"exclusions":exclusions(p,q)}
            count["已提交比较"]+=1
            index[key]=record
            units.append(unit)
        details["计数"]=dict(count)
    coverage["数据完整性"]={"模板提取状态":source["status"],"合同提取状态":signed["status"],
                         "模板提取待核数":len(source.get("pending",[]))+sum(len(p["pending"]) for p in source.get("pages",[])),
                         "合同提取待核数":len(signed.get("pending",[]))}
    write_json(out/"对齐单元.json",{"units":units})
    write_json(out/"对齐与覆盖.json",{"coverage":coverage,"index":index,"pending":pending})
    print(f"已扫描合同四组成 | event=alignment.prepared project={job} compared={len(units)} pending={len(pending)}")


def finish(job,out):
    """归并比较结果，分别列出有证据的候选与未决原文。"""
    evidence=load_json(out/"对齐与覆盖.json")
    result=load_json(out/"包内比对.json")
    diffs=[]
    pending=evidence["pending"][:]
    summaries=Counter()
    for unit in result["units"]:
        ref=evidence["index"][unit["id"]]
        if unit["status"]=="unchanged":
            summaries["对齐后未检出固定变化"]+=1
            continue
        item={**ref,"排除数":unit["excluded_count"],"文本比较片段":unit["changes"]}
        if ref["模板"]["矢量恢复"]:
            pending.append({**item,"原因":"模板为矢量恢复，须先核查原始字形及范围再认定固定差异"})
            summaries["矢量差异待复核"]+=1
        elif ref["模板"]["模板填写线候选"] and not unit["excluded_count"]:
            pending.append({**item,"原因":"模板含填写线，但固定锚点未完全唯一匹配，不能直接认定变化"})
            summaries["填写边界待复核"]+=1
        elif ref["模板"]["模板填写线候选"] and unit["excluded_count"]:
            pending.append({**item,"原因":"同块有填写范围和变化，需确认所有边界与固定字符"})
            summaries["填写边界待复核"]+=1
        else:
            diffs.append({**item,"状态":"固定文字变化候选，需回读段落或表格确认"})
            summaries["固定变化候选"]+=1
    payload={"status":"partial","project":JOBS[job][0],"coverage":evidence["coverage"],
             "summary":dict(summaries),"included_units":result["unit_count"],
             "excluded_count":result["excluded_count"],"differences":diffs,"pending":pending}
    replay_path=out/"已核样本重放.json"
    if replay_path.is_file():
        replay=load_json(replay_path)
        payload["previously_reviewed_replay"]={k:replay[k] for k in ("unit_count","changed_count","excluded_count")}
    write_json(out/"comparison.json",payload)
    write_report(out,payload)
    print(f"已归并比较结果 | event=alignment.delivered project={job} candidates={len(diffs)} pending={len(pending)}")


def write_report(out,payload):
    """呈现已比范围、确定性重放与待复核口径。"""
    coverage=payload["coverage"]
    clinical=payload["summary"]
    report=[f"# {payload['project']} AgentScope 招标与合同比对","",
            "结论为部分完成。已扫描可获得的合同模板组成，并执行已配对单元的确定性比对。",
            "原件在本机处理。模板提取使用包内 PDF 或 Word 入口，章节及段落对齐由本地规则完成。",
            "所有待核对原文、位置和比较候选保存在 [comparison.json](comparison.json)。","",
            "| 合同组成 | 招标范围 | 合同 Word 段落 | 模板／合同块数 | 对齐提交 | 范围说明 |",
            "| --- | --- | --- | ---: | ---: | --- |"]
    for name in (AGREEMENT,GENERAL,SPECIAL,APPENDIX):
        row=coverage[name]
        span=lambda text: "–".join(map(str,text)) if text else "未附"
        report.append(f"| {name} | {span(row['模板范围'])} | {span(row['合同段落范围'])} | "
                      f"{row['模板块数']}／{row['合同块数']} | {row.get('计数',{}).get('已提交比较',0)} | {row['状态']} |")
    report.extend(("", "PDF 招标范围使用物理页号。永乐路招标范围使用本次转换后的 Word 段落号。附件分组另见 JSON。","",
                  f"- 已提交包内比较器 {payload['included_units']} 个对齐单元，排除 {payload['excluded_count']} 个经规则配对的填写范围。",
                  f"- 固定变化候选 {len(payload['differences'])} 项，待核对 {len(payload['pending'])} 条。待核条目可以是段落、表格块或矢量差异，不能直接计为新增、删除或真实固定差异。",
                  f"- 比较后暂未检出固定变化 {clinical.get('对齐后未检出固定变化',0)} 个单元。此数字包含排除值后的相同单元。",
                  "- [模板正文](招标提取/template.md) · [原件定位与范围](对齐与覆盖.json) · [包内比较结果](包内比对.json)"))
    audit=payload.get("previously_reviewed_replay")
    if audit:
        report.extend(("",f"将此前带独立复核证据的 {audit['unit_count']} 个对齐单元另行通过本次 AgentScope 重放，"
                        f"得到 {audit['changed_count']} 个变化单元。此数量与自动候选可能重叠。",
                       "[已核样本重放](已核样本重放.json) · [此前复核报告](../视觉与Skill评测.md)"))
    (out/"审查摘要.md").write_text("\n".join(report)+"\n",encoding="utf-8")


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("job",choices=JOBS)
    parser.add_argument("phase",choices=("prepare","finish"))
    args=parser.parse_args()
    target=ROOT/("合同以及招标-"+JOBS[args.job][0])/"AgentScope完整比对"
    (prepare if args.phase=="prepare" else finish)(args.job,target)
