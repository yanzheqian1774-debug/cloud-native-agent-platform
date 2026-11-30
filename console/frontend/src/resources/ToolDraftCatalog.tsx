import {useEffect,useState} from 'react';
import {Link,useSearchParams} from 'react-router-dom';
import {getWorkbenchSession,workbenchPrincipalKey} from '../api/digitalEmployees';
import {discoverToolDefinitions,listToolDrafts} from '../api/toolDefinitions';
import type {MaintenanceDiscovery} from '../api/capabilityToolMaintenanceAccess';
import {SkillCatalogCard,type SkillCardStatus} from './SkillCatalogCard';
function publication(revision:string,published?:string|null,draft?:string|null):SkillCardStatus{
 return revision===published?{label:'当前发布',tone:'green',basis:'publication'}:revision===draft?{label:'修改草稿',tone:'amber',basis:'publication'}:{label:'版本状态待核对',tone:'neutral',basis:'publication'};
}
export function ToolDraftCatalog(){
 const [params,setParams]=useSearchParams(),cursor=params.get('draftCursor')??'',after=params.get('toolDiscoveryAfter'),key=JSON.stringify([cursor,after]);
 const [data,setData]=useState<{key:string;principal:string;value:Awaited<ReturnType<typeof listToolDrafts>>;discovery:MaintenanceDiscovery|null;discoveryError:boolean;discoveryPending:boolean}|null>(null),[error,setError]=useState<string|null>(null),[retry,setRetry]=useState(0),[expired,setExpired]=useState(false);
 useEffect(()=>{const controller=new AbortController();const expire=()=>{controller.abort();setData(null);setExpired(true)};window.addEventListener('workbench-session-expired',expire);
 getWorkbenchSession(controller.signal).then(async session=>{const principal=workbenchPrincipalKey(session);if(controller.signal.aborted)return;setData(current=>current&&current.principal!==principal?null:current);const value=await listToolDrafts(cursor,principal,controller.signal);if(controller.signal.aborted)return;setData({key,principal,value,discovery:null,discoveryError:false,discoveryPending:true});setError(null);
 let discovery:MaintenanceDiscovery|null=null,discoveryError=false;try{discovery=await discoverToolDefinitions(principal,after,controller.signal)}catch(cause){const error=cause as {code?:string;status?:number};if(error.code==='MAINTENANCE_IDENTITY_CHANGED'||error.status===401){if(!controller.signal.aborted){setData(null);setExpired(true)}return}discoveryError=true}
 if(!controller.signal.aborted)setData(current=>current?.key===key&&current.principal===principal?{...current,discovery,discoveryError,discoveryPending:false}:current)}).catch(()=>{if(!controller.signal.aborted)setError('工具目录未能读回，不能判断是否没有工具。')});
 return()=>{controller.abort();window.removeEventListener('workbench-session-expired',expire)}},[cursor,after,key,retry]);
 const page=data?.key===key?data:null,value=page?.value,discovery=page?.discovery;
 const readable=new Set(value?.items.map(item=>JSON.stringify([item.toolId,item.revisionId]))),eligible=discovery?.items.filter(item=>!readable.has(JSON.stringify([item.selection.identity,item.selection.revision])))??[];
 function move(next:string){const p=new URLSearchParams(params);if(next)p.set('draftCursor',next);else p.delete('draftCursor');setParams(p)}
 function moveDiscovery(next:string|null){const p=new URLSearchParams(params);if(next)p.set('toolDiscoveryAfter',next);else p.delete('toolDiscoveryAfter');setParams(p)}
 if(expired)return null;
 return <section aria-label="导入的工具定义"><h2>导入的工具定义</h2>{error?<p role="alert">{error}<button onClick={()=>setRetry(x=>x+1)}>重新读取工具目录</button></p>:!value?<p role="status">正在读取工具目录…</p>:<>
 {value.items.length>0&&<div className="f3-tools-grid">{value.items.map(item=><SkillCatalogCard key={item.toolId} icon="tool" name={item.name} purpose={item.purpose} statuses={[publication(item.revisionId,item.publishedRevisionId,item.draftRevisionId)]} attribution={item.sourceKind==='API'?'API 描述':'平台插件'} details={<Link className="skill-card-detail" to={'/tools/draft?'+new URLSearchParams({id:item.toolId,revision:item.revisionId,...(item.digest?{digest:item.digest}:{})})}>查看工具定义</Link>}/>)}</div>}
 {cursor&&<button onClick={()=>move('')}>返回首批工具</button>}{value.nextCursor&&<button onClick={()=>move(value.nextCursor!)}>下一批工具</button>}
 {eligible.length>0&&<><h3>可继续打开的工具</h3><p>先查看名称和发布状态，打开后核对完整用途与准确内容。</p><div className="f3-tools-grid">{eligible.map(item=><SkillCatalogCard key={item.selection.identity+item.selection.revision} icon="tool" name={item.name} purpose={null} statuses={[publication(item.selection.revision,item.publishedRevisionId,item.draftRevisionId)]} attribution="选择后核对完整定义" details={<Link className="skill-card-detail" to={'/tools/draft?'+new URLSearchParams({id:item.selection.identity,revision:item.selection.revision,digest:item.selection.digest})}>打开并核对</Link>}/>)}</div></>}
 {page?.discoveryPending?<p role="status">正在查找可打开工具…</p>:(!discovery||!discovery.available||page?.discoveryError)&&<p role="status">可发现的工具范围暂未核对完成，不能据此判断没有工具。<button onClick={()=>setRetry(x=>x+1)}>重新核对工具目录</button></p>}
 {discovery?.available&&!value.items.length&&!eligible.length&&<p role="status">本批尚未发现可打开的工具；这不代表其他批次或范围没有工具。</p>}
 {after&&<button onClick={()=>moveDiscovery(null)}>返回首批可核对工具</button>}{discovery?.available&&discovery.nextAfter&&<button onClick={()=>moveDiscovery(discovery.nextAfter)}>继续查看可核对工具</button>}
 </>}</section>;
}
