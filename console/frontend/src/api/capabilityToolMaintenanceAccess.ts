import {getWorkbenchSession,workbenchPrincipalKey} from './digitalEmployees';
export type MaintenanceKind='TOOL'|'CAPABILITY';
export type MaintenanceAction='LIST'|'READ'|'REVISE'|'VALIDATE'|'TEST'|'PUBLISH'|'REVIEW_PUBLISH'|'IMPORT'|'CREATE';
export type MaintenanceSelection={kind:MaintenanceKind;action:MaintenanceAction;identity?:string;revision?:string;digest?:string;expectedVersion?:number};
export type MaintenanceReference={kind:MaintenanceKind;identity:string;revision:string;digest:string;expectedVersion:number};
type PrepareInput=MaintenanceSelection&{commandKey:string};
type Receipt={schemaVersion:'capability-tool-maintenance-access.v1';commandKey:string;selection:PrepareInput;actor:string;scope:[string,string];policyId:string;policyVersion:string;policyDigest:string;policyDecisionIds:string[];issuer:string;workDigest:string;generation:number;workExpiresAt:string;executionAuthorized:false};
type Saved={principal:string;input:PrepareInput;phase:'PENDING'|'READY'|'BLOCKED';code?:string;receipt?:Receipt};
const root='/api/workbench/v1/capability-tool-maintenance/access';
const flights=new Map<string,Promise<{receipt:Receipt;recovered:boolean}>>();
const stable=(value:unknown):unknown=>Array.isArray(value)?value.map(stable):value&&typeof value==='object'?Object.fromEntries(Object.entries(value).filter(([,v])=>v!==undefined).sort(([a],[b])=>a.localeCompare(b)).map(([k,v])=>[k,stable(v)])):value;
const canonical=(value:unknown):string=>JSON.stringify(stable(value))??'null';
const hash=(value:unknown):value is string=>typeof value==='string'&&/^[a-f0-9]{64}$/.test(value);
export class MaintenanceAccessError extends Error{readonly code:string;readonly status:number;constructor(code:string,status=409){super(code);this.code=code;this.status=status}}
export function maintenanceAccessMessage(error:unknown):string|null{
 const code=(error as {code?:string})?.code;if(code==='GRANT_REQUEST_NOT_FOUND'||code==='RESOURCE_POLICY_SCOPE_DENIED')return '当前维护范围尚未准备好，请联系维护者核对；原内容仍保留。';if(typeof code!=='string'||!code.startsWith('MAINTENANCE_'))return null;
 if(code==='MAINTENANCE_PREPARATION_UNKNOWN'||code==='MAINTENANCE_RECEIPT_NOT_FOUND')return '操作资格准备结果尚未核实。请再次核对原记录；尚未重新提交本次操作。';
 if(code==='MAINTENANCE_RECONFIRM_REQUIRED')return '操作资格已核实，请重新确认本次操作。';
 if(code==='MAINTENANCE_PROBE_STALE')return '资源版本或操作资格已变化，请重新读取后核对；未继续提交。';
 if(code==='MAINTENANCE_REFERENCE_FACTS_MISSING')return '缺少可核对的准确版本信息，请先从资源详情读取当前版本。';
 if(code==='MAINTENANCE_ACCESS_DENIED'||code==='MAINTENANCE_SCOPE_DENIED')return '当前账号或资源不在本次维护范围内，原内容仍保留。';
 if(code==='MAINTENANCE_RECEIPT_NOT_EFFECTIVE')return '原维护资格已不再有效，请核对当前版本与维护范围；未重新申请或提交。';
 if(code==='MAINTENANCE_IDENTITY_CHANGED')return '登录身份已变化，请重新读取原记录；未继续提交。';
 return '暂时无法核实本次维护资格，请保留原记录后重试读取；未重新提交操作。';
}
function validSelection(s:MaintenanceSelection){
 if(!['TOOL','CAPABILITY'].includes(s.kind))return false;
 if(s.action==='IMPORT'||s.action==='CREATE')return (s.kind==='TOOL'&&s.action==='IMPORT'&&s.identity==='tool:collection'||s.kind==='CAPABILITY'&&s.action==='CREATE'&&s.identity==='business-capability:collection')&&[s.revision,s.digest,s.expectedVersion].every(v=>v===undefined);
 const allowed=s.kind==='TOOL'?['LIST','READ','REVISE','VALIDATE','TEST','PUBLISH']:['LIST','READ','REVISE','REVIEW_PUBLISH'];
 if(!allowed.includes(s.action))return false;
 return s.action==='LIST'?[s.identity,s.revision,s.digest,s.expectedVersion].every(v=>v===undefined):!!s.identity&&s.identity.length<=200&&!!s.revision&&s.revision.length<=200&&hash(s.digest)&&Number.isInteger(s.expectedVersion)&&s.expectedVersion!>=1;
}
const refKey=(principal:string,kind:MaintenanceKind,id:string,revision:string)=>'capability-tool-reference:v1:'+JSON.stringify([principal,kind,id,revision]);
export function rememberMaintenanceReference(principal:string,reference:MaintenanceReference){if(!validSelection({...reference,action:'READ'}))return;try{sessionStorage.setItem(refKey(principal,reference.kind,reference.identity,reference.revision),JSON.stringify(reference))}catch{/* No guessed replacement if persistence is unavailable. */}}
export function knownMaintenanceReference(principal:string,kind:MaintenanceKind,id:string,revision:string):MaintenanceReference|null{try{const value=JSON.parse(sessionStorage.getItem(refKey(principal,kind,id,revision))??'null') as MaintenanceReference|null;return value&&value.kind===kind&&value.identity===id&&value.revision===revision&&validSelection({...value,action:'READ'})?value:null}catch{return null}}
async function identity(principal:string,signal?:AbortSignal){let session:Awaited<ReturnType<typeof getWorkbenchSession>>;try{session=await getWorkbenchSession(signal)}catch(error){throw new MaintenanceAccessError(signal?.aborted||(error as {status?:number})?.status===401?'MAINTENANCE_IDENTITY_CHANGED':'MAINTENANCE_AVAILABILITY_UNKNOWN',signal?.aborted?409:((error as {status?:number})?.status??503))}if(workbenchPrincipalKey(session)!==principal)throw new MaintenanceAccessError('MAINTENANCE_IDENTITY_CHANGED');return session}
function validateReceipt(value:unknown,input:PrepareInput,session:Awaited<ReturnType<typeof identity>>):Receipt{
 const r=value as Receipt;
 if(!r||r.schemaVersion!=='capability-tool-maintenance-access.v1'||r.commandKey!==input.commandKey||canonical(r.selection&&Object.fromEntries(Object.entries(r.selection).filter(([key,value])=>!(['LIST','IMPORT','CREATE'].includes(input.action)&&(input.action==='LIST'||key!=='identity')&&['identity','revision','digest','expectedVersion'].includes(key)&&value===null))))!==canonical(input)||r.actor!==session.principal.principalId||JSON.stringify(r.scope)!==JSON.stringify([session.principal.tenantId,session.principal.securityDomain])||!r.policyId||!r.policyVersion||!hash(r.policyDigest)||!hash(r.workDigest)||!r.issuer||!Array.isArray(r.policyDecisionIds)||r.policyDecisionIds.length<1||r.policyDecisionIds.length>32||r.policyDecisionIds.some(v=>typeof v!=='string'||!v)||!Number.isInteger(r.generation)||r.generation<1||!Number.isFinite(Date.parse(r.workExpiresAt))||r.executionAuthorized!==false)throw new MaintenanceAccessError('MAINTENANCE_PREPARATION_UNKNOWN');
 return r;
}
async function receiptRequest(principal:string,input:PrepareInput,signal:AbortSignal|undefined,recover:boolean){const session=await identity(principal,signal);let response:Response;try{response=await fetch(root+(recover?'/'+encodeURIComponent(input.commandKey):''),{method:recover?'GET':'POST',credentials:'same-origin',signal:AbortSignal.any([...(signal?[signal]:[]),AbortSignal.timeout(30000)]),headers:{Accept:'application/json',...(!recover?{'Content-Type':'application/json','x-csrf-token':session.csrfToken}:{})},...(!recover?{body:JSON.stringify(input)}:{})})}catch{throw new MaintenanceAccessError('MAINTENANCE_PREPARATION_UNKNOWN',503)}
 let body: {result?:unknown;reasonCode?:string;schemaVersion?:string};try{body=await response.json()}catch{throw new MaintenanceAccessError('MAINTENANCE_PREPARATION_UNKNOWN',503)}
 await identity(principal,signal);
 if(response.status===401){if(typeof window!=='undefined')window.dispatchEvent(new Event('workbench-session-expired'));throw new MaintenanceAccessError('MAINTENANCE_IDENTITY_CHANGED',401)}
 if(!response.ok)throw new MaintenanceAccessError(body.reasonCode??'MAINTENANCE_PREPARATION_UNKNOWN',response.status);
 if(body.schemaVersion!=='workbench-operation.v1')throw new MaintenanceAccessError('MAINTENANCE_PREPARATION_UNKNOWN',503);
 return validateReceipt(body.result,input,session);
}
export async function prepareMaintenanceAccess(principal:string,selection:MaintenanceSelection,signal?:AbortSignal):Promise<{receipt:Receipt;recovered:boolean}>{
 if(!validSelection(selection))throw new MaintenanceAccessError('MAINTENANCE_REFERENCE_FACTS_MISSING');
 const marker='capability-tool-maintenance:v1:'+canonical([principal,selection]);let flight=flights.get(marker);if(flight)return flight;
 flight=(async()=>{await identity(principal,signal);let saved:Saved|null;try{saved=JSON.parse(sessionStorage.getItem(marker)??'null') as Saved|null}catch{throw new MaintenanceAccessError('MAINTENANCE_PREPARATION_UNKNOWN')}
 if(saved&&(saved.principal!==principal||canonical(Object.fromEntries(Object.entries(saved.input).filter(([key])=>key!=='commandKey')))!==canonical(selection)))throw new MaintenanceAccessError('MAINTENANCE_PREPARATION_UNKNOWN');
 if(saved?.phase==='BLOCKED')throw new MaintenanceAccessError(saved.code??'MAINTENANCE_ACCESS_DENIED');
 const recovered=!!saved;if(!saved){saved={principal,input:{...selection,commandKey:'maintenance-access:'+crypto.randomUUID()},phase:'PENDING'};try{sessionStorage.setItem(marker,JSON.stringify(saved))}catch{throw new MaintenanceAccessError('MAINTENANCE_PREPARATION_UNKNOWN')}}
 try{const receipt=await receiptRequest(principal,saved.input,signal,recovered);sessionStorage.setItem(marker,JSON.stringify({...saved,phase:'READY',receipt}));return{receipt,recovered}}catch(error){const e=error as MaintenanceAccessError;if(!recovered&&e.status>=400&&e.status<500&&!['MAINTENANCE_PREPARATION_UNKNOWN','MAINTENANCE_IDENTITY_CHANGED'].includes(e.code)){sessionStorage.setItem(marker,JSON.stringify({...saved,phase:'BLOCKED',code:e.code}))}throw error}
 })();flights.set(marker,flight);try{return await flight}finally{if(flights.get(marker)===flight)flights.delete(marker)}
}

