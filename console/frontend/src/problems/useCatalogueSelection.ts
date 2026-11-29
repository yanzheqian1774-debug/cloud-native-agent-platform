import {useEffect,useEffectEvent,useLayoutEffect,useRef,useState} from 'react';
import {readWorkbenchSession,type WorkbenchSession} from '../api/businessWorkspace';
import {readConversationJournal,saveConversationJournal,canContinueCurrentWork,type GoalReference} from '../api/conversationGoals';
import {parseSelectionCommand,readCatalogueSelection,selectCatalogueSource,validateSelectionReceipt,journalCarriesSelection,selectionCommandFromRecord,selectionVersion,inferenceSelectionVersion,multisourceSelectionVersion,multisourceInferenceSelectionVersion,sameSelectionRecord,type CatalogueSelectionCommand} from '../api/catalogueSourceSelection';
import {conversationScope} from './conversationViewState';
import {saveViewString} from './workViewState';
import {catalogueSelectionVersionSupported,type CatalogueCandidate,type CatalogueView} from './conversationCatalogueProjection';
export type CatalogueSelectionContext={enabled:boolean;inferenceEnabled?:boolean;currentSelection?:{recordDigest:string;receipt:Record<string,unknown>};eligible:boolean;journalInvocationVersion:number;chat:string;message:string;goal:GoalReference|null;session:WorkbenchSession;onContinued:()=>Promise<void>};
const object=(v:unknown):v is Record<string,unknown>=>!!v&&typeof v==='object'&&!Array.isArray(v);
export function useCatalogueSelection(context:CatalogueSelectionContext|undefined,view:CatalogueView|null,result:unknown){
 const [busy,setBusy]=useState(false),[notice,setNotice]=useState(''),[unknown,setUnknown]=useState(false),flight=useRef(false),alive=useRef(true);
 useEffect(()=>{alive.current=true;return()=>{alive.current=false}},[]);
 const [readSelection,setReadSelection]=useState<{key:string;token:string|null;verified:boolean}|null>(null);
 const selectionKey=JSON.stringify([context?.session.principal,context?.chat,context?.message,context?.goal?.goalId,view?.frameDigest,context?.currentSelection?.recordDigest]);
 const selectedToken=readSelection?.key===selectionKey?readSelection.token:null;
 useEffect(()=>{
  const prior=context?.currentSelection,record=prior?.receipt,command=selectionCommandFromRecord(record);
  if(!context?.enabled||!prior||!record||!command||record.goalId!==(context.goal?.goalId??null)||typeof record.message!=='string'||!object(record.selectedBusinessSource))return;
  const source=record.selectedBusinessSource.source;if(!object(source)||typeof source.resource_id!=='string'||typeof source.revision_id!=='string'||typeof source.digest!=='string'||typeof record.selectedBusinessSource.sourceContentDigest!=='string'||typeof record.selectedBusinessSource.sourceSchema!=='string')return;
  const priorCandidate:CatalogueCandidate={token:command.candidateToken,source:{resource_id:source.resource_id,revision_id:source.revision_id,digest:source.digest},sourceContentDigest:record.selectedBusinessSource.sourceContentDigest,sourceSchema:record.selectedBusinessSource.sourceSchema,suggested:false};
  let live=true;const expectedScope=conversationScope(context.session);
  void(async()=>{try{
   const before=await readWorkbenchSession();if(conversationScope(before)!==expectedScope)throw Error('IDENTITY_CHANGED');
   const value=await readCatalogueSelection(context.chat,record.message as string,command.requestKey,command.version),after=await readWorkbenchSession();if(conversationScope(after)!==expectedScope)throw Error('IDENTITY_CHANGED');
   const receipt=validateSelectionReceipt(value,{command,candidate:priorCandidate,conversation:context.chat,message:record.message as string,session:after});if(receipt.recordDigest!==prior.recordDigest||!sameSelectionRecord(receipt.selection,record))throw Error('SELECTION_CHANGED');
   const current=command.frameDigest===view?.frameDigest&&view.candidates.some(item=>item.token===command.candidateToken);
   if(live)setReadSelection({key:selectionKey,token:current?command.candidateToken:null,verified:true});
  }catch{if(live)setReadSelection({key:selectionKey,token:null,verified:false})}})();return()=>{live=false};
 },[selectionKey,context?.enabled,context?.currentSelection,context?.session,context?.chat,view]);

 const protocolWritable=catalogueSelectionVersionSupported(view?.protocol,context?.enabled);
 const ready=Boolean(protocolWritable&&context?.enabled&&context.eligible&&(!context.currentSelection||readSelection?.key===selectionKey&&readSelection.verified)&&view?.state==='AVAILABLE'&&view.frameDigest&&object(result)&&result.state==='SUCCEEDED'&&result.resultKind==='DRAFT_READY'&&result.problemId==null&&result.inputSource==null&&typeof result.invocationId==='string'&&Number.isSafeInteger(result.aggregateVersion)&&result.aggregateVersion===context.journalInvocationVersion&&object(result.draft)&&typeof result.draft.title==='string'&&Boolean(result.draft.title.trim())&&typeof result.draft.description==='string'&&Boolean(result.draft.description.trim()));
 const scope=context?conversationScope(context.session):'',storage=context?'catalogue-selection:'+JSON.stringify([context.session.principal,context.chat,context.message,context.goal?.goalId??null,view?.frameDigest]):'';
 const activeKey=JSON.stringify([scope,context?.chat,context?.message,context?.goal?.goalId,context?.goal?.goalDigest,context?.enabled,context?.eligible,view?.frameDigest,object(result)?[result.invocationId,result.aggregateVersion,result.state,result.resultKind,result.problemId]:null]),currentKey=useRef(activeKey);useLayoutEffect(()=>{currentKey.current=activeKey},[activeKey]);
 function rawPending(){if(!storage)return '';try{return sessionStorage.getItem('work-view.v1:'+storage+':pending')??''}catch{return '!UNREADABLE_PENDING_STORE!'}}
 function pending(){try{const raw=rawPending();return raw&&raw.length<4000?parseSelectionCommand(JSON.parse(raw)):null}catch{return null}}
 function store(value:CatalogueSelectionCommand|null){saveViewString(storage,'pending',value?JSON.stringify(value):'')}
 async function choose(candidate:CatalogueCandidate,recover=false,inferred=false){
  if(!protocolWritable||(!ready&&!(recover&&pending()))||!context||!view?.frameDigest||!object(result)||flight.current)return;
  const activeContext=context,activeScope=scope,capturedKey=activeKey;flight.current=true;setBusy(true);setNotice('正在核对这份资料与原问题的接续记录。');
  const live=()=>alive.current&&currentKey.current===capturedKey;
  const verify=async()=>{const session=await readWorkbenchSession();if(!live()||conversationScope(session)!==activeScope)throw Error('CATALOGUE_SELECTION_IDENTITY_CHANGED');return session};
  let command=pending();const existed=Boolean(command);
  try{
   if(rawPending()&&!command)throw Error('CATALOGUE_SELECTION_PENDING_INVALID');
   const session=await verify();
   if(command){
    if(command.invocationId!==result.invocationId||command.frameDigest!==view.frameDigest||command.expectedGoalId!==(context.goal?.goalId??null))throw Error('CATALOGUE_SELECTION_PENDING_CONTEXT_CHANGED');
    candidate=view.candidates.find(item=>item.token===command!.candidateToken)!;if(!candidate)throw Error('CATALOGUE_SELECTION_PENDING_CANDIDATE_CHANGED');
   }else{
    if(recover){setUnknown(false);setNotice('未找到本地待核实命令，请先核对原会话记录。');return}
    const journal=await readConversationJournal<Record<string,unknown>>(context.chat,context.goal);await verify();if(!canContinueCurrentWork(journal.currentWork,session.principal.principalId))throw Error('CONVERSATION_CURRENT_WORK_READ_ONLY');const state=journal.state,draft=state?.draft,previous=state?.catalogueSelection;
    if(!state||!object(draft)||draft.invocationId!==result.invocationId||!['UNDERSTAND','CLARIFY','CREATE'].includes(String(state.phase))||['pending','error','problem','planning','run','execution'].some(k=>Boolean(state[k]))||!Number.isSafeInteger(journal.version))throw Error('CATALOGUE_SELECTION_CURRENT_WORK_CHANGED');
    if(inferred&&(!context.inferenceEnabled||view.autoSelection?.token!==candidate.token))throw Error('CATALOGUE_INFERENCE_UNAVAILABLE');
    command={...(inferred?{basis:'SYSTEM_INFERENCE_NOT_USER_CONFIRMATION' as const,sourceDecisionDigest:view.autoSelection!.sourceDecisionDigest}:{}),version:view.protocol==='catalogue-multisource.v1'?(inferred?multisourceInferenceSelectionVersion:multisourceSelectionVersion):(inferred?inferenceSelectionVersion:selectionVersion),requestKey:'catalogue:'+crypto.randomUUID(),invocationId:String(result.invocationId),expectedInvocationVersion:Number(result.aggregateVersion),frameDigest:view.frameDigest,candidateToken:candidate.token,expectedJournalVersion:journal.version,expectedGoalId:context.goal?.goalId??null,expectedPreviousSelectionDigest:object(previous)&&typeof previous.recordDigest==='string'?previous.recordDigest:null};
    if(!parseSelectionCommand(command))throw Error('CATALOGUE_SELECTION_COMMAND_INVALID');store(command);if(JSON.stringify(pending())!==JSON.stringify(command))throw Error('CATALOGUE_SELECTION_RECOVERY_NOT_PERSISTED');
   }
   let value:unknown;
   if(recover){value=await readCatalogueSelection(context.chat,context.message,command.requestKey,command.version)}else{
    // A retained command is recovered by GET first; another explicit click may
    // resend only this exact body/key after an authoritative NOT_FOUND.
    if(unknown||existed){try{value=await readCatalogueSelection(context.chat,context.message,command.requestKey,command.version)}catch(error){if((error as {reasonCode?:string}).reasonCode!=='CATALOGUE_SELECTION_NOT_FOUND')throw error}}
    if(value===undefined){const fresh=await verify();value=await selectCatalogueSource(context.chat,context.message,fresh.csrfToken,command)}
   }
   await verify();const receipt=validateSelectionReceipt(value,{command,candidate,conversation:context.chat,message:context.message,session});
   const current=await readConversationJournal<Record<string,unknown>>(context.chat,context.goal);await verify();if(!canContinueCurrentWork(current.currentWork,session.principal.principalId))throw Error('CONVERSATION_CURRENT_WORK_READ_ONLY');const state=current.state,proof=state?.catalogueSelection;
   if(!state||!object(proof)||!journalCarriesSelection(state,receipt)||!object(state.draft)||state.draft.invocationId!==command.invocationId||state.draft.inputSource!=null)throw Error('CATALOGUE_SELECTION_CURRENT_RECEIPT_CHANGED');
   if(view.criticalUnknowns?.length){if(live()){store(null);setUnknown(false);setNotice('资料已保存；仍需补充当前问题中的必要范围信息，原工作尚未开始。');await activeContext.onContinued()}return}
   if(['UNDERSTAND','CLARIFY'].includes(String(state.phase))){if(['pending','error','problem','planning','run','execution'].some(k=>Boolean(state[k])))throw Error('CATALOGUE_SELECTION_CURRENT_WORK_CHANGED');const fresh=await verify();const written=await saveConversationJournal<Record<string,unknown>>(context.chat,fresh.csrfToken,{expectedVersion:current.version,state:{...state,phase:'CREATE'}},context.goal);await verify();if(written.version!==current.version+1||!object(written.state)||written.state.phase!=='CREATE'||!journalCarriesSelection(written.state,receipt)||!object(written.state.draft)||written.state.draft.invocationId!==command.invocationId||written.state.draft.inputSource!=null)throw Error('CATALOGUE_SELECTION_CREATE_CAS_UNVERIFIED')}
   else if(state.phase!=='CREATE'&&!state.problem)throw Error('CATALOGUE_SELECTION_CONTINUATION_UNVERIFIED');
   // Original Journey reloads the authoritative CREATE journal and follows its
   // existing durable claim/create/admission chain; no model or message is made.
   if(live()){store(null);setUnknown(false);setNotice('资料选择已保存，正在按原目标核对后续办理条件。');await activeContext.onContinued()}
  }catch{if(live()){setUnknown(Boolean(rawPending()));setNotice('尚未核实本次资料选择或后续办理是否完成。原问题、输入和命令记录保留；不会换新命令或重复调用模型。')}}finally{flight.current=false;if(alive.current)setBusy(false)}
 }
 const attemptedInference=useRef(new Set<string>());
 const applyInference=useEffectEvent((candidate:CatalogueCandidate)=>{void choose(candidate,false,true)});
 const auto=view?.autoSelection,currentPending=rawPending();
 useEffect(()=>{if(!ready||!context?.inferenceEnabled||selectedToken||!auto||busy||unknown||currentPending)return;const candidate=view?.candidates.find(item=>item.token===auto.token),key=activeKey+':'+auto.sourceDecisionDigest;if(!candidate||attemptedInference.current.has(key))return;attemptedInference.current.add(key);applyInference(candidate)},[ready,context?.inferenceEnabled,selectedToken,auto,view,activeKey,busy,unknown,currentPending]);
 return {ready,busy,notice,unknown,selectedToken,selectionUnverified:Boolean(context?.currentSelection&&!(readSelection?.key===selectionKey&&readSelection.verified)),pending:Boolean(context?.enabled&&rawPending()),invalidPending:Boolean(context?.enabled&&rawPending()&&!pending()),choose,recover:()=>{const command=pending(),candidate=view?.candidates.find(x=>x.token===command?.candidateToken);if(candidate)return choose(candidate,true)},hasPending:()=>Boolean(pending())};
}
