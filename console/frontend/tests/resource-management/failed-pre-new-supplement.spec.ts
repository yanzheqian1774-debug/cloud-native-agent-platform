import {test,expect,type Page} from '@playwright/test';
import {withCurrentWorkForRoute} from './current-work.fixture';
const goal='old-goal',chat='chat',message='old-message',oldKey='goal:old-goal:draft:1';
async function fixture(page:Page,mode:'safe'|'unknown'|'denied'='safe'){
 const state={key:'goal:old-goal',phase:'UNDERSTAND',pending:'understanding',error:'Error: PROVIDER_INPUT_BOUND_EXCEEDED',understandingProtocol:3,userMessageId:message,question:'比较地区销售额',messages:[{id:'user:'+message,text:'比较地区销售额'}],log:[]};
 const saved={version:3,state,goalId:goal,goalDigest:'a'.repeat(64),rootMessageId:message,goalMode:'INDEPENDENT_GOAL'};
 const initial=JSON.stringify(saved),s={release:false,history:0,historyTotal:0,reads:0,writes:[] as string[],calls:[] as Record<string,unknown>[],messages:[{message_id:message,sequence:1,goalId:goal,content:'比较地区销售额',author_id:'human:ordinary',disposition:'GOAL_RECORDED'}] as Record<string,unknown>[],version:1};
 await page.route('**/api/**',async route=>{const req=route.request(),u=new URL(req.url()),path=u.pathname;if(!path.startsWith('/api/'))return route.continue();const body=req.method()==='POST'?req.postDataJSON():null;const result=(v:unknown)=>route.fulfill({json:{result:withCurrentWorkForRoute(u.href,v,'human:ordinary')}});
 if(req.method()==='POST')s.writes.push(path);
 if(path.endsWith('/session'))return route.fulfill({json:{principal:{principalId:'human:ordinary',tenantId:'tenant',securityDomain:'domain'},csrfToken:'csrf',session:{}}});
 if(path.endsWith('/development-administrator'))return result({enabled:false});
 if(path.endsWith('/conversations/capabilities'))return result({enabled:true,historyReadPreparation:true,conversationGoalSlots:true,naturalIndependentAdoptionReady:true});
 if(path.endsWith('/draft-assistance/capabilities'))return result({conversationUnderstanding:true,conversationRelationRouting:true});
 if(path.endsWith('/chat/history-access')){s.history++;s.historyTotal++;return result({available:true,items:[{state:mode==='denied'?'REVOKED':'APPROVED'}]})}
 if(path.endsWith('/chat/goals'))return result({items:[{goalId:goal,goalDigest:'a'.repeat(64),rootMessageId:message,title:'比较地区销售额'}],hasMore:false,nextCursor:null});
 if(path.endsWith('/chat/goals/'+goal+'/journey')){expect(req.method()).toBe('GET');return result(saved)}
 if(path.endsWith('/chat/journey'))return result({version:0,state:null});
 if(path.endsWith('/conversations/chat/head'))return result({conversation:{conversation_id:chat,title:'地区销售',version:s.version}});
 if(path.endsWith('/conversations/chat/messages')){
  if(req.method()==='GET')return result({conversation:{conversation_id:chat,title:'地区销售',version:s.version},messages:s.messages,links:[]});
  expect(body.goalId).toBe(goal);expect(body.idempotencyKey).not.toBe(oldKey);s.version++;s.messages.push({message_id:'new-message',goalId:goal,content:body.content,author_id:'human:ordinary'});return result({identity:'new-message'});
 }
 if(path.endsWith('/conversations/chat'))return result({conversation:{conversation_id:chat,title:'地区销售',version:s.version},messages:s.messages,links:[]});
 if(path.includes('/understanding-results/')){s.reads++;while(!s.release)await new Promise(resolve=>setTimeout(resolve,20));if(mode==='denied'||s.history===0)return route.fulfill({status:404,json:{reasonCode:'DRAFT_ASSISTANCE_NOT_FOUND'}});return result({state:mode==='unknown'?'OUTCOME_UNKNOWN':'FAILED_PRE_DISPATCH',reasonCode:'PROVIDER_INPUT_BOUND_EXCEEDED',invocationId:'old-failed',aggregateVersion:3,preDispatchNewSupplementAllowed:mode==='safe',resultKind:null})}
 if(path.endsWith('/draft-assistance/invocations')){s.calls.push(body);expect(body.conversationId).toBe(chat);expect(body.conversationMessageId).toBe('new-message');expect(body.failedRetryOf).toBeUndefined();expect(body.idempotencyKey).not.toBe(oldKey);expect(body.idempotencyKey).toMatch(/^conversation-route:/);return result({state:'OUTCOME_UNKNOWN',invocationId:'new-call',resultKind:null})}
 if(req.method()!=='GET')return route.fulfill({status:405,json:{reasonCode:'UNEXPECTED_WRITE'}});
 return result({items:[]});
 });return {s,saved,initial};
}
test('failed pre-dispatch waits for fresh proof, then same Goal new message; reload renews without journal write',async({page})=>{
 const {s,saved,initial}=await fixture(page);await page.goto('/work?conversation=chat&goal='+goal);await expect(page.locator('#private-waiting-input')).toBeVisible();expect(s.calls).toHaveLength(0);s.release=true;await expect(page.locator('#private-input')).toBeVisible();s.history=0;await page.reload();await expect(page.locator('#private-input')).toBeVisible();expect(s.historyTotal).toBeGreaterThanOrEqual(2);expect(JSON.stringify(saved)).toBe(initial);
 await expect(page.getByText('暂时无法继续处理，问题和输入已保留。请先核对原请求的状态。',{exact:true})).toHaveCount(0);await page.locator('#private-input').fill('请按地区比较9月和8月的销售额，币种分开。');await page.getByRole('button',{name:'发送',exact:true}).click();await expect.poll(()=>s.calls.length).toBe(1);expect(s.writes.filter(p=>p.endsWith('/messages'))).toHaveLength(1);expect(s.writes.some(p=>p.endsWith('/journey'))).toBe(false);expect(JSON.stringify(saved)).toBe(initial);
});
for(const mode of ['unknown','denied'] as const)test(mode+' never unlocks new supplement or replays',async({page})=>{const {s,saved,initial}=await fixture(page,mode);s.release=true;await page.goto('/work?conversation=chat&goal='+goal);await expect.poll(()=>s.reads).toBeGreaterThan(0);await expect(page.locator('#private-input')).toHaveCount(0);expect(s.calls).toHaveLength(0);expect(s.writes.filter(p=>!p.endsWith('/history-access'))).toEqual([]);expect(JSON.stringify(saved)).toBe(initial)});
