import {useCallback,useEffect,useLayoutEffect,useRef,useState} from 'react';
import type {WorkbenchSession} from '../api/businessWorkspace';
import {conversationRequest,type PrivateConversation} from '../api/privateConversation';

type Access={available:boolean;items:{state:string}[]};
type Input={id:string|null;scope:string;enabled:boolean;data:PrivateConversation|null;linksReady:boolean;linksNotice:string;verifySession:()=>Promise<WorkbenchSession>;refreshCurrent:()=>Promise<void>;reloadLinks:()=>Promise<void>};
const denied=new Set(['REVOKED','DENIED','NO_PRIOR_READ','REJECTED']);
const states=new Set(['EFFECTIVE','APPROVED','REVOKED','DENIED','NO_PRIOR_READ','REJECTED','PENDING']);

/** View-local recovery workflow only. Every message GET retains server authorization. */
export function useConversationHistoryAccess({id,scope,enabled,data,linksReady,linksNotice,verifySession,refreshCurrent,reloadLinks}:Input){
 const viewKey=JSON.stringify([scope,id]);
 const initial=(key:string)=>({viewKey:key,notice:'',recovering:false,readFailure:false});
 const [status,setStatus]=useState(()=>initial(viewKey));
 const active=status.viewKey===viewKey?status:initial(viewKey);
 // Adjust the view-bound state before commit, including when returning to a
 // previous id. An old asynchronous callback may never update another view.
 if(status.viewKey!==viewKey)setStatus(active);
 const {notice,recovering,readFailure}=active;
 const setNotice=useCallback((value:string)=>setStatus(previous=>previous.viewKey===viewKey?{...previous,notice:value}:previous),[viewKey]);
 const setRecovering=useCallback((value:boolean)=>setStatus(previous=>previous.viewKey===viewKey?{...previous,recovering:value}:previous),[viewKey]);
 const setReadFailure=useCallback((value:boolean)=>setStatus(previous=>previous.viewKey===viewKey?{...previous,readFailure:value}:previous),[viewKey]);
 const epoch=useRef(0),attempted=useRef(false),flight=useRef<number|null>(null);
 useLayoutEffect(()=>{const generation=epoch;generation.current++;attempted.current=false;flight.current=null;return()=>{generation.current++}},[id,scope]);
 const archived=Boolean(data&&'archived_at' in data.conversation&&data.conversation.archived_at!=null);
 const currentPage=Boolean(id&&data?.conversation.conversation_id===id&&!archived);
 const restricted=Boolean(currentPage&&data?.messages.some(message=>message.facts?.readable===false&&message.facts.readState==='ACCESS_RESTRICTED'));
 const otherMessageFailure=Boolean(currentPage&&data?.messages.some(message=>message.facts?.readable===false&&message.facts.readState!=='ACCESS_RESTRICTED'));
 const restrictedLinks=Boolean(currentPage&&linksReady&&data?.links.some(link=>link.readable===false));
 const recover=useCallback(async()=>{
  if(!id||!enabled||!currentPage||flight.current!==null||(!restricted&&!restrictedLinks))return;
  const token=epoch.current,live=()=>token===epoch.current;
  const messagesNeedRead=restricted,linksNeedRead=restrictedLinks;
  flight.current=token;setRecovering(true);setNotice('');
  try{
   const session=await verifySession();if(!live())return;
   const access=await conversationRequest<Access>('/'+encodeURIComponent(id)+'/history-access',session.csrfToken,{});
   if(!live())return;await verifySession();if(!live())return;
   if(typeof access.available!=='boolean'||!Array.isArray(access.items)||access.items.some(item=>!item||!states.has(item.state)))throw Error('HISTORY_RECOVERY_RESPONSE_INVALID');
   setReadFailure(false);
   setNotice(!access.available?'当前历史读取恢复不可用，原记录仍保留。':access.items.some(item=>denied.has(item.state))?'部分历史回复当前不在可访问范围内，其他消息仍可查看。':'');
   // EFFECTIVE can race a masked first GET; it is not proof to skip a fresh read.
   if(access.available&&access.items.some(item=>['EFFECTIVE','APPROVED'].includes(item.state))){
    if(messagesNeedRead)await refreshCurrent();
    else if(linksNeedRead)await reloadLinks();
   }
  }catch(reason){if(live()){setReadFailure(true);setNotice((reason as {status?:number}).status===403?'当前无法恢复这部分历史回复的访问，原内容仍保留。':'历史读取暂时不可用，可重新读取。已保存内容和未发送输入仍保留。')}}
  finally{if(live()){flight.current=null;setRecovering(false)}}
 },[id,enabled,currentPage,restricted,restrictedLinks,verifySession,refreshCurrent,reloadLinks,setNotice,setReadFailure,setRecovering]);
 useEffect(()=>{
  if(enabled&&restricted&&!attempted.current){attempted.current=true;void recover()}
 },[enabled,restricted,recover]);
 const cleanRead=currentPage&&linksReady&&!restricted&&!restrictedLinks&&!otherMessageFailure&&!recovering&&!readFailure;
 const reread=useCallback(async()=>{
  const token=epoch.current;
  try{await verifySession();if(token!==epoch.current)return;
   if(restricted||otherMessageFailure)await refreshCurrent();else await reloadLinks();
   if(token===epoch.current){setReadFailure(false);setNotice('')}
  }catch{if(token===epoch.current)setNotice('暂时无法重新读取，原记录和输入仍保留。')}
 },[verifySession,restricted,otherMessageFailure,refreshCurrent,reloadLinks,setNotice,setReadFailure]);
 return {notice:cleanRead?'':notice||(restricted?'部分历史回复当前读取受限，其他消息仍可查看。':restrictedLinks?'关联工作当前读取受限，已读取消息仍可查看。':otherMessageFailure?'部分历史回复暂不可读，原记录仍保留。':''),recovering,showRecovery:enabled&&(restricted||restrictedLinks)&&!readFailure,showReadRetry:readFailure||otherMessageFailure||Boolean(linksNotice),recoveryLabel:restricted?'重新读取历史回复':'核对关联工作读取',recover,reread};
}
