import {test,expect} from '@playwright/test';
import {catalogueDialogueResult,dialogueCapability} from './conversation-catalogue.fixture';
for(const mode of ['UNDERSTAND','PLAN','CREATE','WAIT','DRAFT_READY','MISSING','MALFORMED','MASKED_HISTORY']as const)test('cross-owner saved work remains read-only with no automatic POST '+mode,async({page})=>{
 const posts:string[]=[],reads:string[]=[];
 const original='原发起人的已保存完整答复，读取不会继续原工作。';
 const response={...catalogueDialogueResult(),state:'SUCCEEDED',invocationId:'original-v5',contextId:'original-context',turnId:'original-turn',turnVersion:1,aggregateVersion:3,problemId:null,inputSource:null,draft:{title:'原工作',description:'原工作要求'},conversationDelivery:{state:'SAVED',messageId:'original-answer'}};
 const problem={business_problem_id:'original-problem',revision_id:'1',digest:'b'.repeat(64)};
 const authority={version:'conversation-current-work.v1',canContinue:false,originator:{principalId:'human:original'},reason:'OTHER_WORK_ORIGINATOR'};
 const state={key:'original-work',phase:mode==='WAIT'?'RUNNING':mode==='DRAFT_READY'||mode==='MISSING'||mode==='MALFORMED'||mode==='MASKED_HISTORY'?'CLARIFY':mode,conversationProtocol:'catalogue-dialogue.v1',understandingProtocol:3,userMessageId:'question-original',question:'核对原通知',messages:[{id:'user:question-original',text:'核对原通知'}],draft:response,log:[],...(['PLAN','CREATE','WAIT'].includes(mode)?{problem}:{}),...(mode==='WAIT'?{execution:'a'.repeat(64)}:{})};
 const chat={conversation_id:'read-original',title:'原有会话',version:2,created_at:'2026-11-28T00:00:00Z'};
 await page.route('**/api/**',async route=>{const req=route.request(),p=new URL(req.url()).pathname;if(!p.startsWith('/api/'))return route.continue();if(req.method()!=='GET'){posts.push(p);return route.fulfill({status:403,json:{reasonCode:'READ_ONLY_TEST_FENCE'}})}reads.push(p);const result=(v:unknown)=>route.fulfill({json:{result:v}});
  if(p.endsWith('/session'))return route.fulfill({json:{principal:{principalId:'human:development-admin',tenantId:'tenant',securityDomain:'domain'},csrfToken:'synthetic-admin-csrf',session:{}}});
  if(p.endsWith('/development-administrator'))return result({enabled:true});
  if(p.endsWith('/conversations/capabilities'))return result({enabled:true,historyMessagePaging:true,historyReadPreparation:true});
  if(p.endsWith('/draft-assistance/capabilities'))return result({conversationUnderstanding:true,conversationRelationRouting:true,initialUnderstandingAdoption:true,catalogueSourceSelection:true,catalogueDialogue:{...dialogueCapability,purposeScopeEligible:false}});
  if(p.endsWith('/messages'))return result({conversation:chat,messages:[{message_id:'question-original',sequence:1,author_id:'human:original',content:'核对原通知',disposition:'GOAL_RECORDED',created_at:chat.created_at},{message_id:'original-answer',sequence:2,author_id:'human:original',kind:'SOURCE',content:mode==='MASKED_HISTORY'?'当前回复读取受限':original,created_at:chat.created_at,facts:{...(mode==='MASKED_HISTORY'?{readable:false,readState:'ACCESS_RESTRICTED'}:{}),assistantResponse:true,state:'SUCCEEDED',invokedBy:'human:original',userMessageId:'question-original',requestKey:'original-request',source:{kind:'DRAFT',invocationId:'original-v5',contextId:'original-context',turnId:'original-turn',turnVersion:1},response:mode==='MASKED_HISTORY'?undefined:response}}],page:{hasMore:false,nextCursor:null,resumeCursor:'opaque-current'}});
  if(p.endsWith('/work-links'))return result({conversation:chat,links:[]});
  if(p.endsWith('/capability-context'))return result({conversation:chat,message:null});
  if(p.endsWith('/understanding-successes'))return result({conversation:chat,items:[],page:{hasMore:false,nextCursor:null},unavailable:false});
  if(p.endsWith('/head'))return result({conversation:chat});
  if(p.endsWith('/journey'))return result({version:4,state,...(mode==='MISSING'?{}:{currentWork:mode==='MALFORMED'?{...authority,canContinue:'true'}:authority})});
  if(p.endsWith('/draft-assistance/invocations/original-v5'))return result(response);
  if(p.includes('/prepared-executions/')){
   if(p.endsWith('/native-progress')){const value={runId:'original-run',steps:[],modelInFlight:false,questions:[{invocationId:'original-model',questionKey:'original-question',questionDigest:'c'.repeat(64),question:'原执行等待补充',expiresAt:'2099-01-01T00:00:00Z',answer:null,expired:false}],durableWaits:[]};return req.headers().accept==='text/event-stream'?route.fulfill({contentType:'text/event-stream',body:'event: snapshot\ndata: '+JSON.stringify({result:value})+'\n\n'}):result(value)}
   return result({digest:'a'.repeat(64),workflowRunId:'original-run',executionStarted:true,admission:{state:'ADMITTED'},preparation:{plan_id:'original-plan',plan_version:1,plan_digest:'e'.repeat(64),approval_id:'original-approval',source_snapshot:problem,semantics:{title:'原工作',target:{problem},tasks:[]},participants:[]},progress:{state:'RUNNING',version:1,tasks:[]},artifacts:[],events:[],outcome:null,resourceUses:[]});
  }
  return result({items:[]});
 });
 await page.goto('/work?conversation=read-original');if(mode==='MASKED_HISTORY'){await expect(page.locator('#conversation-message-original-answer')).toBeVisible();await expect(page.locator('#conversation-message-original-answer').getByText(original,{exact:true})).not.toBeVisible()}else await expect(page.getByText(original,{exact:true})).toBeVisible();await expect(page.getByText('当前为只读查看，原工作不会自动继续或提交。输入已保留。',{exact:true})).toBeVisible();
 const input=page.locator('textarea:visible').first();await input.fill('自己的未发送输入');await expect(input).toHaveValue('自己的未发送输入');
 await expect(page.getByRole('button',{name:'使用这份资料并继续',exact:true})).toHaveCount(0);await expect(page.getByLabel('待你确认 · 补充执行所需信息',{exact:true})).toHaveCount(0);
 await page.waitForTimeout(250);await expect(input).toHaveValue('自己的未发送输入');expect(posts).toEqual([]);expect(reads.some(p=>p.endsWith('/journey'))).toBe(true);expect(reads.some(p=>p.endsWith('/messages'))).toBe(true);
});
