import {withCurrentWorkForRoute} from './current-work.fixture';
import {test,expect} from '@playwright/test';
for(const mode of ['ROUTING','UNAVAILABLE','MOBILE','READ_ERROR','QUESTION','QUESTION_MISMATCH']as const)test('saved business input remains visible through auxiliary loading '+mode,async({page})=>{
 if(mode==='MOBILE')await page.setViewportSize({width:390,height:844});
 let releaseJourney=()=>{},releaseCapability=()=>{};const journey=new Promise<void>(done=>releaseJourney=done),capability=new Promise<void>(done=>releaseCapability=done);const requests:string[]=[],writes:string[]=[];let journeyReads=0;
 const chat={conversation_id:'qa-early',title:'原已完成业务核对',version:2,created_at:'2026-11-28T00:00:00Z'};
 const response={state:'SUCCEEDED',resultKind:'DIRECT_ANSWER',invocationId:'saved-original',contextId:'saved-context',turnId:'saved-turn',turnVersion:1,aggregateVersion:2,answer:'原会话真实结构的已保存助手答复。',draft:null,dataNeeds:[],conversationDelivery:{state:'SAVED',messageId:'answer-original'}};
 const messages=[{message_id:'question-original',sequence:1,author_id:'human:ordinary',content:'原普通问题',disposition:'GOAL_RECORDED',request_key:'original-user',created_at:'2026-11-28T00:00:00Z'},{message_id:'answer-original',sequence:2,author_id:'human:ordinary',kind:'SOURCE',content:response.answer,facts:{assistantResponse:true,invokedBy:'human:ordinary',requestKey:'original-request',userMessageId:'question-original',state:'SUCCEEDED',response,source:{kind:'DRAFT',invocationId:response.invocationId}},created_at:'2026-11-28T00:00:01Z'}];
 await page.addInitScript(()=>{(window as unknown as {draftFocusCount:number}).draftFocusCount=0;window.addEventListener('focus',()=>{(window as unknown as {draftFocusCount:number}).draftFocusCount++})});
 page.on('pageerror',e=>console.log('BROWSER_ERROR',e.message));
 await page.route('**/api/**',async route=>{const req=route.request(),url=new URL(req.url()),p=url.pathname;if(!p.startsWith('/api/'))return route.continue();requests.push(req.method()+' '+p);if(req.method()!=='GET')writes.push(p);const result=(v:unknown)=>route.fulfill({json:{result:withCurrentWorkForRoute(route.request().url(),v,'human:ordinary')}});
  if(p.endsWith('/session')){return route.fulfill({json:{principal:{principalId:'human:ordinary',tenantId:'tenant',securityDomain:'domain'},csrfToken:'current-synthetic-csrf',session:{}}})}
  if(p.endsWith('/development-administrator'))return result({enabled:false});
  if(p.endsWith('/conversations/capabilities'))return result({enabled:true,historyMessagePaging:true,historyReadPreparation:true});
  if(p.endsWith('/draft-assistance/capabilities')){await capability;return result({conversationUnderstanding:true,conversationRelationRouting:!['UNAVAILABLE','QUESTION','QUESTION_MISMATCH'].includes(mode),initialUnderstandingAdoption:true})}
  if(p.endsWith('/history-access'))return result({available:true,items:[{state:'EFFECTIVE'}]});
  if(p.endsWith('/messages'))return result({conversation:chat,messages,page:{hasMore:false,nextCursor:null,resumeCursor:'opaque-current'}});
  if(p.endsWith('/work-links'))return result({conversation:chat,links:[]});
  if(p.endsWith('/capability-context'))return result({conversation:chat,message:null});
  if(p.endsWith('/understanding-successes'))return result({conversation:chat,items:[],page:{hasMore:false,nextCursor:null,resumeCursor:null},unavailable:false});
  if(p.endsWith('/journey')){await journey;journeyReads++;if(mode==='READ_ERROR'&&journeyReads>1)return route.fulfill({status:503,json:{reasonCode:'AUTHORITY_STORAGE_UNAVAILABLE'}});return result({version:4,state:{key:'original-qa',phase:'RUNNING',problem:{business_problem_id:'saved-problem',revision_id:'1',digest:'b'.repeat(64)},execution:'a'.repeat(64),understandingProtocol:3,userMessageId:'question-original',question:'原普通问题',messages:[{id:'user:question-original',text:'原普通问题'}],draft:response,log:[]}})}
  if(p.includes('/prepared-executions/')){
   if(!mode.startsWith('QUESTION'))return route.fulfill({status:503,json:{reasonCode:'SAVED_EXECUTION_READ_UNAVAILABLE'}});
   const digest='a'.repeat(64),ref={resource_id:mode==='QUESTION_MISMATCH'?'different-problem':'saved-problem',revision_id:'1',digest:'b'.repeat(64)},q={invocationId:'original-i',questionKey:'original-q',questionDigest:'c'.repeat(64),question:'请确认原执行问题的准确范围',expiresAt:'2099-01-01T00:00:00Z',answer:null,expired:false};
   if(p.endsWith('/native-progress')){const v={runId:'original-run',steps:[],questions:[q],modelInFlight:false,durableWaits:[]};if(req.headers().accept==='text/event-stream')return route.fulfill({contentType:'text/event-stream',body:'event: snapshot\ndata: '+JSON.stringify({result:v})+'\n\n'});return result(v)}
   return result({digest,workflowRunId:'original-run',executionStarted:true,admission:{state:'ADMITTED',reason:null},preparation:{plan_id:'original-plan',plan_version:1,plan_digest:'e'.repeat(64),approval_id:'original-approval',source_snapshot:ref,semantics:{title:'已保存业务',target:{problem:ref},tasks:[]},participants:[]},progress:{state:'RUNNING',version:1,tasks:[]},artifacts:[],resourceUses:[],events:[],outcome:null});
  }
  if(p.endsWith('/head'))return result({conversation:chat});
  if(req.method()!=='GET')return route.fulfill({status:405,json:{reasonCode:'UNEXPECTED_BUSINESS_WRITE'}});
  return result({items:[]});
 });
 try{
  await page.goto('/work?conversation=qa-early');await expect(page.locator('#conversation-message-answer-original .private-user')).toHaveText(response.answer);
  const text='已完成业务的未发送补充，保留原工作';
  const input=page.getByLabel('描述你的问题',{exact:true});await expect(input).toBeInViewport();await input.fill(text);
  releaseJourney();
  const current=page.getByLabel('补充要求或提出问题',{exact:true});
  await expect(current).toBeVisible();await expect(current).toBeInViewport();await expect(current).toBeEditable();await expect(current).toHaveValue(text);
  await expect(page.getByRole('button',{name:'发送',exact:true})).toBeDisabled();
  await current.fill(text+'（读取期间仍可编辑）');const expected=text+'（读取期间仍可编辑）';releaseCapability();
  if(mode==='QUESTION_MISMATCH'){
   await expect(page.getByRole('alert')).toContainText('EXECUTION_CONTEXT_MISMATCH');await expect(page.getByLabel('待你确认 · 补充执行所需信息',{exact:true})).toHaveCount(0);await expect(current).toBeVisible();await expect(current).toHaveValue(expected);await expect(page.getByRole('button',{name:'发送',exact:true})).toBeDisabled();expect(requests.some(path=>path.includes('/native-progress'))).toBe(false);
  }else if(mode==='QUESTION'){
   const exact=page.getByLabel('待你确认 · 补充执行所需信息',{exact:true});await expect(exact).toBeVisible();await expect(exact).toHaveValue('');await expect(current).not.toBeVisible();
   expect(await page.evaluate(()=>sessionStorage.getItem('work-view.v1:'+JSON.stringify(['human:ordinary','tenant','domain',null])+':private:qa-early:routed-input:answer'))).toBe(expected);
  }else{
   await expect(current).toHaveValue(expected);await expect(current).toBeEditable();
   await expect(page.getByRole('button',{name:'发送',exact:true}))[mode==='UNAVAILABLE'?'toBeDisabled':'toBeEnabled']();
   await page.screenshot({path:'../../../BUSINESS-'+mode+'.png',fullPage:false});
   await page.reload();const restored=page.getByLabel(mode==='READ_ERROR'?'描述你的问题':'补充要求或提出问题',{exact:true});await expect(restored).toHaveValue(expected);
   if(mode==='READ_ERROR'){await expect(page.getByRole('alert')).toContainText('AUTHORITY_STORAGE_UNAVAILABLE');await expect(page.getByRole('button',{name:'发送',exact:true})).toBeDisabled()}
   await page.goto('/work');await page.goto('/work?conversation=qa-early');await expect(restored).toHaveValue(expected);
  }
  expect(writes.every(path=>path.endsWith('/history-access'))).toBe(true);expect(writes.filter(path=>!path.endsWith('/history-access'))).toEqual([]);
 }finally{releaseCapability();releaseJourney()}
});
