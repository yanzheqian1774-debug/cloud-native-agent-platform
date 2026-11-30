import {withCurrentWorkForRoute} from './current-work.fixture';
import {test,expect} from '@playwright/test';
import {dialogueCapability,catalogueDialogueResult} from './conversation-catalogue.fixture';
for(const mode of ['QA','FRAGMENT','CLARIFY','STREAM','WORK']as const)test('dialogue real turn sends only actual text and preserves prior history '+mode,async({page})=>{
 const calls:Record<string,unknown>[]=[],writes:string[]=[],messages:Record<string,unknown>[]=[{message_id:'question-original',sequence:1,author_id:'human:ordinary',content:'请说明通知中的日期',request_key:'first-key',created_at:'2026-11-28T00:00:00Z'}];
 let journal:{fixedWorkSource?:Record<string,unknown>;version:number;state:Record<string,unknown>|null}={version:1,state:{key:'actual-first-question',phase:'UNDERSTAND',understandingProtocol:3,userMessageId:'question-original',question:'请说明通知中的日期',messages:[{id:'user:question-original',text:'请说明通知中的日期'}],log:[]}},messageVersion=1;
 if(mode==='WORK')journal={version:2,state:{...journal.state,phase:'PLAN',problem:{business_problem_id:'existing-problem',revision_id:'revision-1',digest:'a'.repeat(64)},pending:undefined},fixedWorkSource:{mode:'TARGET_REVIEW_ONLY',handoffDigest:'b'.repeat(64),team:{teamId:'team',revisionId:'r1',digest:'c'.repeat(64)},work:{resource_id:'work',revision_id:'r1',digest:'d'.repeat(64)}}};
 if(mode==='STREAM')await page.addInitScript(()=>{
 const original=window.fetch.bind(window);let controller:ReadableStreamDefaultController<Uint8Array>|undefined;let calls=0;
 const emit=(event:string,value:unknown)=>controller?.enqueue(new TextEncoder().encode(`event: ${event}\ndata: ${JSON.stringify(value)}\n\n`));
 Object.assign(window,{streamTest:{emit,count:()=>calls,finish:()=>{emit('result',{status:200,body:{result:{state:'OUTCOME_UNKNOWN',invocationId:'stream-original',reasonCode:'TRANSPORT_AMBIGUOUS',resultKind:null}}});controller?.close()}}});
 window.fetch=async(input,init)=>{if(String(input).endsWith('/draft-assistance/invocations')&&init?.method==='POST'){calls++;return new Response(new ReadableStream<Uint8Array>({start(c){controller=c}}),{headers:{'content-type':'text/event-stream'}})}return original(input,init)};
 });
 await page.route('**/api/**',async route=>{if(!new URL(route.request().url()).pathname.startsWith('/api/'))return route.continue();const req=route.request(),path=new URL(req.url()).pathname,post=req.method()==='POST',body=post?req.postDataJSON():null;const result=(value:unknown)=>route.fulfill({json:{result:withCurrentWorkForRoute(route.request().url(),value,'human:ordinary')}});if(post)writes.push(path);const chat={conversation_id:'dialogue-chat',title:'原会话自然接续',version:messageVersion,created_at:'2026-11-28T00:00:00Z'};
  if(path.endsWith('/session'))return route.fulfill({json:{principal:{principalId:'human:ordinary',tenantId:'tenant',securityDomain:'domain'},csrfToken:'synthetic-csrf',session:{}}});
  if(path.endsWith('/development-administrator'))return result({enabled:false});
  if(path.endsWith('/conversations/capabilities'))return result({enabled:true,historyMessagePaging:true,historyReadPreparation:true});
  if(path.endsWith('/draft-assistance/capabilities'))return result({conversationUnderstanding:true,conversationRelationRouting:true,initialUnderstandingAdoption:true,catalogueDialogue:mode!=='FRAGMENT'?{protocol:'catalogue-multisource.v1',adapterRevision:'v6-catalogue-multisource',wireVersion:'conversation-understanding-wire.v6-multisource',observationVersion:'catalogue-observation.v3-multisource',singleUnderstandingPerUserTurn:true,purposeScopeEligible:true,maximumCandidates:16,maximumDependencies:48,sourceSelectionVersions:['catalogue-source-selection.v3-multisource']}:dialogueCapability,catalogueSourceSelection:true});
  if(path.endsWith('/history-access'))return result({available:true,items:[]});
  if(path.endsWith('/work-links'))return result({conversation:chat,links:[]});
  if(path.endsWith('/capability-context'))return result({conversation:chat,message:null});
  if(path.endsWith('/understanding-successes'))return result({conversation:chat,items:[],page:{hasMore:false,nextCursor:null},unavailable:false});
  if(path.endsWith('/journey')){if(post){expect(body.expectedVersion).toBe(journal.version);journal={version:journal.version+1,state:body.state}}return result(journal)}
  if(path.includes('/understanding-results/')){
   const key=new URL(req.url()).searchParams.get('requestKey');
   const saved=messages.find(m=>{const facts=m.facts as {requestKey?:string}|undefined;return facts?.requestKey===key});
   if(saved)return result((saved.facts as {response:unknown}).response);
   return result({state:'OUTCOME_UNKNOWN',invocationId:'stream-original',resultKind:null});
  }
  if(path.endsWith('/head'))return result({conversation:chat});
  if(path.endsWith('/messages')){if(post){const id='question-'+(calls.length+1);messages.push({message_id:id,sequence:messages.length+1,author_id:'human:ordinary',content:body.content,request_key:body.idempotencyKey,created_at:chat.created_at});messageVersion++;return result({identity:id})}return result({conversation:chat,messages,page:{hasMore:false,nextCursor:null,resumeCursor:'opaque'}})}
  if(path.endsWith('/draft-assistance/invocations')&&post){calls.push(body);const number=calls.length,id='invocation-'+number,userId=body.conversationMessageId,assistantId='answer-'+number;
   const response={...(mode==='FRAGMENT'?catalogueDialogueResult(true):{}),invocationId:id,contextId:'context-'+number,turnId:'turn-'+number,turnVersion:1,aggregateVersion:2,state:'SUCCEEDED',resultKind:mode==='QA'?'DIRECT_ANSWER':mode==='CLARIFY'?'NEEDS_CLARIFICATION':'NEEDS_DATA',answer:mode==='QA'?'已保存的普通回答 '+number:null,clarificationQuestion:mode==='FRAGMENT'||mode==='CLARIFY'?'需要核对哪个适用场所？':null,dataNeeds:mode==='FRAGMENT'?['适用场所']:[],inputSource:null,conversationDelivery:{state:'SAVED',messageId:assistantId},...(mode==='QA'?{conversationRoute:{relation:'INDEPENDENT',intent:'ANSWER'}}:{})};
   messages.push({message_id:assistantId,sequence:messages.length+1,author_id:'human:ordinary',kind:'SOURCE',content:mode==='QA'?response.answer:mode==='FRAGMENT'?'需要以下资料:\n适用场所':response.clarificationQuestion,facts:{assistantResponse:true,invokedBy:'human:ordinary',requestKey:body.idempotencyKey,userMessageId:userId,state:'SUCCEEDED',readable:true,source:{kind:'DRAFT',invocationId:id,contextId:response.contextId,turnId:response.turnId,turnVersion:1},response},created_at:chat.created_at});messageVersion++;return result(response)
  }
  if(post)return route.fulfill({status:405,json:{reasonCode:'NO_OTHER_WRITES'}});return result({items:[]});
 });
 await page.goto('/work?conversation=dialogue-chat');
 if(mode==='WORK'){await expect(page.getByRole('heading',{name:'固定工作目标已准备',exact:true}).first()).toBeVisible();await expect(page.getByRole('complementary',{name:'本次工作进展',exact:true})).toBeVisible();expect(calls).toHaveLength(0);expect(writes.filter(p=>!p.endsWith('/history-access'))).toHaveLength(0);return;}
 if(mode==='STREAM'){
 type StreamWindow=Window&{streamTest:{emit:(event:string,value:unknown)=>void;count:()=>number;finish:()=>void}};
 await expect.poll(()=>page.evaluate(()=>(window as unknown as StreamWindow).streamTest.count())).toBe(1);
 const region=page.locator('.conversation-reply-wait');await expect(region.getByRole('status')).toHaveText('正在回复…');await expect(page.getByRole('heading',{name:'正在办理你的问题'})).toHaveCount(0);await expect(page.getByRole('complementary',{name:'本次工作进展',exact:true})).toBeHidden();
 const emit=(value:unknown)=>page.evaluate(v=>(window as unknown as StreamWindow).streamTest.emit('progress',v),value);
 await emit({kind:'stage',stage:'WAIT_HEADERS'});await expect(region.getByRole('status')).toHaveText('正在回复…');
 await emit({kind:'stage',stage:'READ_BODY'});await expect(region.getByRole('status')).toHaveText('正在回复…');
 await emit({kind:'stream',characters:7115,eventCount:3207,preview:'PRIVATE-CANDIDATE-TOKEN-MUST-NOT-RENDER'});await expect(region.getByRole('status')).toHaveText('正在回复…');await expect(region.getByText('已接收 7115 个输出字符。',{exact:true})).toBeHidden();await region.getByText('查看响应状态',{exact:true}).click();await expect(region).toContainText('已接收 7115 个输出字符');await region.getByText('查看响应状态',{exact:true}).click();await expect(page.getByText('PRIVATE-CANDIDATE-TOKEN-MUST-NOT-RENDER')).toHaveCount(0);await expect(region).toContainText('本页本阶段已等待');
 await emit({kind:'stream',invocationId:'stream-original',businessPreview:{protocol:'catalogue-multisource.v1',state:'DRAFT',field:'answer',text:'通知日期仍在核验',provisional:true}});await expect(region.getByLabel('生成中的回复')).toContainText('通知日期仍在核验');
 await emit({kind:'stream',invocationId:'stream-original',characters:7115,completed:true,businessPreview:{protocol:'catalogue-multisource.v1',state:'CLEARED',provisional:true}});await expect(region.getByRole('status')).toHaveText('回复已接收，正在校验并保存');await expect(region.getByLabel('生成中的回复')).toHaveCount(0);await expect(region.getByText('已接收 7115 个输出字符。',{exact:true})).toBeHidden();
 await page.evaluate(()=>(window as unknown as StreamWindow).streamTest.finish());await expect(region).toHaveCount(0);await expect(page.locator('.f3-elapsed')).toHaveCount(0);expect(await page.evaluate(()=>(window as unknown as StreamWindow).streamTest.count())).toBe(1);expect(writes.some(p=>p.endsWith('/problems')||p.endsWith('/adoption'))).toBe(false);return;
 }
 await expect.poll(()=>calls.length).toBe(1);
 const input=page.getByLabel(mode==='QA'?'继续提问':'补充说明',{exact:true});await expect(input).toBeVisible();
 await expect(page.locator('.journey-stages')).toHaveCount(0);await expect(page.getByRole('complementary',{name:'本次工作进展',exact:true})).toBeHidden();await expect(page.getByRole('heading',{name:'正在办理你的问题'})).toHaveCount(0);await expect(page.locator('#conversation-message-answer-1')).toContainText(mode==='QA'?'已保存的普通回答 1':mode==='FRAGMENT'?'需要以下资料:':'需要核对哪个适用场所？');if(mode==='QA')await expect(page.getByLabel('本次可核对的资料')).toHaveCount(0);
 const text=mode==='QA'?'刚才提到的日期是什么意思？':'园区甲，只核对通知时间，不扩大范围';await input.fill(text);await page.getByRole('button',{name:mode==='QA'?'发送':'发送补充',exact:true}).click();await expect.poll(()=>calls.length).toBe(2);
 expect(calls[0].conversationProtocol).toBe(mode==='FRAGMENT'?'catalogue-dialogue.v1':'catalogue-multisource.v1');expect(calls[1]).toMatchObject({conversationProtocol:mode==='FRAGMENT'?'catalogue-dialogue.v1':'catalogue-multisource.v1',content:text,conversationId:'dialogue-chat',conversationMessageId:'question-2'});expect(calls[1].idempotencyKey).not.toBe(calls[0].idempotencyKey);
 for(const field of ['parentContextId','parentTurnId','predecessorInvocationId','expectedParentVersion'])expect(calls[1][field]).toBeUndefined();
 expect(messages.filter(m=>m.author_id==='human:ordinary'&&!m.kind)).toHaveLength(2);expect(messages.filter(m=>m.kind==='SOURCE')).toHaveLength(2);expect(writes.some(path=>path.endsWith('/problems')||path.endsWith('/adoption'))).toBe(false);
 await expect.poll(()=>journal.state?.pending).toBeUndefined();
 await page.reload();await expect(page.getByRole('complementary',{name:'本次工作进展',exact:true})).toBeHidden();await expect(page.locator('#conversation-message-answer-1')).toBeVisible();await expect(page.locator('#conversation-message-answer-2')).toBeVisible();expect(calls).toHaveLength(2);await expect(page.getByLabel(mode==='QA'?'继续提问':'补充说明',{exact:true})).toHaveValue('');
});
