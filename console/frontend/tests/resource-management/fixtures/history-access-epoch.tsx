import {StrictMode,useCallback,useLayoutEffect,useState} from 'react';
import {createRoot} from 'react-dom/client';
import {useConversationHistoryAccess} from '../../../src/problems/useConversationHistoryAccess';
import type {PrivateConversation} from '../../../src/api/privateConversation';
import type {WorkbenchSession} from '../../../src/api/businessWorkspace';
type View={id:string;scope:string;restricted:boolean};
declare global {interface Window {historyEpochFixture?:{switchView:(view:View)=>void}}}
export function HistoryEpochFixture(){
 const [view,setView]=useState<View>({id:'alpha',scope:'actor-a',restricted:true}),[drafts,setDrafts]=useState<Record<string,string>>({}),[reads,setReads]=useState(0),[linkReads,setLinkReads]=useState(0);
 const key=view.scope+':'+view.id;
 const data={conversation:{conversation_id:view.id,title:'Synthetic',version:1,created_at:'2026-01-01'},messages:[{message_id:'m-'+view.id,sequence:1,author_id:'synthetic',content:view.restricted?'Restricted':'Authorized',disposition:'RECORDED',created_at:'2026-01-01',facts:view.restricted?{readable:false,readState:'ACCESS_RESTRICTED'}:{readable:true}}],links:[]} as PrivateConversation;
 const verify=useCallback(async()=>({principal:{principalId:view.scope,tenantId:'test',securityDomain:'test'},csrfToken:'synthetic',session:{expiresAt:'2027-01-01',idleExpiresAt:'2027-01-01'}} as WorkbenchSession),[view.scope]);
 const refresh=useCallback(async()=>{setReads(n=>n+1)},[]),reloadLinks=useCallback(async()=>{setLinkReads(n=>n+1)},[]);
 const history=useConversationHistoryAccess({id:view.id,scope:view.scope,enabled:true,data,linksReady:true,linksNotice:'',verifySession:verify,refreshCurrent:refresh,reloadLinks});
 useLayoutEffect(()=>{window.historyEpochFixture={switchView:setView};return()=>{delete window.historyEpochFixture}},[]);
 return <section><output data-testid="epoch-state">{JSON.stringify({id:view.id,scope:view.scope,recovering:history.recovering,notice:history.notice,showRecovery:history.showRecovery,showReadRetry:history.showReadRetry,reads,linkReads,cursor:'opaque:'+key})}</output><input aria-label="Epoch fixture draft" value={drafts[key]??''} onChange={e=>setDrafts(old=>({...old,[key]:e.target.value}))}/></section>
}
const node=document.createElement('div');node.id='history-epoch-fixture';document.body.append(node);createRoot(node).render(<StrictMode><HistoryEpochFixture/></StrictMode>);
