import {useLocation,useNavigate} from 'react-router-dom';
import {readOntologyReferenceContext,requireOntologyReference,OntologyReferenceError} from './ontologyReferenceContext';
import {prepareRetainedOntologyRead,OntologyReadUnknown} from './ontologyRetainedRead';
import {useOntologyMaintenance,type OntologyAction} from './useOntologyMaintenance';
import {OntologyDefinition} from './OntologyDefinition';
import { useCallback, useEffect, useRef, useState } from "react";
import { readWorkbenchSession } from "../api/businessWorkspace";
import "./ontology.css";
import { ontologyError, ontologyRevisionLabel, validateOntologyImport } from "./ontologyPresentation";

type SalesContent = { schema_version?: "business-ontology.v1"; name: string; business_owner: string; data_owner: string; rules: { included_kinds: string[] }; metrics: { code: string; name: string }[]; mappings: { code: string }[]; objects: { code: string }[] };
type DocumentContent = { schema_version: "business-document-rules.v1"; name: string; business_owner: string; data_owner: string; scope: string; mappings: { code: string }[]; rules: { code: string; name: string; kind: "REQUIRED_SECTION" | "SINGLE_VALUE_FIELD"; section: string; field?: string }[] };
type Content = SalesContent | DocumentContent;
type DocumentCheck = { schemaVersion: string; documentTitle?: string; rulesDigest: string; sourceDigest: string; findings: { ruleCode: string; ruleName: string; status: string; evidence: { documentId: string; line: number; text: string }[] }[] };
function RuleEvidence({ value }: { value: RecordValue }) {
  const checks = value.facts.filter(f => f.action === "TEST").at(-1)?.result?.checks?.filter(c => c.schemaVersion === "document-rule-result.v1") ?? [];
  const status: Record<string, string> = { SATISFIED: "满足", MISSING: "缺失", UNKNOWN: "待确认", CONFLICT: "冲突" };
  if (!checks.length) return null;
  return <section aria-label="文档规则验证结果"><h3>文档规则验证结果</h3><p>规则版本：{ontologyRevisionLabel(value.revision_id)}。样本运行完成；以下为逐项业务判定。</p>{checks.map((check, index) => <div key={index}><p>{Object.entries(status).map(([code, label]) => `${check.findings.filter(f => f.status === code).length} 项${label}`).join(" · ")}</p>{check.findings.map(finding => <article key={finding.ruleCode}><h4>{finding.ruleName} · {status[finding.status] ?? finding.status}</h4>{finding.evidence.length ? <ul>{finding.evidence.map((line, i) => <li key={i}>{check.documentTitle ?? "原文"} · 第 {line.line} 行：{line.text}</li>)}</ul> : <p>在绑定原文中未找到相应内容。</p>}</article>)}<details><summary>规则与来源依据</summary><p className="ontology-digest">文档标识：{[...new Set(check.findings.flatMap(f => f.evidence.map(e => e.documentId)))].join("、")}<br/>规则：{check.rulesDigest}<br/>来源：{check.sourceDigest}</p></details></div>)}</section>;
}
type RecordValue = { ontology_id: string; revision_id: string; version: number; digest: string; content: Content; state: string; facts: { action: string; actor: string; result?: { checks?: DocumentCheck[] } }[] };
type Item = { ontology_id: string; revision_id: string; name: string; digest: string; version: number };
const root = "/api/workbench/v1/business-ontologies";
async function request<T>(path: string, payload?: unknown): Promise<T> {
  const session = payload ? await readWorkbenchSession() : null;
  const response = await fetch(root + path, { method: payload ? "POST" : "GET", credentials: "same-origin", headers: { Accept: "application/json", ...(payload ? { "Content-Type": "application/json", "X-CSRF-Token": session!.csrfToken } : {}) }, ...(payload ? { body: JSON.stringify(payload) } : {}) });
  const body = await response.json();
  if (!response.ok) throw new Error(body.reasonCode ?? "当前操作未完成");
  return body.result as T;
}

