import {withCurrentWorkForRoute} from './current-work.fixture';
import {test,expect,type Page} from '@playwright/test';
const prompt='帮我分析一下最近的销售情况，看看哪里出了问题';
async function fixture(page:Page){
 const state={title:prompt,journal:{version:0,state:null as Record<string,unknown>|null},messages:[] as Record<string,unknown>[],modelCalls:0};
 await page.route('**/api/**',async route=>{const p=new URL(route.request().url()).pathname,method=route.request().method(),body=method==='POST'?route.request().postDataJSON():null;const result=(r:unknown)=>route.fulfill({json:{result:withCurrentWorkForRoute(route.request().url(),r,'human:development-admin')}});
 if(p.endsWith('/session'))return route.fulfill({json:{principal:{principalId:'human:development-admin',tenantId:'tenant',securityDomain:'domain'},csrfToken:'csrf',session:{}}});
 if(p.endsWith('/development-administrator'))return result({enabled:true});
 if(p.endsWith('/conversations/capabilities'))return result({enabled:true});
 if(p.endsWith('/conversations'))return method==='POST'?result({conversation_id:'new'}):result({items:[]});
 if(p.endsWith('/new/journey')){if(method==='POST'){if(body.expectedVersion!==state.journal.version)return route.fulfill({status:409,json:{reasonCode:'JOURNEY_VERSION_CONFLICT'}});state.journal={version:state.journal.version+1,state:body.state}}return result(state.journal)}
 if(p.endsWith('/new/messages')){state.messages.push({message_id:'m'+state.messages.length,content:body.content,disposition:'GOAL_RECORDED',created_at:'2026-11-09T08:00:00Z'});return result({identity:'m1'})}
 if(p.endsWith('/conversations/new/head'))return result({conversation:{conversation_id:'new',title:state.title,version:state.messages.length}});
 if(p.endsWith('/conversations/new'))return result({conversation:{conversation_id:'new',title:state.title,version:state.messages.length},messages:state.messages,links:[]});
 if(p.endsWith('/draft-assistance/invocations')){const content=JSON.parse(body.content);if(content.messages.some((m:{id:string})=>!m.id.startsWith('user:')))return route.fulfill({status:404,json:{reasonCode:'DRAFT_CONTEXT_INVALID'}});state.modelCalls++;return result({invocationId:'draft'+state.modelCalls,contextId:'context',turnId:'turn',turnVersion:state.modelCalls,state:'SUCCEEDED',resultKind:'NEEDS_CLARIFICATION',clarificationQuestion:'你想比较哪个时间范围的销售？',draft:null,transport:'REAL_PROVIDER'})}
 if(p.endsWith('/conversation-sources'))return result({items:[{source:{resource_id:'source',revision_id:'1',digest:'a'.repeat(64)},name:'项目销售样本',periods:['2026-08','2026-09'],sourceSchema:'sales-diagnostic-source.v1',synthetic:true}]});
 if(p.endsWith('/problems'))return result({problems:[]});
 return result({items:[]});
 });return state;
}
test('one short message starts understanding and clarification stays in the same conversation after reload',async({page})=>{
 const s=await fixture(page);await page.goto('/work');await page.locator('#private-input').fill(prompt);await page.getByRole('button',{name:'发送',exact:true}).click();await expect(page).toHaveURL(/conversation=new/);await expect(page.getByText('请选择本次要分析的资料范围。',{exact:true})).toBeVisible();expect(s.modelCalls).toBe(0);await expect(page.getByRole('link',{name:'在本会话核对目标与草稿'})).toHaveCount(0);
 await page.reload();await expect(page.getByRole('button',{name:'使用2026-08、2026-09销售测试资料'})).toBeVisible();expect(s.modelCalls).toBe(0);
 await page.getByRole('button',{name:'使用2026-08、2026-09销售测试资料'}).click();await expect.poll(()=>s.modelCalls).toBe(1);await expect(page).toHaveURL(/conversation=new/);await page.getByText('本次补充说明',{exact:true}).click();await expect(page.locator('.conversation-journey blockquote')).toContainText('项目销售样本');
});
test('an interrupted claimed operation is preserved and never dispatched again on refresh',async({page})=>{
 const s=await fixture(page);s.journal={version:2,state:{key:'k',question:prompt,phase:'UNDERSTAND',pending:'understanding',messages:[{id:'q',text:prompt}],log:['已收到问题']}};
 await page.goto('/work?conversation=new');await expect(page.getByText('上次请求尚未核实，已保留原记录，暂不重复执行。')).toBeVisible();await expect(page.getByRole('heading',{name:'正在核对原请求',exact:true})).toBeVisible();await page.reload();await expect(page.getByText('上次请求尚未核实，已保留原记录，暂不重复执行。')).toBeVisible();await expect(page.getByRole('heading',{name:'正在核对原请求',exact:true})).toBeVisible();expect(s.modelCalls).toBe(0);
});

for(const reason of ['MODEL_AUTHORIZATION_INVALID','NETWORK_UNKNOWN'])test('only known pre-dispatch rejection offers in-conversation continuation: '+reason,async({page})=>{
 const s=await fixture(page);s.journal={version:2,state:{key:'k',question:prompt,phase:'PLAN',pending:'planning',error:'Error: 规划服务未能完成此操作，请核对权限与配置（'+reason+'）',messages:[{id:'user:q',text:prompt}],log:['分析目标已保存']}};
 await page.goto('/work?conversation=new');await expect(page.getByText('本次请求尚未完成或结果待核实，已有内容已保留。')).toBeVisible();await expect(page.getByRole('heading',{name:'本次处理需要核查',exact:true})).toBeVisible();
 await expect(page.getByRole('button',{name:'配置修复后继续分析'})).toHaveCount(reason==='MODEL_AUTHORIZATION_INVALID'?1:0);expect(s.modelCalls).toBe(0);
});

test('conversation result panel refreshes automatically while execution commands remain read only',async({page})=>{
 const s=await fixture(page),digest='a'.repeat(64),ref={resource_id:'p',revision_id:'1',digest:'b'.repeat(64)};
 s.journal={version:2,state:{key:'k',question:prompt,phase:'RUNNING',execution:digest,problem:{business_problem_id:'p'},messages:[{id:'user:q',text:prompt}],log:['正在执行分析']}};
 let complete=false,posts=0;
 await page.route('**/api/workbench/v1/prepared-executions/**',async route=>{
  if(route.request().method()!=='GET')posts++;
  return route.fulfill({json:{result:{digest,executionStarted:true,preparation:{plan_id:'plan',plan_version:1,plan_digest:'c'.repeat(64),approval_id:'approval',source_snapshot:ref,semantics:{title:'测试分析',target:{problem:ref},tasks:[]},participants:[]},progress:{state:complete?'SUCCEEDED':'RUNNING',version:complete?2:1,tasks:[]},admission:{state:'ADMITTED',reason:null},resourceUses:[],artifacts:[],events:[],outcome:null}}});
 });
 await page.goto('/work?conversation=new');await expect(page.getByRole('button',{name:'请求取消本次执行'})).toBeDisabled();complete=true;
 await expect(page.locator('.prepared-execution')).toHaveClass(/prepared-complete/,{timeout:12000});expect(posts).toBe(0);
});

test('schema-invalid understanding stops honestly and explicitly continues the unchanged question after receipt verification',async({page})=>{
 const s=await fixture(page);let calls=0;const keys:string[]=[];const failure=(id:string)=>({invocationId:id,contextId:'context',turnId:'turn',turnVersion:1,state:'FAILED',reasonCode:'OUTPUT_SCHEMA_INVALID',settlementStatus:'ESTIMATE_SETTLED',localWorkerState:'REAPED',resultKind:null,clarificationQuestion:null,draft:null});
 await page.route('**/draft-assistance/invocations',async route=>{calls++;const body=route.request().postDataJSON();keys.push(body.idempotencyKey);expect(body.parentContextId).toBeUndefined();return route.fulfill({json:{result:failure('failed'+calls)}})});
 await page.route('**/draft-assistance/invocations/failed*',route=>route.fulfill({json:{result:failure('failed'+calls)}}));
 await page.goto('/work');await page.locator('#private-input').fill(prompt);await page.getByRole('button',{name:'发送',exact:true}).click();await page.getByRole('button',{name:'使用2026-08、2026-09销售测试资料'}).click();await expect(page.getByRole('heading',{name:'理解未成功',exact:true})).toBeVisible();expect(calls).toBe(1);const messages=s.messages.length;
 await expect(page.locator('#journey-reply')).toHaveCount(0);await expect(page.getByLabel('全流程进展')).toContainText('理解结果格式未通过校验');await expect(page.getByLabel('模型流式输出')).toHaveCount(0);
 await page.reload();await expect(page.getByRole('button',{name:'沿用原问题重新理解'})).toBeVisible();expect(calls).toBe(1);
 await page.getByRole('button',{name:'沿用原问题重新理解'}).dblclick();await expect.poll(()=>calls).toBe(2);await expect(page.getByRole('heading',{name:'理解未成功',exact:true})).toBeVisible();expect(s.messages).toHaveLength(messages);expect(new Set(keys).size).toBe(2);
});
test('old misleading clarification journal renders stopped and an unknown receipt cannot authorize a new model call',async({page})=>{
 const s=await fixture(page);s.journal={version:2,state:{key:'old',phase:'CLARIFY',question:prompt,messages:[{id:'user:q',text:prompt}],log:[],draft:{invocationId:'failed-old',state:'FAILED',reasonCode:'OUTPUT_SCHEMA_INVALID',settlementStatus:'ESTIMATE_SETTLED',localWorkerState:'REAPED'}}};let posts=0;
 await page.route('**/draft-assistance/invocations',route=>{posts++;return route.abort()});await page.route('**/draft-assistance/invocations/failed-old',route=>route.fulfill({json:{result:{invocationId:'failed-old',state:'UNKNOWN'}}}));
 await page.goto('/work?conversation=new');await expect(page.getByRole('heading',{name:'理解未成功',exact:true})).toBeVisible();await expect(page.locator('#journey-reply')).toHaveCount(0);await page.getByRole('button',{name:'沿用原问题重新理解'}).click();await expect(page.getByText('Error: 原理解调用尚未核实为已结束，不会重新请求。',{exact:true})).toBeVisible();expect(posts).toBe(0);expect(s.journal.version).toBe(2);
});

test('known coverage rejection reads actual gaps and proposes one bounded successor without replaying selection',async({page})=>{
 const s=await fixture(page),ref={resource_id:'source',revision_id:'1',digest:'a'.repeat(64)};let calls=0;const errors:string[]=[];page.on('pageerror',e=>errors.push(e.message));
 s.journal={version:10,state:{key:'k',question:prompt,phase:'SELECT_RESOURCES',pending:'select-resources',error:'Error: AUTOMATIC_SELECTION_COVERAGE_BLOCKED',messages:[{id:'user:q',text:prompt}],log:[],source:{source:ref},problem:{business_problem_id:'p'},planning:{result:{proposal:{proposal_id:'proposal',revision:1},proposal_digest:'b'.repeat(64)}},confirmation:{digest:'c'.repeat(64),plan:{plan_id:'proposal',version:1}}}};
 await page.route('**/api/workbench/v1/planning-v2/proposal/resource-coverage?version=1',route=>route.fulfill({json:{result:{planId:'proposal',planVersion:1,planDigest:'c'.repeat(64),subject:'human:development-admin',candidates:[{state:'REJECTED',reason:'PENDING_MEMBER_REQUIREMENT_UNAVAILABLE'}],selection:null,state:'BLOCKED'}}}));
 await page.route('**/question-activity-input',route=>route.fulfill({json:{result:{state:'READY',planningRequest:{target:{},answers:['original goal'],idempotency_key:route.request().postDataJSON().idempotencyKey,policy:{schema_version:'planning-policy.v2',mode:'FREE',required_operations:[],prohibited_operations:[],business_acceptance_as_task:false,template:null},output_language:'zh-CN'}}}}));
 await page.route('**/planning-v2/invocations',route=>{calls++;const body=route.request().postDataJSON();expect(body.source_proposal).toEqual({resource_id:'proposal',revision_id:'1',digest:'b'.repeat(64)});expect(body.answers.at(-1)).toContain('PENDING_MEMBER_REQUIREMENT_UNAVAILABLE');expect(body.idempotency_key).toBe('k:planning:1');return route.fulfill({status:503,json:{reasonCode:'REPAIR_TEST_STOP'}})});
 await page.goto('/work?conversation=new');await expect.poll(()=>calls).toBe(1);expect(errors).toEqual([]);await expect(page.getByText('本次请求尚未完成或结果待核实，已有内容已保留。')).toBeVisible();await expect(page.getByRole('heading',{name:'本次处理需要核查',exact:true})).toBeVisible();expect(s.journal.state?.cycle).toBe(1);expect(s.journal.state?.expectedPlanVersion).toBe(1);await page.reload();await expect(page.getByText('本次请求尚未完成或结果待核实，已有内容已保留。')).toBeVisible();await expect(page.getByRole('heading',{name:'本次处理需要核查',exact:true})).toBeVisible();expect(calls).toBe(1);
});


