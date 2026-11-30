import {readMaintenanceDiscovery,resolveMaintenanceRead,type ResolvedMaintenanceRead,rememberMaintenanceReference,knownMaintenanceReference,withMaintenanceRead,withMaintenanceAction,MaintenanceAccessError,type MaintenanceSelection} from './capabilityToolMaintenanceAccess';
import {getWorkbenchSession, workbenchPrincipalKey} from './digitalEmployees';

export type ToolSource={kind:'API'|'PLUGIN'|'PLUGIN_ZIP';contentBase64:string};
export type ToolOperation={name:string;description:string;inputSchema:Record<string,unknown>|null;outputSchema:Record<string,unknown>|null;sideEffect:string;source:Record<string,unknown>;blockingIssues:string[];existing?:{toolId:string;revisionId:string;aggregateVersion:number}|null};
export type ToolPreview={files?:{path:string;bytes:number;digest:string}[];sourceDigest:string;operations:ToolOperation[];persisted:false;executionAuthorized:false};
export type ToolContent={name:string;purpose:string;inputSchema:Record<string,unknown>|null;outputSchema:Record<string,unknown>|null;sideEffect:'UNCONFIRMED'|'read-only'|'creates-file'|'external-write'};
export type ToolSourceValidation={blockingIssues:string[];resolvedIssues:string[];sourceExecutionVerified:boolean;runtimeEvidence:{sourceDigest:string;entrypointDigest:string;runtime:string;runtimeRevision:string;commandKey:string}|null;executionAuthorized:false;currentAuthorizationChecked:false};
export type ToolSourceAttempt={commandKey:string;revisionId:string;digest:string;sourceDigest:string;startedAt:string|null;recordedAt:string|null;status:string;reasonCode:string|null;runtime:string|null;runtimeRevision:string|null;expectationMismatch:boolean};
export type ToolSourceReadback={basis:ToolSourceAttempt|null;latest:ToolSourceAttempt|null;currentAvailability:'NOT_ESTABLISHED';allTestsPassed:'NOT_ESTABLISHED';executionAuthorized:false};
export type ToolDraft={sourceRuntimeReadback?:ToolSourceReadback|null;sourceValidation?:ToolSourceValidation|null;effectiveBlockingIssues?:string[];toolId:string;revisionId:string;digest:string;aggregateVersion:number;draftRevisionId:string|null;publishedRevisionId:string|null;record:{name:string;purpose:string;operation:ToolOperation;validation:unknown;state:string};executionAuthorized:false};
export type ToolReceipt={items:{toolId:string;revisionId:string;digest?:string;aggregateVersion:number;changed:boolean}[];executionAuthorized:false};
export class ToolRequestError extends Error {
 readonly code:string;readonly status:number;readonly outcomeUnknown:boolean;
 constructor(code:string,status:number,outcomeUnknown=false){super(code);this.code=code;this.status=status;this.outcomeUnknown=outcomeUnknown}
}
async function access<T>(principal:string,selection:MaintenanceSelection|null,operation:()=>Promise<T>,signal:AbortSignal,write=false,resolve?:()=>Promise<ResolvedMaintenanceRead|null>):Promise<T>{try{return await (write?withMaintenanceAction(principal,selection,operation,signal):withMaintenanceRead(principal,selection,operation,signal,resolve))}catch(error){if(error instanceof MaintenanceAccessError)throw new ToolRequestError(error.code,error.status,false);throw error}}
function rememberToolReferences(principal:string,value:unknown){
 const items=(value as {items?:unknown})?.items,rows=[value,...(Array.isArray(items)?items:[])];
 for(const row of rows){const r=row as Partial<ToolDraft>;if(r&&typeof r.toolId==='string'&&typeof r.revisionId==='string'&&typeof r.digest==='string'&&typeof r.aggregateVersion==='number')rememberMaintenanceReference(principal,{kind:'TOOL',identity:r.toolId,revision:r.revisionId,digest:r.digest,expectedVersion:r.aggregateVersion})}
}
const root='/api/workbench/v1/tool-definitions';
async function request<T>(path:string,principal:string,signal:AbortSignal,payload?:unknown,mutation=false):Promise<T>{
 const bounded=AbortSignal.any([signal,AbortSignal.timeout(30_000)]);let sent=false;
 try{
  const session=await getWorkbenchSession(bounded);
  if(workbenchPrincipalKey(session)!==principal)throw new ToolRequestError('IDENTITY_CHANGED',409);
  sent=true;
  const response=await fetch(root+path,{method:payload===undefined?'GET':'POST',credentials:'same-origin',signal:bounded,headers:{Accept:'application/json',...(payload===undefined?{}:{'Content-Type':'application/json','X-CSRF-Token':session.csrfToken})},...(payload===undefined?{}:{body:JSON.stringify(payload)})});
  const body=await response.json().catch(()=>null);
  if(response.status===401)window.dispatchEvent(new Event('workbench-session-expired'));
  if(!response.ok)throw new ToolRequestError(body?.reasonCode??'TOOL_UNAVAILABLE',response.status,mutation&&response.status>=500);
  if(body?.schemaVersion!=='workbench-operation.v1'||body.result?.executionAuthorized!==false)throw new ToolRequestError('INVALID_RESPONSE',503,mutation);
  const after=await getWorkbenchSession(bounded);
  if(workbenchPrincipalKey(after)!==principal)throw new ToolRequestError('IDENTITY_CHANGED',409,mutation);
  rememberToolReferences(principal,body.result);
  return body.result as T;
 }catch(error){
  if(error instanceof ToolRequestError)throw error;
  throw new ToolRequestError(bounded.aborted?'REQUEST_TIMEOUT':'NETWORK_UNAVAILABLE',503,mutation&&sent);
 }
}
export const checkToolImportAccess=(principal:string,signal:AbortSignal)=>access(principal,{kind:'TOOL',action:'IMPORT',identity:'tool:collection'},()=>request<{allowed:true;executionAuthorized:false}>('/import-access',principal,signal),signal,true);
export const previewToolImport=(source:ToolSource,principal:string,signal:AbortSignal)=>{const submitted=structuredClone(source);return access(principal,{kind:'TOOL',action:'IMPORT',identity:'tool:collection'},()=>request<ToolPreview>('/import-preview',principal,signal,submitted),signal,true)};
export const saveToolImport=(command:ToolSource&{selected:string[];commandId:string;expectedVersions:Record<string,number>;effects?:Record<string,ToolContent['sideEffect']>},principal:string,signal:AbortSignal)=>{const submitted=structuredClone(command);return access(principal,{kind:'TOOL',action:'IMPORT',identity:'tool:collection'},()=>request<ToolReceipt>('/imports',principal,signal,submitted,true),signal,true)};
export const readToolReceipt=(commandId:string,principal:string,signal:AbortSignal)=>request<ToolReceipt>('/imports/'+encodeURIComponent(commandId),principal,signal);
export const readToolDraft=(id:string,revision:string,principal:string,signal:AbortSignal,expectedDigest?:string|null)=>{const ref=knownMaintenanceReference(principal,'TOOL',id,revision);return access(principal,ref&&(expectedDigest==null||ref.digest===expectedDigest)?{...ref,action:'READ'}:null,()=>request<ToolDraft>('/'+encodeURIComponent(id)+'?'+new URLSearchParams({revision}),principal,signal),signal,false,()=>resolveMaintenanceRead(principal,'TOOL',id,revision,expectedDigest,signal))};
export const reviseToolDraft=(id:string,command:{content:ToolContent;expectedVersion:number;commandId:string},principal:string,signal:AbortSignal,reference?:{revisionId:string;digest:string})=>{const submitted=structuredClone(command);return access(principal,reference?{kind:'TOOL',action:'REVISE',identity:id,revision:reference.revisionId,digest:reference.digest,expectedVersion:submitted.expectedVersion}:null,()=>request<ToolReceipt>('/'+encodeURIComponent(id)+'/draft',principal,signal,submitted,true),signal,true)};
export const listToolDrafts=(cursor:string,principal:string,signal:AbortSignal)=>access(principal,{kind:'TOOL',action:'LIST'},()=>request<{items:{toolId:string;revisionId:string;digest:string;aggregateVersion:number;draftRevisionId:string|null;publishedRevisionId:string|null;name:string;purpose:string;sourceKind:string}[];nextCursor:string|null;executionAuthorized:false}>('?'+new URLSearchParams({cursor,pageSize:'25'}),principal,signal),signal);

