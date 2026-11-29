/** Closed opt-in protocol. Presence is availability, never caller authority. */
export const dialogueProtocol='catalogue-dialogue.v1' as const;
export const multisourceProtocol='catalogue-multisource.v1' as const;
export type CatalogueProtocol=typeof dialogueProtocol|typeof multisourceProtocol;
export function isCatalogueProtocol(value:unknown):value is CatalogueProtocol{return value===dialogueProtocol||value===multisourceProtocol}
export type CatalogueMultisourceCapability={protocol:typeof multisourceProtocol;adapterRevision:'v6-catalogue-multisource';wireVersion:'conversation-understanding-wire.v6-multisource';observationVersion:'catalogue-observation.v3-multisource';singleUnderstandingPerUserTurn:true;purposeScopeEligible:boolean;maximumCandidates:16;maximumDependencies:48;sourceSelectionVersions:('catalogue-source-selection.v3-multisource'|'catalogue-source-selection.v3-multisource-inference')[]};
export type CatalogueDialogueCapability={protocol:typeof dialogueProtocol;adapterRevision:'v5-catalogue-dialogue';wireVersion:'conversation-understanding-wire.v5-dialogue';observationVersion:'catalogue-observation.v2-dialogue';singleUnderstandingPerUserTurn:true;purposeScopeEligible:boolean;sourceSelectionVersions:('catalogue-source-selection.v1'|'catalogue-source-selection.v2-inference')[]};
export function readCatalogueDialogueCapability(value:unknown):CatalogueDialogueCapability|CatalogueMultisourceCapability|null{
 if(value===null||value===undefined)return null;
 if(!value||typeof value!=='object'||Array.isArray(value))throw Error('DIALOGUE_CAPABILITY_INVALID');
 const v=value as Record<string,unknown>;
 if(v.protocol===multisourceProtocol){
  if(v.adapterRevision!=='v6-catalogue-multisource'||v.wireVersion!=='conversation-understanding-wire.v6-multisource'||v.observationVersion!=='catalogue-observation.v3-multisource'||v.singleUnderstandingPerUserTurn!==true||typeof v.purposeScopeEligible!=='boolean'||v.maximumCandidates!==16||v.maximumDependencies!==48||!Array.isArray(v.sourceSelectionVersions)||v.sourceSelectionVersions.length>2||(v.sourceSelectionVersions.length>0&&!v.sourceSelectionVersions.includes('catalogue-source-selection.v3-multisource'))||new Set(v.sourceSelectionVersions).size!==v.sourceSelectionVersions.length||v.sourceSelectionVersions.some(x=>!['catalogue-source-selection.v3-multisource','catalogue-source-selection.v3-multisource-inference'].includes(x)))throw Error('MULTISOURCE_CAPABILITY_INVALID');
  return v as CatalogueMultisourceCapability;
 }
 if(v.protocol!==dialogueProtocol||v.adapterRevision!=='v5-catalogue-dialogue'||v.wireVersion!=='conversation-understanding-wire.v5-dialogue'||v.observationVersion!=='catalogue-observation.v2-dialogue'||v.singleUnderstandingPerUserTurn!==true||typeof v.purposeScopeEligible!=='boolean'||!Array.isArray(v.sourceSelectionVersions)||v.sourceSelectionVersions.length>2||!v.sourceSelectionVersions.includes('catalogue-source-selection.v1')||new Set(v.sourceSelectionVersions).size!==v.sourceSelectionVersions.length||v.sourceSelectionVersions.some(x=>!['catalogue-source-selection.v1','catalogue-source-selection.v2-inference'].includes(x)))throw Error('DIALOGUE_CAPABILITY_INVALID');
 return v as CatalogueDialogueCapability;
}
