import {useCatalogueSelection,type CatalogueSelectionContext} from './useCatalogueSelection';
import {useEffect,useEffectEvent,useMemo,useState} from 'react';
import {readDraftAssistance,readWorkbenchSession} from '../api/businessWorkspace';
import type {SourceReference} from '../api/conversationActions';
import {conversationScope} from './conversationViewState';
import {readConversationCatalogue,incompleteCatalogueWithoutMatch,type CatalogueView} from './conversationCatalogueProjection';
import {ConversationInputSource} from './ConversationInputSource';
import './ConversationCatalogue.css';
export function ConversationCatalogue({response,source,scope,selectionContext,onReadUnavailable}:{response:unknown;onReadUnavailable?:()=>void;source?:SourceReference|null;scope?:string;selectionContext?:CatalogueSelectionContext}){
 const immediate=useMemo(()=>readConversationCatalogue(response),[response]),[observed,setObserved]=useState<{key:string;value:unknown}|null>(null),[attempt,setAttempt]=useState(0);
 const reportReadUnavailable=useEffectEvent(()=>onReadUnavailable?.());
 const draft=source?.kind==='DRAFT'?source:undefined;
 const route=response&&typeof response==='object'&&'conversationRoute'in response?response.conversationRoute:undefined;
 const frame=route&&typeof route==='object'&&'candidateFrameDigest'in route&&typeof route.candidateFrameDigest==='string'&&/^[a-f0-9]{64}$/.test(route.candidateFrameDigest)?route.candidateFrameDigest:undefined;
 const hasObservation=!!response&&typeof response==='object'&&'catalogueObservation'in response;
 const directAnswer=!!response&&typeof response==='object'&&'resultKind'in response&&response.resultKind==='DIRECT_ANSWER';
 const lookup=Boolean(!directAnswer&&!hasObservation&&frame&&draft&&scope),key=JSON.stringify([scope,draft,frame,attempt]),loading=lookup&&observed?.key!==key;
 useEffect(()=>{
  if(!lookup||!draft||!scope)return;
  let live=true;const controller=new AbortController();
  const expired=()=>{live=false;controller.abort();setObserved({key,value:null})};window.addEventListener('workbench-session-expired',expired);
  void(async()=>{try{
   const before=await readWorkbenchSession(controller.signal);if(conversationScope(before)!==scope)throw Error('CATALOGUE_IDENTITY_CHANGED');
   const result=await readDraftAssistance(draft.invocationId,controller.signal),after=await readWorkbenchSession(controller.signal);
   if(conversationScope(after)!==scope||result.invocationId!==draft.invocationId||result.contextId!==draft.contextId||result.turnId!==draft.turnId||result.turnVersion!==draft.turnVersion)throw Error('CATALOGUE_RECEIPT_MISMATCH');
   const projected=readConversationCatalogue(result);if(projected?.frameDigest!==frame)throw Error('CATALOGUE_FRAME_MISMATCH');
   if(live)setObserved({key,value:result});
  }catch(error){if(live){const status=(error as {status?:number}).status;if(status===403||status===404)reportReadUnavailable();setObserved({key,value:null})}}})();
  return()=>{live=false;controller.abort();window.removeEventListener('workbench-session-expired',expired)};
 },[key,lookup,attempt,scope,draft,frame]);
 const view:CatalogueView|null=useMemo(()=>lookup?(observed?.key===key?(readConversationCatalogue(observed.value)??{state:'UNAVAILABLE',truncated:false,candidates:[]}):{state:loading?'PENDING':'UNAVAILABLE',truncated:false,candidates:[]}):immediate,[lookup,observed,key,loading,immediate]);
 const choice=useCatalogueSelection(selectionContext,view,lookup&&observed?.key===key?observed.value:response);if(!view)return null;
 const incomplete=incompleteCatalogueWithoutMatch(view,choice.selectedToken);
 const candidateList=<ul>{view.candidates.map(item=><li key={item.token}>
    <div className="conversation-catalogue-heading"><strong>{item.name??item.label??'资料名称未记录'}</strong>{choice.selectedToken===item.token?<span>本次选用资料</span>:item.suggested&&<span>本次建议核对</span>}</div>
    {item.name&&item.label&&item.label!==item.name&&<p>{item.label}</p>}
    {Boolean(item.periods?.length)&&<p>资料期间：{item.periods!.join('、')}</p>}
    {Boolean(item.documentTitles?.length)&&<p>文档：{item.documentTitles!.join('、')}</p>}{item.sourceTitle&&item.sourceTitle!==item.name&&<p>{item.sourceTitle}</p>}{Boolean(item.documentMetadata?.length)&&<ul className="conversation-catalogue-documents">{item.documentMetadata!.map(doc=><li key={doc.id}><span>{doc.role==='POLICY'?'规范材料':'待核对材料'}：{doc.title}</span>{doc.scope&&<small>资料适用标记：{doc.scope}</small>}</li>)}</ul>}
    {choice.ready&&<button type="button" disabled={choice.busy||choice.unknown||choice.pending} onClick={()=>void choice.choose(item)}>{view.criticalUnknowns?.length?'选用这份资料并补充信息':'使用这份资料并继续'}</button>}
    <ConversationInputSource candidate source={{source:item.source,name:item.name??item.label??'资料名称未记录',sourceSchema:item.sourceSchema,sourceContentDigest:item.sourceContentDigest}}/>
    <details><summary>版本与核对依据</summary><dl><dt>资料版本</dt><dd>{item.source.revision_id}</dd><dt>版本摘要</dt><dd>{item.source.digest}</dd><dt>内容摘要</dt><dd>{item.sourceContentDigest}</dd></dl></details>
   </li>)}</ul>;
 return <section className="conversation-catalogue" aria-label="本次可核对的资料">
  <h3>{incomplete?'本次资料发现未完成':'本次资料'}</h3>
  {view.state==='PENDING'?<p role="status">正在读取原请求的资料记录，不会重新提交。</p>:view.state==='UNAVAILABLE'?<p role="status">暂时无法核对这次资料记录，不能据此判断没有资料。原问题与输入保留。{lookup&&<button type="button" onClick={()=>setAttempt(n=>n+1)}>重新读取本次资料记录</button>}</p>:view.state==='EMPTY'?<p>{incomplete?'本轮资料查找已结束，尚未覆盖全部可用资料，不能据此判断没有相关资料。你也可以选择继续补充业务说明，原问题与输入仍保留。':'本次有限范围内未返回可核对的资料，不表示系统没有相关资料。可以继续补充资料名称或范围。'}</p>:<>
   <p>{incomplete?'本轮资料查找已结束，尚未覆盖全部可用资料，不能据此判断没有相关资料。你也可以选择继续补充业务说明，原问题与输入仍保留。':'以下是这次理解时读取的候选；当时尚未采用，也未开始执行。'}</p>
   {!incomplete&&view.protocol&&view.selectionReason&&<p>本次建议依据：{view.selectionReason}<small>（依据当前问题与资料记录推断）</small></p>}{Boolean(view.criticalUnknowns?.length)&&<p role="status">仍需补充：{view.criticalUnknowns!.map(k=>({ENTITY:'具体对象',PERIOD:'时间范围',ENVIRONMENT:'适用场所或环境'}[k]??'必要信息')).join('、')}。选用资料不会代替这些必要说明。</p>}
   {incomplete&&view.candidates.length?<details className="conversation-catalogue"><summary>其他可读取资料（尚未匹配本问题）</summary>{candidateList}</details>:candidateList}
   {choice.selectionUnverified&&<p role="status">原选择记录尚待核对，已有工作保留；不会自动更换资料。</p>}{choice.notice&&<p role="status">{choice.notice}</p>}{choice.invalidPending&&<p role="status">本地选择恢复记录无法核对，原工作保留，暂不生成新命令。</p>}{!choice.invalidPending&&(choice.unknown||choice.pending)&&<div><button type="button" disabled={choice.busy} onClick={()=>void choice.recover()}>核对原选择记录并继续</button><button type="button" disabled={choice.busy||!choice.ready} onClick={()=>{const item=view.candidates[0];if(item)void choice.choose(item)}}>沿用原命令核对并继续</button></div>}
   <p className="conversation-catalogue-note">以上为理解时的候选记录。查看原文不会开始分析或修改原处理记录。</p>
  </>}
  {view.protocol&&view.complete===false&&<p role="status">本轮资料覆盖不完整，未自动采用或开始办理。</p>}
  {view.truncated&&<p role="status">本次只展示部分资料，名称或文档信息也可能不完整；不是完整目录。</p>}
  <details><summary>查看此次读取范围</summary><p>本次仅覆盖已授权的合成知识资料。读取与建议不代表执行权限。</p>{incomplete&&view.selectionReason&&<p>原记录说明：{view.selectionReason}</p>}{view.frameDigest&&<p>本次资料记录摘要：<code>{view.frameDigest}</code></p>}</details>
 </section>;
}
