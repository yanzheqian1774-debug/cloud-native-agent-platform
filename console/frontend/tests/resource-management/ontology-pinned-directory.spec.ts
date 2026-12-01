import {test,expect,type Page} from '@playwright/test';
test.beforeEach(async({page})=>{page.on('pageerror',e=>console.log('PAGE_ERROR',e.message));page.on('console',m=>{if(m.type()==='error')console.log('BROWSER_ERROR',m.text())});});
const A='a'.repeat(64),B='b'.repeat(64),C='c'.repeat(64);
const content=(rev:string)=>({schema_version:'business-ontology.v1',name:'固定口径 '+rev,business_owner:'业务组',data_owner:'数据组',synthetic:true,objects:[{code:'Order',identity_fields:['id'],properties:[{code:'id',kind:'TEXT',required:true}]}],relations:[],metrics:[{code:'net',name:'净额',object_code:'Order',expression:{op:'SUM',field:'amount'},unit:'SOURCE_CURRENCY_2DP',grain:['id'],dimensions:[],time_field:'period'}],mappings:[{code:'source',object_code:'Order',source_schema:'sales-diagnostic-source.v1',source:{resource_id:'knowledge:fixed',revision_id:'fixed-r1',digest:C},source_digest:C,fields:{id:'id'},identity_scope:'SOURCE_SNAPSHOT'}],rules:{included_kinds:['SALE'],excluded_statuses:['CANCELLED'],currency_policy:'SEPARATE_NO_IMPLICIT_FX',max_rows:10,claim:'OBSERVATIONAL_NOT_CAUSAL'},actions:[]});
const record=(rev:string)=>({ontology_id:'ontology',revision_id:rev,digest:rev==='r1'?A:B,version:5,content:content(rev),state:'PUBLISH',facts:[]});
const activity='/business-processes?'+new URLSearchParams({process:'process:fixed',revision:'process-r1',digest:C,activity:'inspect'});
const capBack='/capabilities?'+new URLSearchParams({capability:'cap:fixed',revision:'cap-r1',digest:C,returnConversation:'chat:original',returnHome:'1',businessProcessReturn:activity});
const url=(rev='r1',digest=A,back:string|null=null)=>'/ontology?'+new URLSearchParams({ontology:'ontology',revision:rev,digest,...(back?{capabilityReturn:back}:{})});

