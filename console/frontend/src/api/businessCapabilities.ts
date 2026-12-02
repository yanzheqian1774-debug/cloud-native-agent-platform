import type {CapabilityActivitySource} from './conversationActions';
import {readMaintenanceDiscovery,resolveMaintenanceRead,type ResolvedMaintenanceRead,rememberMaintenanceReference,knownMaintenanceReference,withMaintenanceRead,withMaintenanceAction,MaintenanceAccessError,type MaintenanceSelection} from './capabilityToolMaintenanceAccess';
import {getWorkbenchSession, workbenchPrincipalKey, type WorkbenchSession} from './digitalEmployees';

export type CapabilityReference = {resource_id:string; revision_id:string; digest:string};
export type CapabilityBinding = {kind:'EMPLOYEE'|'SKILL'|'MCP'|'KNOWLEDGE'|'ONTOLOGY'|'TOOL'|'RUNTIME_PROFILE'; reference:CapabilityReference; purpose:string};
export type CapabilityRevision = {
  schemaVersion:'business-capability.v1'; scope:{namespace:string;security_domain:string};
  capability_id:string; revision_id:string; predecessor_revision_id:string|null;
  title:string; intent:string; inputs:string; outputs:string; business_scope:string; business_domain?:string;
  exclusions:string; manual_involvement:string; acceptance_criteria:string[]; known_limitations:string;
  origin:{kind:'INDEPENDENT'|'WORKFLOW_REVISION'|'SAVED_PREPARATION';workflow:CapabilityReference|null;preparation_digest:string|null};
  bindings:CapabilityBinding[];
};
export type CapabilitySummary = {revisionId:string;title:string;intent:string;digest:string;businessDomain?:string|null;inputs?:string;outputs?:string;manualInvolvement?:string;exclusions?:string;originKind?:CapabilityRevision['origin']['kind'];employeeResponsibilities?:string[];employeeNames?:string[];employeeNamesUnavailable?:number};
export type CapabilityItem = CapabilitySummary & {capabilityId:string;aggregateVersion:number;state:'PUBLISHED'|'DRAFT';currentPublished:CapabilitySummary|null;currentDraft:CapabilitySummary|null};
export type CapabilityList = {items:CapabilityItem[];nextCursor:string|null};
export type CapabilityDetail = {members?:{kind:string;resourceId:string;revisionId:string;digest:string;name:string}[];revision:CapabilityRevision;digest:string;aggregateVersion:number;headRevisionId:string;publishedRevisionId:string|null;currentDraftRevisionId:string|null;state:'PUBLISHED'|'DRAFT';executionAuthorized:false};
export type CapabilityPreview = {
  capabilityId:string;revisionId:string;revisionDigest:string;aggregateVersion:number;impactDigest:string;
  fieldChanges:{field:string;before:unknown;after:unknown}[];
  bindingChanges:{kind:string;resourceId:string;before:CapabilityBinding|null;after:CapabilityBinding|null}[];
  previousPublishedRevisionId:string|null; automaticReferenceUpdates:false; executionAuthorized:false;
};
export type CapabilityPublishCommand = {expectedVersion:number;digest:string;impactDigest:string;commandId:string;reason:string};
export class CapabilityRequestError extends Error {
  readonly code:string;readonly status:number;readonly outcomeUnknown:boolean;
  constructor(code:string,status:number,outcomeUnknown=false){super(code);this.code=code;this.status=status;this.outcomeUnknown=outcomeUnknown}
}
async function access<T>(principal:string,selection:MaintenanceSelection|null,operation:()=>Promise<T>,signal?:AbortSignal,write=false,resolve?:()=>Promise<ResolvedMaintenanceRead|null>):Promise<T>{try{return await (write?withMaintenanceAction(principal,selection,operation,signal):withMaintenanceRead(principal,selection,operation,signal,resolve))}catch(error){if(error instanceof MaintenanceAccessError)throw new CapabilityRequestError(error.code,error.status,false);throw error}}
function referenceSelection(principal:string,id:string,revision:string,action:'READ'|'REVISE',expectedVersion?:number):MaintenanceSelection|null{const ref=knownMaintenanceReference(principal,'CAPABILITY',id,revision);return ref?{...ref,action,...(expectedVersion!==undefined?{expectedVersion}:{})}:null}
function rememberCapabilityReferences(principal:string,value:unknown){
 const items=(value as {items?:unknown})?.items,rows=[value,...(Array.isArray(items)?items:[])];
 for(const row of rows){const r=row as {revision?:CapabilityRevision;capabilityId?:string;revisionId?:string;digest?:string;aggregateVersion?:number};if(!r)continue;const id=r.revision?.capability_id??r.capabilityId,revision=r.revision?.revision_id??r.revisionId;if(id&&revision&&typeof r.digest==='string'&&typeof r.aggregateVersion==='number')rememberMaintenanceReference(principal,{kind:'CAPABILITY',identity:id,revision,digest:r.digest,expectedVersion:r.aggregateVersion})}
}
const root='/api/workbench/v1/business-capabilities';
const revisionPath=(id:string,revision:string)=>`${root}/${encodeURIComponent(id)}/revisions/${encodeURIComponent(revision)}`;

