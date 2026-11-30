import {useState} from 'react';
import {createRoot} from 'react-dom/client';
import {useConversationMessages} from '../../../src/problems/useConversationMessages';
import type {WorkbenchSession} from '../../../src/api/businessWorkspace';
const session:WorkbenchSession={schemaVersion:'workbench-session.v1',principal:{principalId:'human:ordinary',tenantId:'tenant',securityDomain:'domain'},session:{expiresAt:'2027-01-01',idleExpiresAt:'2027-01-01'},csrfToken:'synthetic'};
export function Harness(){const [draft,setDraft]=useState('');const state=useConversationMessages('alpha',session,true);return <main><label>原草稿<textarea value={draft} onChange={e=>setDraft(e.target.value)}/></label><button onClick={()=>void state.more()}>读取更早</button><button onClick={()=>void state.load()}>刷新</button><p role="alert">{state.error}</p><output aria-label="链接状态">{state.linksReady?'ready':'waiting'}</output><output aria-label="能力状态">{state.capabilityReady?'ready':'waiting'}</output><p>{state.capabilityMessage?.content}</p><ul>{state.data?.links.map(link=><li key={link.link_id}>{link.title}</li>)}</ul><ol>{state.data?.messages.map(message=><li key={message.message_id} data-message={message.message_id}>{message.content}</li>)}</ol></main>}
createRoot(document.getElementById('root')!).render(<Harness/>);
