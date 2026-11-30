import {ExactPlanningUsage} from './ExactPlanningUsage';
import {useEffect,useState} from 'react';
import {Link,useSearchParams} from 'react-router-dom';
import {readWorkbenchSession,WorkbenchRequestError} from '../api/businessWorkspace';
import {conversationScope} from '../problems/conversationViewState';
import {PageHeader} from '../components/WorkspacePrimitives';
import './ExecutionOperationsPage.css';

type Item={reservation_id:string;invocation_id:string;created_at:string;status:'ESTIMATE_SETTLED'|'PENDING_RECONCILIATION';actual_cost_microusd:number|null;worst_case_cost_microusd:number;input_tokens:number|null;output_tokens:number|null};
type Usage={schemaVersion:'provider-usage-directory.v1';subject:string;tenantId:string;securityDomain:string;ledgerId:string;scope:'CONFIGURED_LEDGER';providerInvoice:'NOT_VERIFIED';totals:{reserved:number;settled:number;retained:number;settled_microusd:number;retained_microusd:number};items:Item[];nextCursor:string|null};
const integer=(v:unknown):v is number=>typeof v==='number'&&Number.isSafeInteger(v)&&v>=0;
const usd=(n:number)=>'USD '+(BigInt(n)/1000000n)+'.'+(BigInt(n)%1000000n).toString().padStart(6,'0');
export function OwnedPlanningUsagePage(){
 const [params]=useSearchParams();const invocation=params.get('invocation');
 return invocation?<ExactPlanningUsage key={invocation} invocation={invocation}/>:<LedgerUsagePage/>;
}
function LedgerUsagePage(){
 const [params,setParams]=useSearchParams(),after=params.get('after')??'',selected=params.get('reservation')??'';
 const [data,setData]=useState<Usage|null>(null),[error,setError]=useState(''),[revision,setRevision]=useState(0);
 useEffect(()=>{
  let live=true;const controller=new AbortController();let timer:ReturnType<typeof setTimeout>|undefined;
  const withdraw=()=>{live=false;controller.abort();setData(null);setError('登录状态已变化，请重新读取。')};
  const focus=()=>{setData(null);setRevision(v=>v+1)};
  async function load(){
   setData(null);setError('');
   const signal=AbortSignal.any([controller.signal,AbortSignal.timeout(30000)]),session=await readWorkbenchSession(signal);
   const until=Math.min(Date.now()+30000,Date.parse(session.session.expiresAt),...(session.session.idleExpiresAt?[Date.parse(session.session.idleExpiresAt)]:[]));if(!Number.isFinite(until)||until<=Date.now())throw Error('登录或读取快照已到期。');
   const q=new URLSearchParams({limit:'25'});if(after)q.set('after',after);
   const response=await fetch('/api/workbench/v1/planning-v2/usage?'+q,{credentials:'same-origin',signal,headers:{Accept:'application/json'}});
   const body=await response.json();
   if(response.status===401)window.dispatchEvent(new Event('workbench-session-expired'));
   if(!response.ok)throw new WorkbenchRequestError(body.reasonCode??'PROVIDER_USAGE_UNAVAILABLE',response.status);
   const v=body.result as Usage;
   if(v?.schemaVersion!=='provider-usage-directory.v1'||v.subject!==session.principal.principalId||v.tenantId!==session.principal.tenantId||v.securityDomain!==session.principal.securityDomain||v.scope!=='CONFIGURED_LEDGER'||v.providerInvoice!=='NOT_VERIFIED'||!v.totals||[v.totals.reserved,v.totals.settled,v.totals.retained,v.totals.settled_microusd,v.totals.retained_microusd].some(x=>!integer(x))||v.totals.reserved!==v.totals.settled+v.totals.retained||!Array.isArray(v.items)||v.items.length>25||v.items.some(i=>!i.reservation_id||!i.invocation_id||!integer(i.worst_case_cost_microusd)||!Number.isFinite(Date.parse(i.created_at))||(i.status==='ESTIMATE_SETTLED'?(!integer(i.actual_cost_microusd)||!integer(i.input_tokens)||!integer(i.output_tokens)):(i.status!=='PENDING_RECONCILIATION'||i.actual_cost_microusd!==null)))||(v.nextCursor!==null&&typeof v.nextCursor!=='string'))throw Error('计量记录格式尚未核实。');
   if(conversationScope(await readWorkbenchSession(signal))!==conversationScope(session))throw Error('登录身份已变化。');
   if(until<=Date.now())throw Error('登录或读取快照已到期。');
   if(live){setData(v);timer=setTimeout(()=>{setData(null);setError('本次计量快照已到期，请重新读取。')},Math.max(0,until-Date.now()))}
  }
  void load().catch(e=>{if(live){setData(null);setError(e instanceof Error?e.message:'计量记录暂不可读取。')}});
  window.addEventListener('workbench-session-expired',withdraw);window.addEventListener('focus',focus);
  return()=>{live=false;controller.abort();clearTimeout(timer);window.removeEventListener('workbench-session-expired',withdraw);window.removeEventListener('focus',focus)};
 },[after,revision]);
 const item=data?.items.find(i=>i.reservation_id===selected);
 function choose(patch:Record<string,string>){setParams(p=>{const n=new URLSearchParams(p);for(const[k,v]of Object.entries(patch)){if(v)n.set(k,v);else n.delete(k)}return n})}
 return <main className="px-page execution-operations"><PageHeader eyebrow="运营与治理" title="费用与使用量" description="按当前成本读取权限核对配置账本；任务与成果可独立查看。" actions={<><button onClick={()=>{setData(null);setRevision(v=>v+1)}}>重新读取计量记录</button><Link to="/tasks">返回我的任务</Link></>}/>
 <section className="operations-scope"><p>仅有当前账本读取资格时展示汇总。结算数是平台记账（可能按上界估算），预留保留不等于已付费用或零费用；远端结果与供应商账单未由本页判定。本页不发起模型调用或结算。</p>{!data&&!error&&<p role="status">正在读取计量摘要…</p>}{error&&<p role="alert">计量记录当前不可读取；不影响查看任务。{error}</p>}</section>
 {data&&<><section className="operations-metrics" aria-label="账本计量统计">{[['已预留调用',data.totals.reserved],['平台结算笔数',data.totals.settled],['未结算预留保留',data.totals.retained],['平台结算记账',usd(data.totals.settled_microusd)],['保留预留上界',usd(data.totals.retained_microusd)]].map(([label,value])=><article key={label}><span>{label}</span><strong>{value}</strong></article>)}</section>
 <section className="operations-content"><div className="operations-table"><table><caption>当前页原计量记录</caption><thead><tr><th>保存时间</th><th>状态</th><th>金额</th><th>明细</th></tr></thead><tbody>{data.items.map(i=><tr key={i.reservation_id}><td>{new Date(i.created_at).toLocaleString('zh-CN')}</td><td>{i.status==='ESTIMATE_SETTLED'?'平台结算记账':'原预留保留，结果待核实'}</td><td>{i.actual_cost_microusd===null?'尚未结算':usd(i.actual_cost_microusd)}</td><td><button onClick={()=>choose({reservation:i.reservation_id})}>查看原计量</button></td></tr>)}</tbody></table></div>{!data.items.length&&<p>当前账本分页没有记录。</p>}<nav aria-label="计量分页"><button disabled={!after} onClick={()=>choose({after:'',reservation:''})}>返回首页</button><button disabled={!data.nextCursor} onClick={()=>choose({after:data.nextCursor??'',reservation:''})}>下一页</button></nav></section></>}
 {item&&<section className="operations-content" aria-label="原计量详情"><h2>原计量详情</h2><p>预留上界：{usd(item.worst_case_cost_microusd)}</p>{item.actual_cost_microusd!==null?<p>平台结算记账：{usd(item.actual_cost_microusd)} · 输入 {item.input_tokens} Token · 输出 {item.output_tokens} Token</p>:<p>预留保留；不能认定远端未处理或零费用。</p>}<details><summary>原记录标识</summary><p>调用：{item.invocation_id}</p><p>预留：{item.reservation_id}</p></details></section>}
 </main>;
}