type Capabilities={schemaVersion:'capability-tool-maintenance-capabilities.v1';available:boolean;authorized:boolean;selection:MaintenanceSelection;intendedAction:MaintenanceAction;actor:string;scope:[string,string];generation:number;policyId:string;policyVersion:string;policyDigest:string;reasonCode:string|null;workExpiresAt:string|null;executionAuthorized:false};
const probeEpochs=new Map<string,number>(),observedGenerations=new Map<string,number>();
const withoutListNulls=(value:unknown,action:MaintenanceAction)=>value&&typeof value==='object'?Object.fromEntries(Object.entries(value).filter(([key,v])=>!(['LIST','IMPORT','CREATE'].includes(action)&&(action==='LIST'||key!=='identity')&&['identity','revision','digest','expectedVersion'].includes(key)&&v===null))):value;
export async function readMaintenanceCapabilities(principal:string,selection:MaintenanceSelection,signal?:AbortSignal):Promise<Capabilities|null>{
 if(!validSelection(selection))throw new MaintenanceAccessError('MAINTENANCE_REFERENCE_FACTS_MISSING');
 const marker=canonical([principal,selection]),epoch=(probeEpochs.get(marker)??0)+1;probeEpochs.set(marker,epoch);
 const session=await identity(principal,signal),query=new URLSearchParams(Object.entries(selection).filter(([,v])=>v!==undefined).map(([key,value])=>[key,String(value)]));
 let response:Response;try{response=await fetch('/api/workbench/v1/capability-tool-maintenance/capabilities?'+query,{credentials:'same-origin',signal:AbortSignal.any([...(signal?[signal]:[]),AbortSignal.timeout(15000)]),headers:{Accept:'application/json'}})}catch{throw new MaintenanceAccessError('MAINTENANCE_AVAILABILITY_UNKNOWN',503)}
 const body=await response.json().catch(()=>null);await identity(principal,signal);
 if(probeEpochs.get(marker)!==epoch||signal?.aborted)throw new MaintenanceAccessError('MAINTENANCE_PROBE_STALE');
 if(response.status===404&&body?.reasonCode==='WORKBENCH_ROUTE_NOT_FOUND')return null;
 if(response.status===401){if(typeof window!=='undefined')window.dispatchEvent(new Event('workbench-session-expired'));throw new MaintenanceAccessError('MAINTENANCE_IDENTITY_CHANGED',401)}
 if(!response.ok)throw new MaintenanceAccessError(body?.reasonCode??'MAINTENANCE_AVAILABILITY_UNKNOWN',response.status);
 const r=body?.result as Capabilities;
 if(body?.schemaVersion!=='workbench-operation.v1'||!r||r.schemaVersion!=='capability-tool-maintenance-capabilities.v1'||typeof r.available!=='boolean'||typeof r.authorized!=='boolean'||canonical(withoutListNulls(r.selection,selection.action))!==canonical(selection)||r.intendedAction!==selection.action||r.actor!==session.principal.principalId||canonical(r.scope)!==canonical([session.principal.tenantId,session.principal.securityDomain])||!Number.isInteger(r.generation)||r.generation<1||!r.policyId||!r.policyVersion||!hash(r.policyDigest)||!(r.reasonCode===null||typeof r.reasonCode==='string')||r.executionAuthorized!==false||(r.available&&(!r.workExpiresAt||!Number.isFinite(Date.parse(r.workExpiresAt))||Date.parse(r.workExpiresAt)<=Date.now())))throw new MaintenanceAccessError('MAINTENANCE_PROBE_STALE');
 const observed=observedGenerations.get(principal)??0;if(r.generation<observed)throw new MaintenanceAccessError('MAINTENANCE_PROBE_STALE');observedGenerations.set(principal,r.generation);return r;
}
function preparationState(principal:string,selection:MaintenanceSelection):Saved['phase']|null{try{const raw=sessionStorage.getItem('capability-tool-maintenance:v1:'+canonical([principal,selection]));if(!raw)return null;const r=JSON.parse(raw) as Saved;if(r.principal!==principal||canonical(withoutListNulls(Object.fromEntries(Object.entries(r.input).filter(([key])=>key!=='commandKey')),selection.action))!==canonical(selection)||!['PENDING','READY','BLOCKED'].includes(r.phase))throw Error('INVALID');return r.phase}catch{throw new MaintenanceAccessError('MAINTENANCE_PREPARATION_UNKNOWN')}}
function verifyPreparedProbe(principal:string,selection:MaintenanceSelection,receipt:Receipt,probe:Capabilities){if(receipt.generation!==probe.generation||receipt.policyId!==probe.policyId||receipt.policyVersion!==probe.policyVersion||receipt.policyDigest!==probe.policyDigest){const marker='capability-tool-maintenance:v1:'+canonical([principal,selection]);const saved=JSON.parse(sessionStorage.getItem(marker)??'null') as Saved|null;if(saved)sessionStorage.setItem(marker,JSON.stringify({...saved,phase:'PENDING'}));throw new MaintenanceAccessError('MAINTENANCE_PROBE_STALE')}}
const ownerAuthMissing=(error:unknown)=>{const r=error as {code?:string;status?:number;outcomeUnknown?:boolean};return r?.code==='AUTHORIZATION_NOT_FOUND'&&(r.status===403||r.status===404)&&r.outcomeUnknown!==true};
export type ResolvedMaintenanceRead={selection:MaintenanceSelection;generation:number;policyId:string;policyVersion:string;policyDigest:string};
export async function resolveMaintenanceRead(principal:string,kind:MaintenanceKind,identityId:string,revision:string,expectedDigest:string|null|undefined,signal?:AbortSignal):Promise<ResolvedMaintenanceRead|null>{
 if(!identityId||identityId.length>200||!revision||revision.length>200||(expectedDigest!=null&&!hash(expectedDigest)))throw new MaintenanceAccessError('MAINTENANCE_REFERENCE_FACTS_MISSING');
 const requested={kind,identity:identityId,revision,expectedDigest:expectedDigest??null},marker=canonical([principal,'read-metadata',requested]),epoch=(probeEpochs.get(marker)??0)+1;probeEpochs.set(marker,epoch);
 const session=await identity(principal,signal),query=new URLSearchParams({kind,identity:identityId,revision,...(expectedDigest!=null?{expectedDigest}:{})});let response:Response;
 try{response=await fetch('/api/workbench/v1/capability-tool-maintenance/read-metadata?'+query,{credentials:'same-origin',signal:AbortSignal.any([...(signal?[signal]:[]),AbortSignal.timeout(15000)]),headers:{Accept:'application/json'}})}catch{throw new MaintenanceAccessError('MAINTENANCE_AVAILABILITY_UNKNOWN',503)}
 const body=await response.json().catch(()=>null);await identity(principal,signal);
 if(signal?.aborted||probeEpochs.get(marker)!==epoch)throw new MaintenanceAccessError('MAINTENANCE_PROBE_STALE');
 if(response.status===404&&body?.reasonCode==='WORKBENCH_ROUTE_NOT_FOUND')return null;
 if(response.status===401){if(typeof window!=='undefined')window.dispatchEvent(new Event('workbench-session-expired'));throw new MaintenanceAccessError('MAINTENANCE_IDENTITY_CHANGED',401)}
 if(!response.ok)throw new MaintenanceAccessError(body?.reasonCode??'MAINTENANCE_AVAILABILITY_UNKNOWN',response.status);
 const r=body?.result;
 if(body?.schemaVersion!=='workbench-operation.v1'||!r||r.schemaVersion!=='capability-tool-maintenance-read-metadata.v1'||typeof r.available!=='boolean'||canonical(r.requestedSelection)!==canonical(requested)||r.intendedAction!=='READ'||r.actor!==session.principal.principalId||canonical(r.scope)!==canonical([session.principal.tenantId,session.principal.securityDomain])||!Number.isInteger(r.generation)||r.generation<1||!r.policyId||!r.policyVersion||!hash(r.policyDigest)||typeof r.reasonCode!=='string'||r.executionAuthorized!==false)throw new MaintenanceAccessError('MAINTENANCE_PROBE_STALE');
 const observed=observedGenerations.get(principal)??0;if(r.generation<observed)throw new MaintenanceAccessError('MAINTENANCE_PROBE_STALE');observedGenerations.set(principal,r.generation);
 if(!r.available){if(r.resolvedSelection!==null)throw new MaintenanceAccessError('MAINTENANCE_PROBE_STALE');throw new MaintenanceAccessError(r.reasonCode||'MAINTENANCE_SCOPE_DENIED')}
 const selection=r.resolvedSelection as MaintenanceSelection;
 if(!selection||!validSelection(selection)||selection.kind!==kind||selection.action!=='READ'||selection.identity!==identityId||selection.revision!==revision||(expectedDigest!=null&&selection.digest!==expectedDigest)||canonical(Object.keys(selection).sort())!==canonical(['kind','action','identity','revision','digest','expectedVersion'].sort()))throw new MaintenanceAccessError('MAINTENANCE_PROBE_STALE');
 return{selection,generation:r.generation,policyId:r.policyId,policyVersion:r.policyVersion,policyDigest:r.policyDigest};
}
export async function withMaintenanceRead<T>(principal:string,selection:MaintenanceSelection|null,operation:()=>Promise<T>,signal?:AbortSignal,resolve?:()=>Promise<ResolvedMaintenanceRead|null>):Promise<T>{
 try{return await operation()}catch(error){
  if(!ownerAuthMissing(error))throw error;let resolved:ResolvedMaintenanceRead|null=null;
  if(!selection&&resolve){resolved=await resolve();if(!resolved)throw error;if(resolved.selection.action!=='READ')throw new MaintenanceAccessError('MAINTENANCE_PROBE_STALE');selection=resolved.selection}
  if(!selection)throw new MaintenanceAccessError('MAINTENANCE_REFERENCE_FACTS_MISSING');
  let probe=await readMaintenanceCapabilities(principal,selection,signal);if(!probe)throw error;
  if(!resolved&&selection.action==='READ'&&resolve&&probe.reasonCode==='MAINTENANCE_EXACT_VERSION_CONFLICT'){
   resolved=await resolve();if(!resolved)throw error;const fresh=resolved.selection;
   if(fresh.action!=='READ'||fresh.kind!==selection.kind||fresh.identity!==selection.identity||fresh.revision!==selection.revision||fresh.digest!==selection.digest)throw new MaintenanceAccessError('MAINTENANCE_PROBE_STALE');
   selection=fresh;probe=await readMaintenanceCapabilities(principal,selection,signal);if(!probe)throw error;
  }
  if(resolved&&(resolved.generation!==probe.generation||resolved.policyId!==probe.policyId||resolved.policyVersion!==probe.policyVersion||resolved.policyDigest!==probe.policyDigest))throw new MaintenanceAccessError('MAINTENANCE_PROBE_STALE');
  if(!probe.available&&!probe.authorized)throw new MaintenanceAccessError(probe.reasonCode??'MAINTENANCE_SCOPE_DENIED');
  if(!probe.authorized){const result=await prepareMaintenanceAccess(principal,selection,signal);verifyPreparedProbe(principal,selection,result.receipt,probe)}
  if(signal?.aborted)throw new MaintenanceAccessError('MAINTENANCE_IDENTITY_CHANGED');return operation();
 }
}
export async function withMaintenanceAction<T>(principal:string,selection:MaintenanceSelection|null,operation:()=>Promise<T>,signal?:AbortSignal):Promise<T>{
 // Missing authoritative metadata cannot become a guessed preparation. The
 // existing normal owner path may still be authorized independently.
 if(!selection){try{return await operation()}catch(error){if(ownerAuthMissing(error))throw new MaintenanceAccessError('MAINTENANCE_REFERENCE_FACTS_MISSING');throw error}}
 const phase=preparationState(principal,selection),probe=await readMaintenanceCapabilities(principal,selection,signal);if(!probe){if(phase==='PENDING'||phase==='BLOCKED')throw new MaintenanceAccessError('MAINTENANCE_PREPARATION_UNKNOWN');return operation()}
 if(phase==='PENDING'||phase==='BLOCKED'){const result=await prepareMaintenanceAccess(principal,selection,signal);verifyPreparedProbe(principal,selection,result.receipt,probe);throw new MaintenanceAccessError('MAINTENANCE_RECONFIRM_REQUIRED')}
 if(!probe.available&&!probe.authorized)throw new MaintenanceAccessError(probe.reasonCode??'MAINTENANCE_SCOPE_DENIED');
 if(!probe.authorized){const result=await prepareMaintenanceAccess(principal,selection,signal);verifyPreparedProbe(principal,selection,result.receipt,probe)}
 if(signal?.aborted)throw new MaintenanceAccessError('MAINTENANCE_IDENTITY_CHANGED');
 // This is still the caller's original explicit owner command; preparation
 // never creates a publication, test invocation or save on its own.
 return operation();
}