test('new-domain criteria stay in the conversation and unavailable tools remain explicit',async({page})=>{
 const s=await fixture(page),source={source:{resource_id:'energy',revision_id:'1',digest:'d'.repeat(64)},name:'能源记录',label:'能耗测试资料',periods:[],sourceSchema:'tabular-diagnostic-source.v1',synthetic:true,completionCriteria:['按计量点和单位分别统计超限记录','缺失数据单列'],assessment:{state:'MISSING_TOOLS',missingOperations:['ANALYZE_DATA'],limitations:['只读分析']}};
 s.journal={version:2,state:{key:'energy',question:'看看能耗哪里异常',phase:'CLARIFY',messages:[{id:'user:q',text:'看看能耗哪里异常'}],sources:[source],log:[]}};
 await page.goto('/work?conversation=new');await expect(page.getByRole('button',{name:'使用现有能耗测试资料'})).toBeDisabled();await expect(page.getByText('“能耗测试资料”可读取，但缺少兼容的执行工具，暂不能自动分析。')).toBeVisible();expect(s.modelCalls).toBe(0);
 s.journal={version:3,state:{...s.journal.state,source,phase:'RUNNING'}};await page.reload();await page.getByText('本次能做什么与完成标准',{exact:true}).click();await expect(page.getByText('按计量点和单位分别统计超限记录')).toBeVisible();await expect(page.getByText('缺失数据单列',{exact:true})).toBeVisible();expect(s.modelCalls).toBe(0);
});


test('resource recheck requires a matching durable no-execution receipt and uses a new key',async({page})=>{
 const s=await fixture(page);let writes=0;
 s.journal={version:10,state:{key:'k',question:prompt,phase:'RESOURCES',pending:'resources',error:'Error: 分析所需能力尚未全部就绪：',messages:[{id:'user:q',text:prompt}],log:[],confirmation:{digest:'c'.repeat(64),plan:{plan_id:'p',version:2}}}};
 await page.route('**/planning-v2/p/resource-preparation**',async route=>{
  if(route.request().method()==='GET')return route.fulfill({json:{result:{planId:'p',planVersion:2,planDigest:'c'.repeat(64),subject:'human:development-admin',state:'PARTIALLY_READY',executionStarted:false}}});
  writes++;expect(route.request().postDataJSON().idempotencyKey).toBe('k:resources:0:recheck:1');return route.fulfill({json:{result:{state:'PARTIALLY_READY',assembly:{reason:'MISSING_TOOL'},resources:[]}}});
 });
 await page.goto('/work?conversation=new');await page.getByRole('button',{name:'重新核对可用能力'}).click();await expect.poll(()=>writes).toBe(1);await expect(page.getByText('Error: 分析所需能力尚未全部就绪：MISSING_TOOL')).toBeVisible();expect(s.modelCalls).toBe(0);
});

for(const reason of ['READONLY_CONTINUATION_VALIDATION_FAILED','NETWORK_UNKNOWN'])test('execution errors alone without a confirmed Plan cannot offer retry: '+reason,async({page})=>{
 const s=await fixture(page);s.journal={version:2,state:{key:'k',question:prompt,phase:'EXECUTE',pending:'execute',error:'Error: '+reason,messages:[{id:'user:q',text:prompt}],log:[]}};
 await page.goto('/work?conversation=new');await expect(page.getByRole('button',{name:'配置修复后继续分析'})).toHaveCount(0);await expect(page.getByRole('button',{name:'核对执行状态',exact:true})).toHaveCount(0);expect(s.modelCalls).toBe(0);
});

test('source selection does not invent a time range or replace the user scope',async({page})=>{
 const s=await fixture(page);s.journal={version:2,state:{key:'latency',question:'看看响应异常',phase:'CLARIFY',messages:[{id:'user:q',text:'看看响应异常'}],sources:[{source:{resource_id:'latency',revision_id:'1',digest:'d'.repeat(64)},name:'响应资料',label:'响应资料',periods:[],sourceSchema:'tabular-diagnostic-source.v1',synthetic:true}],log:[]}};
 await page.goto('/work?conversation=new');await page.getByRole('button',{name:'使用现有响应资料'}).click();await expect.poll(()=>s.modelCalls).toBe(1);expect(s.messages[0].content).toContain('继续按原问题和已确认的要求处理');expect(s.messages[0].content).not.toContain('全部记录');expect(s.messages[0].content).not.toContain('时间范围为。');
});

test('known exhausted coverage can recheck new capabilities without replaying model or execution',async({page})=>{
 const s=await fixture(page);let selections=0;
 s.journal={version:10,state:{key:'k',question:prompt,cycle:2,phase:'SELECT_RESOURCES',pending:'select-resources',error:'Error: 现有能力仍不能完成该方案，已保留资料与方案缺口。',messages:[{id:'user:q',text:prompt}],log:[],confirmation:{digest:'c'.repeat(64),plan:{plan_id:'p',version:3,semantics:{requirements:[{kind:'EMPLOYEE',selected:null}]}}}}};
 await page.route('**/planning-v2/p/resource-coverage?version=3',route=>route.fulfill({json:{result:{planId:'p',planVersion:3,planDigest:'c'.repeat(64),subject:'human:development-admin',candidates:[],state:'BLOCKED'}}}));
 await page.route('**/planning-v2/p/resource-selection/automatic',route=>{selections++;expect(route.request().postDataJSON().idempotencyKey).toBe('k:selection:2:recheck:1');return route.fulfill({status:409,json:{reasonCode:'AUTOMATIC_SELECTION_COVERAGE_BLOCKED'}})});
 await page.goto('/work?conversation=new');await page.getByRole('button',{name:'能力补齐后继续分析'}).click();await expect.poll(()=>selections).toBe(1);await expect(page.getByRole('button',{name:'能力补齐后继续分析'})).toBeVisible();expect(s.modelCalls).toBe(0);
});

test('running native question survives refresh and an answer continues the exact invocation',async({page})=>{
 const s=await fixture(page),digest='a'.repeat(64),ref={resource_id:'p',revision_id:'1',digest:'b'.repeat(64)};
 s.journal={version:2,state:{key:'k',question:'检查交接说明',phase:'RUNNING',execution:digest,problem:{business_problem_id:'p'},messages:[{id:'user:q',text:'检查交接说明'}],log:[]}};
 let answer:string|null=null,posts=0;
 await page.route('**/api/workbench/v1/prepared-executions/**',async route=>{
  const path=new URL(route.request().url()).pathname;
  if(path.endsWith('/native-progress'))return route.fulfill({json:{result:{steps:[{id:'one',decision:{action:'TOOL',tool:'read_document'},output:{lines:[{line:1,text:'交接说明'}]},toolState:'COMPLETED'}],questions:[{invocationId:'invocation',questionKey:'question',questionDigest:'c'.repeat(64),question:'请确认测试环境还是生产环境？',expiresAt:'2099-01-01T00:00:00Z',answer,expired:false}],modelInFlight:false}}});
  if(path.endsWith('/native-answers')){posts++;expect(route.request().postDataJSON()).toEqual({invocationId:'invocation',questionKey:'question',questionDigest:'c'.repeat(64),conversationId:'new',answer:'生产环境'});answer='生产环境';return route.fulfill({json:{result:{accepted:true,replayed:false}}})}
  return route.fulfill({json:{result:{digest,executionStarted:true,preparation:{plan_id:'plan',plan_version:1,plan_digest:'c'.repeat(64),approval_id:'approval',source_snapshot:ref,semantics:{title:'文档检查',target:{problem:ref},tasks:[]},participants:[]},progress:{state:'RUNNING',version:1,tasks:[]},admission:{state:'ADMITTED',reason:null},resourceUses:[],artifacts:[],events:[],outcome:null}}});
 });
 await page.goto('/work?conversation=new');await expect(page.getByText('读取原文与行号',{exact:true})).toBeVisible();await expect(page.locator('#native-clarification-reply')).toBeVisible();await page.reload();await expect(page.locator('#native-clarification-reply')).toBeVisible();expect(posts).toBe(0);
 await page.locator('#native-clarification-reply').fill('生产环境');await page.getByRole('button',{name:'提交回答并继续'}).click();await expect(page.getByText('你的回答：生产环境。回答已保存；后续执行状态以工作步骤为准。')).toBeVisible();await expect(page.locator('#native-clarification-reply')).toHaveCount(0);await page.reload();await expect(page.getByText('你的回答：生产环境。回答已保存；后续执行状态以工作步骤为准。')).toBeVisible();expect(posts).toBe(1);expect(s.modelCalls).toBe(0);
});

test('first understanding request remains visible before the model returns without narration calls',async({page})=>{
 const s=await fixture(page);let release!:()=>void;const gate=new Promise<void>(r=>release=r);let calls=0;
 await page.route('**/draft-assistance/invocations',async route=>{calls++;await gate;await route.fulfill({json:{result:{invocationId:'draft',contextId:'context',turnId:'turn',turnVersion:1,state:'SUCCEEDED',resultKind:'NEEDS_CLARIFICATION',clarificationQuestion:'还需要确认范围',draft:null}}});});
 await page.goto('/work');await page.locator('#private-input').fill(prompt);await page.getByRole('button',{name:'发送',exact:true}).click();await page.getByRole('button',{name:'使用2026-08、2026-09销售测试资料'}).click();
 await expect.poll(()=>calls).toBe(1);await expect(page.getByLabel('全流程进展')).toContainText('正在理解你的提问');await expect(page.getByLabel('全流程进展')).toContainText('收到回复后会在本会话呈现');expect(s.modelCalls).toBe(0);release();await expect(page.getByText('还需要确认范围',{exact:true})).toBeVisible();expect(calls).toBe(1);
});

test('planning has its own visible pending state before its sole model response',async({page})=>{
 const s=await fixture(page);const ref={resource_id:'source',revision_id:'1',digest:'a'.repeat(64)};s.journal={version:2,state:{key:'plan',phase:'PLAN',question:prompt,source:{source:ref},problem:{business_problem_id:'p'},messages:[],log:[]}};
 let release!:()=>void;const gate=new Promise<void>(r=>release=r);let calls=0;
 await page.route('**/question-activity-input',route=>route.fulfill({json:{result:{state:'READY',planningRequest:{target:{},answers:[]}}}}));
 await page.route('**/planning-v2/invocations',async route=>{calls++;await gate;await route.fulfill({status:503,json:{reasonCode:'TEST_STOP'}});});
 await page.goto('/work?conversation=new');await expect.poll(()=>calls).toBe(1);await expect(page.getByLabel('全流程进展')).toContainText('等待方案返回');await expect(page.getByLabel('全流程进展').locator('[aria-current=step]')).toContainText('准备方案');release();await expect(page.getByLabel('全流程进展')).toContainText('最新进展暂无法确认');expect(calls).toBe(1);expect(s.modelCalls).toBe(0);
});

test('first native model shows progress with no completed steps and polling never overlaps',async({page})=>{
 const s=await fixture(page);const digest='a'.repeat(64);s.journal={version:2,state:{key:'run',phase:'RUNNING',execution:digest,problem:{business_problem_id:'p'},messages:[],log:[]}};
 let release!:()=>void;const gate=new Promise<void>(r=>release=r);let reads=0,posts=0,fail=false,completed=false;
 await page.route('**/api/workbench/v1/prepared-executions/**',async route=>{
  if(route.request().method()!=='GET')posts++;
  if(route.request().url().endsWith('/native-progress')){reads++;if(reads===1)await gate;if(fail)return route.fulfill({status:503,json:{}});return route.fulfill({json:{result:{steps:completed?[{id:'read',decision:{action:'TOOL',tool:'read_document'},toolState:'COMPLETED',output:{lines:[{line:1,text:'文档原文'}]}}]:[],questions:[],modelInFlight:!completed}}});}
  return route.fulfill({json:{result:{digest,preparation:{semantics:{tasks:[]},participants:[]},progress:{state:'RUNNING',tasks:[]},artifacts:[],resourceUses:[],events:[]}}});
 });
 await page.goto('/work?conversation=new');await expect(page.getByRole('region',{name:'实时执行过程'})).toContainText('正在读取已保存的执行进展');await expect.poll(()=>reads).toBe(1);await page.waitForTimeout(1600);expect(reads).toBe(1);release();await expect(page.getByRole('region',{name:'实时执行过程'})).toContainText('等待本轮返回');completed=true;await expect(page.getByText('已读取 1 行原文，可展开查看依据。')).toBeVisible();fail=true;await expect(page.getByText('最新进展暂不可用，下方保留上次读到的记录。')).toBeVisible();await expect(page.getByText('已读取 1 行原文，可展开查看依据。')).toBeVisible();fail=false;await expect(page.getByText('最新进展暂不可用，下方保留上次读到的记录。')).toHaveCount(0,{timeout:10000});expect(posts).toBe(0);expect(s.modelCalls).toBe(0);
});

