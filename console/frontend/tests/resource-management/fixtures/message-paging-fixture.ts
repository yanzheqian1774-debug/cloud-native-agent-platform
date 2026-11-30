import {withCurrentWorkForRoute} from '../current-work.fixture';
import {test,expect,type Page} from '@playwright/test';
const pending:(()=>void)[]=[];
function gate(){let release=()=>{};const promise=new Promise<void>(done=>{release=done});pending.push(release);return {promise,release}}
test.afterEach(()=>{pending.splice(0).forEach(release=>release())});
export async function pagingFixture(page:Page,count=3){
 page.on('pageerror',error=>console.log('FIXTURE_BROWSER_ERROR',error.message));
 const state={secondSource:false,secondRestored:false,archived:false,readState:'ACCESS_RESTRICTED',linksRestricted:false,linksFailure:0,historyRestoresLinks:false,historyResult:{available:false,items:[] as {state:string}[]},historyFailure:0,historyRestores:false,restricted:false,count,paging:true,availabilityFailure:0,availabilityOverride:null as null|boolean|string,capabilitySource:null as Record<string,unknown>|null,malformedPage:false,messageFailure:0,initialAdoption:false,denied:false,principal:'human:ordinary',loggedOut:false,unauthorized:false,requests:[] as string[],writes:[] as string[],sessionRequests:0,activeSessions:0,maxSessions:0,capability:gate(),links:gate(),history:gate(),source:gate(),session:gate(),delaySession:false,delayAlpha:false,alpha:gate(),delayOlder:false,older:gate(),sourceFailure:false,sourceMessage:false,routing:false,goalSlots:false};
 const head=(id:string)=>({conversation_id:id,title:'合成历史 '+id,version:state.count,created_at:'2026-11-01T00:00:00Z',archived_at:state.archived?'2026-11-02T00:00:00Z':null});
 const message=(id:string,n:number)=>({message_id:id+'-'+n,sequence:n,author_id:'human:ordinary',content:`${id}消息${n}：保留原文与已提交记录。\n`+'用于阅读位置验证的合成内容。'.repeat(8),disposition:'RECORDED',created_at:'2026-11-01T00:00:00Z'});
 await page.route('**/api/**',async route=>{
  const request=route.request(),url=new URL(request.url()),path=url.pathname,method=request.method();if(!path.startsWith('/api/'))return route.continue();state.requests.push(method+' '+path+url.search);if(method!=='GET')state.writes.push(path);
  const result=(value:unknown)=>route.fulfill({json:{result:withCurrentWorkForRoute(route.request().url(),value,'human:ordinary')}}).catch(()=>{});
  if(path.endsWith('/session')){
   if(method==='DELETE'){state.loggedOut=true;return route.fulfill({status:204}).catch(()=>{})}
   state.sessionRequests++;state.activeSessions++;state.maxSessions=Math.max(state.maxSessions,state.activeSessions);if(state.delaySession)await state.session.promise;state.activeSessions--;
   if(state.loggedOut)return route.fulfill({status:401,json:{reasonCode:'SESSION_EXPIRED'}}).catch(()=>{});
   return route.fulfill({json:{schemaVersion:'workbench-session.v1',principal:{principalId:state.principal,tenantId:'tenant',securityDomain:'domain'},csrfToken:'synthetic-csrf',session:{expiresAt:'2027-01-01',idleExpiresAt:'2027-01-01'}}}).catch(()=>{});
  }
  if(path.endsWith('/development-administrator'))return result({enabled:false});
  if(path.endsWith('/draft-assistance/capabilities')){await state.capability.promise;return result({conversationUnderstanding:state.routing,conversationRelationRouting:state.routing,initialUnderstandingAdoption:state.initialAdoption})}
  if(path.endsWith('/conversations/capabilities')){if(state.availabilityFailure)return route.fulfill({status:state.availabilityFailure,json:{reasonCode:'CAPABILITIES_UNAVAILABLE'}});return result({enabled:true,historyMessagePaging:state.availabilityOverride??(state.paging?true:undefined),historyReadPreparation:true,conversationGoalSlots:state.goalSlots});}
  if(path.endsWith('/test-resource-access/status'))return result({available:true});
  if(path.includes('/test-resource-access/'))return result({state:'UNKNOWN'});
  if(path.endsWith('/conversations'))return result({items:[]});
  if(path.endsWith('/problems'))return result({problems:[]});
  const identity=path.match(/\/conversations\/([^/]+)\//)?.[1]??'alpha';
  if(path.endsWith('/history-access')){await state.history.promise;if(state.historyFailure)return route.fulfill({status:state.historyFailure,json:{reasonCode:'READ_RESTORE_DENIED'}});if(state.historyRestores)state.restricted=false;if(state.historyRestoresLinks)state.linksRestricted=false;return result(state.historyResult)}
  if(path.endsWith('/capability-context'))return result({conversation:head(identity),message:state.capabilitySource});
  if(path.endsWith('/understanding-successes'))return result({conversation:head(identity),items:[],page:{hasMore:false,nextCursor:null,resumeCursor:null},unavailable:false});
  if(!state.paging&&/^\/api\/workbench\/v1\/conversations\/[^/]+$/.test(path))return state.denied?route.fulfill({status:403,json:{reasonCode:'AUTHORIZATION_NOT_FOUND'}}):result({conversation:head(identity),messages:Array.from({length:state.count},(_,i)=>message(identity,i+1)),links:[]});
  if(path.endsWith('/sources/cap-original/journey'))return result({version:1,contractDigest:'e'.repeat(64),sourceMessageId:'cap-original',state:{phase:'PREPARE_PLAN',problemId:'p'}});
  if(path.endsWith('/work-links')){await state.links.promise;if(state.linksFailure)return route.fulfill({status:state.linksFailure,json:{reasonCode:'LINK_READ_UNAVAILABLE'}});return result({conversation:head(identity),links:state.linksRestricted?[{link_id:'existing-link',readable:false}]:[]})}
  if(path.endsWith('/messages')&&method==='GET'){
   if(state.malformedPage)return result({items:[]});
   if(state.messageFailure)return route.fulfill({status:state.messageFailure,json:{reasonCode:'PAGE_READ_DENIED'}});
   const restrictedAtRead=state.restricted,principalAtRead=state.principal,before=url.searchParams.get('before');if(identity==='alpha'&&state.delayAlpha&&!before)await state.alpha.promise;if(before&&state.delayOlder)await state.older.promise;
   if(state.denied)return route.fulfill({status:403,json:{reasonCode:'AUTHORIZATION_NOT_FOUND'}}).catch(()=>{});
   if(state.unauthorized||principalAtRead!=='human:ordinary')return route.fulfill({status:401,json:{reasonCode:'SESSION_EXPIRED'}}).catch(()=>{});
   const ceiling=before?Number(before.split(':')[0].replace('ceiling','')):state.count,start=before?Number(before.split(':')[1]):ceiling+1,low=Math.max(1,start-50),high=start-1;
   const messages=Array.from({length:Math.max(0,high-low+1)},(_,index)=>message(identity,low+index));
   if(before&&messages.length)messages.push(message(identity,start)); // A repeat at the boundary must not duplicate a row.
   if(state.sourceMessage&&high===count){messages[messages.length-1]={...message(identity,count),kind:'SOURCE',content:'已保存的独立答复正文',facts:{assistantResponse:true,state:'SUCCEEDED',source:{kind:'DRAFT',invocationId:'synthetic'},response:{resultKind:'DIRECT_ANSWER',inputSource:{source:{resource_id:'knowledge:synthetic',revision_id:'revision:fixed',digest:'a'.repeat(64)},name:'合成资料',sourceSchema:'synthetic',sourceContentDigest:'b'.repeat(64)}}}} as typeof messages[number]}
   if(state.secondSource)messages[messages.length-2]={...message(identity,count-1),kind:'SOURCE',content:state.secondRestored?'另一条原助手答复正文':'另一条历史回复读取受限',facts:state.secondRestored?{assistantResponse:true,state:'SUCCEEDED',source:{kind:'DRAFT',invocationId:'second-original'},response:{resultKind:'DIRECT_ANSWER'}}:{assistantResponse:true,readable:false,readState:'ACCESS_RESTRICTED'}} as typeof messages[number];
   if(state.sourceMessage&&restrictedAtRead)messages[messages.length-1]={...message(identity,high),kind:'SOURCE',content:'当前回复读取受限',facts:{assistantResponse:true,readable:false,readState:state.readState}} as typeof messages[number];
   return result({conversation:head(identity),messages,page:{hasMore:low>1,nextCursor:low>1?'ceiling'+ceiling+':'+low:null,resumeCursor:before??'ceiling'+ceiling+':'+start}});
  }
  if(path.endsWith('/journey'))return result({version:0,state:null});
  if(path.endsWith('/head'))return result({conversation:head(identity)});
  if(path.includes('/resource-directory/knowledge/')){await state.source.promise;return route.fulfill({status:state.sourceFailure?503:403,json:{reasonCode:'SOURCE_UNAVAILABLE'}}).catch(()=>{})}
  if(method!=='GET')return route.fulfill({status:405,json:{reasonCode:'UNEXPECTED_WRITE'}}).catch(()=>{});
  return result({items:[]});
 });
 return state;
}
export async function current(page:Page,id='alpha',n=3){await expect(page.locator('#conversation-message-'+id+'-'+n)).toBeVisible()}
export async function switchConversation(page:Page,id:string){await page.evaluate(value=>{history.pushState({},'', '/work?conversation='+value);window.dispatchEvent(new PopStateEvent('popstate'))},id)}
