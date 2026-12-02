import type {CapabilityActivitySource} from '../api/conversationActions';
import {activitySourceReturn,matchesActivitySourceReturn,readCapabilityActivitySource,requireCapabilityActivitySource,safeBusinessProcessReturn} from '../businessProcesses/businessRelationNavigation';
import type {CapabilityBinding,CapabilityDetail} from '../api/businessCapabilities';
const identity=(value:string|null):value is string=>!!value&&value.length<=200;
export function safeCapabilityReturn(raw:string|null):string|null{
 if(!raw||raw.length>4500)return null;
 try{
  const url=new URL(raw,window.location.origin),p=url.searchParams;
  if(url.origin!==window.location.origin||url.pathname!=='/capabilities'||url.hash)return null;
  if([...p.keys()].some(key=>!['capability','revision','digest','returnConversation','returnHome','businessProcessReturn','activitySource'].includes(key)||p.getAll(key).length!==1))return null;
  if(!identity(p.get('capability'))||!identity(p.get('revision'))||!/^[a-f0-9]{64}$/.test(p.get('digest')??'')||(p.has('returnConversation')&&!identity(p.get('returnConversation'))))return null;
  if(p.has('businessProcessReturn')&&!safeBusinessProcessReturn(p.get('businessProcessReturn')))return null;
  const activitySource=readCapabilityActivitySource(p.toString());if(!activitySource&&raw.length>1800)return null;if(activitySource&&p.has('businessProcessReturn')&&!matchesActivitySourceReturn(activitySource,p.get('businessProcessReturn')))return null;
  if(p.has('returnHome')&&p.get('returnHome')!=='1')return null;
  return url.pathname+'?'+p;
 }catch{return null}
}
export function capabilityMemberHref(binding:CapabilityBinding,detail:CapabilityDetail,conversation:string|null,returnHome=false,businessProcessReturn:string|null=null,activitySource:CapabilityActivitySource|null=null):string|null{
 const backParams=new URLSearchParams({capability:detail.revision.capability_id,revision:detail.revision.revision_id,digest:detail.digest});if(conversation)backParams.set('returnConversation',conversation);if(returnHome)backParams.set('returnHome','1');
 const processBack=activitySourceReturn(activitySource)??safeBusinessProcessReturn(businessProcessReturn);if(activitySource)backParams.set('activitySource',JSON.stringify(requireCapabilityActivitySource(activitySource)));if(processBack)backParams.set('businessProcessReturn',processBack);
 const back='/capabilities?'+backParams,ref=binding.reference;
 if(binding.kind==='TOOL')return '/tools/draft?'+new URLSearchParams({id:ref.resource_id,revision:ref.revision_id,digest:ref.digest,capabilityReturn:back});
 if(binding.kind==='ONTOLOGY')return '/ontology?'+new URLSearchParams({ontology:ref.resource_id,revision:ref.revision_id,digest:ref.digest,capabilityReturn:back});
 if(binding.kind==='RUNTIME_PROFILE')return '/runtime-profiles?'+new URLSearchParams({resourceId:ref.resource_id,resourceRevision:ref.revision_id,resourceDigest:ref.digest,capabilityReturn:back});
 if(binding.kind==='EMPLOYEE')return '/employees?'+new URLSearchParams({employeeDefinitionId:ref.resource_id,employeeDefinitionRevisionId:ref.revision_id,employeeDefinitionDigest:ref.digest,section:'capabilities',detail:'1',capabilityReturn:back});
 const routes:Partial<Record<CapabilityBinding['kind'],[string,string]>>={SKILL:['/skills','skill'],MCP:['/mcp','mcp'],KNOWLEDGE:['/knowledge','knowledge']};
 const target=routes[binding.kind];if(!target)return null;
 return target[0]+'?'+new URLSearchParams({kind:target[1],query:ref.resource_id,selected:ref.resource_id,resourceRevision:ref.revision_id,resourceDigest:ref.digest,capabilityReturn:back,...(conversation?{returnConversation:conversation}:{})});
}
