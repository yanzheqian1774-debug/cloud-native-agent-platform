import {test,expect} from '@playwright/test';
import {activityCapabilityHref,activitySourceForRelation,activitySourceReturn,matchesActivitySourceReturn,readCapabilityActivitySource,requireCapabilityActivitySource,sameCapabilityActivitySource,sameCapabilityWorkSelection} from '../../src/businessProcesses/businessRelationNavigation';
import {capabilityMemberHref,safeCapabilityReturn} from '../../src/capabilities/capabilityNavigation';
import type {BusinessRelationEntry} from '../../src/api/businessProcesses';
import type {CapabilityConversationSource} from '../../src/api/conversationActions';
import type {CapabilityDetail} from '../../src/api/businessCapabilities';
const fixed=(id:string)=>({resource_id:id,revision_id:id+'-published-old',digest:'a'.repeat(64)});
const source={process:fixed('process:delivery'),activityId:'activity:review',relation:fixed('relation:delivery-review')};
const previousWindow=Object.getOwnPropertyDescriptor(globalThis,'window');
test.afterAll(()=>{if(previousWindow)Object.defineProperty(globalThis,'window',previousWindow);else Reflect.deleteProperty(globalThis,'window')});
test.beforeAll(()=>{Object.defineProperty(globalThis,'window',{configurable:true,value:{location:{origin:'https://console.example'}}})});
test('fixed activity source roundtrips without replacing the published revision',()=>{
 const parsed=readCapabilityActivitySource(new URLSearchParams({activitySource:JSON.stringify(source)}).toString());expect(parsed).toEqual(source);
 expect(activitySourceReturn(parsed)).toBe('/business-processes?'+new URLSearchParams({process:source.process.resource_id,revision:source.process.revision_id,digest:source.process.digest,activity:source.activityId}));
 const reordered='/business-processes?'+new URLSearchParams({activity:source.activityId,digest:source.process.digest,revision:source.process.revision_id,process:source.process.resource_id});expect(matchesActivitySourceReturn(parsed,reordered)).toBe(true);
 expect(sameCapabilityActivitySource(source,{relation:source.relation,activityId:source.activityId,process:source.process})).toBe(true);expect(sameCapabilityActivitySource(undefined,null)).toBe(true);expect(readCapabilityActivitySource('')).toBeNull();
});
test('malformed or conflicting source pins cannot become a work origin',()=>{
 for(const invalid of [{...source,issuer:'user'},{...source,activityId:''},{...source,process:{...source.process,digest:'latest'}},{...source,relation:{...source.relation,grant:true}},{...source,activityId:'bad\nidentity'}])expect(()=>requireCapabilityActivitySource(invalid)).toThrow();
 expect(()=>readCapabilityActivitySource(new URLSearchParams([['activitySource',JSON.stringify(source)],['activitySource',JSON.stringify(source)]]).toString())).toThrow();
 expect(matchesActivitySourceReturn(source,activitySourceReturn({...source,activityId:'another'})!)).toBe(false);expect(matchesActivitySourceReturn(source,'https://outside.example'+activitySourceReturn(source))).toBe(false);expect(matchesActivitySourceReturn(source,activitySourceReturn(source)+'&execute=1')).toBe(false);
 expect(sameCapabilityActivitySource(source,{...source,relation:fixed('other-relation')})).toBe(false);expect(sameCapabilityActivitySource(source,null)).toBe(false);
});
test('relation mapping requires an explicit covered activity and retains fixed historical pins',()=>{
 const entry={relationId:source.relation.resource_id,relationRevisionId:source.relation.revision_id,digest:source.relation.digest,isCurrentRelationRevision:false,record:{process:source.process,activity_ids:[source.activityId],capability:fixed('capability:review')}} as BusinessRelationEntry;
 expect(activitySourceForRelation(entry,source.activityId)).toEqual(source);expect(activitySourceForRelation(entry,undefined)).toBeNull();expect(activitySourceForRelation(entry,'uncovered')).toBeNull();expect(activitySourceForRelation({...entry,withdrawal:{reason:'withdrawn'} as BusinessRelationEntry['withdrawal']},source.activityId)).toBeNull();
});
test('member roundtrip keeps source tuple and rejects a conflicting return URL',()=>{
 const capability=fixed('capability:review'),detail={digest:capability.digest,revision:{capability_id:capability.resource_id,revision_id:capability.revision_id}} as CapabilityDetail;
 const href=capabilityMemberHref({kind:'KNOWLEDGE',reference:fixed('knowledge:input'),purpose:'input'},detail,'same-chat',false,activitySourceReturn(source),source)!;
 const back=new URL(href,'https://console.example').searchParams.get('capabilityReturn')!;expect(safeCapabilityReturn(back)).toBe(back);expect(readCapabilityActivitySource(new URL(back,'https://console.example').search)).toEqual(source);
 const conflict=new URL(back,'https://console.example');conflict.searchParams.set('businessProcessReturn',activitySourceReturn({...source,activityId:'different'})!);expect(safeCapabilityReturn(conflict.pathname+conflict.search)).toBeNull();
 const duplicate=new URL(back,'https://console.example');duplicate.searchParams.append('activitySource',JSON.stringify(source));expect(safeCapabilityReturn(duplicate.pathname+duplicate.search)).toBeNull();
});
test('each stored work source returns to its own activity in a shared chat',()=>{
 const target={capabilityId:'capability:review',revisionId:'cap-revision:old',digest:'b'.repeat(64),objective:'Review',inputNotes:'Existing inputs'};
 const first:CapabilityConversationSource={kind:'CAPABILITY',target:{...target,activitySource:source}},second:CapabilityConversationSource={kind:'CAPABILITY',target:{...target,activitySource:{process:fixed('process:another'),activityId:'activity:other',relation:fixed('relation:other')}}};
 expect(sameCapabilityWorkSelection(first.target,first.target)).toBe(true);expect(sameCapabilityWorkSelection(first.target,second.target)).toBe(false);expect(sameCapabilityWorkSelection(first.target,{...first.target,revisionId:'new-head'})).toBe(false);
 const one=new URL(activityCapabilityHref(first,'same-chat'),'https://console.example'),two=new URL(activityCapabilityHref(second,'same-chat'),'https://console.example');expect(one.searchParams.get('businessProcessReturn')).toBe(activitySourceReturn(first.target.activitySource));expect(two.searchParams.get('businessProcessReturn')).toBe(activitySourceReturn(second.target.activitySource));expect(one.searchParams.get('businessProcessReturn')).not.toBe(two.searchParams.get('businessProcessReturn'));expect(one.searchParams.get('revision')).toBe('cap-revision:old');
 const legacy=new URL(activityCapabilityHref({kind:'CAPABILITY',target},'same-chat'),'https://console.example');expect(legacy.searchParams.has('activitySource')).toBe(false);expect(legacy.searchParams.has('businessProcessReturn')).toBe(false);
});