// Bound reads and writes without retrying commands. Unknown write outcomes must be
// reconciled using the original command identity, never a newly generated command.
async function request<T>(path:string,principal:string,signal?:AbortSignal,payload?:object):Promise<T>{
  const controller=new AbortController();
  const abort=()=>controller.abort();
  if(signal?.aborted)abort();else signal?.addEventListener('abort',abort,{once:true});
  const timeout=window.setTimeout(abort,30_000);
  let sent=false;
  try{
    const session=await getWorkbenchSession(controller.signal);
    if(workbenchPrincipalKey(session)!==principal)throw new CapabilityRequestError('CAPABILITY_IDENTITY_CHANGED',409);
    sent=payload!==undefined;
    const response=await fetch(path,{method:payload?'POST':'GET',credentials:'same-origin',signal:controller.signal,headers:{Accept:'application/json',...(payload?{'Content-Type':'application/json','X-CSRF-Token':session.csrfToken}:{})},...(payload?{body:JSON.stringify(payload)}:{})});
    const body=await response.json().catch(()=>null);
    if(response.status===401)window.dispatchEvent(new Event('workbench-session-expired'));
    if(!response.ok)throw new CapabilityRequestError(body?.reasonCode??'CAPABILITY_UNAVAILABLE',response.status,sent&&response.status>=500);
    if(body?.schemaVersion!=='workbench-operation.v1'||!body.result)throw new CapabilityRequestError('CAPABILITY_RESPONSE_INVALID',503,sent);
    const after=await getWorkbenchSession(controller.signal);
    if(workbenchPrincipalKey(after)!==principal)throw new CapabilityRequestError('CAPABILITY_IDENTITY_CHANGED',409,sent);
    rememberCapabilityReferences(principal,body.result);
    return body.result as T;
  }catch(error){
    if(error instanceof CapabilityRequestError)throw error;
    throw new CapabilityRequestError(controller.signal.aborted?'CAPABILITY_WAIT_EXPIRED':'CAPABILITY_NETWORK_UNAVAILABLE',503,sent);
  }finally{window.clearTimeout(timeout);signal?.removeEventListener('abort',abort)}
}
export async function capabilitySession(signal?:AbortSignal):Promise<WorkbenchSession>{
  return getWorkbenchSession(AbortSignal.any([signal??new AbortController().signal,AbortSignal.timeout(30_000)]));
}
export type CapabilityCatalogueFilters={query:string;domain:string;favoritesOnly:boolean};
export const listCapabilities=(principal:string,cursor:string|null=null,signal?:AbortSignal,filters?:CapabilityCatalogueFilters)=>access(principal,{kind:'CAPABILITY',action:'LIST'},()=>request<CapabilityList>(root+'?'+new URLSearchParams({pageSize:'50',...(cursor?{cursor}:{}),...(filters?{query:filters.query,domain:filters.domain,favoritesOnly:String(filters.favoritesOnly)}:{})}),principal,signal),signal);
export const listCapabilityDomains=(principal:string,signal?:AbortSignal)=>access(principal,{kind:'CAPABILITY',action:'LIST'},()=>request<{domains:string[];hasUnassigned:boolean;readableFavoriteCount:number}>(root+'/domains',principal,signal),signal);
export const readCapability=(id:string,revision:string,principal:string,signal?:AbortSignal,expectedDigest?:string|null)=>{const selected=referenceSelection(principal,id,revision,'READ');return access(principal,selected&&(expectedDigest==null||selected.digest===expectedDigest)?selected:null,()=>request<CapabilityDetail>(revisionPath(id,revision),principal,signal),signal,false,()=>resolveMaintenanceRead(principal,'CAPABILITY',id,revision,expectedDigest,signal))};
export const previewCapability=(id:string,revision:string,principal:string,signal?:AbortSignal)=>access(principal,referenceSelection(principal,id,revision,'READ'),()=>request<CapabilityPreview>(revisionPath(id,revision)+'/publication-preview',principal,signal),signal);
export const publishCapability=(id:string,revision:string,command:CapabilityPublishCommand,principal:string,signal?:AbortSignal)=>{const submitted=structuredClone(command);return access(principal,{kind:'CAPABILITY',action:'REVIEW_PUBLISH',identity:id,revision,digest:submitted.digest,expectedVersion:submitted.expectedVersion},()=>request<{state:'PUBLISHED';aggregateVersion:number}>(revisionPath(id,revision)+'/publication',principal,signal,submitted),signal,true)};
export const saveCapability=(revision:CapabilityRevision,expectedVersion:number,commandId:string,principal:string,signal?:AbortSignal)=>{const submitted=structuredClone({revision,expectedVersion,commandId});const operation=()=>request<unknown>(root,principal,signal,submitted);if(expectedVersion===0)return access(principal,{kind:'CAPABILITY',action:'CREATE',identity:'business-capability:collection'},operation,signal,true);return access(principal,revision.predecessor_revision_id?referenceSelection(principal,revision.capability_id,revision.predecessor_revision_id,'REVISE',expectedVersion):null,operation,signal,true)};

