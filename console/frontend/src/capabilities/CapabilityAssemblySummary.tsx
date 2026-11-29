import {Link} from 'react-router-dom';
import type {CapabilityBinding,CapabilityDetail} from '../api/businessCapabilities';
import {capabilityMemberHref} from './capabilityNavigation';
const labels:Record<CapabilityBinding['kind'],string>={EMPLOYEE:'数字人',SKILL:'技能',MCP:'MCP 服务',KNOWLEDGE:'知识',ONTOLOGY:'本体',TOOL:'工具',RUNTIME_PROFILE:'运行环境'};
const groups:{title:string;kinds:CapabilityBinding['kind'][]}[]=[{title:'承担分工',kinds:['EMPLOYEE']},{title:'方法、资料与业务规则',kinds:['SKILL','KNOWLEDGE','ONTOLOGY']},{title:'连接、工具与运行环境',kinds:['MCP','TOOL','RUNTIME_PROFILE']}];
export function CapabilityAssemblySummary({detail,conversation,returnHome,businessProcessReturn=null,onCheckUpdates}:{detail:CapabilityDetail;conversation:string|null;returnHome:boolean;businessProcessReturn?:string|null;onCheckUpdates:()=>void}){
 const bindings=detail.revision.bindings;
 const member=(binding:CapabilityBinding)=>detail.members?.find(item=>item.kind===binding.kind&&item.resourceId===binding.reference.resource_id&&item.revisionId===binding.reference.revision_id&&item.digest===binding.reference.digest);
 const unresolved=bindings.filter(binding=>!member(binding));
 return <section className="capability-panel capability-assembly" aria-label="本版本固定的分工与资源"><h2>本版本固定的分工与资源</h2><p>{detail.revision.intent}</p><p>以下为本能力采用的固定版本；发布检查与本次工作的资源准备、实际执行分别核对。</p>
 {unresolved.length>0&&<p role="status" className="capability-notice">有 {unresolved.length} 项名称尚未读回，请核对固定引用；当前不能据此判断资源可用。</p>}
 {!bindings.length&&<p>尚未配置数字人与资源，可修改能力后保存适用版本。</p>}
 {groups.map(group=>{const values=bindings.filter(binding=>group.kinds.includes(binding.kind));return values.length>0&&<div key={group.title}><h3>{group.title}</h3>{values.map(binding=>{const value=member(binding),href=capabilityMemberHref(binding,detail,conversation,returnHome,businessProcessReturn);return <article className="capability-binding" key={binding.kind+':'+binding.reference.resource_id+':'+binding.reference.revision_id}><p><strong>{labels[binding.kind]}</strong> · {href?<Link to={href}>{value?.name??'名称尚未读回'}</Link>:<span>{value?.name??'名称尚未读回'}</span>}</p><p>{binding.purpose}</p><details><summary>查看版本依据</summary><dl><div><dt>资源</dt><dd>{binding.reference.resource_id}</dd></div><div><dt>版本</dt><dd>{binding.reference.revision_id}</dd></div><div><dt>内容标识</dt><dd>{binding.reference.digest}</dd></div></dl></details></article>})}</div>})}
 <h3>版本更新</h3><button onClick={onCheckUpdates}>检查资源更新</button><p>历史会话与任务保留启动时的固定引用。修改本能力不会改写已有工作。</p></section>;
}