const labels: Record<string, string> = { CREATE: "草稿已创建", REVISE: "修改草稿已保存", VALIDATE: "定义校验通过", TEST: "样本运行完成", REVIEW: "独立审核通过", PUBLISH: "已发布", DEPRECATE: "已废弃" };
export function OntologyPage(){const routeLocation=useLocation();return <OntologyPageContent key={routeLocation.search}/>;}
function OntologyPageContent() {
  const routeLocation=useLocation(),navigate=useNavigate(),pinnedReference=useRef(false);
  const [referenceBlocked,setReferenceBlocked]=useState(false);
  const [items, setItems] = useState<Item[]>([]), [value, setValue] = useState<RecordValue | null>(null);
  const [content, setContent] = useState<Content | null>(null), [identity, setIdentity] = useState("sales-diagnosis"), [revision, setRevision] = useState("r1");
  const [reason, setReason] = useState("业务定义维护"), [message, setMessage] = useState(""), [busy, setBusy] = useState(false);
  const [editing, setEditing] = useState(false);
  const [detailTab,setDetailTab]=useState<'objects'|'rules'|'agent'|'impact'>('objects'),[showHistory,setShowHistory]=useState(false);
  const [definitionText,setDefinitionText]=useState<string|null>(null),[definitionError,setDefinitionError]=useState(""),[editorMode,setEditorMode]=useState<"structure"|"natural">("structure"),[requestedChange,setRequestedChange]=useState(""),[confirmSave,setConfirmSave]=useState(false);
  const sequence = useRef(0);
  const [fileName, setFileName] = useState("");
  const [readUnknown,setReadUnknown]=useState(false);
  const [directoryNotice,setDirectoryNotice]=useState("");
  const dirty = !!value && (!!definitionError || JSON.stringify(content) !== JSON.stringify(value.content) || revision !== value.revision_id);
  const maintenance=useOntologyMaintenance(identity);
  const can=(action:string)=>!referenceBlocked&&maintenance.ready&&maintenance.allowed.includes(action as OntologyAction);
  const locked=referenceBlocked||busy||maintenance.checking||!!maintenance.pending;
  const applyRecord=useCallback((v:RecordValue)=>{validateOntologyImport(v.content);setReferenceBlocked(false);setValue(v);setContent(v.content);setIdentity(v.ontology_id);setRevision(v.revision_id);setFileName("");setEditing(false);setDefinitionText(null);setDefinitionError("");setConfirmSave(false);setRequestedChange("");setEditorMode("structure");setDetailTab("objects");setShowHistory(false);const url=new URL(location.href);url.searchParams.set('ontology',v.ontology_id);url.searchParams.set('revision',v.revision_id);if(pinnedReference.current)url.searchParams.set('digest',v.digest);history.replaceState(history.state,'',url)},[]);
  const withdrawRead=useCallback(()=>{setValue(null);setContent(null);setEditing(false);setDefinitionText(null);setDefinitionError('');setRequestedChange('');setConfirmSave(false);setShowHistory(false)},[]);
  const readDetail=useCallback(async(id:string,rev:string,current:number,expectedDigest:string|null=null)=>{
    const path=`/${encodeURIComponent(id)}/revisions/${encodeURIComponent(rev)}`;
    setReadUnknown(false);
    const read=async()=>requireOntologyReference(await request<RecordValue>(path),{identity:id,revision:rev,digest:expectedDigest});
    try{return await read()}catch(error){
      if(!(error instanceof Error)||error.message!=='AUTHORIZATION_NOT_FOUND')throw error;
      try{await prepareRetainedOntologyRead(id,rev,()=>current===sequence.current);return await read()}catch(recovery){if(current===sequence.current)setReadUnknown(recovery instanceof OntologyReadUnknown);throw recovery}
    }
  },[]);
  const refresh=useCallback(async()=>{setItems((await request<{items:Item[]}>("")).items)},[]);
  useEffect(()=>{
    let active=true;
    const tracker=sequence,current=++tracker.current;
    const currentRoute=()=>active&&current===sequence.current;
    void(async()=>{
      try{
        const context=readOntologyReferenceContext(routeLocation.search);
        pinnedReference.current=!!context.reference?.digest;
        if(context.reference?.digest&&context.capabilityReturn){
          // A fixed capability reference has its own exact READ authorization.
          // The optional directory must neither gate nor replace that version.
          void request<{items:Item[]}>("").then(list=>{
            if(currentRoute())setItems(list.items);
          }).catch(()=>{
            if(currentRoute())setDirectoryNotice("本体目录暂未读到，可返回原能力继续查看。");
          });
        }else{
          const list=await request<{items:Item[]}>("");
          if(!currentRoute())return;
          setItems(list.items);
        }
        if(context.reference){
          const {identity:id,revision:rev,digest}=context.reference;
          const v=await readDetail(id,rev,current,digest);
          if(currentRoute())applyRecord(v);
        }
      }catch(error){
        if(currentRoute()){
          withdrawRead();
          setReferenceBlocked(error instanceof OntologyReferenceError||pinnedReference.current);
          setMessage(ontologyError(error));
        }
      }
    })();
    return()=>{active=false;tracker.current++};
  },[routeLocation.search,applyRecord,readDetail,withdrawRead]);
  const load=useCallback(async(id:string,rev:string,force=false)=>{
    if(dirty&&!force){setMessage("有尚未保存的后继编辑，请先保存或取消编辑，再切换版本。");return}
    const current=++sequence.current;setBusy(true);setMessage("");const expected=items.find(item=>item.ontology_id===id&&item.revision_id===rev)?.digest??null;withdrawRead();
    try{const v=await readDetail(id,rev,current,expected);if(current===sequence.current)applyRecord(v)}catch(error){if(current===sequence.current){withdrawRead();setReferenceBlocked(error instanceof OntologyReferenceError||pinnedReference.current)}throw error}finally{if(current===sequence.current)setBusy(false)}
  },[dirty,applyRecord,readDetail,items,withdrawRead]);
  const consumedReceipt=useRef('');
  useEffect(()=>{const r=maintenance.receipt;if(!r||r.commandKey===consumedReceipt.current)return;consumedReceipt.current=r.commandKey;void load(r.ontologyId,r.outcome.revision_id,true).then(refresh).then(()=>setMessage(labels[r.action])).catch(e=>setMessage(`已收到提交结果，详情暂未读到：${ontologyError(e)}`))},[maintenance.receipt,load,refresh]);
  async function act(action:string){
    if(definitionError||locked||!can(action))return;
    await maintenance.submit(action as OntologyAction,{expectedVersion:value?.version??0,reason,...(action==='CREATE'?{content}:action==='REVISE'?{content,baseRevision:value?.revision_id,baseDigest:value?.digest}:{revision:value?.revision_id,digest:value?.digest})});
  }
  const quickRules = content ? (content.schema_version === "business-document-rules.v1" ? <section aria-label="文档核对规则"><h3>文档核对规则</h3><p>适用范围：{content.scope}</p><ul>{content.rules.map(rule => <li key={rule.code}><strong>{rule.name}</strong> · {rule.kind === "REQUIRED_SECTION" ? "必备章节" : "单一字段值"}<label>核对章节 · {rule.name}<input disabled={locked || !editing || !!definitionError} value={rule.section} onChange={event => {setDefinitionText(null); setConfirmSave(false); setContent({ ...content, rules: content.rules.map(item => item.code === rule.code ? { ...item, section: event.target.value } : item) })}}/></label>{rule.kind === "SINGLE_VALUE_FIELD" && <label>字段名称 · {rule.name}<input disabled={locked || !editing || !!definitionError} value={rule.field ?? ""} onChange={event => {setDefinitionText(null); setConfirmSave(false); setContent({ ...content, rules: content.rules.map(item => item.code === rule.code ? { ...item, field: event.target.value } : item) })}}/></label>}</li>)}</ul><p>{content.mappings.length} 个来源映射。满足表示匹配已定义规则，不代表业务内容正确；缺失、待确认和冲突会分别显示。</p></section> : <><label className="ontology-check"><input disabled={locked || !editing || !!definitionError} type="checkbox" checked={content.rules.included_kinds.includes("RETURN")} onChange={e => {setDefinitionText(null); setConfirmSave(false); setContent({ ...content, rules: { ...content.rules, included_kinds: e.target.checked ? ["SALE", "RETURN"] : ["SALE"] } })}} />销售金额冲减退货</label><p>取消记录始终排除；各币种分别计算。变更口径需创建后继修订并重新审核。</p><h3>指标与对象</h3><ul>{content.metrics.map(m => <li key={m.code}>{m.name}</li>)}</ul><p>{content.objects.length} 类业务对象 · {content.mappings.length} 个来源映射</p></>) : null;
  return <main className={"ontology-page"+(editing?" ontology-edit-view":"")}><nav aria-label="面包屑">{editing&&value?<button className="ontology-back" type="button" disabled={locked} onClick={()=>{if(dirty||requestedChange.trim()){setMessage('有未保存的修改或描述，请先保存修改，或选择取消编辑。');return}setEditing(false)}}>← 返回详情</button>:<><a href="/catalog">企业资源</a> / 业务本体</>}</nav><header>{!editing&&<p className="ontology-eyebrow">业务标准与口径</p>}<h1>{value?(editing?`修改 ${value.content.name}`:value.content.name):'业务本体'}</h1>{!value&&<p>管理销售口径与文档核对规则，让每次分析使用可确认、可追溯的业务定义。</p>}{editing?<p className="ontology-edit-subtitle">本体 · 修改草稿{value?` · 基于 ${ontologyRevisionLabel(value.revision_id)}`:' · 尚未保存'}</p>:<span className="ontology-badge">合成测试资料</span>}</header>
    {directoryNotice&&<p className="ontology-notice">{directoryNotice}</p>}
    <div role="status" aria-live="polite" className="ontology-message">{referenceBlocked?message:maintenance.message||message}</div>{maintenance.pending&&<div className="ontology-notice"><p>正在核对本次提交结果，暂不接受新的维护提交。</p><button type="button" disabled={maintenance.checking} onClick={()=>void maintenance.recover()}>核对提交结果</button></div>}
    {readUnknown&&<button type="button" disabled={busy} onClick={()=>{const q=new URLSearchParams(location.search),id=q.get('ontology'),rev=q.get('revision');if(id&&rev)void load(id,rev,true).catch(e=>setMessage(ontologyError(e)))}}>核对读取结果</button>}
    <div className={"ontology-layout"+(editing?" ontology-editing":value?" ontology-selected":"")}><section aria-label="业务定义目录"><h2>业务定义目录</h2><p>仅显示当前账号有权查看的修订。</p><button disabled={locked} onClick={() => refresh().catch(e => setMessage(ontologyError(e)))}>刷新目录</button>{items.length === 0 && <p>暂无可见定义。</p>}{items.map(i => <button className="ontology-item" disabled={locked} aria-pressed={value?.ontology_id === i.ontology_id && value?.revision_id === i.revision_id} key={i.ontology_id + i.revision_id} onClick={() => load(i.ontology_id, i.revision_id).catch(e => setMessage(ontologyError(e)))}><strong>{i.name}</strong><span className="ontology-revision" title={i.revision_id}>{ontologyRevisionLabel(i.revision_id)}</span></button>)}</section>
    <section aria-label="业务定义维护">{!value&&!referenceBlocked&&maintenance.creationAvailable&&<h2>创建业务定义</h2>}{value&&!editing&&<><div className="ontology-detail-heading"><p>本体 · 当前查看 {ontologyRevisionLabel(value.revision_id)} · {labels[value.state]??value.state}</p><button type="button" onClick={()=>setShowHistory(!showHistory)}>历史记录</button><button type="button" onClick={()=>{setValue(null);setContent(null);setDefinitionText(null);setDefinitionError('');setRequestedChange('');setShowHistory(false);const url=new URL(location.href);url.searchParams.delete('ontology');url.searchParams.delete('revision');url.searchParams.delete('digest');url.searchParams.delete('capabilityReturn');navigate(url.pathname+url.search,{replace:true})}}>返回目录</button></div>{showHistory&&<section aria-label="本体历史记录"><h3>已有可读修订</h3><p>仅展示当前目录返回的本体修订；未列出不代表不存在。</p>{items.filter(i=>i.ontology_id===value.ontology_id).map(i=><button type="button" key={i.revision_id} disabled={locked} onClick={()=>load(i.ontology_id,i.revision_id).catch(e=>setMessage(ontologyError(e)))}>{ontologyRevisionLabel(i.revision_id)}{i.revision_id===value.revision_id?' · 正在查看':''}</button>)}<details><summary>所查看修订的操作记录</summary><ol>{value.facts.map((f,i)=><li key={i}>{labels[f.action]??f.action} · {f.actor}</li>)}</ol></details></section>}<div className="ontology-detail-tabs" role="group" aria-label="本体详情">{([['objects','对象与关系'],['rules','规则与来源'],['agent','Agent使用'],['impact','引用与影响']] as const).map(([key,label])=><button type="button" key={key} aria-pressed={detailTab===key} onClick={()=>setDetailTab(key)}>{label}</button>)}</div></>}{!value && !referenceBlocked && maintenance.creationAvailable && <label className="ontology-file">导入业务定义包<span className="ontology-file-button">选择定义文件</span><span className="ontology-file-name">{fileName || "尚未选择文件（JSON）"}</span><input type="file" accept=".json" disabled={locked} onChange={async event => { try { const file = event.target.files?.[0]; if (!file) return; if (file.size > 98304) throw new Error("定义包过大"); const parsed: unknown = JSON.parse(await file.text()); validateOntologyImport(parsed); const v = parsed as Content; setContent(v); setValue(null); setEditing(true); setDefinitionText(null); setDefinitionError(""); setConfirmSave(false); setFileName(file.name); setMessage("定义包已载入，保存后由服务端校验"); } catch (e) { setMessage(ontologyError(e)); } }} /></label>}
    {!value && !referenceBlocked && maintenance.creationAvailable && <label>业务定义标识<input value={identity} onChange={e => setIdentity(e.target.value)} /></label>}
    {dirty && <div className="ontology-notice"><strong>正在编辑后继草稿，已保存修订保持不变。</strong><p>保存后形成修改草稿，验证和发布前不会用于新的执行。</p><button disabled={locked} onClick={() => { setContent(value!.content); setRevision(value!.revision_id); setEditing(false); setDefinitionText(null); setDefinitionError(""); setConfirmSave(false); setMessage("已放弃后继编辑，重新显示已保存修订。"); }}>放弃未保存编辑</button></div>}{content && (editing||!value||detailTab==='rules') && <><section className="ontology-modification-card" aria-label="本次修改">{editing&&<h3>本次修改</h3>}<div className="ontology-modification-grid"><div><label>业务名称<input disabled={locked || !editing || !!definitionError} value={content.name} onChange={e => {setDefinitionText(null); setConfirmSave(false); setContent({ ...content, name: e.target.value })}} /></label><div className="ontology-fields"><label>业务负责人<input disabled={locked || !editing || !!definitionError} value={content.business_owner} onChange={e => {setDefinitionText(null); setConfirmSave(false); setContent({ ...content, business_owner: e.target.value })}} /></label><label>数据负责人<input disabled={locked || !editing || !!definitionError} value={content.data_owner} onChange={e => {setDefinitionText(null); setConfirmSave(false); setContent({ ...content, data_owner: e.target.value })}} /></label></div></div>{editing&&<aside className="ontology-edit-meta"><span>修改去向</span><strong>后继修订</strong><p>本次编辑尚未保存</p></aside>}</div>{editing&&<p className="ontology-hint">用途与使用边界暂未提供独立保存字段；现有规则、动作约束和来源保留在完整定义中。</p>}</section>{!editing&&quickRules}</>}
    {content&&<section className="ontology-editor" aria-label="本体定义"><h3>本体定义</h3><div className={editing?'ontology-edit-workspace':''}>{editing&&<div className="ontology-edit-input"><div className="ontology-editor-tabs" role="group" aria-label="本体编辑方式"><button type="button" aria-pressed={editorMode==='natural'} onClick={()=>setEditorMode('natural')}>描述修改</button><button type="button" aria-pressed={editorMode==='structure'} onClick={()=>setEditorMode('structure')}>结构化定义</button></div>{editorMode==='natural'?<><label>希望怎样修改本体？<textarea disabled={locked} value={requestedChange} onChange={e=>setRequestedChange(e.target.value)} placeholder="描述要补充或修正的对象、关系或规则"/></label><p>描述修改建议尚未接入。此处文字未提交，也不会改动定义；当前可切换结构化定义编辑。</p><button type="button" disabled>生成修改建议（待接入）</button></>:<label>完整结构化定义 · JSON<textarea disabled={locked} className="ontology-code" spellCheck={false} value={definitionText??JSON.stringify(content,null,2)} onChange={e=>{const raw=e.target.value;setDefinitionText(raw);setConfirmSave(false);try{const parsed:unknown=JSON.parse(raw);validateOntologyImport(parsed);setContent(parsed as Content);setDefinitionError('')}catch(error){setDefinitionError(ontologyError(error))}}}/></label>}{definitionError&&<p role="alert">{definitionError} 当前文本仅在本页保留，尚未保存；下方仍为上一份可解析定义，不代表当前文本。</p>}<p>保存形成新修订；修改后需重新验证，已有发布版本和任务引用保持不变。</p></div>}<OntologyDefinition tab={editing||!value?'all':detailTab} content={content} versionLabel={editing?'本地未保存候选':`正在查看 ${ontologyRevisionLabel(value?.revision_id??revision)}`}/></div>{editing&&<details className="ontology-quick-fields"><summary>已有规则字段</summary>{quickRules}</details>}</section>}
    {maintenance.allowed.length>0&&<label>维护说明<input disabled={locked} value={reason} onChange={e => setReason(e.target.value)} /></label>}<div className="ontology-actions">
      {!value && can('CREATE') && <button disabled={locked || !content || !!definitionError} onClick={() => act("CREATE")}>保存草稿</button>}
      {value && !editing && can('REVISE') && value.state !== "DEPRECATE" && <button disabled={locked} onClick={() => setEditing(true)}>{value.state === "PUBLISH" ? "修改定义" : "继续编辑"}</button>}
      {value && editing && can('REVISE') && <><button disabled={locked || !dirty || !!definitionError} onClick={() => setConfirmSave(true)}>保存修改</button><button disabled={locked} onClick={() => { setContent(value.content); setEditing(false); setDefinitionText(null); setDefinitionError(""); setConfirmSave(false); }}>取消编辑</button></>}
      {value && !editing && !dirty && can(({CREATE:"VALIDATE",REVISE:"VALIDATE",VALIDATE:"TEST",TEST:"REVIEW",REVIEW:"PUBLISH"} as Record<string,string>)[value.state]) && ({CREATE:"VALIDATE",REVISE:"VALIDATE",VALIDATE:"TEST",TEST:"REVIEW",REVIEW:"PUBLISH"} as Record<string,string>)[value.state] && <button disabled={locked} onClick={() => act(({CREATE:"VALIDATE",REVISE:"VALIDATE",VALIDATE:"TEST",TEST:"REVIEW",REVIEW:"PUBLISH"} as Record<string,string>)[value.state])}>{({CREATE:"验证定义",REVISE:"验证定义",VALIDATE:"运行样本",TEST:"独立审核",REVIEW:"发布定义"} as Record<string,string>)[value.state]}</button>}
      {value?.state === "TEST" && !editing && <p>当前业务定义发布策略要求由另一位有权限的审核人审核；样本运行完成不代表每项业务规则均满足。</p>}
      {value?.state === "PUBLISH" && !editing && can('DEPRECATE') && <details><summary>更多操作</summary><button disabled={locked} onClick={() => act("DEPRECATE")}>废弃定义</button></details>}
    </div>
    {value&&editing&&can('REVISE')&&confirmSave&&!definitionError&&<section aria-label="确认修改差异"><h3>确认本次差异</h3><div className="ontology-table"><table><thead><tr><th>修改项</th><th>修改前</th><th>修改后</th></tr></thead><tbody>{Object.keys({...value.content,...content}).filter(k=>JSON.stringify((value.content as unknown as Record<string,unknown>)[k])!==JSON.stringify((content as unknown as Record<string,unknown>)[k])).map(k=><tr key={k}><th>{({name:'业务名称',business_owner:'业务负责人',data_owner:'数据负责人',objects:'对象定义',relations:'类型关系',metrics:'指标口径',mappings:'来源映射',rules:'规则',actions:'动作边界',scope:'适用范围'} as Record<string,string>)[k]??k}</th><td><pre>{JSON.stringify((value.content as unknown as Record<string,unknown>)[k],null,2)??'未登记'}</pre></td><td><pre>{JSON.stringify((content as unknown as Record<string,unknown>)[k],null,2)??'未登记'}</pre></td></tr>)}</tbody></table></div><p>确认仅保存后继修订，不发布或升级已有引用。</p><button disabled={locked} onClick={()=>act('REVISE')}>确认差异并保存修改</button><button onClick={()=>setConfirmSave(false)}>返回修改</button></section>}
    {value && <>{(editing||detailTab==='rules')&&<RuleEvidence value={value}/>}<h3>定义状态：{labels[value.state] ?? value.state}</h3><details><summary>查看变更记录</summary><ol>{value.facts.map((f, i) => <li key={i}>{labels[f.action] ?? f.action} · {f.actor}</li>)}</ol></details><details><summary>查看精确版本与依据</summary><p className="ontology-digest">{value.ontology_id} / {value.revision_id}<br />{value.digest}</p><button type="button" onClick={()=>void Promise.resolve().then(()=>navigator.clipboard.writeText(value.revision_id)).then(()=>setMessage('修订标识已复制。')).catch(()=>setMessage('自动复制未完成，可在详情中选择修订标识复制。'))}>复制修订标识</button></details>{!dirty && value.content.schema_version !== "business-document-rules.v1" && value.state === "PUBLISH" && <a href={`/ontology/sales?ontology=${encodeURIComponent(value.ontology_id)}&revision=${encodeURIComponent(value.revision_id)}`}>使用此版本进行销售诊断 →</a>}</>}
    </section></div></main>;
}