export type CapabilityWorkInput={problem:{title:string;description:string};criterion:{criterionType:'HUMAN_EVALUATED';measurement:{rubric:string};requiredEvidenceKinds:string[];evaluatorType:string;evaluatorVersion:string;applicability:{capabilityContractDigest:string;capabilityConstraints:CapabilityExecutionContract['contract']}}};
export type CapabilityExecutionContract = {workInput?:CapabilityWorkInput;contractDigest:string;admissionState:'NOT_ADMITTED';executionAuthorized:false;executionStarted:false;contract:{activitySource?:CapabilityActivitySource;schemaVersion:'capability-execution-constraints.v1';scope:{tenantId:string;securityDomain:string};conversationId:string;sourceMessageId:string;capability:CapabilityReference;objective:string;inputNotes:string;inputs:string;outputs:string;acceptanceCriteria:string[];businessScope:string;exclusions:string;manualInvolvement:string;knownLimitations:string;bindings:CapabilityBinding[]}};

export type CapabilityCatalogueState={query:string;domain:string;layout:'cards'|'list';favoritesOnly:boolean;favorites:string[];scrollTop:number;loadedCount:number};
export type CapabilityCataloguePreferences={version:number;state:CapabilityCatalogueState;commandId:string|null;replayed:boolean};
export const readCapabilityPreferences=(principal:string,signal?:AbortSignal)=>access(principal,{kind:'CAPABILITY',action:'LIST'},()=>request<CapabilityCataloguePreferences>(root+'/preferences',principal,signal),signal);
export const saveCapabilityPreferences=(principal:string,expectedVersion:number,commandId:string,state:CapabilityCatalogueState,signal?:AbortSignal)=>request<CapabilityCataloguePreferences>(root+'/preferences',principal,signal,{expectedVersion,commandId,state});

export type CapabilityWorkflowSourceDetail={definition:{workflowDefinitionId:string;name:string};revision:{revisionId:string;digest:string;state:string;content:Record<string,unknown>}};
export async function readCapabilityWorkflowSource(reference:CapabilityReference,principal:string,signal?:AbortSignal){
 const value=await request<CapabilityWorkflowSourceDetail>('/api/workbench/v1/workflows/'+encodeURIComponent(reference.resource_id)+'/revisions/'+encodeURIComponent(reference.revision_id),principal,signal);
 if(value.definition?.workflowDefinitionId!==reference.resource_id||value.revision?.revisionId!==reference.revision_id||value.revision?.digest.replace(/^sha256:/,'')!==reference.digest)throw new CapabilityRequestError('CAPABILITY_SOURCE_VERSION_MISMATCH',409);
 return value;
}

export const listWorkflowDerivedCapabilities=(reference:CapabilityReference,principal:string,cursor:string|null=null,signal?:AbortSignal)=>access(principal,{kind:'CAPABILITY',action:'LIST'},()=>request<CapabilityList>(root+'?'+new URLSearchParams({pageSize:'20',workflowId:reference.resource_id,workflowRevision:reference.revision_id,workflowDigest:reference.digest,...(cursor?{cursor}:{})}),principal,signal),signal);

export const listCapabilityOntologies=(principal:string,signal?:AbortSignal)=>request<{items:{ontology_id:string;revision_id:string;digest:string;name:string;state:string}[];limitations?:string[]}>('/api/workbench/v1/business-ontologies',principal,signal);

export const discoverCapabilities=(principal:string,after:string|null,signal:AbortSignal)=>readMaintenanceDiscovery(principal,'CAPABILITY',after,signal);
