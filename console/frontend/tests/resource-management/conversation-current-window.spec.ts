import {test,expect} from '@playwright/test';
import type {ConversationMessagePage,PrivateConversation} from '../../src/api/privateConversation';
import {isRestoredCompleteMessagePage,isSavedDirectAnswerConversation,isCompleteMessageObservation} from '../../src/problems/conversationMessageRouting';

function savedPage():ConversationMessagePage{
 return {conversation:{conversation_id:'qa',title:'已保存问答',version:2,created_at:'2026-11-29'},messages:[
  {message_id:'user',sequence:1,author_id:'human:ordinary',content:'普通问题',disposition:'GOAL_RECORDED'},
  {message_id:'answer',sequence:2,author_id:'human:ordinary',content:'原答复',disposition:'SOURCE',kind:'SOURCE',facts:{assistantResponse:true,state:'SUCCEEDED',invokedBy:'human:ordinary',requestKey:'same-original-key',userMessageId:'user',source:{kind:'DRAFT',invocationId:'original',contextId:'context',turnId:'turn',turnVersion:1},response:{resultKind:'DIRECT_ANSWER',conversationRoute:{relation:'INDEPENDENT'}}}},
 ],page:{hasMore:false,nextCursor:null,resumeCursor:'opaque-original-server-cursor'}};
}

test('saved latest two-message QA anchor is current without clearing cursor or offset',()=>{
 const page=savedPage(),position={cursor:page.page.resumeCursor,messageId:'answer',offset:31};
 const snapshot=JSON.stringify({page,position});
 expect(isRestoredCompleteMessagePage(page,position.messageId)).toBe(true);
 expect(isSavedDirectAnswerConversation({...page,links:[]})).toBe(true);
 expect(JSON.stringify({page,position})).toBe(snapshot);
});
for(const change of ['new-message','new-link','new-pending-intent'] as const)test('old complete cursor is not current after '+change,()=>{
 const page=savedPage();page.conversation.version=3;
 expect(page.page.hasMore).toBe(false);
 expect(isRestoredCompleteMessagePage(page,'answer')).toBe(false);
});
for(const fault of ['older-remain','older-window','missing-anchor','invalid-sequence','invalid-head'] as const)test('unknown/incomplete restored window remains historical '+fault,()=>{
 const page=savedPage();let anchor='answer';
 if(fault==='older-remain')page.page={...page.page,hasMore:true,nextCursor:'older'};
 if(fault==='older-window')page.messages=page.messages.slice(0,1);
 if(fault==='missing-anchor')anchor='not-in-this-window';
 if(fault==='invalid-sequence')page.messages[1].sequence=NaN;
 if(fault==='invalid-head')page.conversation.version=NaN;
 expect(isRestoredCompleteMessagePage(page,anchor)).toBe(false);
});
for(const work of ['linked','pending','unreadable','wrong-actor'] as const)test('current page proof never overrides saved work or current source facts '+work,()=>{
 const page=savedPage();const data:PrivateConversation={...page,links:[]};
 if(work==='linked')data.links=[{link_id:'work',readable:false}];
 if(work==='pending')data.messages[1]={...data.messages[1],kind:'ACTION_INTENT'};
 if(work==='unreadable')data.messages[1].facts!.readable=false;
 if(work==='wrong-actor')data.messages[1].facts!.invokedBy='human:other';
 expect(isRestoredCompleteMessagePage(page,'answer')).toBe(true);
 expect(isSavedDirectAnswerConversation(data)).toBe(false);
});

for(const [page,capability,head,expected] of [[2,2,2,true],[2,3,3,false],[2,2,3,false],[null,null,undefined,false]] as const)test('current frame requires coherent endpoint versions '+page+'/'+capability+'/'+head,()=>{
 expect(isCompleteMessageObservation(false,false,page,capability,head)).toBe(expected);
 expect(isCompleteMessageObservation(true,false,page,capability,head)).toBe(false);
});
