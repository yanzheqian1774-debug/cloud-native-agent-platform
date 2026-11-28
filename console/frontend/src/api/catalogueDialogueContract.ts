/** Closed opt-in protocol. Presence is availability, never caller authority. */
export const dialogueProtocol='catalogue-dialogue.v1' as const;
export type CatalogueDialogueCapability={protocol:typeof dialogueProtocol;adapterRevision:'v5-catalogue-dialogue';wireVersion:'conversation-understanding-wire.v5-dialogue';observationVersion:'catalogue-observation.v2-dialogue';singleUnderstandingPerUserTurn:true;purposeScopeEligible:boolean;sourceSelectionVersions:('catalogue-source-selection.v1'|'catalogue-source-selection.v2-inference')[]};
export function readCatalogueDialogueCapability(value:unknown):CatalogueDialogueCapability|null{
 if(value===null||value===undefined)return null;
 if(!value||typeof value!=='object'||Array.isArray(value))throw Error('DIALOGUE_CAPABILITY_INVALID');
 const v=value as Record<string,unknown>;
 if(v.protocol!==dialogueProtocol||v.adapterRevision!=='v5-catalogue-dialogue'||v.wireVersion!=='conversation-understanding-wire.v5-dialogue'||v.observationVersion!=='catalogue-observation.v2-dialogue'||v.singleUnderstandingPerUserTurn!==true||typeof v.purposeScopeEligible!=='boolean'||!Array.isArray(v.sourceSelectionVersions)||v.sourceSelectionVersions.length>2||!v.sourceSelectionVersions.includes('catalogue-source-selection.v1')||new Set(v.sourceSelectionVersions).size!==v.sourceSelectionVersions.length||v.sourceSelectionVersions.some(x=>!['catalogue-source-selection.v1','catalogue-source-selection.v2-inference'].includes(x)))throw Error('DIALOGUE_CAPABILITY_INVALID');
 return v as CatalogueDialogueCapability;
}
