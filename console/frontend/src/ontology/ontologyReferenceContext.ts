import {safeCapabilityReturn} from '../capabilities/capabilityNavigation';
import {isRecord} from './ontologyPresentation';

export type OntologyReference = {identity:string;revision:string;digest:string|null};
export type OntologyReferenceContext = {reference:OntologyReference|null;capabilityReturn:string|null};
export class OntologyReferenceError extends Error {}
const contextError=()=>new OntologyReferenceError('本体来源版本信息不完整或不安全，请返回原能力核对固定引用。');
const identifier=(value:string|null):value is string=>!!value&&value.length<=200&&!/\s/.test(value)&&![...value].some(c=>c.charCodeAt(0)<32||c.charCodeAt(0)===127);
export function readOntologyReferenceContext(search:string):OntologyReferenceContext{
 const params=new URLSearchParams(search);
 for(const key of ['ontology','revision','digest','capabilityReturn'])if(params.getAll(key).length>1)throw contextError();
 const identity=params.get('ontology'),revision=params.get('revision'),digest=params.get('digest');
 const capabilityReturn=params.has('capabilityReturn')?safeCapabilityReturn(params.get('capabilityReturn')):null;
 if(params.has('capabilityReturn')&&!capabilityReturn)throw contextError();
 if(params.has('digest')&&!/^[a-f0-9]{64}$/.test(digest??''))throw contextError();
 if(!identity&&!revision&&!params.has('digest')&&!params.has('capabilityReturn'))return {reference:null,capabilityReturn:null};
 if(!identifier(identity)||!identifier(revision)||(capabilityReturn&&!digest))throw contextError();
 return {reference:{identity,revision,digest},capabilityReturn};
}
export function requireOntologyReference<T>(value:T,reference:OntologyReference):T{
 if(!isRecord(value)||value.ontology_id!==reference.identity||value.revision_id!==reference.revision||(reference.digest!==null&&value.digest!==reference.digest))throw new OntologyReferenceError('读取的本体与固定来源版本不一致，已停止显示；请返回原能力核对。');
 return value;
}
