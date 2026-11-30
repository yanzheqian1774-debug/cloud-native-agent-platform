import {useEffect,useRef,useState} from 'react';
import {createGoal,readConversationJournal,readGoalReceipt,type GoalReference} from '../api/conversationGoals';
import {conversationRequest,readConversationHead,readConversationMessages,type PrivateMessage} from '../api/privateConversation';
import {readWorkbenchSession,readConversationUnderstandingCapability,type WorkbenchSession} from '../api/businessWorkspace';
import {conversationScope} from './conversationViewState';
import {startConversationJourney} from './startConversationJourney';
type Original={rootMessageId:string;key:string};
type Intent={version:1;scope:string;chat:string;original:Original;text:string;messageKey:string;commandId:string;messageSent:boolean;messageVersion:number;messageId?:string;slotBody?:{commandId:string;messageId:string;expectedConversationVersion:number};slotSent?:boolean;goal?:GoalReference;initializationSent?:boolean};
type OriginalJournal={key?:string;userMessageId?:string;pending?:string;error?:string;draft?:{state?:string}};
export function useIndependentConversationQuestion({chat,session,enabled,onSelected}:{chat:string|null;session:WorkbenchSession;enabled:boolean;onSelected:(id:string)=>void}){
 const scope=conversationScope(session),storage='work-view.v1:'+scope+':private:'+chat+':independent-question';
 const [original,setOriginal]=useState<Original|null>(null),[editing,setEditing]=useState(false),[notice,setNotice]=useState(''),[busy,setBusy]=useState(false),[recoverable,setRecoverable]=useState(false);
 const flight=useRef(false),live=useRef(true);
 useEffect(()=>{live.current=true;let active=true;void Promise.resolve().then(()=>{if(!active)return;setOriginal(null);setEditing(false);setNotice('');setRecoverable(false);
  if(chat&&enabled){let retained:Intent|null=null;void readConversationJournal<OriginalJournal>(chat).then(j=>{const s=j.state;if(active&&s?.key&&s.userMessageId&&(s.pending||s.error||['OUTCOME_UNKNOWN','UNKNOWN','PENDING_RECONCILIATION'].includes(s.draft?.state??'')||retained?.original.key===s.key&&retained.original.rootMessageId===s.userMessageId))setOriginal({rootMessageId:s.userMessageId,key:s.key})}).catch(()=>{if(active)setNotice('原请求状态暂不可核实，未开放独立提问。')});
   try{const value=sessionStorage.getItem(storage);if(value){const i=JSON.parse(value) as Intent;if(i.version!==1||i.scope!==scope||i.chat!==chat)throw Error();retained=i;setEditing(true);setRecoverable(true);setNotice('这条独立问题有已保存的提交记录，请先核对原记录。')}}catch{setNotice('独立问题的本地记录不可读取，未继续提交。')}}
  });return()=>{active=false;live.current=false};
 },[chat,enabled,scope,storage]);
 // A sent marker is durable before HTTP. Uncertain responses only read original receipts.
 const persist=(i:Intent)=>{sessionStorage.setItem(storage,JSON.stringify(i));if(sessionStorage.getItem(storage)!==JSON.stringify(i))throw Error('INDEPENDENT_INTENT_NOT_PERSISTED')};
 async function head(identity:string){const value=await readConversationHead(identity);if(value.conversation.conversation_id!==identity||!Number.isSafeInteger(value.conversation.version)||value.conversation.version<0)throw Error('INDEPENDENT_CONVERSATION_HEAD_MISMATCH');return value}
 async function verifyCapability(){const capability=await readConversationUnderstandingCapability();if(capability.conversationUnderstanding!==true||capability.conversationRelationRouting!==true)throw Error('INDEPENDENT_UNDERSTANDING_UNAVAILABLE')}
 async function verify(){if(!live.current||conversationScope(await readWorkbenchSession())!==scope||!live.current)throw Error('INDEPENDENT_IDENTITY_CHANGED')}
 async function findMessage(i:Intent){let cursor:string|undefined;const seen=new Set<string>();let found:PrivateMessage|undefined;
  do{const p=await readConversationMessages(i.chat,cursor);await verify();for(const m of p.messages)if(m.request_key===i.messageKey){if(found&&found.message_id!==m.message_id)throw Error('INDEPENDENT_MESSAGE_AMBIGUOUS');if(m.author_id!==session.principal.principalId||m.content!==i.text||m.focus_link_id||m.kind)throw Error('INDEPENDENT_MESSAGE_MISMATCH');found=m}if(found)return found.message_id;if(!p.page.hasMore)return;cursor=p.page.nextCursor!;if(seen.has(cursor))throw Error('INDEPENDENT_MESSAGE_CURSOR_INVALID');seen.add(cursor)}while(live.current);
 }
 async function submit(text:string){if(flight.current||!chat||!enabled||!original)return false;flight.current=true;setBusy(true);setNotice('');try{await verify();await verifyCapability();await verify();let i:Intent;const saved=sessionStorage.getItem(storage);
   if(saved){i=JSON.parse(saved) as Intent;if(i.version!==1||i.scope!==scope||i.chat!==chat||i.original.rootMessageId!==original.rootMessageId||i.original.key!==original.key)throw Error('INDEPENDENT_INTENT_CONTEXT_MISMATCH');if(i.messageId){const savedMessage=await findMessage(i);if(savedMessage!==i.messageId||savedMessage===original.rootMessageId)throw Error('INDEPENDENT_RETAINED_MESSAGE_MISMATCH')}}
   else{if(!text.trim())return false;const old=await readConversationJournal<OriginalJournal>(chat);await verify();if(old.state?.key!==original.key||old.state.userMessageId!==original.rootMessageId)throw Error('INDEPENDENT_ORIGINAL_CHANGED');const currentHead=await head(chat);await verify();i={version:1,scope,chat,original,text:text.trim(),messageKey:'independent-message:'+crypto.randomUUID(),commandId:'independent-goal:'+crypto.randomUUID(),messageSent:false,messageVersion:currentHead.conversation.version};persist(i)}
   // This message has no focus on the held work and is never the old UNKNOWN message.
   if(!i.messageId){if(i.messageSent){i.messageId=await findMessage(i);if(!i.messageId)throw Error('新问题消息尚未读回；不会重新发送。')}
    else{i.messageSent=true;persist(i);const sent=await conversationRequest<{identity:string}>('/'+encodeURIComponent(chat)+'/messages',session.csrfToken,{expectedVersion:i.messageVersion,idempotencyKey:i.messageKey,content:i.text,focusLinkId:null});await verify();if(typeof sent.identity!=='string'||!sent.identity)throw Error('INDEPENDENT_MESSAGE_RECEIPT_INVALID');i.messageId=sent.identity}persist(i)}
   if(i.messageId===original.rootMessageId)throw Error('INDEPENDENT_ORIGINAL_MESSAGE_REUSE');
   if(!i.goal){if(i.slotSent){const receipt=await readGoalReceipt(chat,i.commandId);await verify();if(receipt.state!=='RECORDED')throw Error('独立问题尚未读回；不会重新创建。');i.goal={goalId:receipt.goalId,goalDigest:receipt.goalDigest}}
    else{const currentHead=await head(chat);await verify();i.slotBody={commandId:i.commandId,messageId:i.messageId,expectedConversationVersion:currentHead.conversation.version};i.slotSent=true;persist(i);i.goal=await createGoal(chat,session.csrfToken,i.slotBody);await verify()}persist(i)}
   // Initialize only its exact new goal; never overwrite the default journal.
   const journal=await readConversationJournal<{key?:string;userMessageId?:string}>(chat,i.goal);await verify();if(journal.rootMessageId!==i.messageId||journal.state&&journal.state.userMessageId!==i.messageId)throw Error('INDEPENDENT_GOAL_ROOT_MISMATCH');
   if(!journal.state){if(i.initializationSent)throw Error('独立问题初始化尚未读回；不会重复提交。');if(journal.version!==0)throw Error('INDEPENDENT_GOAL_NOT_EMPTY');i.initializationSent=true;persist(i);await startConversationJourney(chat,session.csrfToken,i.text,i.messageId,i.goal);await verify()}
   sessionStorage.removeItem(storage);setRecoverable(false);setEditing(false);onSelected(i.goal.goalId);return true;
  }catch(e){if(live.current){try{setRecoverable(Boolean(sessionStorage.getItem(storage)))}catch{setRecoverable(false)}setNotice(String(e)+' 原请求和新问题记录保留，未重发原请求。')}return false}finally{flight.current=false;if(live.current)setBusy(false)}}
 return {available:enabled&&Boolean(original),original,editing,busy,notice,recoverable,begin:()=>{if(enabled&&original){setEditing(true);setNotice('原请求的记录保留；这条新问题不会重试它。')}},cancel:()=>{if(!busy&&!recoverable)setEditing(false)},submit};
}