export function encodeToolSource(bytes:Uint8Array):string{
 if(!bytes.length||bytes.length>100000)throw new ToolRequestError('IMPORT_SIZE_LIMIT',422);
 let binary='';for(const byte of bytes)binary+=String.fromCharCode(byte);
 return btoa(binary);
}

export type ToolLifecycleCommand={action:'validate'|'successor'|'test'|'publish';commandId:string;expectedVersion:number;revisionId:string;digest:string;testName?:string;input?:Record<string,unknown>;expectedOutput?:Record<string,unknown>;comparison?:'exact'|'subset'};
export type ToolTestResult={status:string;actual:unknown;actualExecution:boolean;reasonCode:string;verificationLevel?:string;revisionId:string;revisionDigest:string;durationMs?:number};
export type ToolLifecycleReceipt=ToolReceipt&{commandKind:string;testResult?:ToolTestResult;testCase?:{name:string;input:unknown;expected:unknown};validation?:{status:string;scope:string;executionVerified:false}};
export const runToolCommand=(id:string,command:ToolLifecycleCommand,principal:string,signal:AbortSignal)=>{const submitted=structuredClone(command),action=submitted.action==='successor'?'REVISE':submitted.action==='validate'?'VALIDATE':submitted.action==='test'?'TEST':'PUBLISH';return access(principal,{kind:'TOOL',action,identity:id,revision:submitted.revisionId,digest:submitted.digest,expectedVersion:submitted.expectedVersion},()=>request<ToolLifecycleReceipt>('/'+encodeURIComponent(id)+'/commands',principal,signal,submitted,true),signal,true)};
export const readToolHistory=(id:string,principal:string,signal:AbortSignal)=>request<{revisions:ToolDraft[];commands:ToolLifecycleReceipt[];validations:{revisionId:string;digest:string}[];references:{kind:string;identity:string;revisionId:string;members:unknown[]}[];impactComplete:false;automaticMigration:false}>('/'+encodeURIComponent(id)+'/history',principal,signal);
export const listToolCandidates=(principal:string,signal:AbortSignal)=>access(principal,{kind:'TOOL',action:'LIST'},()=>request<{items:ToolDraft[];complete:boolean}>('/candidates',principal,signal),signal);

