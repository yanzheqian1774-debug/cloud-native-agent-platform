import {test,expect} from '@playwright/test';
import {definitionFamily,documentRuleMeaning,expressionMeaning,salesRuleStatements,propertyKind} from '../../src/ontology/ontologyBusinessProjection';

test('registered families are distinguished and unknown format is not inferred',()=>{
 expect(definitionFamily({schema_version:'business-ontology.v1'})).toBe('sales');
 expect(definitionFamily({schema_version:'business-document-rules.v1'})).toBe('document');
 for(const value of [{objects:[]},{schema_version:'future.v2'},null])expect(definitionFamily(value)).toBe('unknown');
});
test('expression projection preserves operand order and rejects unsupported or malformed expressions',()=>{
 expect(expressionMeaning({op:'SUBTRACT',operands:[{op:'SUM',field:'sales'},{op:'SUM',field:'returns'}]})).toBe('（汇总「sales」）减去（汇总「returns」）');
 for(const value of [{op:'EVAL',field:'anything'},{op:'SUBTRACT',operands:[]},{op:'SUM',field:'a',operands:[{op:'SUM',field:'b'}]}])expect(expressionMeaning(value)).toContain('无法解释');
 let nested:unknown={op:'SUM',field:'x'};for(let i=0;i<20;i++)nested={op:'SUBTRACT',operands:[nested,{op:'SUM',field:'y'}]};expect(expressionMeaning(nested)).toContain('无法解释');
});
test('missing rules never imply cancellation exclusion currency handling or causal limits',()=>{
 expect(salesRuleStatements({})).toEqual(['纳入计算：未登记','排除记录：未登记','币种处理方式未登记或无法识别','单次资料行数上限未登记','结论适用边界未登记或无法识别']);
 const rules={included_kinds:['SALE','RETURN'],excluded_statuses:['CANCELLED'],currency_policy:'SEPARATE_NO_IMPLICIT_FX',max_rows:231,claim:'OBSERVATIONAL_NOT_CAUSAL'};
 const original=JSON.stringify(rules);expect(salesRuleStatements(rules).join(' ')).toContain('退货记录');expect(salesRuleStatements(rules).join(' ')).toContain('231');expect(JSON.stringify(rules)).toBe(original);
 expect(propertyKind('BOOLEAN')).toContain('未识别');
});
test('document rules retain precise section and field rather than becoming sales calculations',()=>{
 expect(documentRuleMeaning({kind:'REQUIRED_SECTION',section:'职责'})).toBe('要求存在「职责」章节');
 expect(documentRuleMeaning({kind:'SINGLE_VALUE_FIELD',section:'回退',field:'责任人'})).toContain('「回退」章节中的「责任人」');
 expect(documentRuleMeaning({kind:'future',section:'职责'})).toContain('尚未识别');
});

const sales={schema_version:'business-ontology.v1',name:'经营口径',business_owner:'经营部',data_owner:'数据组',synthetic:true,objects:[{code:'Order',identity_fields:['id'],properties:[{code:'id',kind:'TEXT',required:true}]}],relations:[],metrics:[{code:'net',name:'净额',aliases:['净收入'],object_code:'Order',unit:'SOURCE_CURRENCY_2DP',grain:['id'],dimensions:['region'],time_field:'period',expression:{op:'SUBTRACT',operands:[{op:'SUM',field:'sales'},{op:'SUM',field:'returns'}]}}],mappings:[{code:'orders',object_code:'Order',source_schema:'sales-diagnostic-source.v1',source:{resource_id:'knowledge:orders',revision_id:'orders-r7',digest:'b'.repeat(64)},source_digest:'c'.repeat(64),fields:{id:'rowId'},identity_scope:'SOURCE_SNAPSHOT'}],rules:{included_kinds:['SALE','RETURN'],excluded_statuses:['CANCELLED'],currency_policy:'SEPARATE_NO_IMPLICIT_FX',max_rows:231,claim:'OBSERVATIONAL_NOT_CAUSAL'},actions:[]};
const document={schema_version:'business-document-rules.v1',name:'交接定义',business_owner:'车间',data_owner:'数据组',synthetic:true,scope:'生产交接',rules:[{code:'owner',name:'责任人唯一',kind:'SINGLE_VALUE_FIELD',section:'回退安排',field:'责任人'}],mappings:[{code:'handover',source_schema:'document-review-source.v1',source:{resource_id:'knowledge:handover',revision_id:'handover-r3',digest:'d'.repeat(64)},source_digest:'e'.repeat(64)}],actions:[{operation:'READ_DATA',side_effect:'READ_ONLY',executor_id:'reader',executor_revision:'1',skill:{resource_id:'skill:reader',revision_id:'reader-r1',digest:'f'.repeat(64)}}]};
for(const [name,content] of [['sales',sales],['document',document]] as const){
 test(`${name} definition is read without commands and preserves exact source tuple`,async({page},info)=>{
 const errors:string[]=[];page.on('pageerror',e=>{errors.push(e.message);console.log('PAGEERROR',e.message)});page.on('response',r=>{if(r.status()>=400)console.log('HTTP',r.status(),r.url())});const writes:string[]=[];await page.route('**/api/workbench/**',route=>{const r=route.request(),p=new URL(r.url()).pathname;const result=(v:unknown)=>route.fulfill({json:{result:v}});
 if(r.method()!=='GET'){writes.push(p);return route.fulfill({status:403,json:{reasonCode:'NO_COMMANDS'}})}
 if(p.endsWith('/session'))return route.fulfill({json:{principal:{principalId:'human:reader',tenantId:'test',securityDomain:'isolated'},csrfToken:'unused',session:{}}});
 if(p.includes('/ontology-maintenance/capabilities/'))return result({allowedActions:[]});
 const value={ontology_id:'definition',revision_id:'fixed-r1',version:2,digest:'a'.repeat(64),content,state:'PUBLISH',facts:[]};
 if(p.endsWith('/business-ontologies'))return result({items:[{...value,name:content.name}]});
 if(p.includes('/business-ontologies/'))return result(value);
 return result({items:[]});});
 await page.goto('/ontology?ontology=definition&revision=fixed-r1');await expect(page.locator('#root')).not.toBeEmpty();expect(errors).toEqual([]);
 {if(name==='sales')await expect(page.getByRole('region',{name:'指标与业务口径'})).toContainText('（汇总「sales」）减去（汇总「returns」）');await page.getByRole('button',{name:'规则与来源',exact:true}).click();const sources=page.getByRole('region',{name:'来源映射与版本'});await expect(sources).toContainText(name==='sales'?'orders-r7':'handover-r3');await expect(sources).toContainText('不代表已读取原文');const rules=page.getByRole('region',{name:'规则与动作边界'});await expect(rules).toContainText(name==='sales'?'不自动换汇':'「回退安排」章节中的「责任人」');if(name==='document')await expect(rules).not.toContainText('销售口径');
 await page.setViewportSize({width:1280,height:900});await sources.scrollIntoViewIfNeeded();await page.screenshot({path:info.outputPath(`${name}-1280.png`),fullPage:true});await page.setViewportSize({width:390,height:844});await sources.scrollIntoViewIfNeeded();await page.screenshot({path:info.outputPath(`${name}-390.png`),fullPage:true});expect(await page.evaluate(()=>document.documentElement.scrollWidth<=window.innerWidth)).toBe(true);await rules.scrollIntoViewIfNeeded();await page.screenshot({path:info.outputPath(`${name}-rules-390.png`)});
 }expect(writes).toEqual([]);
 });
}
