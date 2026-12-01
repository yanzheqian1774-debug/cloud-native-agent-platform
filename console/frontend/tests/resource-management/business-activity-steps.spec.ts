import {test,expect,type Page} from '@playwright/test';
const root='/api/workbench/v1/business-processes';
const architecture={domains:[{domain_id:'d1',name:'采购管理',band:'CORE'}],groups:[{group_id:'g1',domain_id:'d1',name:'供应商管理'}]};
const content={name:'到货核验',business_code:'B-1',domain_id:'d1',group_id:'g1',owner_description:'采购经理',purpose:'核对到货与订单',improvement_notes:null,activities:[{activity_id:'a1',name:'核对到货',responsible_role:'仓储专员',inputs:['到货单'],outputs:['差异清单'],completion_conditions:['每项差异有依据'],human_boundary:'采购经理判断例外处理'},{activity_id:'a2',name:'补充凭证',responsible_role:'采购专员',inputs:[],outputs:[],completion_conditions:[],human_boundary:null}],handoffs:[{from_activity_id:'a1',to_activity_id:'a2',event:'NEEDS_INFORMATION',explanation:'缺少凭证时转去补齐',responsible_role:'采购专员'},{from_activity_id:'a2',to_activity_id:'a1',event:'COMPLETED',explanation:'补齐后返回核对',responsible_role:'采购专员'}]};
async function fixture(page:Page){
 const state={writes:[] as string[],reads:[] as string[],denied:false,mismatch:false,empty:false,editorDenied:false,principalId:'human:test',tenantId:'tenant'};
 await page.route('**/api/workbench/**',route=>{
  const url=new URL(route.request().url()),path=url.pathname;state.reads.push(path+url.search);
  if(route.request().method()!=='GET')state.writes.push(path);
  const json=(result:unknown)=>route.fulfill({json:{schemaVersion:'workbench-operation.v1',result}});
  if(path.endsWith('/session'))return route.fulfill({json:{schemaVersion:'workbench-session.v1',principal:{principalId:state.principalId,tenantId:state.tenantId,securityDomain:'domain'},session:{expiresAt:'2099-01-01',idleExpiresAt:'2099-01-01'},csrfToken:'csrf'}});
  if(path===root+'/editor-access')return state.editorDenied?route.fulfill({status:404,json:{reasonCode:'AUTHORIZATION_NOT_FOUND'}}):json({allowed:true,kind:url.searchParams.get('kind'),action:url.searchParams.get('action'),objectId:url.searchParams.get('objectId')});
  if(path===root+'/architecture')return json({objectId:'architecture',revisionId:url.searchParams.get('revision')||'architecture-current',digest:state.mismatch?'b'.repeat(64):'a'.repeat(64),aggregateVersion:2,record:{content:url.searchParams.has('revision')?architecture:state.empty?{domains:[],groups:[]}:{domains:[{...architecture.domains[0],name:'采购管理（当前）'}],groups:architecture.groups}}});
  if(path===root+'/p1')return state.denied?route.fulfill({status:404,json:{reasonCode:'AUTHORIZATION_NOT_FOUND'}}):json({objectId:'p1',revisionId:'r1',digest:'c'.repeat(64),aggregateVersion:1,record:{content,architectureReference:{revisionId:'architecture-v1',digest:'a'.repeat(64)}}});
  if(path===root){const second=!!url.searchParams.get('cursor');return json({items:state.empty?[]:[{processId:second?'p2':'p1',revisionId:second?'r2':'r1',name:second?'合同核对':'到货核验',domainId:'d1',groupId:'g1',ownerDescription:'采购经理',state:'DRAFT',aggregateVersion:1}],nextCursor:second||state.empty?null:'page-two'})}
  return json({items:[],entries:[],rejectedResources:0});
 });
 return state;
}