for(const interrupted of [false,true])test('streamed understanding shows provisional text and never resends after disconnect '+interrupted,async({page})=>{
 const s=await fixture(page);
 await page.addInitScript(()=>{
  const original=window.fetch;let count=0;
  Object.assign(window,{streamCalls:()=>count});
  window.fetch=async(input,init)=>{
   if(String(input).endsWith('/draft-assistance/invocations')){
    count++;const enc=new TextEncoder();let controller:ReadableStreamDefaultController<Uint8Array>;
    const stream=new ReadableStream<Uint8Array>({start(c){controller=c;c.enqueue(enc.encode('event: progress\ndata: '+JSON.stringify({kind:'stream',characters:12,preview:'正在检查交接说明'})+'\n\n'));}});
    Object.assign(window,{finishStream:(interrupted:boolean)=>{if(!interrupted)controller.enqueue(enc.encode('event: result\ndata: '+JSON.stringify({status:201,body:{result:{invocationId:'draft',contextId:'c',turnId:'t',turnVersion:1,state:'SUCCEEDED',resultKind:'NEEDS_CLARIFICATION',clarificationQuestion:'请确认环境',draft:null}}})+'\n\n'));controller.close();}});
    return new Response(stream,{headers:{'Content-Type':'text/event-stream'}});
   }return original(input,init);
  };
 });
 await page.goto('/work');await page.locator('#private-input').fill(prompt);await page.getByRole('button',{name:'发送',exact:true}).click();await page.getByRole('button',{name:'使用2026-08、2026-09销售测试资料'}).click();
 await expect(page.getByLabel('模型流式输出')).toContainText('正在检查交接说明');await expect(page.getByLabel('模型流式输出')).toContainText('尚未核验');expect(s.modelCalls).toBe(0);
 await page.evaluate(interrupted=>Reflect.get(window,'finishStream')(interrupted),interrupted);
 if(interrupted){await expect(page.getByRole('alert')).toContainText('不会自动重发原请求');await page.reload();await expect(page.getByRole('alert')).toContainText('不会自动重发原请求');expect(s.modelCalls).toBe(0);}
 else{await expect(page.getByText('请确认环境',{exact:true})).toBeVisible();expect(await page.evaluate(()=>Reflect.get(window,'streamCalls')())).toBe(1);}
});

async function nativeQuestionFixture(page:Page){
 const state=await fixture(page);state.journal={version:2,state:{key:'f3',phase:'RUNNING',execution:'a'.repeat(64),problem:{business_problem_id:'p'},messages:[],log:[]}};
 const q={invocationId:'invocation',questionKey:'q1',questionDigest:'d1',question:'请确认适用《测试环境交接规范》还是《生产环境交接规范》？',expiresAt:new Date(Date.now()+600000).toISOString(),answer:null as string|null,expired:false};
 const calls:{answer:string;questionKey:string}[]=[];let denied=false,receipt='ok';
 await page.route('**/api/workbench/v1/prepared-executions/**',async route=>{
  if(route.request().url().endsWith('/native-progress'))return denied?route.fulfill({status:403,json:{}}):route.fulfill({json:{result:{steps:[],questions:[q],modelInFlight:false}}});
  if(route.request().method()==='POST'){calls.push(route.request().postDataJSON());await new Promise(r=>setTimeout(r,300));if(receipt==='rejected')return route.fulfill({status:422,json:{reasonCode:'INVALID_ANSWER'}});if(receipt==='unknown')return route.fulfill({status:503,json:{}});q.answer=calls.at(-1)!.answer;if(receipt==='lost')return route.abort();return route.fulfill({json:{result:{accepted:true,replayed:false}}});}
  return route.fulfill({json:{result:{digest:'a'.repeat(64),executionStarted:true,preparation:{plan_id:'plan',plan_version:1,plan_digest:'c'.repeat(64),approval_id:'approval',source_snapshot:{resource_id:'source',revision_id:'1',digest:'b'.repeat(64)},semantics:{title:'文档检查',target:{problem:{resource_id:'p',revision_id:'1',digest:'b'.repeat(64)}},tasks:[]},participants:[]},progress:{state:'RUNNING',version:1,tasks:[]},admission:{state:'ADMITTED',reason:null},artifacts:[],resourceUses:[],events:[],outcome:null}}});
 });return {q,calls,deny:()=>{denied=true},setReceipt:(value:string)=>{receipt=value}};
}
test('F3 fixed composer and right rail preserve exact-question draft on reload and submit once',async({page})=>{
 const s=await nativeQuestionFixture(page);await page.goto('/work?conversation=new');
 await expect(page.locator('.f3-progress-rail').getByLabel('全流程进展')).toBeVisible();
 await expect(page.locator('.f3-composer-dock #native-clarification-reply')).toBeVisible();
 await expect(page.getByRole('button',{name:'生产环境交接规范',exact:true})).toHaveAttribute('aria-pressed','false');
 await page.getByRole('button',{name:'生产环境交接规范',exact:true}).click();await page.reload();
 await expect(page.locator('#native-clarification-reply')).toHaveValue('《生产环境交接规范》');
 const dock=await page.locator('.f3-composer-dock').boundingBox();const stream=page.locator('.px-message-stream');await stream.evaluate(e=>e.scrollTop=e.scrollHeight);expect(await page.locator('.f3-composer-dock').boundingBox()).toEqual(dock);
 await page.getByRole('button',{name:'提交回答并继续'}).dblclick();await expect.poll(()=>s.calls.length).toBe(1);await expect(page.getByText('你的回答：《生产环境交接规范》。回答已保存；后续执行状态以工作步骤为准。')).toBeVisible();expect(s.calls[0].questionKey).toBe('q1');
});
test('F3 expired or replaced question does not reuse another question draft',async({page})=>{
 const s=await nativeQuestionFixture(page);await page.goto('/work?conversation=new');await page.locator('#native-clarification-reply').fill('保留的旧回答');
 s.q.questionKey='q2';s.q.questionDigest='d2';await expect(page.locator('#native-clarification-reply')).toHaveValue('');s.q.expired=true;
 await expect(page.locator('#native-clarification-reply')).toHaveCount(0);await expect(page.getByText('本次等待期限已到，原记录保留；不会自动重跑。')).toBeVisible();expect(s.calls).toHaveLength(0);
});
test('F3 denied current progress removes answer action without submitting',async({page})=>{
 const s=await nativeQuestionFixture(page);await page.goto('/work?conversation=new');await expect(page.locator('#native-clarification-reply')).toBeVisible();s.deny();await expect(page.getByText('最新进展无法读取，请重新核对登录与权限。')).toBeVisible({timeout:10000});await expect(page.locator('#native-clarification-reply')).toHaveCount(0);expect(s.calls).toHaveLength(0);
});
test('F3 new conversation draft survives return and fits a narrow viewport',async({page})=>{
 await fixture(page);await page.setViewportSize({width:390,height:844});await page.goto('/work');await page.locator('#private-input').fill('新的问题草稿');await page.reload();await expect(page.locator('#private-input')).toHaveValue('新的问题草稿');expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBe(true);
});
test('F3 narrow active conversation keeps the answer visible and progress expandable',async({page})=>{
 await nativeQuestionFixture(page);await page.setViewportSize({width:390,height:844});await page.goto('/work?conversation=new');await expect(page.locator('#native-clarification-reply')).toBeVisible();const box=await page.locator('#native-clarification-reply').boundingBox();if(box!.y+box!.height>=844)console.log(await page.locator('#native-clarification-reply').evaluate(node=>{const out=[];for(let e:Element|null=node;e;e=e.parentElement){const c=getComputedStyle(e);out.push({class:e.className,rect:e.getBoundingClientRect().toJSON(),display:c.display,height:c.height,minHeight:c.minHeight,flex:c.flex,overflow:c.overflow})}return out}));expect(box!.y+box!.height).toBeLessThan(844);await page.getByRole('button',{name:'展开工作进展'}).click();await expect(page.getByLabel('全流程进展')).toBeVisible();expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBe(true);
});

test('F3 actual Chinese-quoted alternatives preserve the selected literal without a default',async({page})=>{
 const s=await nativeQuestionFixture(page);s.q.question='本次检查采用“测试环境交接规范”还是“生产环境交接规范”？';await page.goto('/work?conversation=new');const option=page.getByRole('button',{name:'生产环境交接规范',exact:true});await expect(option).toHaveAttribute('aria-pressed','false');await option.click();await page.reload();await expect(page.locator('#native-clarification-reply')).toHaveValue('“生产环境交接规范”');await expect(option).toHaveAttribute('aria-pressed','true');expect(s.calls).toHaveLength(0);
});
test('F3 explicit answer rejection retains text and only manual resubmission writes again',async({page})=>{
 const s=await nativeQuestionFixture(page);s.setReceipt('rejected');await page.goto('/work?conversation=new');await page.locator('#native-clarification-reply').fill('生产环境');await page.getByRole('button',{name:'提交回答并继续'}).click();await expect(page.getByRole('button',{name:'重新提交回答'})).toBeEnabled();await expect(page.locator('#native-clarification-reply')).toHaveValue('生产环境');expect(s.calls).toHaveLength(1);s.setReceipt('ok');await page.getByRole('button',{name:'重新提交回答'}).click();await expect.poll(()=>s.calls.length).toBe(2);await expect(page.locator('#native-clarification-reply')).toHaveCount(0);
});
for(const receipt of ['unknown','lost'])test('F3 ambiguous answer receipt reads existing state without another POST: '+receipt,async({page})=>{
 const s=await nativeQuestionFixture(page);s.setReceipt(receipt);await page.goto('/work?conversation=new');await page.locator('#native-clarification-reply').fill('生产环境');await page.getByRole('button',{name:'提交回答并继续'}).click();await expect.poll(()=>s.calls.length).toBe(1);
 if(receipt==='lost'){await expect(page.getByText('你的回答：生产环境。回答已保存；后续执行状态以工作步骤为准。')).toBeVisible();await expect(page.locator('#native-clarification-reply')).toHaveCount(0);expect(await page.evaluate(()=>Object.values(sessionStorage).includes('生产环境'))).toBe(false);await expect(page.getByLabel('实时执行过程').getByRole('alert')).toHaveCount(0);}
 else{await expect(page.getByLabel('实时执行过程').getByRole('alert')).toContainText('不会自动重发');await expect(page.locator('#native-clarification-reply')).toHaveValue('生产环境');await expect(page.getByRole('button',{name:'提交回答并继续'})).toBeDisabled();await page.waitForTimeout(1500);}
 expect(s.calls).toHaveLength(1);
});
test('F3 expired input stays only within the old question for optional reference',async({page})=>{
 const s=await nativeQuestionFixture(page);await page.goto('/work?conversation=new');await page.locator('#native-clarification-reply').fill('尚未提交的回答');s.q.expired=true;await expect(page.locator('#native-clarification-reply')).toHaveCount(0);await page.getByText('查看本题未提交内容',{exact:true}).click();await expect(page.getByText('尚未提交的回答',{exact:true})).toBeVisible();expect(s.calls).toHaveLength(0);
});

test('actual unquoted either-or question offers literal options without a default and still allows free text',async({page})=>{
 const s=await nativeQuestionFixture(page);s.q.question='请确认本次完整性检查适用测试环境交接规范，还是生产环境交接规范？';await page.goto('/work?conversation=new');const option=page.getByRole('button',{name:'生产环境交接规范',exact:true});await expect(option).toHaveAttribute('aria-pressed','false');await option.click();await expect(page.locator('#native-clarification-reply')).toHaveValue('生产环境交接规范');await page.reload();await expect(option).toHaveAttribute('aria-pressed','true');await page.locator('#native-clarification-reply').fill('其他范围，暂不检查');await expect(option).toHaveAttribute('aria-pressed','false');expect(s.calls).toHaveLength(0);
});
test('ambiguous unquoted choice wording stays free text rather than inventing alternatives',async({page})=>{
 const s=await nativeQuestionFixture(page);s.q.question='先检查资料还是先确认范围，还是暂停处理？';await page.goto('/work?conversation=new');await expect(page.getByRole('group',{name:'选择明确选项'})).toHaveCount(0);await expect(page.locator('#native-clarification-reply')).toBeVisible();expect(s.calls).toHaveLength(0);
});


