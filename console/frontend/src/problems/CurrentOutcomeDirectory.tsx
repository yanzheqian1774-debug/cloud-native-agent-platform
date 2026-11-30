import {useEffect,useLayoutEffect,useState} from 'react';
import {Link,useSearchParams} from 'react-router-dom';
import {readDirectoryPage,type DirectoryItem} from './currentWorkDirectoryApi';
import {SelectedWork} from './CurrentWorkDirectoryF3';
import {pageScrollTop,scrollPageTo} from './pageScroll';
import {readViewString,saveViewString} from './workViewState';
import {formatTime} from '../journey/formatTime';
import './CurrentWorkDirectory.css';

export function CurrentOutcomeDirectory(){
 const [params,setParams]=useSearchParams(),filter=params.get('filter')==='stage'?'stage':'accepted',query=params.get('q')??'',cursor=params.get('cursor')??'',selected=params.get('work')??'',origin=params.get('origin')??'';
 const key=JSON.stringify([filter,query,cursor]);
 const [read,setRead]=useState<{key:string;value:Awaited<ReturnType<typeof readDirectoryPage>>}|null>(null),[error,setError]=useState(''),[revision,setRevision]=useState(0);
 const [now]=useState(Date.now);
 const page=read?.key===key?read.value.page:null,positionKey=read?.value.viewKey+':outcomes:'+key;
 function choose(patch:Record<string,string>){setParams(p=>{const n=new URLSearchParams(p);for(const[k,v]of Object.entries(patch)){if(v)n.set(k,v);else n.delete(k)}return n})}
 useEffect(()=>{
  if(selected)return;
  let live=true;const controller=new AbortController();
  const expired=()=>{live=false;controller.abort();setRead(null);setError('登录已失效，请重新登录。')};
  const focus=()=>{setRead(null);setRevision(v=>v+1)};
  window.addEventListener('workbench-session-expired',expired);window.addEventListener('focus',focus);
  const timer=setTimeout(()=>{setRead(null);setError('');void readDirectoryPage({scope:'visible',query,state:'all',cursor,projection:filter==='accepted'?'accepted':'summary'},controller.signal).then(value=>{
   if(filter==='accepted'&&value.page.items.some(i=>!['ACCEPTED','NOT_RECORDED','RETRACTED','SUPERSEDED','UNAVAILABLE'].includes(i.deliveryAcceptanceStatus??'')))throw Error('交付接受状态尚未核实。');
   if(live)setRead({key,value});
  }).catch(e=>{if(live)setError(e instanceof Error?e.message:'成果目录暂不可读。')})},200);
  return()=>{live=false;controller.abort();clearTimeout(timer);window.removeEventListener('workbench-session-expired',expired);window.removeEventListener('focus',focus)};
 },[selected,key,filter,query,cursor,revision]);
 useLayoutEffect(()=>{if(selected||!page)return;const digest=readViewString(positionKey,'focus');if(!digest)return;const frame=requestAnimationFrame(()=>{scrollPageTo(Number(readViewString(positionKey,'scroll','0'))||0);document.querySelector<HTMLButtonElement>(`[data-outcome="${CSS.escape(digest)}"]`)?.focus({preventScroll:true})});return()=>cancelAnimationFrame(frame)},[selected,page,positionKey]);
 function open(i:DirectoryItem){saveViewString(positionKey,'scroll',String(pageScrollTop()));saveViewString(positionKey,'focus',i.preparationDigest);choose({work:i.preparationDigest,origin:i.originConversationId??''});scrollPageTo(0)}
 const items=page?.items.filter(i=>filter==='accepted'?i.deliveryAcceptanceStatus==='ACCEPTED':i.artifactCount>0)??[];
 return <main className="f3-work-page"><header className="f3-work-heading"><div><small>DELIVERABLES</small><h1>{selected?'成果预览':'成果与记录'}</h1><p>查看交付内容与依据；接受交付不代表业务问题已解决。</p></div>{selected?<button onClick={()=>choose({work:'',origin:'',workView:''})}>返回成果与记录</button>:<Link to="/work">返回会话</Link>}</header>
 {selected?<SelectedWork key={selected+origin+revision} digest={selected} origin={origin} version={revision} now={now}/>:<>
 <div className="f3-work-toolbar"><nav aria-label="成果与记录分组">{[['accepted','已确认成果'],['stage','阶段与执行记录']].map(([id,label])=><button key={id} aria-pressed={filter===id} onClick={()=>choose({filter:id,cursor:''})}>{label}</button>)}</nav><label>搜索工作<input value={query} onChange={e=>choose({q:e.target.value,cursor:''})}/></label><button onClick={()=>setRevision(v=>v+1)}>重新读取</button></div>
 {error?<p role="alert">{error}</p>:!page?<p role="status">正在读取当前页成果记录…</p>:<>
 <p>按当前可读任务分页查找；只核对本页，不是全部成果数量。打开一项后读取完整内容与依据。</p>
 {filter==='accepted'&&page.items.some(i=>i.deliveryAcceptanceStatus==='UNAVAILABLE')&&<p role="status">本页部分接受状态暂不可核实；未列出不代表未接受。</p>}
 <div className="f3-work-results">{items.map(i=><article className="f3-work-result" key={i.workflowRunId}><div className="f3-work-report-preview"><small>{filter==='accepted'?'原交付包已接受':'保存的阶段产物'}</small><h2>{i.title}</h2><p>已有 {i.artifactCount} 份产物，打开后阅读结论与依据。</p></div><dl><dt>更新</dt><dd>{formatTime(i.updatedAt??i.createdAt)}</dd><dt>来源</dt><dd>{i.originVerified?'原会话':i.originConversationId?'关联会话':'原会话待核实'}</dd></dl><footer><button className="f3-work-primary" data-outcome={i.preparationDigest} onClick={()=>open(i)}>阅读成果与依据</button>{i.originVerified&&i.originConversationId&&<Link to={'/work?'+new URLSearchParams({conversation:i.originConversationId})}>返回原会话</Link>}</footer></article>)}</div>
 {!items.length&&<p role="status">本页没有已核实的{filter==='accepted'?'已确认成果':'阶段产物'}；{page.nextCursor?'可继续查找下一批。':'已到本次分页末尾，不可读状态仍待核实。'}</p>}
 <nav className="f3-work-toolbar" aria-label="成果分页"><button disabled={!cursor} onClick={()=>choose({cursor:''})}>返回首页</button><button disabled={!page.nextCursor} onClick={()=>choose({cursor:page.nextCursor??''})}>下一页</button></nav>
 </>}
 </>}
 </main>;
}
