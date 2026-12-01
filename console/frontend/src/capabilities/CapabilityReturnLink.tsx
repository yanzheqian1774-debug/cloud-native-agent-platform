import {safeBusinessProcessReturn} from '../businessProcesses/businessRelationNavigation';
import {Link,useLocation} from 'react-router-dom';
import {safeCapabilityReturn} from './capabilityNavigation';
export function CapabilityReturnLink(){
 const location=useLocation(),params=new URLSearchParams(location.search),processHref=params.getAll('businessProcessReturn').length===1?safeBusinessProcessReturn(params.get('businessProcessReturn')):null,href=params.getAll('capabilityReturn').length===1?safeCapabilityReturn(params.get('capabilityReturn')):null;
 if(processHref&&['/employees','/digital-employees','/knowledge','/skills','/mcp','/runtime-profiles','/tools/draft','/ontology'].includes(location.pathname))return <Link className="capability-origin-return" to={processHref}>← 返回原流程与活动</Link>;
 if(!href||!['/employees','/digital-employees','/skills','/mcp','/knowledge','/runtime-profiles','/tools/draft','/ontology'].includes(location.pathname))return null;
 return <Link className="capability-origin-return" to={href}>← 返回业务能力详情</Link>;
}
