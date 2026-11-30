import {readWorkbenchSession,WorkbenchRequestError,type WorkbenchSession} from '../api/businessWorkspace';
import {conversationScope} from './conversationViewState';
import {readViewString} from './workViewState';
export type WorkScope='visible'|'initiated';
export type DirectoryItem={workflowRunId:string;preparationDigest:string;title:string;createdAt:string;initiatorId:string|null;requestedById?:string|null;attributionKind?:'VERIFIED_REQUESTER'|'DIRECT_START'|'UNVERIFIED';startedByIds?:string[];executionState:string;displayState:string;progressVersion:number|null;problemId:string;problemRevisionId:string;problemDigest:string;pendingQuestionCount:number|null;answeredQuestionCount?:number|null;artifactCount:number;businessResolution:string|null;deliveryAcceptanceStatus?:'ACCEPTED'|'NOT_RECORDED'|'SUPERSEDED'|'RETRACTED'|'UNAVAILABLE';originConversationId:string|null;originVerified:boolean;planVersion:number|null;participantCount:number|null;completedTaskCount:number|null;taskCount:number|null;updatedAt:string|null};
export type DirectoryPage={schemaVersion:'current-work-directory.v1';acceptanceCoverage?:'CURRENT_PAGE_ONLY';scopeFilter:WorkScope;sourceFilter?:'all'|'conversation';subject:string;tenantId:string;securityDomain:string;complete:true;questionStatusComplete?:boolean;answerHistoryComplete?:boolean;readAt:string;total:number;counts:Record<string,number>;items:DirectoryItem[];nextCursor:string|null};
export const directoryViewKey=(session:WorkbenchSession)=>conversationScope(session)+':directory:tasks-native';
export const directoryTimeoutMessage='读取超过 30 秒，请重新核对。';
type DirectoryInput={scope?:string;query:string;state:string;cursor:string;source?:string;projection?:'summary'|'accepted'};
export async function readDirectoryPage(input:DirectoryInput,signal:AbortSignal){
 const deadline=new AbortController();
 const timer=window.setTimeout(()=>deadline.abort(),30_000);
 try{return await readBoundedDirectoryPage(input,AbortSignal.any([signal,deadline.signal]))}
 catch(error){if(deadline.signal.aborted&&!signal.aborted)throw new Error(directoryTimeoutMessage,{cause:error});throw error}
 finally{window.clearTimeout(timer)}
}
async function readBoundedDirectoryPage(input:DirectoryInput,signal:AbortSignal){
 const session=await readWorkbenchSession(signal),viewKey=directoryViewKey(session),scope=input.scope||readViewString(viewKey,'scope');
 const query=new URLSearchParams({query:input.query,state:input.state,pageSize:'25'});
 if(input.projection)query.set('projection',input.projection);
 if(input.source==='conversation')query.set('sourceFilter','conversation');
 if(scope==='visible'||scope==='initiated')query.set('scopeFilter',scope);
 if(input.cursor)query.set('cursor',input.cursor);
 const response=await fetch('/api/workbench/v1/current-work?'+query,{credentials:'same-origin',headers:{Accept:'application/json'},signal});
 if(response.status===401)window.dispatchEvent(new Event('workbench-session-expired'));
 const body=await response.json();
 if(!response.ok)throw new WorkbenchRequestError(body.reasonCode??'CURRENT_WORK_UNAVAILABLE',response.status);
 const page=body.result as DirectoryPage;
 if(page?.schemaVersion!=='current-work-directory.v1'||page.subject!==session.principal.principalId||page.tenantId!==session.principal.tenantId||page.securityDomain!==session.principal.securityDomain||page.complete!==true||!['visible','initiated'].includes(page.scopeFilter)||!Array.isArray(page.items)||!Number.isSafeInteger(page.total)||page.total<page.items.length||!page.counts||Object.values(page.counts).some(v=>!Number.isSafeInteger(v)||v<0)||Object.values(page.counts).reduce((a,b)=>a+b,0)!==page.total||page.items.some(i=>typeof i.workflowRunId!=='string'||!/^[0-9a-f]{64}$/.test(i.preparationDigest)||typeof i.title!=='string'||!Number.isFinite(Date.parse(i.createdAt))))throw Error('任务目录返回内容尚未核实，请重新读取。');
 if(input.projection==='accepted'&&page.acceptanceCoverage!=='CURRENT_PAGE_ONLY')throw Error('交付接受状态的分页范围尚未核实。');
 if(input.source==='conversation'&&(body.result?.sourceFilter!=='conversation'||body.result?.items?.some((item:DirectoryItem)=>!item.originVerified||!item.originConversationId)))throw Error('会话来源筛选尚未核实，请重新读取。');
 if(conversationScope(await readWorkbenchSession(signal))!==conversationScope(session))throw Error('登录身份已变化，请重新读取当前工作。');
 return {page,viewKey};
}

export async function prepareDirectoryHistory(afterConversationId?:string){
 const session=await readWorkbenchSession(AbortSignal.timeout(15000));
 const capability=await fetch('/api/workbench/v1/conversations/capabilities',{credentials:'same-origin',signal:AbortSignal.timeout(15000)});
 if(!capability.ok)throw new WorkbenchRequestError('CONVERSATION_HISTORY_UNAVAILABLE',capability.status);
 const capabilities=await capability.json();
 if(capabilities.result?.historyReadPreparation!==true)return {prepared:false,partial:false,incomplete:false,hasMore:false,nextConversationId:null as string|null};
 const response=await fetch('/api/workbench/v1/current-work/history-access',{method:'POST',credentials:'same-origin',signal:AbortSignal.timeout(60000),headers:{'Content-Type':'application/json','X-CSRF-Token':session.csrfToken},body:JSON.stringify(afterConversationId?{afterConversationId}:{})});
 const body=await response.json();
 if(!response.ok)throw new WorkbenchRequestError(body.reasonCode??'CONVERSATION_HISTORY_UNAVAILABLE',response.status);
 if(conversationScope(await readWorkbenchSession(AbortSignal.timeout(15000)))!==conversationScope(session))throw Error('登录身份已变化');
 const value=body.result;
 if(typeof value?.partial!=='boolean'||typeof value.hasMore!=='boolean'||(value.hasMore&&(typeof value.nextConversationId!=='string'||!value.nextConversationId)))throw Error('历史读取结果尚未核实');
 return {prepared:true,partial:value.partial as boolean,incomplete:value.partial===true&&(!value.hasMore||value.failed!==0),hasMore:value.hasMore as boolean,nextConversationId:value.hasMore?value.nextConversationId as string:null};
}
