import {readMultisourceCatalogue} from './conversationMultisourceProjection';
/** Metadata is a proposal, never an adopted source or permission. */
export type CatalogueSource={resource_id:string;revision_id:string;digest:string};
export type CatalogueCandidate={token:string;source:CatalogueSource;sourceContentDigest:string;sourceSchema:string;sourceTitle?:string;documentMetadata?:{id:string;title:string;role:'SUBMISSION'|'POLICY';scope?:string}[];name?:string;label?:string;periods?:string[];documentTitles?:string[];suggested:boolean};
export type CatalogueView={state:'AVAILABLE'|'EMPTY'|'UNAVAILABLE'|'PENDING';frameDigest?:string;truncated:boolean;candidates:CatalogueCandidate[];invalid?:boolean;protocol?:'catalogue-dialogue.v1'|'catalogue-multisource.v1';matchingComplete?:boolean;comparisons?:{token:string;match:'MATCH'|'NOT_MATCH'|'UNCERTAIN';reason:string;verified:boolean}[];complete?:boolean;dialogueDigest?:string;inputMessageId?:string;rootMessageId?:string;criticalUnknowns?:string[];selectionReason?:string;matchedToken?:string;autoSelection?:{token:string;sourceDecisionDigest:string;basis:'SYSTEM_INFERENCE_NOT_USER_CONFIRMATION'}};
const sha=(v:unknown):v is string=>typeof v==='string'&&/^[a-f0-9]{64}$/.test(v);
const object=(v:unknown):v is Record<string,unknown>=>!!v&&typeof v==='object'&&!Array.isArray(v);
const text=(v:unknown,max=400):v is string=>typeof v==='string'&&v.length>0&&v.length<=max;
const schemas=new Set(['document-review-source.v1','tabular-diagnostic-source.v1','sales-diagnostic-source.v1','synthetic-delivery-source.v1']);
function exact(v:unknown):v is CatalogueSource{return object(v)&&Object.keys(v).length===3&&text(v.resource_id,200)&&text(v.revision_id,200)&&sha(v.digest)}
const same=(a:CatalogueSource,b:CatalogueSource)=>a.resource_id===b.resource_id&&a.revision_id===b.revision_id&&a.digest===b.digest;
const unavailable=():CatalogueView=>({state:'UNAVAILABLE',truncated:false,candidates:[],invalid:true});
export function readConversationCatalogue(response:unknown):CatalogueView|null{
 if(!object(response)||response.resultKind==='DIRECT_ANSWER')return null;
 const observation=response.catalogueObservation,route=response.conversationRoute;
 if(object(observation)&&observation.protocol==='catalogue-multisource.v1')return readMultisourceCatalogue(response);
 if(observation===undefined)return object(route)&&('candidateSuggestions'in route)?unavailable():null;
 if(!object(observation)||observation.executionStarted!==false)return unavailable();
 if(observation.state==='RECEIPT_ONLY')return Array.isArray(observation.candidates)&&observation.candidates.length===0?{state:'PENDING',truncated:false,candidates:[]}:unavailable();
 if(observation.adoption!=='NOT_ADOPTED')return unavailable();
 if(observation.state==='AS_SENT_METADATA_UNAVAILABLE')return unavailable();
 if(observation.state!=='AS_SENT_METADATA_CURRENT_READ'||!sha(observation.frameDigest)||observation.coverage!=='AUTHORIZED_REGISTERED_SYNTHETIC_KNOWLEDGE_ONLY'||typeof observation.truncated!=='boolean'||!Array.isArray(observation.candidates)||observation.candidates.length>8)return unavailable();
 const dialogue=['observationVersion','protocol','wireVersion'].some(k=>observation[k]!==undefined);
 if(dialogue&&(observation.observationVersion!=='catalogue-observation.v2-dialogue'||observation.protocol!=='catalogue-dialogue.v1'||observation.wireVersion!=='conversation-understanding-wire.v5-dialogue'||typeof observation.complete!=='boolean'||!sha(observation.dialogueDigest)||!text(observation.inputMessageId,256)||!text(observation.rootMessageId,256)))return unavailable();
 if(new TextEncoder().encode(JSON.stringify(observation.candidates)).length>12000)return unavailable();
 if(!['AVAILABLE','EMPTY_OR_NOT_READABLE','UNAVAILABLE','PURPOSE_NOT_ADMITTED'].includes(String(observation.status)))return unavailable();
 if(observation.status!=='AVAILABLE'&&observation.candidates.length)return unavailable();
 const candidates:CatalogueCandidate[]=[],tokens=new Set<string>();
 for(const item of observation.candidates){
  if(!object(item)||Object.keys(item).some(k=>![...'token,source,sourceContentDigest,sourceSchema,name,label,periods,documentTitles'.split(','),...(dialogue?['sourceTitle','documentMetadata']:[])].includes(k))||!sha(item.token)||tokens.has(item.token)||!exact(item.source)||!sha(item.sourceContentDigest)||typeof item.sourceSchema!=='string'||!schemas.has(item.sourceSchema))return unavailable();
  for(const k of ['name','label',...(dialogue?['sourceTitle']:[])])if(item[k]!==undefined&&!text(item[k]))return unavailable();
  for(const k of ['periods','documentTitles'])if(item[k]!==undefined&&(!Array.isArray(item[k])||item[k].length>4||!item[k].every(v=>text(v))))return unavailable();
  if(item.documentMetadata!==undefined){if(!Array.isArray(item.documentMetadata)||item.documentMetadata.length>4)return unavailable();for(const doc of item.documentMetadata)if(!object(doc)||Object.keys(doc).some(k=>!['id','title','role','scope'].includes(k))||!text(doc.id)||!text(doc.title)||!['SUBMISSION','POLICY'].includes(String(doc.role))||doc.scope!==undefined&&!text(doc.scope,200))return unavailable();}
  tokens.add(item.token);candidates.push({...item,suggested:false} as CatalogueCandidate);
 }
 if(object(route)&&'candidateSuggestions'in route){
  if(route.candidateSuggestionState!=='READ_VERIFIED_AT_OBSERVATION_PROPOSAL_ONLY'||route.candidateFrameDigest!==observation.frameDigest||!Array.isArray(route.candidateSuggestions)||route.candidateSuggestions.length>2)return unavailable();
  const selected=new Set<string>();
  for(const suggestion of route.candidateSuggestions){
   if(!object(suggestion)||!sha(suggestion.token)||selected.has(suggestion.token)||suggestion.frameDigest!==observation.frameDigest||suggestion.state!=='CURRENT_READ_VERIFIED'||!exact(suggestion.source)||!sha(suggestion.sourceContentDigest))return unavailable();
   const item=candidates.find(x=>x.token===suggestion.token);if(!item||!same(item.source,suggestion.source)||item.sourceContentDigest!==suggestion.sourceContentDigest)return unavailable();
   selected.add(suggestion.token);item.suggested=true;
  }
 }
 const decision=dialogue&&object(route)?readDialogueDecision(route.sourceDecision,observation,candidates,response):null;if(dialogue&&!decision)return unavailable();
 return {...(dialogue?{protocol:'catalogue-dialogue.v1' as const,complete:observation.complete as boolean,dialogueDigest:observation.dialogueDigest as string,inputMessageId:observation.inputMessageId as string,rootMessageId:observation.rootMessageId as string,...decision}:{}),state:observation.status==='AVAILABLE'?'AVAILABLE':observation.status==='EMPTY_OR_NOT_READABLE'?'EMPTY':'UNAVAILABLE',frameDigest:observation.frameDigest,truncated:observation.truncated,candidates};
}

