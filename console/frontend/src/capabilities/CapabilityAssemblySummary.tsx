import type {CapabilityActivitySource} from '../api/conversationActions';
import {Link} from 'react-router-dom';
import type {CapabilityBinding,CapabilityDetail} from '../api/businessCapabilities';
import {capabilityMemberHref} from './capabilityNavigation';
const labels:Record<CapabilityBinding['kind'],string>={EMPLOYEE:'数字人',SKILL:'技能',MCP:'MCP 服务',KNOWLEDGE:'知识',ONTOLOGY:'本体',TOOL:'工具',RUNTIME_PROFILE:'运行环境'};
const groups:{title:string;kinds:CapabilityBinding['kind'][]}[]=[{title:'承担工作的数字人',kinds:['EMPLOYEE']},{title:'使用的工具与方法',kinds:['TOOL','SKILL','MCP']},{title:'所需资料与业务口径',kinds:['KNOWLEDGE','ONTOLOGY']},{title:'运行条件',kinds:['RUNTIME_PROFILE']}];
const provided=(value:unknown)=>typeof value==='string'&&value.trim()?value.trim():'未提供';
const purposeLabel=(kind:CapabilityBinding['kind'])=>kind==='EMPLOYEE'?'本次职责':kind==='KNOWLEDGE'||kind==='ONTOLOGY'?'资料作用':'本次用途';
export function CapabilityAssemblySummary({detail,conversation,returnHome,businessProcessReturn=null,activitySource=null,onCheckUpdates}:{detail:CapabilityDetail;conversation:string|null;returnHome:boolean;businessProcessReturn?:string|null;activitySource?:CapabilityActivitySource|null;onCheckUpdates:()=>void}){
 const bindings=detail.revision.bindings;
 const member=(binding:CapabilityBinding)=>detail.members?.find(item=>item.kind===binding.kind&&item.resourceId===binding.reference.resource_id&&item.revisionId===binding.reference.revision_id&&item.digest===binding.reference.digest);
 const unresolved=bindings.filter(binding=>provided(member(binding)?.name)==='未提供');
 return <section className="capability-panel capability-assembly" aria-label="本版本固定的分工与资源"><h2>用途与交付</h2>
 <dl>{([['intent','能力用途'],['inputs','需要提供'],['outputs','交付结果'],['business_scope','适用范围']] as const).map(([field,label])=><div key={field}><dt>{label}</dt><dd>{provided(detail.revision[field])}</dd></div>)}</dl>
 {unresolved.length>0&&<p role="status" className="capability-notice">有 {unresolved.length} 项资源未提供可核对的业务名称，可展开版本依据查看固定引用。</p>}
 {!bindings.length&&<p>尚未配置数字人与资源，可修改能力后保存适用版本。</p>}
 {groups.map(group=>{const values=bindings.filter(binding=>group.kinds.includes(binding.kind));return values.length>0&&<div key={group.title}><h3>{group.title}</h3>{values.map(binding=>{const value=member(binding),href=capabilityMemberHref(binding,detail,conversation,returnHome,businessProcessReturn,activitySource),name=provided(value?.name)==='未提供'?'未提供业务名称':provided(value?.name);return <article className="capability-binding" key={binding.kind+':'+binding.reference.resource_id+':'+binding.reference.revision_id}><p><strong>{href?<Link to={href}>{name}</Link>:name}</strong> · {labels[binding.kind]}</p><dl><div><dt>{purposeLabel(binding.kind)}</dt><dd>{provided(binding.purpose)}</dd></div>{binding.kind==='TOOL'&&<div><dt>当前执行可用性</dt><dd>未提供当前核验记录</dd></div>}</dl><details><summary>查看版本依据</summary><dl><div><dt>资源</dt><dd>{binding.reference.resource_id}</dd></div><div><dt>版本</dt><dd>{binding.reference.revision_id}</dd></div><div><dt>内容标识</dt><dd>{binding.reference.digest}</dd></div></dl></details></article>})}</div>})}
 <p>以上为本能力定义中的分工与用途，实际执行条件以具体工作的资源准备为准。</p>
 <details><summary>版本依据与资源更新</summary><p>历史会话与任务保留启动时的固定引用。修改本能力不会改写已有工作。</p><button onClick={onCheckUpdates}>检查资源更新</button><p>工具定义发布仅固定描述，不能据此判断当前执行可用性。</p></details></section>;
}