test('fixed activity steps retain their own resource mapping and old activities stay undefined',async({page})=>{
 const state=await fixture(page);
 const expanded={...content,activities:[{...content.activities[0],support_mode:'AI_ASSISTED',support_summary:'核对规则后由业务人员复核',resources:[{binding_id:'binding-rule',kind:'SKILL',reference:{resource_id:'skill-1',revision_id:'skill-v2',digest:'d'.repeat(64)},purpose:'核对日期字段'}],steps:[{step_id:'s1',name:'读取订单',processing_type:'SYSTEM',summary:'按原订单读取',responsible_role:'采购专员',inputs:['订单'],outputs:['订单字段'],completion_conditions:['字段齐全'],failure_handling:'缺凭证时转补充',failure_handoff_id:'h1',resource_binding_ids:[]},{step_id:'s2',name:'日期核验',processing_type:'RULE',summary:null,responsible_role:'采购专员',inputs:['订单字段'],outputs:['日期差异'],completion_conditions:['日期逐项核验'],failure_handling:null,resource_binding_ids:['binding-rule']}]},content.activities[1]],handoffs:content.handoffs.map((edge,index)=>({...edge,handoff_id:'h'+(index+1)}))};
 await page.route('**/api/workbench/v1/business-processes/p1?revision=*',route=>route.fulfill({json:{schemaVersion:'workbench-operation.v1',result:{objectId:'p1',revisionId:'r1',digest:'c'.repeat(64),aggregateVersion:1,record:{content:expanded,architectureReference:{revisionId:'architecture-v1',digest:'a'.repeat(64)}},referenceDetails:{items:[{kind:'skill',activityId:'a1',bindingId:'binding-rule',reference:expanded.activities[0].resources[0].reference,status:'AVAILABLE',name:'日期核验技能'}],executionAuthorized:false}}}}));
 await page.goto('/business-processes?process=p1&revision=r1&digest='+ 'c'.repeat(64)+'&activity=a1');
 
 await page.locator('.bp-activity-node').first().getByText('内部步骤（2）',{exact:true}).click();
 await expect(page.locator('.bp-activity-node').first().getByRole('button',{name:'日期核验 规则处理',exact:true})).toBeVisible();
 const inspector=page.getByRole('complementary',{name:'选中活动或交接详情'});
 await expect(inspector.getByText('核对规则后由业务人员复核',{exact:true})).toBeVisible();
 await inspector.locator('summary').filter({hasText:'日期核验'}).click();
 await expect(inspector.getByText('日期差异',{exact:true})).toBeVisible();
 await expect(inspector.getByText('日期核验技能',{exact:true}).first()).toBeVisible();
 await expect(inspector.getByText('以下为业务定义，不代表已运行。',{exact:true})).toBeVisible();
 await page.getByRole('button',{name:'活动 2 补充凭证 采购专员',exact:true}).click();
 await expect(inspector.getByText('此版本尚未定义内部步骤。',{exact:true})).toBeVisible();expect(state.writes).toEqual([]);
});

async function writableFixture(page:Page){
 const state=await fixture(page);
 const writes:Record<string,unknown>[]=[];let saved:Record<string,unknown>|null=null;
 const extra={loseResponse:false,denyReplay:false,hideReceipt:false};
 await page.route('**/api/workbench/v1/business-processes/commands**',route=>{
  const json=(result:unknown)=>route.fulfill({json:{schemaVersion:'workbench-operation.v1',result}});
  if(route.request().method()==='POST'){
   const body=route.request().postDataJSON();writes.push(body);
   if(extra.denyReplay)return route.fulfill({status:404,json:{reasonCode:'AUTHORIZATION_NOT_FOUND'}});
   saved=body;
   if(extra.loseResponse)return route.abort('failed');
   return json({objectId:body.objectId,revisionId:'saved-r1',digest:'c'.repeat(64),aggregateVersion:body.expectedVersion+1,state:'DRAFT',executionAuthorized:false});
  }
  if(!saved||extra.hideReceipt)return route.fulfill({status:404,json:{reasonCode:'BUSINESS_PROCESS_COMMAND_NOT_FOUND'}});
  return json({objectId:saved.objectId,revisionId:'saved-r1',digest:'c'.repeat(64),aggregateVersion:Number(saved.expectedVersion)+1,state:'DRAFT',executionAuthorized:false});
 });
 await page.route('**/api/workbench/v1/business-processes/*?revision=*',route=>{
  if(!saved||new URL(route.request().url()).pathname.endsWith('/architecture'))return route.fallback();
  return route.fulfill({json:{schemaVersion:'workbench-operation.v1',result:{objectId:saved.objectId,revisionId:'saved-r1',digest:'c'.repeat(64),aggregateVersion:Number(saved.expectedVersion)+1,record:{content:saved.content,architectureReference:{revisionId:'architecture-v1',digest:'a'.repeat(64)}}}}});
 });
 return {state,writes,extra};
}
async function register(page:Page){
 await page.goto('/business-processes');await page.getByRole('button',{name:'登记业务流程',exact:true}).click();
 await page.getByRole('textbox',{name:'流程名称',exact:true}).fill('设备保养交接');
 await page.getByRole('combobox',{name:'业务领域',exact:true}).selectOption('d1');
 await page.getByRole('combobox',{name:'流程组',exact:true}).selectOption('g1');
 await page.getByRole('button',{name:'添加业务活动',exact:true}).click();
 await page.getByRole('textbox',{name:'活动名称',exact:true}).fill('核实保养记录');
 await page.getByRole('textbox',{name:'活动输入（每行一项）',exact:true}).fill('维修记录\n保养计划');
 await page.getByRole('button',{name:'基本信息',exact:true}).click();await page.getByRole('textbox',{name:'业务负责人',exact:true}).fill('设备主管');
}

