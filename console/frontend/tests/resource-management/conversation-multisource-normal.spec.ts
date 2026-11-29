import {withCurrentWorkForRoute} from './current-work.fixture';
import {test,expect} from '@playwright/test';
import {dialogueCapability,catalogueDialogueResult} from './conversation-catalogue.fixture';
const v6={protocol:'catalogue-multisource.v1',adapterRevision:'v6-catalogue-multisource',wireVersion:'conversation-understanding-wire.v6-multisource',observationVersion:'catalogue-observation.v3-multisource',singleUnderstandingPerUserTurn:true,purposeScopeEligible:true,maximumCandidates:16,maximumDependencies:48,sourceSelectionVersions:['catalogue-source-selection.v3-multisource','catalogue-source-selection.v3-multisource-inference']};
for(const previous of [false,true])test('v6 normal QA sends genuine new turn only, retained v5 never redispatched '+previous,async({page})=>{
 const mode='QA' as 'QA'|'FRAGMENT';
 const calls:Record<string,unknown>[]=[],writes:string[]=[],messages:Record<string,unknown>[]=[{message_id:'question-original',sequence:1,author_id:'human:ordinary',content:'请说明通知中的日期',request_key:'first-key',created_at:'2026-11-28T00:00:00Z'}];
 let journal:{version:number;state:Record<string,unknown>|null}={version:1,state:{key:'actual-first-question',phase:'UNDERSTAND',understandingProtocol:3,userMessageId:'question-original',question:'请说明通知中的日期',messages:[{id:'user:question-original',text:'请说明通知中的日期'}],log:[]}},messageVersion=1;
 await page.route('**/api/**',async route=>{const req=route.request(),path=new URL(req.url()).pathname,post=req.method()==='POST',body=post?req.postDataJSON():null;const result=(value:unknown)=>route.fulfill({json:{result:withCurrentWorkForRoute(route.request().url(),value,'human:ordinary')}});if(post)writes.push(path);const chat={conversation_id:'dialogue-chat',title:'原会话自然接续',version:messageVersion,created_at:'2026-11-28T00:00:00Z'};
  if(path.endsWith('/session'))return route.fulfill({json:{principal:{principalId:'human:ordinary',tenantId:'tenant',securityDomain:'domain'},csrfToken:'synthetic-csrf',session:{}}});
  if(path.endsWith('/development-administrator'))return result({enabled:false});
  if(path.endsWith('/conversations/capabilities'))return result({enabled:true,historyMessagePaging:true,historyReadPreparation:true});
  if(path.endsWith('/draft-assistance/capabilities'))return result({conversationUnderstanding:true,conversationRelationRouting:true,initialUnderstandingAdoption:true,catalogueDialogue:previous&&calls.length===0?dialogueCapability:v6,catalogueSourceSelection:true});
  if(path.endsWith('/history-access'))return result({available:true,items:[]});
  if(path.endsWith('/work-links'))return result({conversation:chat,links:[]});
  if(path.endsWith('/capability-context'))return result({conversation:chat,message:null});
  if(path.endsWith('/understanding-successes'))return result({conversation:chat,items:[],page:{hasMore:false,nextCursor:null},unavailable:false});
  if(path.endsWith('/journey')){if(post){expect(body.expectedVersion).toBe(journal.version);journal={version:journal.version+1,state:body.state}}return result(journal)}
  if(path.endsWith('/head'))return result({conversation:chat});
  if(path.endsWith('/messages')){if(post){const id='question-'+(calls.length+1);messages.push({message_id:id,sequence:messages.length+1,author_id:'human:ordinary',content:body.content,request_key:body.idempotencyKey,created_at:chat.created_at});messageVersion++;return result({identity:id})}return result({conversation:chat,messages,page:{hasMore:false,nextCursor:null,resumeCursor:'opaque'}})}
  if(path.endsWith('/draft-assistance/invocations')&&post){calls.push(body);const number=calls.length,id='invocation-'+number,userId=body.conversationMessageId,assistantId='answer-'+number;
   const response={...(mode==='FRAGMENT'?catalogueDialogueResult(true):{}),invocationId:id,contextId:'context-'+number,turnId:'turn-'+number,turnVersion:1,aggregateVersion:2,state:'SUCCEEDED',resultKind:mode==='QA'?'DIRECT_ANSWER':'NEEDS_DATA',answer:mode==='QA'?'已保存的普通回答 '+number:null,clarificationQuestion:mode==='FRAGMENT'?'需要核对哪个适用场所？':null,dataNeeds:mode==='FRAGMENT'?['适用场所']:[],inputSource:null,conversationDelivery:{state:'SAVED',messageId:assistantId},...(mode==='QA'?{conversationRoute:{relation:'INDEPENDENT',intent:'ANSWER'}}:{})};
   messages.push({message_id:assistantId,sequence:messages.length+1,author_id:'human:ordinary',kind:'SOURCE',content:mode==='QA'?response.answer:response.clarificationQuestion,facts:{assistantResponse:true,invokedBy:'human:ordinary',requestKey:body.idempotencyKey,userMessageId:userId,state:'SUCCEEDED',readable:true,source:{kind:'DRAFT',invocationId:id,contextId:response.contextId,turnId:response.turnId,turnVersion:1},response},created_at:chat.created_at});messageVersion++;return result(response)
  }
  if(post)return route.fulfill({status:405,json:{reasonCode:'NO_OTHER_WRITES'}});return result({items:[]});
 });
 await page.goto('/work?conversation=dialogue-chat');await expect.poll(()=>calls.length).toBe(1);
 const input=page.getByLabel(mode==='QA'?'继续提问':'补充说明',{exact:true});await expect(input).toBeVisible();
 await expect(page.locator('.journey-stages')).toHaveCount(0);if(mode==='QA')await expect(page.getByLabel('本次可核对的资料')).toHaveCount(0);
 const text=mode==='QA'?'刚才提到的日期是什么意思？':'园区甲，只核对通知时间，不扩大范围';await input.fill(text);await page.getByRole('button',{name:mode==='QA'?'发送':'发送补充',exact:true}).click();await expect.poll(()=>calls.length).toBe(2);
 expect(calls[0].conversationProtocol).toBe(previous?'catalogue-dialogue.v1':'catalogue-multisource.v1');expect(calls[1]).toMatchObject({conversationProtocol:'catalogue-multisource.v1',content:text,conversationId:'dialogue-chat',conversationMessageId:'question-2'});expect(calls[1].idempotencyKey).not.toBe(calls[0].idempotencyKey);
 for(const field of ['parentContextId','parentTurnId','predecessorInvocationId','expectedParentVersion'])expect(calls[1][field]).toBeUndefined();
 expect(messages.filter(m=>m.author_id==='human:ordinary'&&!m.kind)).toHaveLength(2);expect(messages.filter(m=>m.kind==='SOURCE')).toHaveLength(2);expect(writes.some(path=>path.endsWith('/problems')||path.endsWith('/adoption'))).toBe(false);
 await page.reload();await expect(page.locator('#conversation-message-answer-1')).toBeVisible();await expect(page.locator('#conversation-message-answer-2')).toBeVisible();expect(calls).toHaveLength(2);await expect(page.getByLabel(mode==='QA'?'继续提问':'补充说明',{exact:true})).toHaveValue('');
});