export function hasCatalogueEvidence(response:unknown){return object(response)&&('catalogueObservation'in response||object(response.conversationRoute)&&('candidateFrameDigest'in response.conversationRoute||'candidateSuggestions'in response.conversationRoute))}

function readDialogueDecision(value:unknown,observation:Record<string,unknown>,candidates:CatalogueCandidate[],response:Record<string,unknown>):Pick<CatalogueView,'criticalUnknowns'|'selectionReason'|'matchedToken'|'autoSelection'>|null{
 if(!object(value)||value.version!=='catalogue-source-intent.v2-business-inference'||value.frameDigest!==observation.frameDigest||value.dialogueDigest!==observation.dialogueDigest||!sha(value.userMessageDigest)||!sha(value.decisionDigest)||value.basis!=='SYSTEM_INFERENCE_NOT_USER_CONFIRMATION'||!['NONE','RECOMMEND','ASK_BUSINESS_CHOICE','CORRECT_PREEXECUTION','AUTO_USE_EXPLICIT_UNIQUE','AUTO_USE_RELEVANT_UNIQUE'].includes(String(value.intent))||!(value.token===null||sha(value.token)&&candidates.some(c=>c.token===value.token))||!Array.isArray(value.criticalUnknowns)||value.criticalUnknowns.length>3||new Set(value.criticalUnknowns).size!==value.criticalUnknowns.length||value.criticalUnknowns.some(k=>!['ENTITY','PERIOD','ENVIRONMENT'].includes(String(k)))||typeof value.selectionReason!=='string'||value.selectionReason.length>400||!Array.isArray(value.verifiedEvidence)||value.verifiedEvidence.length>2||!Array.isArray(value.verifiedMetadataEvidence)||value.verifiedMetadataEvidence.length>4)return null;
 for(const span of value.verifiedEvidence)if(!object(span)||!text(span.messageId,300)||!text(span.text)||!Number.isSafeInteger(span.start)||!Number.isSafeInteger(span.end)||Number(span.start)<0||Number(span.end)<=Number(span.start))return null;
 for(const evidence of value.verifiedMetadataEvidence)if(!object(evidence)||!text(evidence.path,400)||!sha(evidence.valueDigest))return null;
 const literal=value.intent==='AUTO_USE_EXPLICIT_UNIQUE'&&value.autoEligibility==='VERIFIED_UNIQUE_EXPLICIT_INFERENCE',business=value.intent==='AUTO_USE_RELEVANT_UNIQUE'&&value.autoEligibility==='VERIFIED_UNIQUE_BUSINESS_INFERENCE'&&value.relevance==='DIRECT_USER_GOAL_MATCH'&&value.verifiedMetadataEvidence.length>0&&Boolean(value.selectionReason.trim());
 const auto=(literal||business)&&observation.complete===true&&observation.truncated===false&&observation.status==='AVAILABLE'&&candidates.length===1&&value.token===candidates[0].token&&candidates[0].suggested&&value.criticalUnknowns.length===0&&value.evidenceState==='VERIFIED_LITERAL_USER_SPANS'&&value.verifiedEvidence.some(e=>object(e)&&e.messageId==='user:'+observation.inputMessageId)&&object(response.conversationRoute)&&response.conversationRoute.intent==='TASK'&&['INDEPENDENT','CURRENT_UNSTARTED_GOAL'].includes(String(response.conversationRoute.relation))&&response.resultKind==='DRAFT_READY';
 const matched=sha(value.token)&&value.relevance==='DIRECT_USER_GOAL_MATCH'&&['RECOMMEND','CORRECT_PREEXECUTION','AUTO_USE_EXPLICIT_UNIQUE','AUTO_USE_RELEVANT_UNIQUE'].includes(String(value.intent))&&value.verifiedEvidence.length>0&&value.verifiedMetadataEvidence.length>0;
 return {criticalUnknowns:value.criticalUnknowns as string[],selectionReason:value.selectionReason,...(matched?{matchedToken:String(value.token)}:{}),...(auto?{autoSelection:{token:String(value.token),sourceDecisionDigest:value.decisionDigest,basis:'SYSTEM_INFERENCE_NOT_USER_CONFIRMATION' as const}}:{})};
}

/** A bounded discovery observation, never proof that material is absent. */
export function incompleteCatalogueWithoutMatch(view:CatalogueView|null,selectedToken?:unknown){
 return Boolean((view?.protocol==='catalogue-dialogue.v1'||view?.protocol==='catalogue-multisource.v1')&&['AVAILABLE','EMPTY'].includes(view.state)&&(view.complete===false||view.truncated)&&!view.candidates.some(item=>item.suggested||item.token===view.matchedToken||item.token===selectedToken));
}

/** No v6 selection owner has been composed in this first codec group. */
export function catalogueSelectionVersionSupported(protocol:unknown,enabled=false){return protocol===undefined||protocol==='catalogue-dialogue.v1'||protocol==='catalogue-multisource.v1'&&enabled}