test('reopening saved execution waits for authoritative progress without claiming a new execution',async({page})=>{
 const s=await fixture(page),digest='a'.repeat(64),ref={resource_id:'p',revision_id:'1',digest:'b'.repeat(64)};
 s.journal={version:2,state:{key:'saved',question:prompt,phase:'RUNNING',execution:digest,problem:{business_problem_id:'p'},messages:[{id:'user:q',text:prompt}],log:[]}};
 let release!:()=>void;const gate=new Promise<void>(r=>release=r);let posts=0;
 await page.route('**/api/workbench/v1/prepared-executions/**',async route=>{
  if(route.request().method()!=='GET')posts++;
  await gate;
  if(route.request().url().endsWith('/native-progress'))return route.fulfill({json:{result:{steps:[],questions:[],modelInFlight:false}}});
  return route.fulfill({json:{result:{digest,executionStarted:true,preparation:{plan_id:'plan',plan_version:1,plan_digest:'c'.repeat(64),approval_id:'approval',source_snapshot:ref,semantics:{title:'已保存分析',target:{problem:ref},tasks:[]},participants:[]},progress:{state:'SUCCEEDED',version:2,tasks:[]},admission:{state:'ADMITTED',reason:null},resourceUses:[],artifacts:[],events:[],outcome:null}}});
 });
 await page.goto('/work?conversation=new');await expect(page.getByRole('heading',{name:'正在读取本次工作',exact:true})).toBeVisible();
 await expect(page.getByRole('region',{name:'全流程进展'})).toContainText('正在读取已保存的执行进度与结果');await expect(page.locator('.journey-stages [aria-current=step]')).toHaveCount(0);
 await expect(page.getByText('执行状态：正在读取 · 产物数量待读取',{exact:true})).toBeVisible();await expect(page.getByText(/执行状态：正在读取.*已生成0份产物/)).toHaveCount(0);await expect(page.getByRole('region',{name:'实时执行过程'})).toContainText('不会重新提交或执行任务');release();
 await expect(page.getByRole('region',{name:'全流程进展'})).toContainText('结果已返回');await expect(page.getByRole('region',{name:'实时执行过程'})).toContainText('执行已结束');expect(posts).toBe(0);expect(s.modelCalls).toBe(0);
});

test('real step opens inside original conversation, remembers disclosure and does not fabricate successful tool state',async({page})=>{
 const s=await fixture(page),digest='a'.repeat(64);s.journal={version:2,state:{key:'run',phase:'RUNNING',execution:digest,problem:{business_problem_id:'p'},messages:[],log:[]}};let posts=0;
 await page.route('**/api/workbench/v1/prepared-executions/**',r=>{if(r.request().method()!=='GET')posts++;if(r.request().url().endsWith('/native-progress'))return r.fulfill({json:{result:{steps:[{id:'actual-step',at:'2026-11-10T00:00:00Z',decision:{action:'TOOL',tool:'read_document'},toolState:'COMPLETED',output:{lines:[{line:1,text:'固定原文'}]}},{id:'unknown-step',decision:{action:'TOOL',tool:'search_documents'},toolState:'UNKNOWN',output:null}],questions:[],modelInFlight:false}}});return r.fulfill({json:{result:{digest,preparation:{semantics:{tasks:[]},participants:[]},progress:{state:'RUNNING',tasks:[]},artifacts:[],resourceUses:[],events:[]}}})});
 await page.goto('/work?conversation=new');const step=page.locator('[data-native-step="actual-step"]');await expect(step).toContainText('本步已返回');await expect(page.locator('[data-native-step="unknown-step"]')).toContainText('状态待核实');await step.click();const detail=page.getByRole('region',{name:'所选步骤详情'});await expect(detail).toBeVisible();await expect(detail.getByText('决策记录时间：',{exact:false})).toBeVisible();await expect(detail.getByLabel('文档阅读')).toContainText('固定原文');await detail.getByText('核对原文与行号',{exact:true}).click();await expect(detail.getByLabel('本步返回原文')).toContainText('第 1 行');await expect(detail.locator('.native-line-text')).toHaveText('固定原文');await expect(detail.locator('pre')).not.toBeVisible();await detail.getByText('查看原始技术记录',{exact:true}).click();await expect(detail.locator('pre')).toContainText('固定原文');await page.reload();await expect(detail.locator('pre')).toBeVisible();await expect(detail.locator('pre')).toContainText('固定原文');await detail.getByRole('button',{name:'收起步骤详情'}).click();await expect(detail).toHaveCount(0);await expect(step).toBeFocused();expect(posts).toBe(0);expect(s.modelCalls).toBe(0);
});

test('document step uses returned source and literal lines; malformed lines keep raw evidence without invented text',async({page})=>{
 const s=await fixture(page),digest='a'.repeat(64);s.journal={version:2,state:{key:'run',phase:'RUNNING',execution:digest,problem:{business_problem_id:'p'},messages:[],log:[]}};
 let output:unknown={documentId:'saved-source',lines:[{line:1,text:'# 原始规范'},{line:3,text:'<script>仅作为原文展示</script>'},{line:8,text:''}]};let posts=0;
 await page.route('**/api/workbench/v1/prepared-executions/**',r=>{if(r.request().method()!=='GET')posts++;if(r.request().url().endsWith('/native-progress'))return r.fulfill({json:{result:{steps:[{id:'document-step',decision:{action:'TOOL',tool:'read_document'},toolState:'COMPLETED',output}],questions:[],modelInFlight:false}}});return r.fulfill({json:{result:{digest,preparation:{semantics:{tasks:[]},participants:[]},progress:{state:'RUNNING',tasks:[]},artifacts:[],resourceUses:[],events:[]}}})});
 await page.goto('/work?conversation=new');const button=page.locator('[data-native-step="document-step"]');await expect(button).toContainText('原始规范');await button.click();const detail=page.getByRole('region',{name:'所选步骤详情'});await expect(detail.locator('.native-line-text')).toHaveText(['# 原始规范','<script>仅作为原文展示</script>','']);await expect(detail.locator('script')).toHaveCount(0);await expect(detail.locator('.native-line-number')).toHaveText(['第 1 行','第 3 行','第 8 行']);await expect(detail.locator('pre')).not.toBeVisible();
 for(const lines of [[{line:0,text:'不应伪造行号'}],[{line:1,text:'甲'},{line:1,text:'乙'}],[{line:1,text:'部分原文'},{line:2,text:42}],[]]){output={documentId:'saved-source',lines};await page.reload();await expect(detail.getByLabel('本步返回原文')).toHaveCount(0);await expect(detail.getByText('本步返回未提供可直接展示的完整原文行记录，请查看实际返回记录。')).toBeVisible();}
 expect(posts).toBe(0);expect(s.modelCalls).toBe(0);
});

test('complete Markdown reads as headings emphasis lists and tables while exact source remains inspectable',async({page})=>{
 const s=await fixture(page),digest='a'.repeat(64);s.journal={version:2,state:{key:'run',phase:'RUNNING',execution:digest,problem:{business_problem_id:'p'},messages:[],log:[]}};
 const text='# 文档标题\n\n## 负责人\n\n**负责人**与*说明*\n\n- 第一项\n- 第二项\n\n> 原文引用\n\n| 项目 | 状态 |\n| --- | --- |\n| 验证 | 待补充 |\n\n```js\nconst x = "原文";\n```\n\n[普通链接](https://example.com) [危险链接](javascript:alert(1))\n\n![测试图片](https://example.com/tracker.png)\n\n<script>window.markdownExecuted=true</script>';
 const lines=text.split('\n').map((text,i)=>({line:i+1,text}));let posts=0,external=0;
 await page.route('https://example.com/**',r=>{external++;return r.abort()});
 await page.route('**/api/workbench/v1/prepared-executions/**',r=>{if(r.request().method()!=='GET')posts++;if(r.request().url().endsWith('/native-progress'))return r.fulfill({json:{result:{steps:[{id:'markdown-step',decision:{action:'TOOL',tool:'read_document'},toolState:'COMPLETED',output:{documentId:'md',lines}}],questions:[],modelInFlight:false}}});return r.fulfill({json:{result:{digest,preparation:{semantics:{tasks:[]},participants:[]},progress:{state:'RUNNING',tasks:[]},artifacts:[],resourceUses:[],events:[]}}})});
 await page.goto('/work?conversation=new');await page.locator('[data-native-step="markdown-step"]').click();const detail=page.getByRole('region',{name:'所选步骤详情'}),reading=detail.getByLabel('文档阅读');await expect(reading.getByRole('heading',{name:'文档标题',level:1})).toBeVisible();await expect(reading.getByRole('heading',{name:'负责人',level:2})).toBeVisible();await expect(reading.locator('strong')).toHaveText('负责人');await expect(reading.locator('em')).toHaveText('说明');await expect(reading.locator('ul li')).toHaveCount(2);await expect(reading.getByRole('table')).toContainText('待补充');await expect(reading.locator('pre code')).toContainText('const x');await expect(reading.locator('script,img')).toHaveCount(0);await expect(reading.getByRole('link',{name:'危险链接'})).toHaveCount(0);expect(external).toBe(0);await expect(detail.getByLabel('本步返回原文')).not.toBeVisible();await detail.getByText('核对原文与行号',{exact:true}).click();expect(await detail.locator('.native-line-text').allTextContents()).toEqual(lines.map(l=>l.text));await page.reload();await expect(detail.getByLabel('本步返回原文')).toBeVisible();expect(posts).toBe(0);expect(s.modelCalls).toBe(0);
});

test('conversation rail separates fixed resource versions from exact attempt records and never links restricted bindings',async({page})=>{
 const s=await fixture(page),digest='a'.repeat(64),resource={resource_id:'skill:shared',revision_id:'old-revision',digest:'b'.repeat(64)},source={resource_id:'knowledge:fixed',revision_id:'source-old',digest:'c'.repeat(64)};s.journal={version:2,state:{key:'run',phase:'RUNNING',execution:digest,problem:{business_problem_id:'p'},messages:[],log:[]}};let posts=0;
 const participants=['read','analyze'].map(task_id=>({task_id,skill:{reference:resource,operation:task_id}}));const uses=[{resourceUseId:'use-read',state:'SUCCEEDED',binding:{kind:'SKILL',resource,taskId:'read',attemptId:'attempt-read',attemptOrdinal:1,operation:'read'}},{resourceUseId:'use-analyze-1',state:'FAILED',binding:{kind:'SKILL',resource,taskId:'analyze',attemptId:'attempt-analyze-1',attemptOrdinal:1,operation:'analyze'}},{resourceUseId:'use-analyze-2',state:'SUCCEEDED',binding:{kind:'SKILL',resource,taskId:'analyze',attemptId:'attempt-analyze-2',attemptOrdinal:2,operation:'analyze'}},{resourceUseId:'restricted',state:'READ_RESTRICTED',binding:{kind:'SKILL',resource:{...resource,resource_id:'secret'},taskId:'read',attemptId:'private',attemptOrdinal:1,operation:'read'}},{resourceUseId:'mismatch',state:'SUCCEEDED',binding:{kind:'SKILL',resource:{...resource,revision_id:'wrong'},taskId:'read',attemptId:'wrong',attemptOrdinal:1,operation:'read'}}];
 await page.route('**/api/workbench/v1/prepared-executions/**',r=>{if(r.request().method()!=='GET')posts++;if(r.request().url().endsWith('/native-progress'))return r.fulfill({json:{result:{steps:[],questions:[],modelInFlight:false}}});return r.fulfill({json:{result:{digest,preparation:{source_snapshot:source,semantics:{tasks:[{task_id:'read',title:'读取资料'},{task_id:'analyze',title:'分析资料'}]},participants},progress:{state:'RUNNING',tasks:[]},artifacts:[],resourceUses:uses,events:[]}}})});
 await page.goto('/work?conversation=new');const rail=page.getByLabel('本次数据与交付');await expect(rail.getByRole('button',{name:'查看结果与引用'})).toBeDisabled();await expect(rail.getByRole('link',{name:'查看本次资料与固定版本'})).toHaveAttribute('href',/resourceRevision=source-old.*fromExecution=.*returnConversation=new/);await rail.getByText('使用资源与来源',{exact:true}).click();await expect(rail).toContainText('1 个已核对资源版本 · 3 条调用记录');await expect(rail).toContainText('2 条关联未完整核实或读取受限');await expect(rail.getByRole('link',{name:'查看本次使用的 Skill 版本'})).toHaveCount(1);await expect(rail.getByRole('link',{name:'查看本次使用的 Skill 版本'})).toHaveAttribute('href',/selected=skill%3Ashared.*resourceRevision=old-revision/);await expect(rail).toContainText('第 1 次 · 调用失败');await expect(rail).toContainText('第 2 次 · 调用完成');await expect(rail).not.toContainText('secret');await page.reload();await expect(rail.getByRole('link',{name:'查看本次使用的 Skill 版本'})).toBeVisible();expect(posts).toBe(0);expect(s.modelCalls).toBe(0);
});

