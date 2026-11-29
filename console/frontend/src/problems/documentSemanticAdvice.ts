export type Citation={documentId:string;documentDigest:string;startLine:number;endLine:number;quote:string};
type Finding={kind:string;statement:string;citations:Citation[];origin:string;semanticTruthVerified:false};
type Criterion={criterion:string;rationale:string;citations:Citation[];state:string};
type Advice={state:string;findings:Finding[];criterionSuggestions:Criterion[];limitations:string[]};
const object=(v:unknown):v is Record<string,unknown>=>Boolean(v)&&typeof v==='object'&&!Array.isArray(v);
const hash=(v:unknown)=>typeof v==='string'&&/^[0-9a-f]{64}$/.test(v);
const citation=(v:unknown):v is Citation=>object(v)&&typeof v.documentId==='string'&&hash(v.documentDigest)&&Number.isInteger(v.startLine)&&Number(v.startLine)>0&&Number.isInteger(v.endLine)&&Number(v.endLine)>=Number(v.startLine)&&typeof v.quote==='string'&&v.quote.length>0;
export function semanticAdvice(review:unknown):Advice|null{
 if(!object(review)||!object(review.semanticReview))return null;
 const a=review.semanticReview;
 if(a.schemaVersion!=='document-semantic-advice.v1'||a.origin!=='MODEL_INFERENCE_ADVISORY'||a.semanticTruthVerified!==false||a.businessAcceptance!==false||a.formalCriteriaChanged!==false||a.citationVerification!=='EXACT_TEXT_ONLY'||!hash(a.goalDigest)||!hash(a.internalCriteriaDigest)||a.sourceDigest!==review.sourceDigest||!object(a.sourceSnapshot)||!object(review.sourceSnapshot)||a.sourceSnapshot.resource_id!==review.sourceSnapshot.resource_id||a.sourceSnapshot.revision_id!==review.sourceSnapshot.revision_id||a.sourceSnapshot.digest!==review.sourceSnapshot.digest||a.scope!==review.scope||!['ISSUES_SUGGESTED','NO_ADDITIONAL_ISSUE_IDENTIFIED_BY_MODEL','NOT_ASSESSED'].includes(String(a.state)))return null;
 if(!Array.isArray(a.findings)||a.findings.length>3||!a.findings.every(f=>object(f)&&['POSSIBLE_AMBIGUITY','POSSIBLE_CONFLICT','INFORMATION_GAP_TO_CONFIRM','CONTEXTUAL_RECOMMENDATION'].includes(String(f.kind))&&typeof f.statement==='string'&&f.origin==='MODEL_INFERENCE_ADVISORY'&&f.semanticTruthVerified===false&&Array.isArray(f.citations)&&f.citations.length>0&&f.citations.every(citation)))return null;
 if((a.state==='ISSUES_SUGGESTED')!==Boolean(a.findings.length)||!Array.isArray(a.criterionSuggestions)||a.criterionSuggestions.length>3||!a.criterionSuggestions.every(c=>object(c)&&typeof c.criterion==='string'&&typeof c.rationale==='string'&&c.state==='SUGGESTED_NOT_ADOPTED'&&Array.isArray(c.citations)&&c.citations.length>0&&c.citations.every(citation))||!Array.isArray(a.limitations)||!a.limitations.every(l=>typeof l==='string')||(a.state==='NOT_ASSESSED'&&a.criterionSuggestions.length))return null;
 return a as unknown as Advice;
}
