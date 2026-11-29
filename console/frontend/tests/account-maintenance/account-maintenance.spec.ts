import {test,expect,type Page} from '@playwright/test';
const password='synthetic-only-password-324';
const member={accountId:'local-account:demo324',username:'demo324',status:'ENABLED',revision:1,own:false,allowedActions:['RESET','DISABLE','REVOKE_SESSIONS']};
const own={...member,accountId:'local-account:devadmin',username:'devadmin',own:true,allowedActions:[]};
async function mock(page:Page,mode:'admin'|'ordinary'|'unknown'|'self'|'identity'|'malformed'){
 const posts:string[]=[],bodies:unknown[]=[];let committed=false;
 await page.route('**/api/**',async route=>{
  const r=route.request(),p=new URL(r.url()).pathname;
  if(p.endsWith('/problems'))return route.fulfill({json:{result:{problems:[]}}});
  if(p.endsWith('/conversations'))return route.fulfill({json:{result:{conversations:[]}}});
  if(p.endsWith('/session'))return route.fulfill({json:{schemaVersion:'workbench-session.v1',principal:{principalId:mode==='identity'?'human:demo323-requester':'human:development-admin',tenantId:'s5-323-demo',securityDomain:'isolated-real-demo'},session:{},csrfToken:'synthetic-csrf'}});
  if(p.endsWith('/local-accounts'))return route.fulfill({json:{schemaVersion:'local-account-directory.v1',principal:{principalId:'human:development-admin',tenantId:'s5-323-demo',securityDomain:'isolated-real-demo'},accounts:mode==='ordinary'?[own]:[own,member],selfPasswordChange:mode!=='ordinary'}});
  if(p.includes('/local-accounts/')&&r.method()==='GET')return route.fulfill({json:mode==='malformed'?{}:{schemaVersion:'local-account-command.v1',state:committed?'COMMITTED':'NOT_FOUND',accountId:'local-account:demo324',actorId:'human:development-admin',recordedAt:'2026-11-29T00:00:00Z',action:'RESET',revision:2}});
  if(r.method()==='POST'){
   posts.push(p);bodies.push(r.postDataJSON());committed=true;
   if(mode==='malformed')return route.fulfill({json:{schemaVersion:'local-account-command.v1',state:'COMMITTED'}});
   if(mode==='unknown')return route.fulfill({status:503,json:{reasonCode:'ACCOUNT_RESULT_UNAVAILABLE'}});
   await new Promise(resolve=>setTimeout(resolve,150));
   return route.fulfill({json:{schemaVersion:'local-account-command.v1',state:'COMMITTED',accountId:p.endsWith('/password')?'local-account:devadmin':'local-account:demo324',actorId:'human:development-admin',recordedAt:'2026-11-29T00:00:00Z',action:p.endsWith('/password')?'PASSWORD_CHANGE':'RESET',revision:2}});
  }
  return route.fulfill({json:{result:{enabled:false,items:[]}}});
 });
 return {posts,bodies};
}
test('admin cancel zero POST and reset one explicit submit clears passwords',async({page})=>{
 const m=await mock(page,'admin');await page.goto('/settings');
 const row=page.getByRole('row').filter({hasText:'demo324'});await row.locator('summary').click();await row.getByRole('button',{name:'重置密码',exact:true}).click();
 await page.getByLabel('管理员新密码',{exact:true}).fill(password);await page.getByLabel('管理员确认新密码',{exact:true}).fill(password);await page.getByRole('button',{name:'关闭',exact:true}).click();expect(m.posts).toEqual([]);
 await row.getByRole('button',{name:'重置密码',exact:true}).click();await expect(page.getByLabel('管理员新密码',{exact:true})).toHaveValue('');
 await page.getByLabel('管理员新密码',{exact:true}).fill(password);await page.getByLabel('管理员确认新密码',{exact:true}).fill(password);await page.getByRole('button',{name:'确认',exact:true}).dblclick();
 await expect(page.getByRole('heading',{name:'操作已完成'})).toBeVisible();expect(m.posts).toHaveLength(1);await expect(page.locator('input[type=password]')).toHaveCount(0);
 expect(page.url()).not.toContain(password);expect(await page.evaluate(()=>JSON.stringify(localStorage))).not.toContain(password);
});
test('unknown keeps exact command, no POST retry and explicit readback',async({page})=>{
 const m=await mock(page,'unknown');await page.goto('/settings');const row=page.getByRole('row').filter({hasText:'demo324'});await row.locator('summary').click();await row.getByRole('button',{name:'重置密码',exact:true}).click();await page.getByLabel('管理员新密码',{exact:true}).fill(password);await page.getByLabel('管理员确认新密码',{exact:true}).fill(password);await page.getByRole('button',{name:'确认',exact:true}).click();
 await expect(page.getByText('原操作结果待核实，暂不提交新命令。')).toBeVisible();await expect(page.getByLabel('管理员新密码',{exact:true})).toHaveValue('');expect(m.posts).toHaveLength(1);expect(page.url()).toContain('accountCommand=');expect(page.url()).not.toContain(password);
 await page.reload();await expect(page.getByText('原操作结果待核实，暂不提交新命令。')).toBeVisible();expect(m.posts).toHaveLength(1);
 await page.getByRole('button',{name:'读取原操作回执',exact:true}).click();await expect(page.getByRole('heading',{name:'操作已完成'})).toBeVisible();expect(m.posts).toHaveLength(1);expect(page.url()).not.toContain('accountCommand=');
});
test('no server permission gives no management action or password form',async({page})=>{
 const m=await mock(page,'ordinary');await page.goto('/settings');await expect(page.getByRole('heading',{name:'工作空间成员'})).toBeVisible();await expect(page.locator('summary').filter({hasText:'更多'})).toHaveCount(0);await page.getByRole('button',{name:'账号安全 展开'}).click();await expect(page.getByText('本人改密入口尚未启用。')).toBeVisible();expect(m.posts).toEqual([]);
});
test('own password mismatch cancels locally, success requires relogin',async({page})=>{
 const m=await mock(page,'self');await page.goto('/settings#account-security');await page.getByRole('button',{name:'账号安全 展开'}).click();
 const form=page.getByRole('heading',{name:'修改本人密码'}).locator('..');await form.getByLabel('当前密码',{exact:true}).fill('synthetic-old-password');await form.getByLabel('新密码',{exact:true}).fill(password);await form.getByLabel('确认新密码',{exact:true}).fill(password+'different');await form.getByRole('button',{name:'保存新密码'}).click();await expect(page.getByText('两次输入的新密码不一致。')).toBeVisible();expect(m.posts).toEqual([]);await expect(form.getByLabel('当前密码',{exact:true})).toHaveValue('');
 await form.getByLabel('当前密码',{exact:true}).fill('synthetic-old-password');await form.getByLabel('新密码',{exact:true}).fill(password);await form.getByLabel('确认新密码',{exact:true}).fill(password);await form.getByRole('button',{name:'保存新密码'}).click();await expect(page.getByText('密码已修改，原会话已失效，请重新登录。')).toBeVisible();expect(m.posts).toEqual(['/api/workbench/v1/account/password']);expect(page.url()).not.toContain(password);await expect(page.locator('input[type=password]')).toHaveCount(0);
});

