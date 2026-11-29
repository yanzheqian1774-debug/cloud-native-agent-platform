import {test,expect} from '@playwright/test';
import {readFileSync} from 'node:fs';
const fixture=JSON.parse(readFileSync(new URL('../fixtures/catalogue_multisource_projection.json',import.meta.url),'utf8'));
import {readConversationCatalogue,catalogueSelectionVersionSupported} from '../../src/problems/conversationCatalogueProjection';
const copy=()=>structuredClone(fixture);
test('complete16 is read as explicit v6 model comparison but no old selection owner writes',()=>{
 const view=readConversationCatalogue(copy());
 expect(view?.protocol).toBe('catalogue-multisource.v1');expect(view?.candidates).toHaveLength(16);
 expect(view?.comparisons?.filter(x=>x.match==='MATCH')).toHaveLength(1);expect(view?.autoSelection?.token).toBe(view?.candidates[0].token);
 expect(catalogueSelectionVersionSupported(view?.protocol)).toBe(false);
 expect(catalogueSelectionVersionSupported('catalogue-dialogue.v1')).toBe(true);
 expect(catalogueSelectionVersionSupported(undefined)).toBe(true);
});
test('partial scope and authority unknown cannot use a visible match as uniqueness',()=>{
 for(const fault of ['partial','authority']){const value=copy();if(fault==='partial'){value.catalogueObservation.complete=false;value.catalogueObservation.truncated=true}else{value.catalogueObservation.complete=false;value.catalogueObservation.authorityState='UNAVAILABLE'}expect(readConversationCatalogue(value)?.autoSelection).toBeUndefined()}
});
test('two matches or one uncertain comparison disables automatic adoption',()=>{
 for(const match of ['MATCH','UNCERTAIN']){const value=copy();value.conversationRoute.sourceDecision.verifiedComparisons[1].match=match;expect(readConversationCatalogue(value)?.autoSelection).toBeUndefined()}
});
test('an unrelated comparison cannot masquerade as recommendation',()=>{
 const value=copy();value.conversationRoute.sourceDecision.verifiedComparisons[0].match='NOT_MATCH';expect(readConversationCatalogue(value)?.state).toBe('UNAVAILABLE');
});
test('wrong snapshot, old v5 identity and duplicate comparison are not reinterpreted',()=>{
 for(const fault of ['frame','version','duplicate']){const value=copy();if(fault==='frame')value.conversationRoute.candidateSuggestions[0].frameDigest='f'.repeat(64);if(fault==='version')value.catalogueObservation.wireVersion='conversation-understanding-wire.v5-dialogue';if(fault==='duplicate')value.conversationRoute.sourceDecision.verifiedComparisons[1]=structuredClone(value.conversationRoute.sourceDecision.verifiedComparisons[0]);expect(readConversationCatalogue(value)?.state).toBe('UNAVAILABLE')}
});
test('ordinary direct answer shows no task catalogue and unknown protocol cannot write',()=>{
 const value=copy();value.resultKind='DIRECT_ANSWER';expect(readConversationCatalogue(value)).toBeNull();expect(catalogueSelectionVersionSupported('unknown.v99')).toBe(false);
});

test('v6 rejects dishonest scope and incomplete enumeration presented as complete',()=>{
 for(const mutate of [
  (o:Record<string,unknown>)=>{o.scopeBasis={kind:'ALL_TENANT_DATA'}},
  (o:Record<string,unknown>)=>{o.enumerationCoverage={observedCount:true}},
  (o:Record<string,unknown>)=>{o.truncationReasons=['CONFIGURED_ENUMERATION_LIMIT'];o.complete=true},
 ]){
  const value=structuredClone(fixture);mutate(value.catalogueObservation);
  expect(readConversationCatalogue(value)?.invalid).toBe(true);
 }
});

import {readCatalogueDialogueCapability} from '../../src/api/catalogueDialogueContract';
import {parseSelectionCommand,multisourceSelectionVersion,multisourceInferenceSelectionVersion} from '../../src/api/catalogueSelectionContract';
import {incompleteCatalogueWithoutMatch} from '../../src/problems/conversationCatalogueProjection';
export const multisourceCapability={protocol:'catalogue-multisource.v1',adapterRevision:'v6-catalogue-multisource',wireVersion:'conversation-understanding-wire.v6-multisource',observationVersion:'catalogue-observation.v3-multisource',singleUnderstandingPerUserTurn:true,purposeScopeEligible:true,maximumCandidates:16,maximumDependencies:48,sourceSelectionVersions:[multisourceSelectionVersion,multisourceInferenceSelectionVersion]};
test('normal v6 availability is exact and separate from old owner availability',()=>{
 expect(readCatalogueDialogueCapability(multisourceCapability)).toEqual(multisourceCapability);
 expect(readCatalogueDialogueCapability({...multisourceCapability,sourceSelectionVersions:[]})).not.toBeNull();
 for(const delta of [{maximumCandidates:8},{wireVersion:'conversation-understanding-wire.v5-dialogue'},{sourceSelectionVersions:[multisourceInferenceSelectionVersion]}])expect(()=>readCatalogueDialogueCapability({...multisourceCapability,...delta})).toThrow();
 const command={version:multisourceInferenceSelectionVersion,requestKey:'new-choice',invocationId:'actual',expectedInvocationVersion:3,frameDigest:'a'.repeat(64),candidateToken:'b'.repeat(64),expectedJournalVersion:1,expectedGoalId:null,expectedPreviousSelectionDigest:null,basis:'SYSTEM_INFERENCE_NOT_USER_CONFIRMATION',sourceDecisionDigest:'c'.repeat(64)};
 expect(parseSelectionCommand(command)).toEqual(command);expect(parseSelectionCommand({...command,basis:'USER_CONFIRMED'})).toBeNull();
 const view=readConversationCatalogue(copy());expect(catalogueSelectionVersionSupported(view?.protocol,true)).toBe(true);
});
test('v6 incomplete discovery preserves Root current presentation without inventing matches',()=>{
 const value=copy();value.catalogueObservation.complete=false;value.catalogueObservation.truncated=true;
 value.conversationRoute.candidateSuggestions=[];value.conversationRoute.sourceDecision.token=null;
 value.conversationRoute.sourceDecision.verifiedMetadataEvidence=[];value.conversationRoute.sourceDecision.intent='NONE';
 const view=readConversationCatalogue(value);expect(incompleteCatalogueWithoutMatch(view)).toBe(true);
 expect(incompleteCatalogueWithoutMatch(view,view?.candidates[0].token)).toBe(false);
});