export type MaintenanceDiscoveryItem={selection:MaintenanceSelection&{identity:string;revision:string;digest:string;expectedVersion:number};name:string;publishedRevisionId:string|null;draftRevisionId:string|null;preparationAvailable:true};
export type MaintenanceDiscovery={schemaVersion:'capability-tool-maintenance-discovery.v1';available:boolean;reasonCode:string;actor:string;scope:[string,string];generation:number;policyId:string;policyVersion:string;policyDigest:string;executionAuthorized:false;items:MaintenanceDiscoveryItem[];nextAfter:string|null;pageScanComplete:boolean;scannedCount:number};
export async function readMaintenanceDiscovery(principal:string,kind:MaintenanceKind,after:string|null=null,signal?:AbortSignal):Promise<MaintenanceDiscovery|null>{
 if(!['TOOL','CAPABILITY'].includes(kind)||(after!==null&&(!after||after.length>200)))throw new MaintenanceAccessError('MAINTENANCE_DISCOVERY_REQUEST_INVALID');
 const marker=canonical([principal,'discovery',kind,after]),epoch=(probeEpochs.get(marker)??0)+1;probeEpochs.set(marker,epoch);const session=await identity(principal,signal),query=new URLSearchParams({kind,pageSize:'25',...(after?{after}:{})});let response:Response;
 try{response=await fetch('/api/workbench/v1/capability-tool-maintenance/discovery?'+query,{credentials:'same-origin',signal:AbortSignal.any([...(signal?[signal]:[]),AbortSignal.timeout(15000)]),headers:{Accept:'application/json'}})}catch{throw new MaintenanceAccessError('MAINTENANCE_AVAILABILITY_UNKNOWN',503)}
 const body=await response.json().catch(()=>null);await identity(principal,signal);if(signal?.aborted||probeEpochs.get(marker)!==epoch)throw new MaintenanceAccessError('MAINTENANCE_PROBE_STALE');
 if(response.status===404&&body?.reasonCode==='WORKBENCH_ROUTE_NOT_FOUND')return null;
 if(response.status===401){if(typeof window!=='undefined')window.dispatchEvent(new Event('workbench-session-expired'));throw new MaintenanceAccessError('MAINTENANCE_IDENTITY_CHANGED',401)}
 if(!response.ok)throw new MaintenanceAccessError(body?.reasonCode??'MAINTENANCE_AVAILABILITY_UNKNOWN',response.status);
 const r=body?.result as MaintenanceDiscovery;
 if(body?.schemaVersion!=='workbench-operation.v1'||!r||r.schemaVersion!=='capability-tool-maintenance-discovery.v1'||typeof r.available!=='boolean'||typeof r.reasonCode!=='string'||r.actor!==session.principal.principalId||canonical(r.scope)!==canonical([session.principal.tenantId,session.principal.securityDomain])||!Number.isSafeInteger(r.generation)||r.generation<1||!r.policyId||!r.policyVersion||!hash(r.policyDigest)||r.executionAuthorized!==false||!Array.isArray(r.items)||r.items.length>25||typeof r.pageScanComplete!=='boolean'||!Number.isSafeInteger(r.scannedCount)||r.scannedCount<0||(r.nextAfter!==null&&(typeof r.nextAfter!=='string'||!r.nextAfter||r.nextAfter.length>200||r.nextAfter===after)))throw new MaintenanceAccessError('MAINTENANCE_PROBE_STALE');
 if(!r.available&&(r.items.length||r.nextAfter!==null))throw new MaintenanceAccessError('MAINTENANCE_PROBE_STALE');const seen=new Set<string>();
 for(const item of r.items){const v=item?.selection,key=canonical([v?.identity,v?.revision]);if(!item||Object.keys(item).sort().join(',')!=='draftRevisionId,name,preparationAvailable,publishedRevisionId,selection'||!v||!validSelection(v)||v.kind!==kind||v.action!=='READ'||!v.identity||!v.revision||!v.digest||!v.expectedVersion||Object.keys(v).sort().join(',')!=='action,digest,expectedVersion,identity,kind,revision'||typeof item.name!=='string'||!item.name.trim()||item.name.length>1000||item.preparationAvailable!==true||(item.publishedRevisionId!==null&&item.publishedRevisionId!==v.revision)||(item.draftRevisionId!==null&&item.draftRevisionId!==v.revision)||seen.has(key))throw new MaintenanceAccessError('MAINTENANCE_PROBE_STALE');seen.add(key)}
 const observed=observedGenerations.get(principal)??0;if(r.generation<observed)throw new MaintenanceAccessError('MAINTENANCE_PROBE_STALE');observedGenerations.set(principal,r.generation);return r;
}
