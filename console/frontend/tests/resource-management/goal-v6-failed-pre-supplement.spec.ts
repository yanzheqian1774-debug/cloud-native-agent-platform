import {test,expect,type Page} from '@playwright/test';
import {withCurrentWorkForRoute} from './current-work.fixture';
const goal='old-goal',chat='chat',message='old-message',oldKey='goal:old-goal:draft:1';
async function fixture(page:Page,mode:'safe'|'unknown'|'denied'='safe'){
 const v6={protocol:'catalogue-multisource.v1',adapterRevision:'v6-catalogue-multisource',wireVersion:'conversation-understanding-wire.v6-multisource',observationVersion:'catalogue-observation.v3-multisource',singleUnderstandingPerUserTurn:true,purposeScopeEligible:true,maximumCandidates:16,maximumDependencies:48,sourceSelectionVersions:['catalogue-source-selection.v3-multisource']};
 const prior={state:'SUCCEEDED',resultKind:'DRAFT_READY',invocationId:'saved-success',aggregateVersion:6,contextId:'success-context',turnId:'success-turn',turnVersion:1,inputSource:null,draft:{title:'地区销售',description:'9月主值，8月参考'}};
 const state={conversationProtocol:'catalogue-multisource.v1',draft:prior,key:'goal:old-goal',phase:'UNDERSTAND',pending:'understanding',error:'Error: PROVIDER_INPUT_BOUND_EXCEEDED',understandingProtocol:3,userMessageId:message,question:'比较地区销售额',messages:[{id:'user:'+message,text:'比较地区销售额'}],log:[]};
 const saved={version:3,state,goalId:goal,goalDigest:'a'.repeat(64),rootMessageId:message,goalMode:'INDEPENDENT_GOAL'};
 const initial=JSON.stringify(saved),s={release:false,history:0,historyTotal:0,reads:0,writes:[] as string[],calls:[] as Record<string,unknown>[],messages:[{message_id:message,sequence:1,goalId:goal,content:'比较地区销售额',author_id:'human:ordinary',disposition:'GOAL_RECORDED'}] as Record<string,unknown>[],version:1};
 await page.route('**/api/**',async route=>{const req=route.request(),u=new URL(req.url()),path=u.pathname;if(!path.startsWith('/api/'))return route.continue();const body=req.method()==='POST'?req.postDataJSON():null;const result=(v:unknown)=>route.fulfill({json:{result:withCurrentWorkForRoute(u.href,v,'human:ordinary')}});
 if(req.method()==='POST')s.writes.push(path);
 if(path.endsWith('/session'))return route.fulfill({json:{principal:{principalId:'human:ordinary',tenantId:'tenant',securityDomain:'domain'},csrfToken:'csrf',session:{}}});
 if(path.endsWith('/development-administrator'))return result({enabled:false});
 if(path.endsWith('/conversations/capabilities'))return result({enabled:true,historyReadPreparation:true,conversationGoalSlots:true,naturalIndependentAdoptionReady:true});
 if(path.endsWith('/draft-assistance/capabilities'))return result({conversationUnderstanding:true,conversationRelationRouting:true,catalogueDialogue:v6,catalogueSourceSelection:true});
 if(path.endsWith('/chat/history-access')){s.history++;s.historyTotal++;return result({available:true,items:[{state:mode==='denied'?'REVOKED':'APPROVED'}]})}
 if(path.endsWith('/chat/goals'))return result({items:[{goalId:goal,goalDigest:'a'.repeat(64),rootMessageId:message,title:'比较地区销售额'}],hasMore:false,nextCursor:null});
 if(path.endsWith('/chat/goals/'+goal+'/journey')){if(req.method()==='POST'){expect(body.expectedVersion).toBe(saved.version);saved.version++;saved.state=body.state}return result(saved)}
 if(path.endsWith('/chat/journey'))return result({version:0,state:null});
 if(path.endsWith('/conversations/chat/head'))return result({conversation:{conversation_id:chat,title:'地区销售',version:s.version}});
 if(path.endsWith('/conversations/chat/messages')){
  if(req.method()==='GET')return result({conversation:{conversation_id:chat,title:'地区销售',version:s.version},messages:s.messages,links:[]});
  expect(body.goalId).toBe(goal);expect(body.idempotencyKey).not.toBe(oldKey);s.version++;s.messages.push({message_id:'new-message',goalId:goal,content:body.content,author_id:'human:ordinary'});return result({identity:'new-message'});
 }
 if(path.endsWith('/conversations/chat'))return result({conversation:{conversation_id:chat,title:'地区销售',version:s.version},messages:s.messages,links:[]});
 if(path.includes('/understanding-results/')&&s.calls.length)return result(saved.state.draft);
 if(path.includes('/understanding-results/')){s.reads++;while(!s.release)await new Promise(resolve=>setTimeout(resolve,20));if(mode==='denied'||s.history===0)return route.fulfill({status:404,json:{reasonCode:'DRAFT_ASSISTANCE_NOT_FOUND'}});return result({state:mode==='unknown'?'OUTCOME_UNKNOWN':'FAILED_PRE_DISPATCH',reasonCode:'PROVIDER_INPUT_BOUND_EXCEEDED',invocationId:'old-failed',aggregateVersion:3,preDispatchNewSupplementAllowed:mode==='safe',resultKind:null})}
 if(path.endsWith('/draft-assistance/invocations')){s.calls.push(body);expect(body).toMatchObject({conversationProtocol:'catalogue-multisource.v1',conversationId:chat,conversationMessageId:'new-message'});expect(body.conversationRouting).toBeUndefined();expect(body.failedRetryOf).toBeUndefined();expect(body.parentContextId).toBeUndefined();expect(body.idempotencyKey).not.toBe(oldKey);expect(saved.state.error).toBeUndefined();expect(saved.state.draft.invocationId).toBe('saved-success');const response={state:'SUCCEEDED',invocationId:'new-call',contextId:'new-context',turnId:'new-turn',turnVersion:1,aggregateVersion:6,resultKind:'DIRECT_ANSWER',answer:'9月是主值，8月仅作比较基准。',conversationRoute:{relation:'CURRENT_UNSTARTED_GOAL',intent:'ANSWER'},conversationDelivery:{state:'SAVED',messageId:'saved-answer'},inputSource:null};s.messages.push({message_id:'saved-answer',sequence:3,goalId:goal,kind:'SOURCE',author_id:'human:ordinary',content:response.answer,facts:{assistantResponse:true,invokedBy:'human:ordinary',requestKey:body.idempotencyKey,userMessageId:'new-message',state:'SUCCEEDED',source:{kind:'DRAFT',invocationId:'new-call',contextId:'new-context',turnId:'new-turn',turnVersion:1},response}});return result(response)}
 if(req.method()!=='GET')return route.fulfill({status:405,json:{reasonCode:'UNEXPECTED_WRITE'}});
 return result({items:[]});
 });return {s,saved,initial};
}
test('same Goal v6 failed-pre supplement uses normal journal, clears error and preserves prior until saved result; refresh never dispatches',async({page})=>{
 const {s,saved}=await fixture(page);s.release=true;await page.goto('/work?conversation=chat&goal='+goal);await expect(page.locator('#journey-reply')).toBeVisible();await page.reload();await expect(page.locator('#journey-reply')).toBeVisible();expect(s.calls).toHaveLength(0);expect(saved.state.draft.invocationId).toBe('saved-success');
 await page.locator('#journey-reply').fill('请按地区比较9月和8月，币种分开。');await page.getByRole('button',{name:'发送补充',exact:true}).click();await expect.poll(()=>s.calls.length).toBe(1);await expect(page.locator('#conversation-message-saved-answer')).toBeVisible();await expect.poll(()=>saved.state.draft.invocationId).toBe('new-call');expect(s.writes.filter(x=>x.endsWith('/messages'))).toHaveLength(1);await page.reload();await expect(page.locator('#conversation-message-saved-answer')).toBeVisible();expect(s.calls).toHaveLength(1);
});
for(const mode of ['unknown','denied'] as const)test('v6 '+mode+' cannot unlock or replay',async({page})=>{const {s}=await fixture(page,mode);s.release=true;await page.goto('/work?conversation=chat&goal='+goal);await expect.poll(()=>s.reads).toBeGreaterThan(0);await expect(page.getByRole('button',{name:'发送补充',exact:true})).toHaveCount(0);expect(s.calls).toHaveLength(0);expect(s.writes.filter(x=>!x.endsWith('/history-access'))).toHaveLength(0)});