test('saved Native steps arriving before run state remain readback rather than a new execution',async({page})=>{
 const s=await fixture(page),digest='a'.repeat(64);s.journal={version:2,state:{key:'saved',phase:'RUNNING',execution:digest,problem:{business_problem_id:'p'},messages:[],log:[]}};let release!:()=>void;const gate=new Promise<void>(r=>release=r);let posts=0;
 await page.route('**/api/workbench/v1/prepared-executions/**',async r=>{if(r.request().method()!=='GET')posts++;if(r.request().url().endsWith('/native-progress'))return r.fulfill({json:{result:{steps:[{id:'old-step',decision:{action:'TOOL',tool:'read_document'},toolState:'COMPLETED',output:{lines:[{line:1,text:'保存的原文'}]}}],questions:[],modelInFlight:false}}});await gate;return r.fulfill({json:{result:{digest,preparation:{semantics:{tasks:[]},participants:[]},progress:{state:'SUCCEEDED',tasks:[]},artifacts:[],resourceUses:[],events:[]}}})});
 await page.goto('/work?conversation=new');await expect(page.locator('[data-native-step="old-step"]')).toBeVisible();const status=page.getByRole('region',{name:'实时执行过程'}).locator('p[role=status]');await expect(status).toContainText('正在读取已保存的执行状态');await expect(status).not.toContainText('正在衔接下一步');release();await expect(status).toContainText('执行已结束');expect(posts).toBe(0);expect(s.modelCalls).toBe(0);
});

for(const width of [1440,390])test(`message groups show recorded authors and honest times without losing content at ${width}`,async({page})=>{
 await page.setViewportSize({width,height:900});const s=await fixture(page);let writes=0;
 page.on('request',request=>{if(request.method()!=='GET'&&request.url().includes('/api/'))writes++});
 const texts=['好','第一行说明\n第二行保留原文 '+ '长文字'.repeat(45),'没有作者和时间的历史记录','保留原办理意图内容'];
 s.messages=[{message_id:'short',author_id:'human:original-author',created_at:'2026-11-09T08:03:00Z',content:texts[0],disposition:'GOAL_RECORDED'},
 {message_id:'long',author_id:'human:another-author',created_at:'not-a-date',content:texts[1],disposition:'GOAL_RECORDED'},
 {message_id:'missing',content:texts[2],disposition:'GOAL_RECORDED'},
 {message_id:'action',author_id:'human:requester',created_at:'2026-11-09T08:04:00Z',content:texts[3],kind:'ACTION_INTENT',disposition:'ACTION_INTENT',facts:{state:'NOT_SUBMITTED'}}];
 await page.goto('/work?conversation=new');const short=page.locator('[data-message-id="short"]'),long=page.locator('[data-message-id="long"]'),missing=page.locator('[data-message-id="missing"]'),action=page.locator('[data-message-id="action"]');
 await expect(short.locator('.conversation-message-author summary')).toHaveText('用户');await short.locator('.conversation-message-author summary').click();await expect(short.getByText('记录账号：human:original-author',{exact:true})).toBeVisible();await short.locator('.conversation-message-author summary').click();await expect(short.locator('time')).toHaveAttribute('datetime','2026-11-09T08:03:00Z');await expect(short.locator('time')).toContainText('16:03');
 await expect(long.locator('.conversation-message-time')).toHaveText('时间待核实');await expect(missing.locator('.conversation-message-author')).toHaveText('操作人未记录');await expect(missing.locator('.conversation-message-time')).toHaveText('时间未记录');
 expect(await page.locator('.private-user>p').allTextContents()).toEqual([...texts.slice(0,3),'处理记录已保存，可展开查看。']);await expect(action.getByText(texts[3],{exact:true})).toBeHidden();await expect(page.locator('.private-message .conversation-message-author').filter({hasText:'human:development-admin'})).toHaveCount(0);
 await expect(action.locator('.conversation-message-author summary')).toHaveText('操作人：用户');await action.locator('.conversation-message-author summary').click();await expect(action.getByText('记录账号：human:requester',{exact:true})).toBeVisible();await action.locator('.conversation-message-author summary').click();await action.getByText('查看处理详情',{exact:true}).click();await expect(action.getByText('已确认的办理意图',{exact:true})).toBeVisible();await expect(action.getByText(texts[3],{exact:true})).toBeVisible();
 await short.scrollIntoViewIfNeeded();const geometry=await short.evaluate(node=>{const bubble=node.querySelector('.private-user')!.getBoundingClientRect(),group=node.getBoundingClientRect();return {bubbleWidth:bubble.width,groupWidth:group.width,rightGap:group.right-bubble.right,textAlign:getComputedStyle(node.querySelector('.private-user p')!).textAlign,receiptHeight:node.querySelector('.private-receipt')!.getBoundingClientRect().height}});
 expect(geometry.bubbleWidth).toBeLessThan(geometry.groupWidth/2);expect(geometry.rightGap).toBeLessThan(3);expect(geometry.textAlign).toBe('left');await expect(short.locator('.private-user')).toHaveCSS('border-top-width','1px');await expect(short.locator('.conversation-message-author')).toHaveCSS('order','1');await expect(short.locator('time')).toHaveCSS('order','0');expect(geometry.receiptHeight).toBeLessThan(40);
 expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBe(true);
 await page.locator('#private-input').fill('未发送的内容');await page.reload();await expect(page.locator('#private-input')).toHaveValue('未发送的内容');expect(await page.locator('.private-user>p').allTextContents()).toEqual([...texts.slice(0,3),'处理记录已保存，可展开查看。']);await expect(action.getByText(texts[3],{exact:true})).toBeHidden();expect(writes).toBe(0);expect(s.modelCalls).toBe(0);
});

for(const admitted of [true,false])test('assistant identifies itself and preserves historical success despite current admission '+admitted,async({page})=>{
 const s=await fixture(page),digest='a'.repeat(64),ref={resource_id:'p',revision_id:'1',digest:'b'.repeat(64)};let writes=0;
 s.messages=[{message_id:'first',author_id:'human:original',content:prompt,created_at:'2026-11-09T08:00:00Z',disposition:'GOAL_RECORDED'}];
 s.journal={version:2,state:{key:'k',question:prompt,phase:'RUNNING',execution:digest,problem:{business_problem_id:'p'},messages:[{id:'user:q',text:prompt}],log:[]}};
 await page.route('**/api/workbench/v1/prepared-executions/**',route=>{if(route.request().method()!=='GET')writes++;return route.fulfill({json:{result:{digest,executionStarted:true,preparation:{plan_id:'plan',plan_version:1,source_snapshot:ref,semantics:{title:'历史分析',target:{problem:ref},tasks:[]},participants:[]},progress:{state:'SUCCEEDED',version:3,tasks:[]},admission:{state:admitted?'ADMITTED':'NOT_ADMITTED',reason:admitted?null:'BOUND_RESOURCE_INELIGIBLE'},resourceUses:[],artifacts:[],events:[{version:3,created_at:'2026-11-09T08:08:00Z',record:{action:'SUCCEEDED'}},{version:2,created_at:'2026-11-09T08:01:00Z',record:{action:'RUNNING'}}],outcome:null}}})});
 await page.goto('/work?conversation=new');const identity=page.locator('.conversation-journey>.conversation-message-identity');await expect(identity.locator('.conversation-message-author')).toHaveText('工作助手');await expect(identity.locator('time')).toContainText('执行更新');await expect(identity.locator('time')).toHaveAttribute('datetime','2026-11-09T08:08:00Z');await expect(page.getByRole('heading',{name:'分析结果',exact:true})).toBeVisible();
 await expect(page.locator('.conversation-assistant-bubble')).toHaveCSS('border-top-width','1px');expect(await identity.evaluate(node=>getComputedStyle(node).justifyContent)).not.toBe('flex-end');await expect(page.locator('.prepared-execution')).toHaveClass(/prepared-complete/);if(!admitted){await page.getByText('核对标准、执行记录与来源',{exact:true}).click();await expect(page.getByText('当前再次运行条件尚未满足',{exact:true})).toBeVisible();await expect(page.getByText('这是对当前资源与授权条件的核验，不改变已保存的执行状态、成果或业务评价。再次执行前需重新核验。',{exact:true})).toBeVisible();await expect(page.getByRole('button',{name:'启动本次只读执行',exact:true})).toHaveCount(0);}expect(writes).toBe(0);expect(s.modelCalls).toBe(0);
});

for(const reason of ['MODEL_AUTHORIZATION_INVALID','NETWORK_UNKNOWN'])test('understanding errors show an unresolved result without inventing clarification or retry: '+reason,async({page})=>{
 const s=await fixture(page);s.journal={version:2,state:{key:'stopped-understanding',question:prompt,phase:'UNDERSTAND',pending:'understanding',error:'Error: 问题理解尚未完成：'+reason,messages:[{id:'user:q',text:prompt}],log:['原问题已保存']}};let writes=0;
 page.on('request',r=>{if(r.method()!=='GET'&&r.url().includes('/api/'))writes++});
 await page.goto('/work?conversation=new');await expect(page.getByRole('heading',{name:'理解进展待核实',exact:true})).toBeVisible();await expect(page.getByRole('heading',{name:'正在办理你的问题',exact:true})).toHaveCount(0);await expect(page.locator('#journey-reply')).toHaveCount(0);await expect(page.getByRole('button',{name:'沿用原问题重新理解',exact:true})).toHaveCount(0);await expect(page.getByLabel('全流程进展')).toContainText('需要核查');
 await page.reload();await expect(page.getByRole('heading',{name:'理解进展待核实',exact:true})).toBeVisible();expect(writes).toBe(0);expect(s.modelCalls).toBe(0);expect(s.journal.version).toBe(2);
});

