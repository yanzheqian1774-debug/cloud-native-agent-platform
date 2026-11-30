import {test,expect} from '@playwright/test';
test('readable Tool cards render before delayed discovery, then metadata supplements without grants or commands',async({page})=>{
 const hash='a'.repeat(64),principal={principalId:'human:ordinary',tenantId:'tenant',securityDomain:'domain'};let discoverySeen=false,release:()=>void=()=>{};const posts:string[]=[];
 await page.route('**/api/workbench/v1/**',async route=>{const req=route.request(),url=new URL(req.url()),path=url.pathname,j=(result:unknown)=>route.fulfill({json:{schemaVersion:'workbench-operation.v1',result}});
 if(req.method()==='POST'){posts.push(path);return route.fulfill({status:500,json:{reasonCode:'UNEXPECTED_POST'}})}
 if(path.endsWith('/session'))return route.fulfill({json:{schemaVersion:'workbench-session.v1',principal,session:{expiresAt:'2099-01-01'},csrfToken:'synthetic'}});
 if(path.endsWith('/test-resource-access/status'))return route.fulfill({status:404,json:{reasonCode:'WORKBENCH_ROUTE_NOT_FOUND'}});
 if(path==='/api/workbench/v1/tool-definitions')return j({items:[{toolId:'tool:readable',revisionId:'rev:published',digest:hash,aggregateVersion:4,name:'已可读的发布工具',purpose:'原有完整用途',sourceKind:'API',publishedRevisionId:'rev:published',draftRevisionId:null}],nextCursor:null,executionAuthorized:false});
 if(path.endsWith('/capability-tool-maintenance/discovery')){if(url.searchParams.has('after'))return route.fulfill({status:503,json:{reasonCode:'MAINTENANCE_AVAILABILITY_UNKNOWN'}});discoverySeen=true;await new Promise<void>(resolve=>{release=resolve});return j({schemaVersion:'capability-tool-maintenance-discovery.v1',available:true,reasonCode:'ELIGIBLE_METADATA_DISCOVERED',actor:principal.principalId,scope:['tenant','domain'],generation:39,policyId:'p',policyVersion:'v1',policyDigest:hash,executionAuthorized:false,items:[{selection:{kind:'TOOL',action:'READ',identity:'tool:eligible',revision:'rev:eligible',digest:hash,expectedVersion:2},name:'可核对新工具',publishedRevisionId:'rev:eligible',draftRevisionId:null,preparationAvailable:true}],nextAfter:'tool:scan1',pageScanComplete:false,scannedCount:25})}
 return j({items:[],conversations:[],nextCursor:null,executionAuthorized:false});
 });
 await page.goto('/tools');const readable=page.getByRole('article',{name:'已可读的发布工具',exact:true});await expect(readable).toBeVisible();await expect(readable.getByText('原有完整用途',{exact:true})).toBeVisible();await expect.poll(()=>discoverySeen).toBe(true);await expect(page.getByText('正在查找可打开工具…',{exact:true})).toBeVisible();await expect(page.getByRole('article',{name:'可核对新工具',exact:true})).toHaveCount(0);expect(posts).toEqual([]);
 release();await expect(page.getByRole('article',{name:'可核对新工具',exact:true})).toBeVisible();await expect(readable).toBeVisible();expect(posts).toEqual([]);
 await page.getByRole('button',{name:'继续查看可核对工具',exact:true}).click();await expect(page.getByText('可发现的工具范围暂未核对完成，不能据此判断没有工具。',{exact:false})).toBeVisible();await expect(readable).toBeVisible();expect(posts).toEqual([]);
});