type Options={list?:'deny'|'pending'|'ok';detail?:'ok'|'deny'|'mismatch'|'recover';document?:boolean};
async function setup(page:Page,options:Options={}){
 const reads:string[]=[],writes:unknown[]=[];let restored=false,releaseList:()=>void=()=>{};
 const gate=new Promise<void>(r=>{releaseList=r});
 await page.route('**/api/workbench/**',async route=>{
  const req=route.request(),path=new URL(req.url()).pathname;
  const result=(value:unknown)=>route.fulfill({json:{schemaVersion:'workbench-operation.v1',result:value}});
  const denied=()=>route.fulfill({status:404,json:{reasonCode:'AUTHORIZATION_NOT_FOUND'}});
  if(req.method()!=='GET'){
   const body=req.postDataJSON();writes.push(body);
   if(options.detail==='recover'&&path.endsWith('/ontology-maintenance/commands')&&body.action==='PREPARE_READ'){
    restored=true;return result({schemaVersion:'ontology-maintenance-read.v1',commandKey:body.commandKey,ontologyId:'ontology',revision:'r1',digest:A,version:5});
   }
   return route.fulfill({status:403,json:{reasonCode:'NO_WRITES'}});
  }
  if(path.endsWith('/session'))return route.fulfill({json:{schemaVersion:'workbench-session.v1',principal:{principalId:'human:reader',tenantId:'test',securityDomain:'isolated'},csrfToken:'unused',session:{expiresAt:'2099-01-01',idleExpiresAt:'2099-01-01'}}});
  if(path.includes('/ontology-maintenance/capabilities/'))return result({allowedActions:[],creationAvailable:false,writeEligible:options.detail==='recover'});
  if(path.endsWith('/business-ontologies')){
   reads.push('LIST');
   if(options.list==='pending')await gate;
   return options.list==='ok'?result({items:[{...record('r2'),name:'另一个目录版本'}]}):denied();
  }
  if(path.includes('/business-ontologies/')){
   const rev=decodeURIComponent(path.split('/').at(-1)!);reads.push(rev);
   if(options.detail==='deny'||options.detail==='recover'&&!restored)return denied();
   const value=options.document?{...record(rev),content:{schema_version:'business-document-rules.v1',name:'固定交接规则',business_owner:'车间',data_owner:'数据组',synthetic:true,scope:'生产交接',rules:[{code:'owner',name:'责任人唯一',kind:'SINGLE_VALUE_FIELD',section:'回退安排',field:'责任人'}],mappings:[{code:'handover',source_schema:'document-review-source.v1',source:{resource_id:'knowledge:handover',revision_id:'handover-r3',digest:C},source_digest:C}],actions:[{operation:'READ_DATA',side_effect:'READ_ONLY',executor_id:'reader',executor_revision:'1',skill:{resource_id:'skill:reader',revision_id:'reader-r1',digest:C}}]}}:record(rev);
   return result(options.detail==='mismatch'?{...value,digest:B}:value);
  }
  return result({items:[],entries:[]});
 });
 return {reads,writes,releaseList};
}
const fixed=()=>url('r1',A,capBack);
test('fixed capability detail remains readable when independent LIST denies; refresh preserves pin and safe return',async({page},info)=>{
 const f=await setup(page);await page.goto(fixed());
 await expect(page.getByRole('heading',{name:'固定口径 r1',exact:true})).toBeVisible();
 await expect(page.getByText('本体目录暂未读到，可返回原能力继续查看。',{exact:true})).toBeVisible();
 await page.reload();await expect(page.getByRole('heading',{name:'固定口径 r1',exact:true})).toBeVisible();
 const params=new URL(page.url()).searchParams;expect(params.get('digest')).toBe(A);expect(params.get('capabilityReturn')).toBe(capBack);
 expect(f.reads.filter(v=>v==='r1').length).toBeGreaterThanOrEqual(2);expect(f.reads.every(v=>v==='LIST'||v==='r1')).toBe(true);expect(f.writes).toEqual([]);
 await page.setViewportSize({width:1280,height:900});await page.screenshot({path:info.outputPath('fixed-list-denied-1280.png')});
 await page.setViewportSize({width:390,height:844});await page.screenshot({path:info.outputPath('fixed-list-denied-390.png')});
});
test('pending LIST does not delay exact detail and late LIST denial cannot withdraw it',async({page})=>{
 const f=await setup(page,{list:'pending'});await page.goto(fixed());
 await expect(page.getByRole('heading',{name:'固定口径 r1',exact:true})).toBeVisible();
 f.releaseList();await expect(page.getByText('本体目录暂未读到，可返回原能力继续查看。',{exact:true})).toBeVisible();
 await expect(page.getByRole('heading',{name:'固定口径 r1',exact:true})).toBeVisible();expect(f.writes).toEqual([]);
});
test('exact READ denial does not expose definition even with valid return and LIST denial',async({page})=>{
 const f=await setup(page,{detail:'deny'});await page.goto(fixed());
 await expect(page.getByRole('status')).toContainText('当前账号无权读取此修订');
 await expect(page.getByRole('region',{name:'本体定义',exact:true})).toHaveCount(0);expect(f.writes).toEqual([]);
});
test('exact retained owner READ recovery still prepares only the selected revision without LIST grant',async({page})=>{
 const f=await setup(page,{detail:'recover'});await page.goto(fixed());
 await expect(page.getByRole('heading',{name:'固定口径 r1',exact:true})).toBeVisible();
 expect(f.writes).toHaveLength(1);expect(f.writes[0]).toMatchObject({action:'PREPARE_READ',ontologyId:'ontology',revision:'r1'});
 expect(f.reads.filter(v=>v==='r1').length).toBeGreaterThanOrEqual(2);expect(f.reads.every(v=>v==='LIST'||v==='r1')).toBe(true);expect(new URL(page.url()).searchParams.get('digest')).toBe(A);
});
test('digest mismatch is withdrawn independently of denied LIST',async({page})=>{
 const f=await setup(page,{detail:'mismatch'});await page.goto(fixed());
 await expect(page.getByRole('status')).toContainText('固定来源版本不一致');
 await expect(page.getByRole('region',{name:'本体定义',exact:true})).toHaveCount(0);expect(f.writes).toEqual([]);
});
test('directory success never substitutes its other revision for the exact fixed reference',async({page})=>{
 const f=await setup(page,{list:'ok'});await page.goto(fixed());
 await expect(page.getByRole('heading',{name:'固定口径 r1',exact:true})).toBeVisible();
 expect(new URL(page.url()).searchParams.get('revision')).toBe('r1');expect(f.reads.filter(v=>v==='r2')).toHaveLength(0);expect(f.writes).toEqual([]);
});
test('legacy no-digest maintenance route retains LIST-first behavior',async({page})=>{
 const f=await setup(page);await page.goto('/ontology?ontology=ontology&revision=r1');
 await expect(page.getByRole('status')).not.toBeEmpty();expect(f.reads.length).toBeGreaterThan(0);expect(f.reads.every(v=>v==='LIST')).toBe(true);expect(f.writes).toEqual([]);
 await expect(page.getByRole('region',{name:'本体定义',exact:true})).toHaveCount(0);
});
test('unsafe return prevents both directory and exact reads before any recovery',async({page})=>{
 const f=await setup(page);await page.goto('/ontology?'+new URLSearchParams({ontology:'ontology',revision:'r1',digest:A,capabilityReturn:'https://outside.invalid/capabilities'}));
 await expect(page.getByRole('status')).toContainText('不完整或不安全');expect(f.reads).toEqual([]);expect(f.writes).toEqual([]);
});

test('document-family fixed rules and sources remain readable with denied directory',async({page},info)=>{
 const f=await setup(page,{document:true});await page.goto(fixed());
 await expect(page.getByRole('heading',{name:'固定交接规则',exact:true})).toBeVisible();
 await page.getByRole('button',{name:'规则与来源',exact:true}).click();
 await expect(page.getByRole('heading',{name:'责任人唯一',exact:true})).toBeVisible();
 await expect(page.getByRole('region',{name:'来源映射与版本',exact:true})).toContainText('knowledge:handover');
 await expect(page.getByRole('region',{name:'来源映射与版本',exact:true})).toContainText('handover-r3');
 expect(new URL(page.url()).searchParams.get('digest')).toBe(A);expect(f.writes).toEqual([]);
 await page.setViewportSize({width:1280,height:900});await page.screenshot({path:info.outputPath('document-fixed-list-denied-1280.png')});
 await page.setViewportSize({width:390,height:844});await page.screenshot({path:info.outputPath('document-fixed-list-denied-390.png')});
});