for(const recovery of ['normal','lost-source-response','denied-source','lost-reply-response'])test('planning clarification resumes the same problem in the fixed composer without restarting understanding: '+recovery,async({page},testInfo)=>{
 await page.setViewportSize({width:1440,height:1000});
 const s=await fixture(page),question='检查交接说明还缺什么',source={source:{resource_id:'source',revision_id:'1',digest:'a'.repeat(64)},name:'交接说明',periods:[],sourceSchema:'document-review-source.v1',synthetic:true};
 s.title=question;s.messages=[{message_id:'q1',content:question,disposition:'GOAL_RECORDED'}];
 s.journal={version:1,state:{key:'document',question,phase:'PLAN',messages:[{id:'user:q1',text:question}],log:[],problem:{business_problem_id:'p'},criterion:'criterion-one',source}};
 let calls=0,created=0,confirmations=0,sourceWrites=0,replyWrites=0;
 await page.route('**/conversations/new/messages',route=>{replyWrites++;const body=route.request().postDataJSON();s.messages.push({message_id:'saved-reply',request_key:body.idempotencyKey,content:body.content,disposition:'GOAL_RECORDED'});if(recovery==='lost-reply-response'&&replyWrites===1)return route.abort();return route.fulfill({json:{result:{identity:'saved-reply'}}})});
 await page.route('**/conversations/new/sources',route=>{sourceWrites++;if(recovery==='denied-source'&&sourceWrites===1)return route.fulfill({status:403,json:{reasonCode:'CONVERSATION_SOURCE_NOT_READABLE'}});const body=route.request().postDataJSON();s.messages.push({message_id:'saved-question',kind:'SOURCE',request_key:body.idempotencyKey,content:'原办理来源记录',facts:{source:Object.fromEntries(Object.entries(body.source).reverse()),observation:{state:'SUCCEEDED',resultKind:'NEEDS_CLARIFICATION',questions:['按测试环境还是生产环境检查？']}}});if(recovery==='lost-source-response'&&sourceWrites===1)return route.abort();return route.fulfill({json:{result:{identity:'saved-question'}}})});
 await page.route('**/conversation-sources',route=>route.fulfill({json:{result:{items:[source]}}}));
 await page.route('**/question-activity-input',route=>{expect(route.request().postDataJSON().problemId).toBe('p');return route.fulfill({json:{result:{state:'READY',planningRequest:{target:{problem:{resource_id:'p'}},answers:[question],idempotency_key:route.request().postDataJSON().idempotencyKey,policy:{},output_language:'zh-CN'}}}})});
 await page.route('**/problems',route=>{if(route.request().method()==='POST')created++;return route.fulfill({json:{result:{problems:[]}}})});
 await page.route('**/planning-v2/invocations',route=>{calls++;const body=route.request().postDataJSON();if(calls===2){expect(body.predecessor_invocation_id).toBe('plan-first');expect(body.answers.at(-1)).toContain('按测试环境检查');expect(body.idempotency_key).toBe('document:planning:clarification:1');expect(body.target.problem.resource_id).toBe('p')}return route.fulfill({json:{result:{invocation:{target:{invocation_id:calls===1?'plan-first':'plan-second',suggestion_context_id:'context',request_revision:calls,problem:{problem:{resource_id:'p'}}},request:body},result:calls===1?{technical_status:'SUCCEEDED',kind:'NEEDS_CLARIFICATION',questions:['按测试环境还是生产环境检查？']}:{technical_status:'SUCCEEDED',kind:'VALID_SUGGESTION',proposal:{proposal_id:'proposal',revision:1,semantics:{target:{problem:{resource_id:'p',revision_id:'p:1',digest:'c'.repeat(64)}}}},proposal_digest:'b'.repeat(64)}}}})});
 await page.route('**/planning-v2/proposal/**',route=>{confirmations++;return route.fulfill({status:503,json:{reasonCode:'CONFIRMATION_TEST_BOUNDARY'}})});
 await page.goto('/work?conversation=new');
 await expect(page.getByRole('region',{name:'方案补充确认'})).toContainText('按测试环境还是生产环境检查？');
 await expect(page.locator('#planning-reply')).toBeVisible();expect(calls).toBe(1);
 await page.reload();await expect(page.locator('#planning-reply')).toBeVisible();expect(calls).toBe(1);
 await page.screenshot({path:testInfo.outputPath('planning-clarification.png'),fullPage:true});
 await page.locator('#planning-reply').fill('按测试环境检查');await page.getByRole('button',{name:'发送补充',exact:true}).click();
 if(recovery!=='normal'){await expect(page.getByRole('alert')).toBeVisible();expect(calls).toBe(1);expect(s.messages.filter(m=>m.content==='按测试环境检查')).toHaveLength(recovery==='lost-reply-response'?1:0);await page.getByRole('button',{name:'发送补充',exact:true}).click();}
 await expect.poll(()=>calls).toBe(2);await expect.poll(()=>confirmations).toBe(1);
 expect(s.journal.state?.problem).toEqual({business_problem_id:'p'});expect(s.journal.state?.criterion).toBe('criterion-one');expect(s.journal.state?.planningPredecessor).toBeUndefined();expect(s.journal.state?.planningAnswers).toEqual(['按测试环境检查']);expect(s.journal.state?.source).toMatchObject(source);
 expect(s.modelCalls).toBe(0);expect(created).toBe(0);expect(replyWrites).toBe(1);expect(sourceWrites).toBe(recovery==='denied-source'?2:1);await expect(page.getByRole('region',{name:'已保存的方案追问'})).toContainText('按测试环境还是生产环境检查？');
 await page.reload();await expect(page.getByRole('alert')).toBeVisible();expect(calls).toBe(2);await expect(page.getByRole('region',{name:'已保存的方案追问'})).toContainText('按测试环境还是生产环境检查？');expect(sourceWrites).toBe(recovery==='denied-source'?2:1);
 await page.getByRole('region',{name:'已保存的方案追问'}).scrollIntoViewIfNeeded();await page.screenshot({path:testInfo.outputPath('retained-planning-question.png'),fullPage:true});
});

for(const scenario of [
 {schema:'document-review-source.v1',name:'交接说明',goal:'只比较测试与生产交接规范的差异，分成两列，不要做完整性检查。'},
 {schema:'tabular-diagnostic-source.v1',name:'响应资料',goal:'只看9月第一周的响应记录，按负责人列出原文，不做销售或毛利分析。'},
])test('source selection preserves the original goal without injecting a scenario: '+scenario.schema,async({page})=>{
 const s=await fixture(page),source={source:{resource_id:'exact-source',revision_id:'r2',digest:'c'.repeat(64)},name:scenario.name,periods:['2026-08','2026-09'],sourceSchema:scenario.schema,synthetic:true};
 s.title=scenario.goal;s.messages=[{message_id:'original',content:scenario.goal,disposition:'GOAL_RECORDED'}];
 s.journal={version:1,state:{key:'goal-preservation',question:scenario.goal,phase:'CLARIFY',understandingProtocol:3,userMessageId:'original',messages:[{id:'user:original',text:scenario.goal}],sources:[source],log:[]}};
 let calls=0;
 await page.route('**/draft-assistance/invocations',route=>{calls++;const body=route.request().postDataJSON(),input=JSON.parse(body.content);expect(input.messages[0].text).toBe(scenario.goal);expect(input.messages.at(-1).text).toBe('使用系统现有的'+scenario.name+'作为资料。继续按原问题和已确认的要求处理。');expect(s.journal.state?.question).toBe(scenario.goal);expect(s.journal.state?.source).toEqual(source);return route.fulfill({json:{result:{invocationId:'clarify',state:'SUCCEEDED',resultKind:'NEEDS_CLARIFICATION',clarificationQuestion:'结果需要包含原文位置吗？',conversationDelivery:{state:'SAVED'}}}})});
 await page.goto('/work?conversation=new');await page.getByRole('button',{name:'使用2026-08、2026-09交付测试资料',exact:true}).click();
 await expect(page.getByRole('heading',{name:'有一点需要确认',exact:true})).toBeVisible();expect(calls).toBe(1);expect(s.messages[0].content).toBe(scenario.goal);expect(s.messages).toHaveLength(2);
 await page.reload();await expect(page.getByLabel('补充说明',{exact:true})).toBeVisible();expect(calls).toBe(1);
});

for(const mismatch of [false,true])test(`saved journey enables its exact existing work without relinking: mismatch=${mismatch}`,async({page})=>{
 const s=await fixture(page),digest='a'.repeat(64),ref={resource_id:'p',revision_id:'1',digest:'b'.repeat(64)};let writes=0;
 page.on('request',r=>{if(r.method()!=='GET'&&r.url().includes('/api/'))writes++});
 s.journal={version:2,state:{key:'saved',question:prompt,phase:'RUNNING',execution:digest,problem:{business_problem_id:'p',revision_id:'1',digest:ref.digest},messages:[],log:[]}};
 await page.route('**/api/workbench/v1/conversations/new',r=>r.fulfill({json:{result:{conversation:{conversation_id:'new',title:prompt,version:1},messages:[],links:[{link_id:'existing',title:'已保存分析',readable:true,target:{problemId:'p',revisionId:mismatch?'other':'1',problemDigest:ref.digest}}]}}}));
 await page.route('**/api/workbench/v1/prepared-executions/**',r=>r.fulfill({json:{result:r.request().url().endsWith('/native-progress')?{steps:[],questions:[],modelInFlight:false}:{digest,executionStarted:true,preparation:{plan_id:'plan',plan_version:1,source_snapshot:ref,semantics:{title:'已保存分析',target:{problem:ref},tasks:[]},participants:[]},progress:{state:'SUCCEEDED',version:2,tasks:[]},admission:{state:'ADMITTED'},resourceUses:[],artifacts:[],events:[],outcome:null}}}));
 await page.goto('/work?conversation=new');await expect(page.getByText('执行状态：SUCCEEDED · 已生成0份产物',{exact:true})).toBeVisible();const tab=page.getByRole('button',{name:'当前工作',exact:true});
 if(mismatch)await expect(tab).toBeDisabled();else{await expect(tab).toBeEnabled();await tab.click();await expect(page.locator('.private-work')).toContainText('已保存分析');await expect(page.locator('.conversation-journey')).toBeHidden();await page.getByRole('button',{name:'会话消息',exact:true}).click();await expect(page.locator('.conversation-journey')).toBeVisible();await expect(page.locator('.private-work')).toHaveCount(0);await expect(page.getByText('已关联问题，尚未关联精确执行。',{exact:false})).toHaveCount(0)}
 expect(writes).toBe(0);expect(s.modelCalls).toBe(0);
});

for(const approvalChanged of [false,true])test('unknown planning needs independent approval and explicit original-conversation continuation; reload never dispatches '+approvalChanged,async({page})=>{
 const s=await fixture(page);let prepares=0,calls=0,approved=false,attempts=0;
 s.journal={version:3,state:{key:'k',question:'检查上线交接说明是否完整',phase:'PLAN',pending:'planning',error:'Error: 原结果待核实',messages:[{id:'user:q',text:'检查上线交接说明是否完整'}],log:['原问题已保存'],problem:{business_problem_id:'original-problem'}}};
 const old={invocation:{target:{invocation_id:'old'},request:{idempotency_key:'k:planning'}},result:{technical_status:'OUTCOME_UNKNOWN',kind:null}};
 await page.route('**/planning-v2/requests/**/read-only',route=>route.fulfill({json:{result:withCurrentWorkForRoute(route.request().url(),old,'human:development-admin')}}));
 await page.route('**/planning-v2/recoveries/for-invocation/old?**',route=>route.fulfill({json:{result:{state:prepares?(approved?'AUTHORIZED':'AUTHORIZATION_PENDING'):'NOT_REQUESTED',original_outcome:'OUTCOME_UNKNOWN',recovery_id:prepares?'recovery-1':undefined,new_request_key:'fresh'}}}));
 await page.route('**/planning-v2/recoveries',route=>{prepares++;expect(route.request().postDataJSON().conversation_id).toBe('new');return route.fulfill({json:{result:{state:'AUTHORIZATION_PENDING',original_outcome:'OUTCOME_UNKNOWN',recovery_id:'recovery-1'}}})});
 await page.route('**/planning-v2/recoveries/recovery-1/continue',route=>{if(approvalChanged&&++attempts===1){approved=false;return route.fulfill({json:{result:{invocation:{target:{invocation_id:'fresh'},request:{idempotency_key:'fresh'}},result:{technical_status:'AUTHORIZATION_PENDING',kind:null}}}})}calls++;return route.fulfill({json:{result:{invocation:{target:{invocation_id:'fresh'},request:{idempotency_key:'fresh'}},result:{technical_status:'SUCCEEDED',kind:'NEEDS_CLARIFICATION',questions:['需要检查哪个上线环境？']}}}})});
 await page.goto('/work?conversation=new');await expect(page.getByRole('button',{name:'申请继续原问题'})).toBeVisible();expect(calls).toBe(0);expect(prepares).toBe(0);
 await page.reload();await page.getByRole('button',{name:'申请继续原问题'}).click();await expect(page.getByRole('region',{name:'继续原问题'}).getByText('恢复申请已提交，等待核对；当前无需操作。')).toBeVisible();expect(prepares).toBe(1);expect(calls).toBe(0);
 approved=true;await page.reload();await expect(page.getByRole('button',{name:'继续原问题',exact:true})).toBeVisible();expect(calls).toBe(0);
 await page.getByRole('button',{name:'继续原问题',exact:true}).click();if(approvalChanged){await expect(page.getByRole('region',{name:'继续原问题'}).getByText('恢复申请已提交，等待核对；当前无需操作。')).toBeVisible();expect(calls).toBe(0);expect(s.journal.state?.planning).toBeUndefined();approved=true;await page.getByRole('button',{name:'读取处理进展'}).click();await page.getByRole('button',{name:'继续原问题',exact:true}).click();}await expect(page.getByText('需要检查哪个上线环境？',{exact:true}).first()).toBeVisible();expect(calls).toBe(1);expect(s.journal.state?.phase).toBe('PLANNING_CLARIFY');expect((s.journal.state?.problem as {business_problem_id:string}).business_problem_id).toBe('original-problem');
 await page.reload();await expect(page.getByText('需要检查哪个上线环境？',{exact:true}).first()).toBeVisible();expect(calls).toBe(1);expect(prepares).toBe(1);
});

