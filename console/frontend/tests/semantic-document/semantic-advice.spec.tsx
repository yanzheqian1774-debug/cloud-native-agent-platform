import {test,expect} from '@playwright/test';
import {readFileSync} from 'node:fs';
import {semanticAdvice} from '../../src/problems/documentSemanticAdvice';
const report=JSON.parse(readFileSync(new URL('./report.json',import.meta.url),'utf8'));
test('exact cited advisory remains separate from formal criteria and truth',()=>{
 const value=semanticAdvice(report);expect(value).not.toBeNull();
 expect(value?.findings[0].citations[0].startLine).toBe(21);
 expect(value?.criterionSuggestions[0].state).toBe('SUGGESTED_NOT_ADOPTED');
 expect(report.ruleResult).toBeDefined();expect(report.semanticReview.businessAcceptance).toBe(false);
});
test('wrong source, truth, approval or unknown version cannot be shown as verified advice',()=>{
 for(const patch of [{sourceDigest:'0'.repeat(64)},{semanticTruthVerified:true},{businessAcceptance:true},{formalCriteriaChanged:true},{schemaVersion:'unknown'}]){
 expect(semanticAdvice({...report,semanticReview:{...report.semanticReview,...patch}})).toBeNull();
 }
 expect(semanticAdvice({ruleResult:{}})).toBeNull();
});
