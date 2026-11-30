import {test,expect,type Page} from '@playwright/test';
async function setup(page:Page){
 const s={calls:[] as string[],deny:false,detail:0};
 await page.route('**/api/workbench/**',async route=>{
  const r=route.request(),u=new URL(r.url()),p=u.pathname;s.calls.push(p+u.search);
  if(r.method()!=='GET')return route.abort();
  if(p.endsWith('/session'))return route.fulfill({json:{schemaVersion:'workbench-session.v1',principal:{principalId:'human:alice',tenantId:'fixture',securityDomain:'isolated'},session:{expiresAt:'2099-01-01'},csrfToken:'test'}});
  if(p.endsWith('/conversations/capabilities'))return route.fulfill({json:{result:{enabled:true}}});
  if(p.endsWith('/current-work')){const n=u.searchParams.get('cursor')?'2':'1';return route.fulfill({json:{result:{schemaVersion:'current-work-directory.v1',acceptanceCoverage:'CURRENT_PAGE_ONLY',scopeFilter:'visible',subject:'human:alice',tenantId:'fixture',securityDomain:'isolated',complete:true,total:2,counts:{completed:2},items:[{workflowRunId:'run'+n,preparationDigest:n.repeat(64),title:'成果'+n,createdAt:'2026-11-30T01:00:00Z',artifactCount:4,businessResolution:null,originConversationId:'chat'+n,originVerified:true,deliveryAcceptanceStatus:'ACCEPTED'}],nextCursor:n==='1'?'next':null}}})}
  if(p.includes('/prepared-executions/')){s.detail++;return route.fulfill({status:503,json:{reasonCode:'DETAIL_UNAVAILABLE'}})}
  if(p.endsWith('/planning-v2/usage'))return route.fulfill(s.deny?{status:404,json:{reasonCode:'AUTHORIZATION_NOT_FOUND'}}:{json:{result:{schemaVersion:'provider-usage-directory.v1',subject:'human:alice',tenantId:'fixture',securityDomain:'isolated',ledgerId:'server-ledger',scope:'CONFIGURED_LEDGER',providerInvoice:'NOT_VERIFIED',totals:{reserved:2,settled:1,retained:1,settled_microusd:7,retained_microusd:20},items:[{reservation_id:'r1',invocation_id:'i1',created_at:'2026-11-30T01:00:00Z',status:'PENDING_RECONCILIATION',actual_cost_microusd:null,worst_case_cost_microusd:20,input_tokens:null,output_tokens:null}],nextCursor:null}}});
  return route.fulfill({status:404,json:{reasonCode:'NOT_FOUND'}});
 });return s;
}
test('outcomes reads only selected page and preserves page on return',async({page})=>{
 const s=await setup(page);await page.goto('/outcomes?filter=stage');await expect(page.getByRole('heading',{name:'成果1',exact:true})).toBeVisible();expect(s.calls.filter(x=>x.includes('/current-work?'))).toHaveLength(1);expect(s.detail).toBe(0);
 await page.getByRole('button',{name:'下一页',exact:true}).click();await expect(page.getByRole('heading',{name:'成果2',exact:true})).toBeVisible();expect(s.detail).toBe(0);
 await page.getByRole('button',{name:'阅读成果与依据'}).click();await expect(page.getByRole('heading',{name:'当前无法读取这项工作'})).toBeVisible();await page.getByRole('button',{name:'返回成果与记录'}).click();await expect(page.getByRole('heading',{name:'成果2',exact:true})).toBeVisible();await expect(page.getByRole('button',{name:'阅读成果与依据'})).toBeFocused();expect(s.calls.some(x=>x.includes('history-access'))).toBe(false);
});
test('cost aggregation is independent and never scans conversations',async({page})=>{
 const s=await setup(page);await page.goto('/usage');await expect(page.getByRole('region',{name:'账本计量统计'})).toBeVisible();await expect(page.getByText('原预留保留，结果待核实')).toBeVisible();expect(s.calls.some(x=>/\/conversations\/(?!capabilities$)[^/]+$/.test(x))).toBe(false);await page.getByRole('button',{name:'查看原计量'}).click();await expect(page.getByText('预留保留；不能认定远端未处理或零费用。')).toBeVisible();
});
test('cost denial discloses no amounts and tasks remain reachable',async({page})=>{
 const s=await setup(page);s.deny=true;await page.goto('/usage');await expect(page.getByRole('alert')).toContainText('不影响查看任务');await expect(page.getByRole('region',{name:'账本计量统计'})).toHaveCount(0);await expect(page.getByText(/USD/)).toHaveCount(0);await page.getByRole('link',{name:'返回我的任务'}).click();await expect(page.getByRole('button',{name:'查看任务'})).toHaveCount(1);
});