for(const mode of ['clarification','cycle','fresh-recovery'])test('planning recovery reads the current pending key rather than historical success: '+mode,async({page})=>{
 const s=await fixture(page),reads:string[]=[];
 const currentKey=mode==='clarification'?'k:planning:clarification:1':mode==='cycle'?'k:planning:1':'recovery:exact-fresh';
 s.journal={version:8,state:{key:'k',phase:'PLAN',pending:'planning',error:'Error: 当前结果待核实',question:prompt,messages:[{id:'user:q',text:prompt}],log:[],planningReply:mode==='clarification'?1:undefined,cycle:mode==='cycle'?1:undefined,planningRequestKey:mode==='fresh-recovery'?currentKey:undefined,planning:{invocation:{target:{invocation_id:'previous-success'},request:{idempotency_key:'k:planning'}},result:{technical_status:'SUCCEEDED',kind:'NEEDS_CLARIFICATION',questions:['原追问']}}}};
 await page.route('**/planning-v2/requests/**/read-only',route=>{const key=decodeURIComponent(new URL(route.request().url()).pathname.split('/requests/')[1].split('/read-only')[0]);reads.push(key);return route.fulfill({json:{result:{invocation:{target:{invocation_id:'current-unknown'},request:{idempotency_key:key}},result:{technical_status:key===currentKey?'OUTCOME_UNKNOWN':'SUCCEEDED',kind:null}}}})});
 await page.route('**/planning-v2/recoveries/for-invocation/current-unknown?**',route=>route.fulfill({json:{result:{state:'NOT_REQUESTED',original_outcome:'OUTCOME_UNKNOWN'}}}));
 await page.goto('/work?conversation=new');await expect(page.getByRole('button',{name:'申请继续原问题'})).toBeVisible();await page.reload();await expect(page.getByRole('button',{name:'申请继续原问题'})).toBeVisible();expect(reads.length).toBeGreaterThanOrEqual(2);expect(new Set(reads)).toEqual(new Set([currentKey]));expect(s.modelCalls).toBe(0);
});

test('recovery waiting is primary in conversation and rail; observation refresh is GET only',async({page},testInfo)=>{
 const s=await fixture(page);let state='AUTHORIZATION_PENDING',reads=0,writes=0;
 s.journal={version:7,state:{key:'k',phase:'PLAN',pending:'planning',error:'Error: 流式连接中断，结果尚待核实；不会自动重发原请求。',question:prompt,messages:[{id:'user:q',text:prompt}],log:['原问题已保存']}};
 const original=JSON.stringify(s.journal);
 page.on('request',r=>{if(r.method()!=='GET'&&r.url().includes('/api/'))writes++});
 await page.route('**/planning-v2/requests/**/read-only',r=>r.fulfill({json:{result:{invocation:{target:{invocation_id:'old'},request:{idempotency_key:'k:planning'}},result:{technical_status:'OUTCOME_UNKNOWN',kind:null}}}}));
 await page.route('**/planning-v2/recoveries/for-invocation/old?**',r=>{reads++;return r.fulfill({json:{result:{state,original_outcome:'OUTCOME_UNKNOWN',recovery_id:'recovery',new_request_key:'fresh'}}})});
 await page.goto('/work?conversation=new');
 await expect(page.getByRole('heading',{name:'恢复申请已提交，等待核对',exact:true})).toBeVisible();
 await expect(page.getByRole('region',{name:'全流程进展'})).toContainText('当前无需操作');
 await expect(page.getByRole('region',{name:'继续原问题'})).toContainText('等待核对；当前无需操作');
 await expect(page.getByRole('alert')).toHaveCount(0);
 await expect(page.getByText(s.journal.state!.error as string,{exact:true})).toBeHidden();
 await page.screenshot({path:testInfo.outputPath('recovery-waiting.png'),fullPage:true});
 state='AUTHORIZED';await expect(page.getByRole('button',{name:'继续原问题',exact:true})).toBeVisible({timeout:10000});
 await expect(page.getByRole('region',{name:'全流程进展'})).toContainText('尚未自动执行');
 expect(reads).toBeGreaterThan(1);expect(writes).toBe(0);expect(s.modelCalls).toBe(0);expect(JSON.stringify(s.journal)).toBe(original);
 await page.screenshot({path:testInfo.outputPath('recovery-authorized.png'),fullPage:true});
 await page.getByText('上次处理详情与错误记录',{exact:true}).click();await expect(page.getByText(s.journal.state!.error as string,{exact:true})).toBeVisible();
});

for(const delayedFailure of [false,true])test('late recovery observation cannot replace explicit continuation progress '+delayedFailure,async({page})=>{
 const s=await fixture(page);let reads=0,posts=0;let releaseRead!:()=>void,releaseContinue!:()=>void;
 const heldRead=new Promise<void>(r=>{releaseRead=r}),heldContinue=new Promise<void>(r=>{releaseContinue=r});
 s.journal={version:7,state:{key:'k',phase:'PLAN',pending:'planning',error:'Error: 原结果待核实',question:prompt,messages:[{id:'user:q',text:prompt}],log:[]}};
 await page.route('**/planning-v2/requests/**/read-only',r=>r.fulfill({json:{result:{invocation:{target:{invocation_id:'old'},request:{idempotency_key:'k:planning'}},result:{technical_status:'OUTCOME_UNKNOWN',kind:null}}}}));
 await page.route('**/planning-v2/recoveries/for-invocation/old?**',async r=>{const n=++reads;if(n===2){await heldRead;if(delayedFailure)return r.abort();}return r.fulfill({json:{result:{state:n<=2?'AUTHORIZATION_PENDING':'AUTHORIZED',original_outcome:'OUTCOME_UNKNOWN',recovery_id:'recovery',new_request_key:'fresh'}}})});
 await page.route('**/planning-v2/recoveries/recovery/continue',async r=>{posts++;await heldContinue;return r.fulfill({json:{result:{invocation:{target:{invocation_id:'fresh'},request:{idempotency_key:'fresh'}},result:{technical_status:'SUCCEEDED',kind:'NEEDS_CLARIFICATION',questions:['需要哪个环境？']}}}})});
 try{
  await page.goto('/work?conversation=new');await expect.poll(()=>reads,{timeout:10000}).toBe(2);
  await page.getByRole('button',{name:'读取处理进展'}).click();await expect(page.getByRole('button',{name:'继续原问题',exact:true})).toBeVisible();
  await page.getByRole('button',{name:'继续原问题',exact:true}).click();await expect.poll(()=>posts).toBe(1);
  await expect(page.getByRole('heading',{name:'正在继续原问题',exact:true})).toBeVisible();
  const delivered=page.waitForEvent(delayedFailure?'requestfailed':'requestfinished',r=>r.url().includes('/recoveries/for-invocation/old'));
  releaseRead();await delivered;
  await expect(page.getByRole('region',{name:'全流程进展'})).toContainText('正在处理恢复请求');
  await expect(page.getByRole('heading',{name:'正在继续原问题',exact:true})).toBeVisible();
  expect(posts).toBe(1);expect(s.modelCalls).toBe(0);
  releaseContinue();await expect(page.getByText('需要哪个环境？',{exact:true}).first()).toBeVisible();expect(posts).toBe(1);
 }finally{releaseRead();releaseContinue()}
});

for(const mode of ['existing','absent','race','denied','other404','mismatch','post-lost'])test('original execute recovery reads before continuing: '+mode,async({page})=>{
 const s=await fixture(page),digest='b'.repeat(64),preparation='c'.repeat(64);
 s.journal={version:8,state:{key:'original-question',question:prompt,phase:'EXECUTE',pending:'execute',error:'Error: GRANT_REQUEST_NOT_FOUND',messages:[{id:'user:q',text:prompt}],log:[],confirmation:{digest,plan:{plan_id:'original-plan',version:2}}}};
 let reads=0,posts=0;
 const receipt={sourcePlanId:'original-plan',sourcePlanVersion:2,sourcePlanDigest:digest,subject:'human:development-admin',preparationDigest:preparation,executionStarted:true};
 await page.route('**/planning-v2/original-plan/readonly-continuation*',route=>{
  if(route.request().method()==='POST'){
   posts++;expect(route.request().postDataJSON()).toEqual({version:2});
   if(mode==='post-lost')return route.fulfill({status:503,json:{reasonCode:'RESPONSE_LOST'}});
   return route.fulfill({json:{result:{receipt}}});
  }
  reads++;
  if(mode==='denied'||mode==='other404')return route.fulfill({status:mode==='denied'?403:404,json:{reasonCode:'GRANT_REQUEST_NOT_FOUND'}});
  if(mode==='absent'||mode==='post-lost'||(mode==='race'&&reads===1))return route.fulfill({status:404,json:{reasonCode:'READONLY_CONTINUATION_NOT_FOUND'}});
  return route.fulfill({json:{result:{receipt:mode==='mismatch'?{...receipt,sourcePlanDigest:'f'.repeat(64)}:receipt}}});
 });
 await page.route('**/prepared-executions/**',route=>route.fulfill({status:404,json:{reasonCode:'ISOLATED_EXECUTION_VIEW_NOT_PROVIDED'}}));
 await page.goto('/work?conversation=new');await expect(page.getByRole('button',{name:'核对执行状态',exact:true})).toBeVisible();
 await page.reload();await expect(page.getByRole('button',{name:'核对执行状态',exact:true})).toBeVisible();expect(posts).toBe(0);expect(reads).toBe(0);
 await page.getByRole('button',{name:'核对执行状态',exact:true}).click();
 if(['absent','race','post-lost'].includes(mode)){
  await expect(page.getByRole('button',{name:'继续原方案执行',exact:true})).toBeVisible();expect(posts).toBe(0);expect(s.journal.version).toBe(8);
  await page.getByRole('button',{name:'继续原方案执行',exact:true}).click();
  if(mode==='post-lost'){
   await expect(page.getByText('Error: RESPONSE_LOST',{exact:true})).toBeVisible();expect(s.journal.version).toBe(8);expect(s.journal.state?.pending).toBe('execute');
   await page.reload();await expect(page.getByRole('button',{name:'核对执行状态',exact:true})).toBeVisible();await expect(page.getByRole('button',{name:'继续原方案执行',exact:true})).toHaveCount(0);expect(posts).toBe(1);
  }else{await expect.poll(()=>s.journal.state?.phase).toBe('RUNNING');expect(posts).toBe(mode==='race'?0:1);expect(reads).toBe(2);}
 }else if(mode==='existing'){
  await expect.poll(()=>s.journal.state?.phase).toBe('RUNNING');expect(s.journal.state?.execution).toBe(preparation);expect(posts).toBe(0);
 }else{
  await expect(page.getByText('Error: '+(mode==='mismatch'?'READONLY_CONTINUATION_CONTEXT_MISMATCH':'GRANT_REQUEST_NOT_FOUND'),{exact:true})).toBeVisible();await expect(page.getByRole('button',{name:'继续原方案执行',exact:true})).toHaveCount(0);expect(s.journal.version).toBe(8);expect(posts).toBe(0);
 }
 expect(s.modelCalls).toBe(0);
});

 test('saved NEEDS_DATA source failure recovers by read only in the original conversation',async({page})=>{
  const s=await fixture(page);s.journal={version:5,state:{key:'saved',phase:'UNDERSTAND',pending:'source-discovery',error:'Error: 规划服务未能完成此操作 AUTHORIZATION_NOT_FOUND',understandingProtocol:3,userMessageId:'original',question:prompt,messages:[{id:'user:original',text:prompt}],log:[],draft:{invocationId:'completed',state:'SUCCEEDED',resultKind:'NEEDS_DATA',conversationDelivery:{state:'SAVED'}}}};
  let reads=0;await page.route('**/conversations/new/sources',route=>{reads++;return route.fulfill({json:{result:{items:[]}}})});
  await page.setViewportSize({width:1440,height:1000});await page.goto('/work?conversation=new');await expect(page.getByRole('button',{name:'重新读取可用资料'})).toBeVisible();await expect(page.locator('#source-reply')).toBeVisible();await page.screenshot({path:test.info().outputPath('source-recovery-1440.png'),fullPage:true});
  await page.reload();await expect(page.getByRole('button',{name:'重新读取可用资料'})).toBeVisible();expect(s.modelCalls).toBe(0);
  await page.getByRole('button',{name:'重新读取可用资料'}).click();await expect.poll(()=>s.journal.state?.phase).toBe('CLARIFY');expect(reads).toBe(1);expect(s.modelCalls).toBe(0);expect(s.journal.state?.userMessageId).toBe('original');expect(s.journal.state?.draft).toMatchObject({invocationId:'completed',state:'SUCCEEDED'});
 });