test('activity step edit reaches the original owner save payload and fixed resource selection',async({page})=>{
 const {writes}=await writableFixture(page);
 await page.route('**/api/workbench/v1/tool-definitions/candidates',route=>route.fulfill({json:{schemaVersion:'workbench-operation.v1',result:{items:[{toolId:'tool-date',revisionId:'published-date-r1',digest:'e'.repeat(64),aggregateVersion:2,draftRevisionId:null,publishedRevisionId:'published-date-r1',record:{name:'日期查询工具',purpose:'读取日期字段',state:'DRAFT'},executionAuthorized:false}],complete:true,executionAuthorized:false}}}));
 await register(page);
 await page.getByRole('button',{name:'核实保养记录',exact:false}).first().click();
 await page.getByRole('button',{name:'添加内部步骤',exact:true}).click();
 await page.getByRole('textbox',{name:'步骤名称',exact:true}).fill('校验保养日期');
 await page.getByRole('combobox',{name:'处理方式',exact:true}).selectOption('RULE');
 await page.getByRole('textbox',{name:'步骤输入（每行一项）',exact:true}).fill('原始保养日期');
 await page.getByRole('textbox',{name:'步骤输出（每行一项）',exact:true}).fill('日期差异');
 await page.getByRole('textbox',{name:'失败去向说明',exact:true}).fill('缺少日期时由设备主管补资料');
 await page.getByText('选择活动资源',{exact:true}).click();
 const toolPicker=page.getByRole('region',{name:'工具',exact:true});
 await toolPicker.getByRole('button',{name:'选择工具',exact:true}).click();
 await toolPicker.getByRole('button',{name:'日期查询工具',exact:true}).click();
 await page.getByRole('textbox',{name:'资源在本活动的用途',exact:true}).fill('读取日期字段供规则核对');
 await page.getByRole('checkbox',{name:'读取日期字段供规则核对',exact:true}).check();
 await page.getByRole('button',{name:'保存登记草稿',exact:true}).click();
 await expect.poll(()=>writes.length).toBe(1);
 const value=writes[0].content as {activities:{steps:{processing_type:string;inputs:string[];outputs:string[];failure_handling:string}[]}[]};
 expect(writes[0].content).toMatchObject({activities:[{resources:[{kind:'TOOL',reference:{resource_id:'tool-date',revision_id:'published-date-r1',digest:'e'.repeat(64)},purpose:'读取日期字段供规则核对'}]}]});
 expect(value.activities[0].steps[0]).toMatchObject({name:'校验保养日期',processing_type:'RULE',inputs:['原始保养日期'],outputs:['日期差异'],failure_handling:'缺少日期时由设备主管补资料'});
});

test('resource navigation keeps the exact process and rejects unsafe return contexts',async({page})=>{
 await fixture(page);await page.goto('/business-processes');
 const result=await page.evaluate(async()=>{const module=await import('/src/businessProcesses/businessRelationNavigation.ts');const reference={resource_id:'tool-1',revision_id:'fixed-r1',digest:'a'.repeat(64)},back='/business-processes?process=p1&revision=r1&digest='+ 'b'.repeat(64)+'&activity=a1';return {links:['employee','knowledge','skill','mcp','runtime','ontology','tool'].map(kind=>module.businessReferenceHref(kind,reference,back)),outside:module.businessReferenceHref('tool',reference,'https://invalid.example/business-processes?process=p1&revision=r1&digest='+ 'b'.repeat(64)),unknown:module.safeBusinessProcessReturn(back+'&execute=1'),duplicate:module.safeBusinessProcessReturn(back+'&activity=a2')}});
 expect(result.links.every(value=>value?.includes('businessProcessReturn='))).toBeTruthy();expect(result.links[6]).toContain('/tools/draft?id=tool-1&revision=fixed-r1&digest=');expect(result.outside).toBeNull();expect(result.unknown).toBeNull();expect(result.duplicate).toBeNull();
});