test('task detail renders original report and preserves list query on return',async({page})=>{
 const s=await setup(page);
 const {readFileSync}=await import('node:fs');
 const report=JSON.parse(readFileSync(new URL('../e2e/fixtures/delivery-report324.json',import.meta.url),'utf8'));
 const plan=JSON.parse(readFileSync(new URL('../e2e/fixtures/delivery-plan.json',import.meta.url),'utf8'));
 const digest='1'.repeat(64),source=report.sourceSnapshot;
 await page.route('**/api/workbench/v1/prepared-executions/'+digest,route=>{s.detail++;return route.fulfill({json:{result:{digest,workflowRunId:'run1',executionStarted:true,preparation:{plan_id:'plan1',plan_version:4,source_snapshot:source,semantics:{...plan.semantics,title:'交付分析',target:{problem:{resource_id:'p1',revision_id:'r1',digest:'a'.repeat(64)}}},participants:plan.semantics.tasks.map((t:{task_id:string;operation:string})=>({task_id:t.task_id,instance_id:'worker',assignment_id:'assignment',definition:source,skill:{reference:source,operation:t.operation},profile:source}))},progress:{state:'SUCCEEDED',version:1,tasks:plan.semantics.tasks.map((t:{task_id:string})=>({task_id:t.task_id,state:'SUCCEEDED',attempt_ordinal:1}))},admission:{state:'ADMITTED'},resourceUses:[],artifacts:[{artifact_id:'a1',task_id:plan.semantics.tasks.at(-1).task_id,digest:'f'.repeat(64),bytes:1000,created_at:'2026-11-30T01:00:00Z',contentAccess:'AUTHORIZED',content:JSON.stringify(report)}],events:[],outcome:{businessResolution:'UNDETERMINED',confirmationId:null,evaluation:{results:[]}}}}})});
 await page.route('**/api/workbench/v1/problems/p1',route=>route.fulfill({json:{result:{problem:{business_problem_id:'p1'},revisions:[{business_problem_id:'p1',revision_id:'r1',digest:'a'.repeat(64),title:'成果1',description:'固定范围'}]}}}));
 await page.route('**/api/workbench/v1/conversations/chat1/work-links',route=>route.fulfill({json:{result:{conversation:{conversation_id:'chat1',version:1},links:[{readable:true,target:{problemId:'p1',executionDigest:digest}}]}}}));
 await page.route('**/api/workbench/v1/conversations/chat1/journey',route=>route.fulfill({json:{result:{state:{execution:digest,problem:{business_problem_id:'p1'}}}}}));
 await page.goto('/tasks?q=成果');await expect(page.getByRole('button',{name:'查看任务',exact:true})).toHaveCount(1);expect(s.detail).toBe(0);
 await page.getByRole('button',{name:'查看任务',exact:true}).click();await expect(page.locator('.px-delivery-summary')).toBeVisible();await expect(page.getByRole('link',{name:'回到原会话',exact:true})).toHaveAttribute('href','/work?conversation=chat1');
 await page.getByRole('button',{name:'返回我的任务',exact:true}).click();await expect(page.getByRole('textbox',{name:'搜索工作'})).toHaveValue('成果');await expect(page.getByRole('button',{name:'查看任务',exact:true})).toBeFocused();expect(s.detail).toBe(1);
});

