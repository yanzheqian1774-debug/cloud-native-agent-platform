/** Explicit v6 projection; model comparisons are not semantic or execution proof. */
import type {CatalogueCandidate,CatalogueView} from './conversationCatalogueProjection';
const object=(v:unknown):v is Record<string,unknown>=>!!v&&typeof v==='object'&&!Array.isArray(v);
const sha=(v:unknown):v is string=>typeof v==='string'&&/^[a-f0-9]{64}$/.test(v);
const text=(v:unknown,max=400):v is string=>typeof v==='string'&&v.length>0&&v.length<=max;
const invalid=():CatalogueView=>({state:'UNAVAILABLE',truncated:false,candidates:[],invalid:true});
const schemas=new Set(['document-review-source.v1','tabular-diagnostic-source.v1','sales-diagnostic-source.v1','synthetic-delivery-source.v1']);
const scope='FULL_AUTHORIZED_REGISTERED_SYNTHETIC_KNOWLEDGE_SCOPE';
function spans(value:unknown):value is Record<string,unknown>[] {
 return Array.isArray(value)&&value.length<=2&&value.every(e=>object(e)&&text(e.messageId,300)&&text(e.text)&&Number.isSafeInteger(e.start)&&Number.isSafeInteger(e.end)&&Number(e.start)>=0&&Number(e.end)>Number(e.start)&&Number(e.end)-Number(e.start)===[...String(e.text)].length);
}
function metadata(value:unknown,c:CatalogueCandidate):value is Record<string,unknown>[] {
 if(!Array.isArray(value)||value.length>4)return false;
 const paths=new Set<string>();
 for(const k of ['name','label','sourceTitle'] as const)if(c[k])paths.add(k);
 for(const k of ['periods','documentTitles'] as const)c[k]?.forEach((_,i)=>paths.add(k+'/'+i));
 c.documentMetadata?.forEach((d,i)=>{if(d.role==='SUBMISSION')paths.add('documentMetadata/'+i+'/title')});
 return value.every(e=>object(e)&&Object.keys(e).length===2&&typeof e.path==='string'&&paths.has(e.path)&&sha(e.valueDigest));
}
function scopeVerified(o:Record<string,unknown>):boolean {
 const b=o.scopeBasis,c=o.enumerationCoverage,reasons=o.truncationReasons;
 if(!object(b)||!object(c)||Object.values(c).some(v=>!Number.isSafeInteger(v)||Number(v)<0)||!Array.isArray(reasons)||new Set(reasons).size!==reasons.length||reasons.some(v=>!['FRAME_CANDIDATE_OR_BYTE_LIMIT','CONFIGURED_ENUMERATION_LIMIT','CONFIGURED_HEAD_UNAVAILABLE','READ_ELIGIBILITY_UNKNOWN','AUTHORITY_UNAVAILABLE','SOURCE_UNAVAILABLE'].includes(String(v)))||o.complete&&reasons.length>0)return false;
 if(b.kind==='CURRENT_STATIC_TEST_READ_KNOWLEDGE_TARGETS')return Object.keys(b).length===2&&sha(b.policyDigest)&&Object.keys(c).length===3&&['configuredCount','inspectedCount','currentHeadCount'].every(k=>k in c)&&Number(c.currentHeadCount)<=Number(c.inspectedCount)&&Number(c.inspectedCount)<=Number(c.configuredCount);
 return b.kind==='CURRENT_READ_REGISTERED_KNOWLEDGE'&&Object.keys(b).length===1&&Object.keys(c).length===1&&'observedCount' in c;
}
export function readMultisourceCatalogue(response:Record<string,unknown>):CatalogueView {
 const o=response.catalogueObservation,r=response.conversationRoute;
 if(!object(o)||!object(r)||o.protocol!=='catalogue-multisource.v1'||o.observationVersion!=='catalogue-observation.v3-multisource'||o.wireVersion!=='conversation-understanding-wire.v6-multisource'||o.state!=='AS_SENT_METADATA_CURRENT_READ'||o.adoption!=='NOT_ADOPTED'||o.executionStarted!==false||o.coverage!=='AUTHORIZED_REGISTERED_SYNTHETIC_KNOWLEDGE_ONLY'||o.scope!==scope||!['CURRENT_VERIFIED','UNAVAILABLE'].includes(String(o.authorityState))||typeof o.complete!=='boolean'||typeof o.truncated!=='boolean'||o.complete&&(o.authorityState!=='CURRENT_VERIFIED'||o.truncated)||!sha(o.frameDigest)||!sha(o.dialogueDigest)||!text(o.inputMessageId,256)||!text(o.rootMessageId,256)||!Array.isArray(o.candidates)||o.candidates.length>16||new TextEncoder().encode(JSON.stringify(o.candidates)).length>24000||!['AVAILABLE','EMPTY_OR_NOT_READABLE','UNAVAILABLE','PURPOSE_NOT_ADMITTED'].includes(String(o.status))||o.status!=='AVAILABLE'&&o.candidates.length)return invalid();
 if(!scopeVerified(o))return invalid();
 const candidates:CatalogueCandidate[]=[],tokens=new Set<string>(),sources=new Set<string>();
 for(const c of o.candidates){
  if(!object(c)||Object.keys(c).some(k=>!['token','source','sourceContentDigest','sourceSchema','name','label','sourceTitle','periods','documentTitles','documentMetadata'].includes(k))||!sha(c.token)||tokens.has(c.token)||!object(c.source)||Object.keys(c.source).length!==3||!text(c.source.resource_id,200)||!text(c.source.revision_id,200)||!sha(c.source.digest)||!sha(c.sourceContentDigest)||!schemas.has(String(c.sourceSchema)))return invalid();
  for(const k of ['name','label','sourceTitle'])if(c[k]!==undefined&&!text(c[k]))return invalid();
  for(const k of ['periods','documentTitles'])if(c[k]!==undefined&&(!Array.isArray(c[k])||c[k].length>4||!c[k].every(v=>text(v))))return invalid();
  if(c.documentMetadata!==undefined){if(!Array.isArray(c.documentMetadata)||c.documentMetadata.length>4)return invalid();for(const d of c.documentMetadata)if(!object(d)||Object.keys(d).some(k=>!['id','title','role','scope'].includes(k))||!text(d.id)||!text(d.title)||!['SUBMISSION','POLICY'].includes(String(d.role))||d.scope!==undefined&&!text(d.scope,200))return invalid();}
  const source=JSON.stringify(c.source);if(sources.has(source))return invalid();sources.add(source);tokens.add(c.token);
  candidates.push({...c,suggested:false} as CatalogueCandidate);
 }
 const d=r.sourceDecision;
 if(!object(d)||d.version!=='catalogue-source-intent.v3-multisource-comparison'||d.frameDigest!==o.frameDigest||d.dialogueDigest!==o.dialogueDigest||!sha(d.userMessageDigest)||!sha(d.decisionDigest)||d.basis!=='SYSTEM_INFERENCE_NOT_USER_CONFIRMATION'||d.relevanceBasis!=='MODEL_INFERENCE_OVER_VERIFIED_INPUTS_NOT_SEMANTIC_PROOF'||!['NONE','RECOMMEND','ASK_BUSINESS_CHOICE','CORRECT_PREEXECUTION','AUTO_USE_EXPLICIT_UNIQUE','AUTO_USE_RELEVANT_UNIQUE'].includes(String(d.intent))||!(d.token===null||typeof d.token==='string'&&tokens.has(d.token))||!Array.isArray(d.criticalUnknowns)||d.criticalUnknowns.length>3||new Set(d.criticalUnknowns).size!==d.criticalUnknowns.length||d.criticalUnknowns.some(k=>!['ENTITY','PERIOD','ENVIRONMENT'].includes(String(k)))||typeof d.selectionReason!=='string'||d.selectionReason.length>400||!spans(d.verifiedEvidence)||!Array.isArray(d.verifiedComparisons)||d.verifiedComparisons.length>16||!['ALL_SENT_CANDIDATES_COMPARED','INCOMPLETE_NOT_AUTOMATIC'].includes(String(d.comparisonState)))return invalid();
 const comparisons:NonNullable<CatalogueView['comparisons']>=[],seen=new Set<string>();
 for(const row of d.verifiedComparisons){
  if(!object(row)||typeof row.token!=='string'||!tokens.has(row.token)||seen.has(row.token)||row.frameDigest!==o.frameDigest||!['MATCH','NOT_MATCH','UNCERTAIN'].includes(String(row.match))||!text(row.reason,240)||!spans(row.verifiedEvidence)||!['VERIFIED_LITERAL_USER_SPANS','UNVERIFIED_MODEL_QUOTE'].includes(String(row.evidenceState)))return invalid();
  const c=candidates.find(c=>c.token===row.token)!;if(!metadata(row.verifiedMetadataEvidence,c))return invalid();
  seen.add(row.token);comparisons.push({token:row.token,match:row.match as 'MATCH'|'NOT_MATCH'|'UNCERTAIN',reason:row.reason,verified:row.evidenceState==='VERIFIED_LITERAL_USER_SPANS'&&row.verifiedEvidence.length>0&&row.verifiedMetadataEvidence.length>0});
 }
 const all=seen.size===tokens.size&&comparisons.every(x=>x.verified),matches=comparisons.filter(x=>x.match==='MATCH');
 if(d.comparisonState==='ALL_SENT_CANDIDATES_COMPARED'&&!all)return invalid();
 if(r.candidateFrameDigest!==o.frameDigest||r.candidateSuggestionState!=='READ_VERIFIED_AT_OBSERVATION_PROPOSAL_ONLY'||!Array.isArray(r.candidateSuggestions)||r.candidateSuggestions.length>2)return invalid();
 const suggested=new Set<string>();
 for(const x of r.candidateSuggestions){
  if(!object(x)||typeof x.token!=='string'||suggested.has(x.token)||x.frameDigest!==o.frameDigest||x.state!=='CURRENT_READ_VERIFIED')return invalid();
  const c=candidates.find(c=>c.token===x.token),comparison=comparisons.find(c=>c.token===x.token);
  if(!c||!comparison||comparison.match!=='MATCH'||!comparison.verified||!object(x.source)||Object.keys(x.source).length!==3||x.source.resource_id!==c.source.resource_id||x.source.revision_id!==c.source.revision_id||x.source.digest!==c.source.digest||x.sourceContentDigest!==c.sourceContentDigest)return invalid();
  suggested.add(x.token);c.suggested=true;
 }
 const chosen=candidates.find(x=>x.token===d.token);
 if(!chosen&&(!Array.isArray(d.verifiedMetadataEvidence)||d.verifiedMetadataEvidence.length!==0)||chosen&&!metadata(d.verifiedMetadataEvidence,chosen))return invalid();
 const auto=d.autoEligibility==='VERIFIED_UNIQUE_MATCH_IN_COMPLETE_SCOPE'&&d.comparisonState==='ALL_SENT_CANDIDATES_COMPARED'&&all&&matches.length===1&&!comparisons.some(x=>x.match==='UNCERTAIN')&&matches[0].token===d.token&&chosen?.suggested===true&&o.complete&&o.authorityState==='CURRENT_VERIFIED'&&!o.truncated&&o.status==='AVAILABLE'&&d.criticalUnknowns.length===0&&d.evidenceState==='VERIFIED_LITERAL_USER_SPANS'&&d.verifiedEvidence.some(e=>e.messageId==='user:'+o.inputMessageId)&&r.intent==='TASK'&&['INDEPENDENT','CURRENT_UNSTARTED_GOAL'].includes(String(r.relation))&&response.resultKind==='DRAFT_READY';
 return {state:o.status==='AVAILABLE'?'AVAILABLE':o.status==='EMPTY_OR_NOT_READABLE'?'EMPTY':'UNAVAILABLE',protocol:'catalogue-multisource.v1',frameDigest:o.frameDigest,truncated:o.truncated,complete:o.complete,dialogueDigest:o.dialogueDigest,inputMessageId:o.inputMessageId,rootMessageId:o.rootMessageId,candidates,criticalUnknowns:d.criticalUnknowns as string[],selectionReason:d.selectionReason,...(chosen&&comparisons.some(x=>x.token===chosen.token&&x.match==='MATCH'&&x.verified)?{matchedToken:chosen.token}:{}),comparisons,matchingComplete:all,...(auto?{autoSelection:{token:String(d.token),sourceDecisionDigest:d.decisionDigest,basis:'SYSTEM_INFERENCE_NOT_USER_CONFIRMATION' as const}}:{})};
}