test('initial question cites the server saved message identity and refresh never substitutes an optimistic id',async({page})=>{
 const s=await fixture(page),savedId='6afb547e-0ddb-40a5-b4e2-dffed962d08e';let calls=0;
 await page.route('**/draft-assistance/capabilities',route=>route.fulfill({json:{result:{conversationUnderstanding:true}}}));
 await page.route('**/conversations/new/messages',async route=>{const body=route.request().postDataJSON();s.messages.push({message_id:savedId,author_id:'human:development-admin',content:body.content,disposition:'GOAL_RECORDED'});return route.fulfill({json:{result:{identity:savedId}}})});
 await page.route('**/draft-assistance/invocations',async route=>{calls++;const body=route.request().postDataJSON(),content=JSON.parse(body.content);expect(body.conversationMessageId).toBe(savedId);expect(content.messages[0]).toEqual({id:'user:'+savedId,text:prompt});return route.fulfill({json:{result:{invocationId:'actual-primary',contextId:'actual-context',turnId:'actual-turn',turnVersion:1,state:'SUCCEEDED',resultKind:'NEEDS_CLARIFICATION',clarificationQuestion:'请确认检查范围',draft:null,conversationDelivery:{state:'SAVED',messageId:'answer'}}}})});
 await page.goto('/work');await page.locator('#private-input').fill(prompt);await page.getByRole('button',{name:'发送',exact:true}).click();await expect.poll(()=>s.journal.state?.phase).toBe('CLARIFY');expect(s.journal.state?.userMessageId).toBe(savedId);expect(s.journal.state?.messages).toEqual([{id:'user:'+savedId,text:prompt}]);expect(calls).toBe(1);await page.reload();await expect(page.getByText('请确认检查范围',{exact:true})).toBeVisible();expect(calls).toBe(1);expect(s.journal.state?.messages).toEqual([{id:'user:'+savedId,text:prompt}]);
});

for(const observation of ['READ_UNAVAILABLE','UNVERIFIED'])test(`source ${observation} remains unverified rather than missing tools`,async({page})=>{
 const s=await fixture(page),source={source:{resource_id:'document',revision_id:'7',digest:'d'.repeat(64)},name:'生产交接测试资料',periods:[],sourceSchema:'document-review-source.v1',synthetic:true,businessEligibility:{state:'SOURCE_SCOPE_MATCHED',executionReady:false},assessment:{state:observation,missingOperations:[],limitations:['只读分析']}};
 s.journal={version:2,state:{key:'document',question:'检查交接资料',phase:'CLARIFY',messages:[{id:'user:q',text:'检查交接资料'}],sources:[source],log:[]}};
 await page.goto('/work?conversation=new');await expect(page.getByRole('button',{name:'使用生产交接测试资料'})).toBeDisabled();await expect(page.getByText(/缺少兼容的执行工具/)).toHaveCount(0);await expect(page.getByText(observation==='READ_UNAVAILABLE'?'资料可读取，但当前无法读取所需能力，暂不能核实自动处理条件。':'资料可读取，自动处理能力尚未核实。',{exact:false})).toBeVisible();expect(s.modelCalls).toBe(0);
 await page.reload();await expect(page.getByRole('button',{name:'使用生产交接测试资料'})).toBeDisabled();expect(s.modelCalls).toBe(0);
});

for(const mode of ['saved-absent','saved-unknown','live-absent'] as const)test(`execution binding preparation ${mode} preserves evidence without retry`,async({page},testInfo)=>{
 const s=await fixture(page),digest='b'.repeat(64);let reads=0,posts=0;
 const oldLog='资源核验完成，正在执行分析并生成结果。';
 s.journal={version:8,state:{key:'binding-case',question:prompt,phase:mode==='live-absent'?'RESOURCES':'EXECUTE',pending:mode==='live-absent'?undefined:'execute',error:mode==='live-absent'?undefined:'Error: ONTOLOGY_EXECUTOR_BINDING_MISMATCH',messages:[{id:'user:q',text:prompt}],log:mode==='live-absent'?[]:[oldLog],confirmation:{digest,plan:{plan_id:'binding-plan',version:2}},draft:{state:'SUCCEEDED',draft:{description:'已保存的检查目标'}}}};
 await page.route('**/planning-v2/binding-plan/resource-preparation',route=>route.fulfill({json:{result:{state:'READY',resources:[]}}}));
 await page.route('**/planning-v2/binding-plan/readonly-continuation*',route=>{
  if(route.request().method()==='POST'){posts++;return route.fulfill({status:409,json:{reasonCode:'ONTOLOGY_EXECUTOR_BINDING_MISMATCH'}})}
  reads++;return route.fulfill({status:mode==='saved-unknown'?403:404,json:{reasonCode:mode==='saved-unknown'?'ACCESS_DENIED':'READONLY_CONTINUATION_NOT_FOUND'}});
 });
 await page.goto('/work?conversation=new');await expect(page.getByRole('heading',{name:'执行准备暂停',exact:true})).toBeVisible();await expect.poll(()=>reads).toBe(1);
 const alert=page.getByRole('alert').filter({hasText:'暂不需要补充资料'});await expect(alert).toBeVisible();
 const before=await alert.evaluate(node=>Boolean(node.compareDocumentPosition(Array.from(document.querySelectorAll('summary')).find(item=>item.textContent==='查看已完成的办理记录')!)&Node.DOCUMENT_POSITION_FOLLOWING));expect(before).toBe(true);
 const stages=page.getByRole('list',{name:'暂停的办理阶段'});await expect(stages.locator('[data-state=done]')).toHaveCount(2);await expect(stages.locator('[aria-current]')).toHaveCount(0);await expect(stages.locator('[data-state=current]')).toHaveCount(0);const paused=stages.locator('[data-state=paused]');await expect(paused).toHaveCount(1);await expect(paused).toHaveText('3准备资源 · 暂停');await expect(paused).toBeVisible();if(mode==='saved-unknown'){await expect(stages).not.toContainText('尚未开始');await expect(stages).toContainText('执行检查 · 待核实')}else await expect(stages).toContainText('执行检查 · 尚未开始');
 if(mode==='saved-unknown'){await expect(alert).toContainText('是否已经启动尚待确认');await expect(alert).not.toContainText('检查尚未开始')}
 else await expect(alert).toContainText('检查尚未开始');
 if(mode==='saved-absent')await page.screenshot({path:testInfo.outputPath('execution-preparation-paused.png'),fullPage:true});
 await expect(page.getByText('Error: ONTOLOGY_EXECUTOR_BINDING_MISMATCH',{exact:true})).toBeHidden();await alert.getByText('技术详情',{exact:true}).click();await expect(alert.getByText('Error: ONTOLOGY_EXECUTOR_BINDING_MISMATCH',{exact:true})).toBeVisible();
 await page.getByText('查看已完成的办理记录',{exact:true}).click();await expect(page.getByText(oldLog,{exact:true})).toHaveCount(0);await expect(page.getByText('资源核验完成，正在核对执行启动条件。',{exact:true})).toBeVisible();
 if(mode!=='live-absent')expect(s.journal.state?.log).toEqual([oldLog]);
 expect(posts).toBe(mode==='live-absent'?1:0);expect(s.modelCalls).toBe(0);
 await page.reload();await expect.poll(()=>reads).toBe(2);await expect(page.getByRole('heading',{name:'执行准备暂停',exact:true})).toBeVisible();expect(posts).toBe(mode==='live-absent'?1:0);expect(s.modelCalls).toBe(0);
});

test('execution preparation receipt wording follows returned receipt only',async()=>{
 const {executionPreparationFeedback,executionReceiptLog}=await import('../../src/problems/executionPreparationFeedback');
 expect(executionReceiptLog(true)).toContain('启动回执已返回');expect(executionReceiptLog(false)).not.toContain('启动回执');
 expect(executionPreparationFeedback('RUNNING','ONTOLOGY_EXECUTOR_BINDING_MISMATCH',true)).toBeUndefined();
 expect(executionPreparationFeedback('EXECUTE','NETWORK_UNKNOWN',false,true)).toBeUndefined();
 expect(executionPreparationFeedback('EXECUTE','ONTOLOGY_EXECUTOR_BINDING_MISMATCH',false)?.detail).not.toContain('检查尚未开始');
});

test('original saved execution waits for exact READ renewal without business replay',async({page})=>{
 const s=await fixture(page);const keys:string[]=[],business:string[]=[];let histories=0;
 s.journal={version:4,state:{key:'saved-read-work',question:prompt,phase:'EXECUTE',pending:'execute',error:'Error: ONTOLOGY_EXECUTOR_BINDING_MISMATCH',messages:[{id:'user:q',text:prompt}],log:[],problem:{business_problem_id:'p'},confirmation:{digest:'b'.repeat(64),plan:{plan_id:'saved-plan',version:2}}}};
 await page.route('**/api/workbench/v1/conversations/capabilities',route=>route.fulfill({json:{result:{enabled:true,historyReadPreparation:true}}}));
 await page.route('**/api/workbench/v1/test-resource-access/**',async route=>{
  if(route.request().method()==='GET')return route.fulfill({json:{result:{available:true,policyDigest:'a'.repeat(64)}}});
  keys.push(route.request().postDataJSON().idempotencyKey);
  return route.fulfill({json:{result:{policyDigest:'a'.repeat(64),items:[{state:keys.length===1?'EXPIRED':'APPROVED'}]}}});
 });
 await page.route('**/api/workbench/v1/conversations/new/history-access',async route=>{histories++;expect(new Set(keys).size).toBe(2);return route.fulfill({json:{result:{available:true,items:[{state:'EFFECTIVE'}]}}})});
 await page.route('**/api/workbench/v1/planning-v2/saved-plan/readonly-continuation**',route=>{if(route.request().method()!=='GET')business.push('START');return route.fulfill({status:403,json:{reasonCode:'ACCESS_DENIED'}})});
 await page.route('**/draft-assistance/invocations',route=>{business.push('MODEL');return route.abort()});
 await page.goto('/work?conversation=new');
 await expect(page.getByRole('heading',{name:'执行准备暂停',exact:true})).toBeVisible();
 expect(new Set(keys).size).toBe(2);expect(histories).toBeGreaterThan(0);expect(business).toEqual([]);expect(s.modelCalls).toBe(0);
 await expect(page.getByRole('button',{name:'继续原方案执行'})).toHaveCount(0);
 expect(s.messages).toHaveLength(0);expect(s.journal.version).toBe(4);
});

for(const mode of ['unrelated-denied','unrelated-revoked','preparation-unknown','required-denied'])test(`inventory is not exact work admission: ${mode}`,async({page})=>{
 const s=await fixture(page),digest='b'.repeat(64),keys:string[]=[];let reads=0,posts=0;
 s.journal={version:8,state:{key:'original-question',question:prompt,phase:'EXECUTE',pending:'execute',error:'Error: GRANT_REQUEST_NOT_FOUND',messages:[{id:'user:q',text:prompt}],log:[],confirmation:{digest,plan:{plan_id:'original-plan',version:2}}}};
 await page.route('**/test-resource-access/**',route=>{
  if(route.request().method()==='GET')return route.fulfill({json:{result:{available:true,policyDigest:'a'.repeat(64)}}});
  keys.push(route.request().postDataJSON().idempotencyKey);
  if(mode==='preparation-unknown')return route.abort();
  return route.fulfill({json:{result:{policyDigest:'a'.repeat(64),items:[{state:'EFFECTIVE'},{state:mode==='unrelated-revoked'?'REVOKED':'DENIED'}]}}});
 });
 await page.route('**/planning-v2/original-plan/readonly-continuation*',route=>{
  if(route.request().method()==='POST'){posts++;expect(route.request().postDataJSON()).toEqual({version:2});return route.fulfill({json:{result:{receipt:{sourcePlanId:'original-plan',sourcePlanVersion:2,sourcePlanDigest:digest,subject:'human:development-admin',preparationDigest:'c'.repeat(64),executionStarted:true}}}})}
  reads++;if(mode==='required-denied'&&reads>1)return route.fulfill({status:403,json:{reasonCode:'OWNED_BUSINESS_READ_DENIED'}});
  return route.fulfill({status:404,json:{reasonCode:'READONLY_CONTINUATION_NOT_FOUND'}});
 });
 await page.route('**/prepared-executions/**',route=>route.fulfill({status:404,json:{reasonCode:'ISOLATED_EXECUTION_VIEW_NOT_PROVIDED'}}));
 await page.goto('/work?conversation=new');await page.getByRole('button',{name:'核对执行状态',exact:true}).click();
 await expect(page.getByRole('button',{name:'继续原方案执行',exact:true})).toBeVisible();expect(posts).toBe(0);
 await page.getByRole('button',{name:'继续原方案执行',exact:true}).click();
 if(mode==='required-denied'){await expect(page.getByText('Error: OWNED_BUSINESS_READ_DENIED',{exact:true})).toBeVisible();expect(posts).toBe(0);expect(s.journal.version).toBe(8)}
 else{await expect.poll(()=>s.journal.state?.phase).toBe('RUNNING');expect(posts).toBe(1)}
 expect(reads).toBe(2);expect(new Set(keys).size).toBe(1);expect(s.modelCalls).toBe(0);expect(s.messages).toHaveLength(0);
});