test('cost refresh after revocation removes previous amounts',async({page})=>{
 const s=await setup(page);await page.goto('/usage');await expect(page.getByRole('region',{name:'账本计量统计'})).toBeVisible();s.deny=true;await page.getByRole('button',{name:'重新读取计量记录'}).click();await expect(page.getByRole('alert')).toBeVisible();await expect(page.getByText(/USD/)).toHaveCount(0);
});
test('accepted outcomes never classify unavailable package as unaccepted or success',async({page})=>{
 await setup(page);await page.route('**/api/workbench/v1/current-work?*',async route=>new URL(route.request().url()).searchParams.has('cursor')?route.fallback():route.fulfill({json:{result:{schemaVersion:'current-work-directory.v1',acceptanceCoverage:'CURRENT_PAGE_ONLY',scopeFilter:'visible',subject:'human:alice',tenantId:'fixture',securityDomain:'isolated',complete:true,total:2,counts:{completed:2},items:[{workflowRunId:'r1',preparationDigest:'1'.repeat(64),title:'待核实包',createdAt:'2026-11-30T01:00:00Z',artifactCount:1,deliveryAcceptanceStatus:'UNAVAILABLE'}],nextCursor:'next'}}}));
 await page.goto('/outcomes');await expect(page.getByText('本页部分接受状态暂不可核实；未列出不代表未接受。')).toBeVisible();await expect(page.getByRole('button',{name:'阅读成果与依据'})).toHaveCount(0);await page.getByRole('button',{name:'下一页',exact:true}).click();await expect(page.getByRole('heading',{name:'成果2',exact:true})).toBeVisible();
});

test('light read pages retain F3 summary presentation',async({page},testInfo)=>{
 await setup(page);await page.setViewportSize({width:1440,height:1000});await page.goto('/outcomes?filter=stage');await expect(page.getByRole('heading',{name:'成果1',exact:true})).toBeVisible();await page.screenshot({path:testInfo.outputPath('outcomes-page.png'),fullPage:true});await page.goto('/usage');await expect(page.getByRole('region',{name:'账本计量统计'})).toBeVisible();await page.screenshot({path:testInfo.outputPath('cost-page.png'),fullPage:true});
});

test('ordinary exact invocation read remains separate from ledger permission',async({page})=>{
 const s=await setup(page);s.deny=true;
 await page.route('**/api/workbench/v1/planning-v2/invocations/known-call/usage',route=>route.fulfill({json:{result:{schemaVersion:'provider-usage-read.v1',reservationId:'known-reservation',providerInvoice:'NOT_VERIFIED',settlement:{status:'PENDING_RECONCILIATION',reservation_retained:true}}}}));
 await page.goto('/usage?invocation=known-call');await expect(page.getByText('未结算预留保留，远端结果待核实')).toBeVisible();expect(s.calls.some(x=>x.includes('/planning-v2/usage?'))).toBe(false);await expect(page.getByRole('region',{name:'账本计量统计'})).toHaveCount(0);
});

test('cost values withdraw at actual idle expiry before the snapshot ceiling',async({page})=>{
 const s=await setup(page);const now=new Date('2026-11-30T00:00:00Z');await page.clock.install({time:now});
 await page.route('**/api/workbench/v1/session',route=>route.fulfill({json:{schemaVersion:'workbench-session.v1',principal:{principalId:'human:alice',tenantId:'fixture',securityDomain:'isolated'},session:{expiresAt:'2026-11-30T00:00:05Z',idleExpiresAt:'2026-11-30T00:00:03Z'},csrfToken:'test'}}));
 await page.goto('/usage');await expect(page.getByRole('region',{name:'账本计量统计'})).toBeVisible();await page.clock.fastForward(3100);await expect(page.getByRole('region',{name:'账本计量统计'})).toHaveCount(0);await expect(page.getByText(/USD/)).toHaveCount(0);expect(s.calls.filter(x=>x.includes('/planning-v2/usage?'))).toHaveLength(1);
});
