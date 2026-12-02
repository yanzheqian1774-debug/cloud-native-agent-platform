import type {CapabilityActivitySource,CapabilityConversationSource} from '../api/conversationActions';
import type {BusinessRelationEntry} from '../api/businessProcesses';
import type {FixedBusinessReference} from '../api/businessProcesses';
export function businessProcessHref(reference:FixedBusinessReference,activity?:string,handoff?:string){return '/business-processes?'+new URLSearchParams({process:reference.resource_id,revision:reference.revision_id,digest:reference.digest,...(handoff?{handoff}:activity?{activity}:{})})}
export function safeBusinessProcessReturn(raw:string|null){
 if(!raw||raw.length>1600)return null;
 try{const url=new URL(raw,window.location.origin),p=url.searchParams;if(url.origin!==window.location.origin||url.pathname!=='/business-processes'||url.hash||[...p.keys()].some(key=>!['process','revision','digest','activity','handoff','edit','draft'].includes(key)||p.getAll(key).length!==1))return null;
  if(p.has('draft'))return p.size===2&&p.get('edit')==='process'&&/^business-process:[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$/.test(p.get('draft')??'')?url.pathname+'?'+p:null;
  if(p.has('edit')&&p.get('edit')!=='process')return null;
  if(!['process','revision'].every(key=>{const value=p.get(key);return value&&value.trim()&&value.length<=200})||!/^[a-f0-9]{64}$/.test(p.get('digest')??''))return null;
  if(p.has('handoff')&&(!p.get('handoff')?.trim()||p.get('handoff')!.length>1000||p.has('activity')))return null;
  if(p.has('activity')&&(!p.get('activity')?.trim()||p.get('activity')!.length>200))return null;return url.pathname+'?'+p;
 }catch{return null}
}

export function businessReferenceHref(kind:'knowledge'|'employee'|'skill'|'mcp'|'ontology'|'tool'|'runtime',reference:FixedBusinessReference,returnTo:string){
 const back=safeBusinessProcessReturn(returnTo);if(!back)return null;
 if(kind==='employee')return '/employees?'+new URLSearchParams({employeeDefinitionId:reference.resource_id,employeeDefinitionRevisionId:reference.revision_id,employeeDefinitionDigest:reference.digest,section:'capabilities',detail:'1',businessProcessReturn:back});
 if(kind==='tool')return '/tools/draft?'+new URLSearchParams({id:reference.resource_id,revision:reference.revision_id,digest:reference.digest,businessProcessReturn:back});
 if(kind==='ontology')return '/ontology?'+new URLSearchParams({ontology:reference.resource_id,revision:reference.revision_id,digest:reference.digest,businessProcessReturn:back});
 if(kind==='runtime')return '/runtime-profiles?'+new URLSearchParams({resourceId:reference.resource_id,resourceRevision:reference.revision_id,resourceDigest:reference.digest,businessProcessReturn:back});
 return ({knowledge:'/knowledge',skill:'/skills',mcp:'/mcp'}[kind])+'?' +new URLSearchParams({kind,query:reference.resource_id,selected:reference.resource_id,resourceRevision:reference.revision_id,resourceDigest:reference.digest,businessProcessReturn:back});
}

const sourceError=()=>new Error('活动来源版本未能核对，请返回原活动重新选择能力。');
const sourceIdentity=(value:unknown):value is string=>typeof value==='string'&&value.length>0&&value.length<=200&&value.trim()===value&&![...value].some(character=>character.charCodeAt(0)<32||character.charCodeAt(0)===127);
function sourceObject(value:unknown,keys:string[]):value is Record<string,unknown>{return !!value&&typeof value==='object'&&!Array.isArray(value)&&Object.keys(value).length===keys.length&&keys.every(key=>Object.hasOwn(value,key))}
export function requireCapabilityActivitySource(value:unknown):CapabilityActivitySource{
 if(!sourceObject(value,['process','activityId','relation'])||!sourceIdentity(value.activityId))throw sourceError();
 const fixed=(ref:unknown)=>{if(!sourceObject(ref,['resource_id','revision_id','digest'])||!sourceIdentity(ref.resource_id)||!sourceIdentity(ref.revision_id)||typeof ref.digest!=='string'||!/^[a-f0-9]{64}$/.test(ref.digest))throw sourceError();return {resource_id:ref.resource_id,revision_id:ref.revision_id,digest:ref.digest}};
 return {process:fixed(value.process),activityId:value.activityId,relation:fixed(value.relation)};
}
export function readCapabilityActivitySource(search:string):CapabilityActivitySource|null{
 const params=new URLSearchParams(search);if(!params.has('activitySource'))return null;
 const values=params.getAll('activitySource');if(values.length!==1||values[0].length>2000)throw sourceError();
 try{return requireCapabilityActivitySource(JSON.parse(values[0]))}catch{throw sourceError()}
}
export function sameCapabilityActivitySource(a:unknown,b:unknown){
 if(a==null||b==null)return a==null&&b==null;
 try{return JSON.stringify(requireCapabilityActivitySource(a))===JSON.stringify(requireCapabilityActivitySource(b))}catch{return false}
}
export function activitySourceReturn(value:unknown):string|null{
 if(value==null)return null;try{const source=requireCapabilityActivitySource(value);return businessProcessHref(source.process,source.activityId)}catch{return null}
}
export function activitySourceForRelation(item:BusinessRelationEntry,activityId:string|undefined):CapabilityActivitySource|null{
 if(!activityId||item.withdrawal||!item.record.activity_ids.includes(activityId))return null;
 try{return requireCapabilityActivitySource({process:item.record.process,activityId,relation:{resource_id:item.relationId,revision_id:item.relationRevisionId,digest:item.digest}})}catch{return null}
}
export function activityCapabilityHref(source:CapabilityConversationSource,conversation:string){
 const target=source.target,back=activitySourceReturn(target.activitySource);
 return '/capabilities?'+new URLSearchParams({capability:target.capabilityId,revision:target.revisionId,digest:target.digest,returnConversation:conversation,...(back?{businessProcessReturn:back,activitySource:JSON.stringify(requireCapabilityActivitySource(target.activitySource))}:{})});
}

export function matchesActivitySourceReturn(value:unknown,raw:string|null){
 const back=safeBusinessProcessReturn(raw);if(!back)return false;
 try{const source=requireCapabilityActivitySource(value),params=new URL(back,window.location.origin).searchParams;return params.size===4&&params.get('process')===source.process.resource_id&&params.get('revision')===source.process.revision_id&&params.get('digest')===source.process.digest&&params.get('activity')===source.activityId}catch{return false}
}

export function sameCapabilityWorkSelection(a:CapabilityConversationSource['target'],b:Pick<CapabilityConversationSource['target'],'capabilityId'|'revisionId'|'digest'|'activitySource'>){return a.capabilityId===b.capabilityId&&a.revisionId===b.revisionId&&a.digest===b.digest&&sameCapabilityActivitySource(a.activitySource,b.activitySource)}