/** A successful original owner response is a version hint, never an authority. */
export type KnownToolCommit={commandId:string;toolId:string;revisionId:string;digest:string;aggregateVersion:number};
export function knownToolCommit(receipt:ToolReceipt,toolId:string,commandId:string,commandKind?:string):KnownToolCommit{
 const item=receipt?.items?.[0];
 if(receipt?.executionAuthorized!==false||!Array.isArray(receipt.items)||receipt.items.length!==1||!item||item.toolId!==toolId||!item.revisionId||typeof item.digest!=='string'||!/^[a-f0-9]{64}$/.test(item.digest)||!Number.isSafeInteger(item.aggregateVersion)||item.aggregateVersion<1||(commandKind!==undefined&&(receipt as ToolLifecycleReceipt).commandKind!==commandKind))throw new ToolRequestError('TOOL_COMMITTED_RESPONSE_INVALID',503,true);
 return{commandId,toolId,revisionId:item.revisionId,digest:item.digest,aggregateVersion:item.aggregateVersion};
}
export async function readKnownToolCommit(known:KnownToolCommit,toolId:string,commandId:string,principal:string,signal:AbortSignal){
 if(!known||known.commandId!==commandId||known.toolId!==toolId||!known.revisionId||!/^[a-f0-9]{64}$/.test(known.digest)||!Number.isSafeInteger(known.aggregateVersion)||known.aggregateVersion<1)throw new ToolRequestError('TOOL_COMMITTED_RESPONSE_INVALID',409,true);
 rememberMaintenanceReference(principal,{kind:'TOOL',identity:toolId,revision:known.revisionId,digest:known.digest,expectedVersion:known.aggregateVersion});
 const value=await readToolDraft(toolId,known.revisionId,principal,signal,known.digest);
 if(value.toolId!==toolId||value.revisionId!==known.revisionId||value.digest!==known.digest||value.aggregateVersion<known.aggregateVersion)throw new ToolRequestError('TOOL_COMMITTED_VERSION_MISMATCH',409,true);
 return value;
}

export const discoverToolDefinitions=(principal:string,after:string|null,signal:AbortSignal)=>readMaintenanceDiscovery(principal,'TOOL',after,signal);