test('changed identity stops before any password POST',async({page})=>{const m=await mock(page,'identity');await page.goto('/settings');await page.getByRole('button',{name:'账号安全 展开'}).click();const form=page.getByRole('heading',{name:'修改本人密码'}).locator('..');await form.getByLabel('当前密码',{exact:true}).fill('synthetic-old-password');await form.getByLabel('新密码',{exact:true}).fill(password);await form.getByLabel('确认新密码',{exact:true}).fill(password);await form.getByRole('button',{name:'保存新密码'}).click();await expect(page.getByText('当前登录身份已变化，请重新读取账号资料。')).toBeVisible();expect(m.posts).toEqual([]);await expect(form.getByLabel('当前密码',{exact:true})).toHaveValue('')});

test('malformed successful response remains unknown and readback cannot clear it',async({page})=>{const m=await mock(page,'malformed');await page.goto('/settings');const row=page.getByRole('row').filter({hasText:'demo324'});await row.locator('summary').click();await row.getByRole('button',{name:'撤销会话',exact:true}).click();await page.getByRole('button',{name:'确认',exact:true}).click();await expect(page.getByText('原操作结果待核实，暂不提交新命令。')).toBeVisible();await page.getByRole('button',{name:'读取原操作回执',exact:true}).click();await expect(page.getByText('原操作结果待核实，暂不提交新命令。')).toBeVisible();expect(m.posts).toHaveLength(1);await expect(page.getByRole('heading',{name:'操作已完成'})).toHaveCount(0)});

test('unknown original command is not reclassified absent under another actor',async({page})=>{const m=await mock(page,'unknown');await page.goto('/settings');const row=page.getByRole('row').filter({hasText:'demo324'});await row.locator('summary').click();await row.getByRole('button',{name:'撤销会话',exact:true}).click();await page.getByRole('button',{name:'确认',exact:true}).click();await expect(page.getByText('原操作结果待核实，暂不提交新命令。')).toBeVisible();const original=page.url();let readbacks=0;await page.route('**/api/workbench/v1/session',r=>r.fulfill({json:{schemaVersion:'workbench-session.v1',principal:{principalId:'human:other',tenantId:'s5-323-demo',securityDomain:'isolated-real-demo'},session:{},csrfToken:'synthetic-csrf'}}));await page.route('**/local-accounts/*/commands/*',r=>{readbacks++;return r.fulfill({json:{schemaVersion:'local-account-command.v1',state:'NOT_FOUND'}})});await page.reload();await page.getByRole('button',{name:'读取原操作回执',exact:true}).click();await expect(page.getByText('当前登录身份已变化，请重新读取账号资料。')).toBeVisible();await expect(page.getByText('原操作结果待核实，暂不提交新命令。')).toBeVisible();expect(readbacks).toBe(0);expect(m.posts).toHaveLength(1);expect(page.url()).toBe(original)});

test('explicit fresh read closes stale revision form without submitting',async({page})=>{const m=await mock(page,'admin');await page.goto('/settings');const row=page.getByRole('row').filter({hasText:'demo324'});await row.locator('summary').click();await row.getByRole('button',{name:'重置密码',exact:true}).click();await page.getByLabel('管理员新密码',{exact:true}).fill(password);await page.getByRole('button',{name:'重新读取',exact:true}).click();await expect(page.getByLabel('管理员新密码',{exact:true})).toHaveCount(0);expect(m.posts).toEqual([]);await row.getByRole('button',{name:'重置密码',exact:true}).click();await expect(page.getByLabel('管理员新密码',{exact:true})).toHaveValue('')});
