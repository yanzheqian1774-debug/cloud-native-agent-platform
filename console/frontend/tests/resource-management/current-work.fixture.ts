/** Synthetic server contract fact: this fixture explicitly models a proven same-owner work. */
export function sameOwnerWork(principalId:string,empty=false){return {version:'conversation-current-work.v1' as const,canContinue:true,originator:{principalId},reason:empty?'NO_CURRENT_WORK':'CURRENT_WORK_OWNER'}}
export function withCurrentWork(value:unknown,principalId:string){if(!value||typeof value!=='object')return value;return {...value,currentWork:sameOwnerWork(principalId,'state'in value&&value.state==null)}}
export function withCurrentWorkForRoute(url:string,value:unknown,principalId:string){return /\/conversations\/[^/]+\/(?:goals\/[^/]+\/)?journey$/.test(new URL(url).pathname)?withCurrentWork(value,principalId):value}
