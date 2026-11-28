import {conversationRequest} from './privateConversation';
import {selectionVersion,type CatalogueSelectionCommand} from './catalogueSelectionContract';
export * from './catalogueSelectionContract';
function path(chat:string,message:string){return '/'+encodeURIComponent(chat)+'/understanding-results/'+encodeURIComponent(message)+'/adoption'}
export const readCatalogueSelection=(chat:string,message:string,key:string,version:CatalogueSelectionCommand['version']=selectionVersion)=>conversationRequest<unknown>(path(chat,message)+'?'+new URLSearchParams({requestKey:key,selectionVersion:version}));
export const selectCatalogueSource=(chat:string,message:string,csrf:string,body:CatalogueSelectionCommand)=>conversationRequest<unknown>(path(chat,message),csrf,body);
