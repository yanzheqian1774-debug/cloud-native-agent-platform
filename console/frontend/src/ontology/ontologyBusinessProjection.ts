import {isRecord} from './ontologyPresentation';

export type Definition = Record<string, unknown>;
export const definitionList = (value: unknown): Definition[] => Array.isArray(value) ? value.filter(isRecord) : [];
export const definitionText = (value: unknown): string => typeof value === 'string' && value.trim() ? value : '未登记';
export const definitionNames = (value: unknown): string => Array.isArray(value) && value.length ? value.map(definitionText).join('、') : '未登记';
export function definitionFamily(value: unknown): 'sales' | 'document' | 'unknown' {
  if (!isRecord(value)) return 'unknown';
  return value.schema_version === 'business-ontology.v1' ? 'sales' : value.schema_version === 'business-document-rules.v1' ? 'document' : 'unknown';
}
const kindNames: Record<string, string> = {TEXT:'文本', MONEY:'金额', PERIOD:'期间'};
export const propertyKind = (value: unknown): string => kindNames[definitionText(value)] ?? `未识别类型（${definitionText(value)}）`;
export const operationName = (value: unknown): string => ({READ_DATA:'读取资料', VALIDATE_DATA:'核对资料', ANALYZE_DATA:'分析资料', SUMMARIZE:'汇总分析', RENDER_REPORT:'生成报告'} as Record<string,string>)[definitionText(value)] ?? `未识别动作（${definitionText(value)}）`;
export const sourceFormat = (value: unknown): string => ({'sales-diagnostic-source.v1':'销售诊断资料','document-review-source.v1':'文档核对资料'} as Record<string,string>)[definitionText(value)] ?? `未识别格式（${definitionText(value)}）`;
export function expressionMeaning(value: unknown, depth = 0): string {
  if (!isRecord(value) || depth > 16) return '计算定义无法解释，请核对结构化定义';
  if (value.op === 'SUM' && typeof value.field === 'string' && value.field.trim() && (!Array.isArray(value.operands) || value.operands.length === 0)) return `汇总「${value.field}」`;
  if (value.op === 'SUBTRACT' && !value.field && Array.isArray(value.operands) && value.operands.length === 2) {
    const parts = value.operands.map(v => expressionMeaning(v, depth + 1));
    if (parts.every(v => !v.includes('无法解释'))) return `（${parts[0]}）减去（${parts[1]}）`;
  }
  return '计算定义无法解释，请核对结构化定义';
}
export function salesRuleStatements(value: unknown): string[] {
  if (!isRecord(value)) return ['尚未登记销售口径'];
  const labels: Record<string,string> = {SALE:'销售记录',RETURN:'退货记录',CANCELLED:'取消记录'};
  const names = (v: unknown) => Array.isArray(v) && v.length ? v.map(x => labels[definitionText(x)] ?? `未识别记录类型（${definitionText(x)}）`).join('、') : '未登记';
  return [
    `纳入计算：${names(value.included_kinds)}`,
    `排除记录：${names(value.excluded_statuses)}`,
    value.currency_policy === 'SEPARATE_NO_IMPLICIT_FX' ? '币种分别计算，不自动换汇或跨币种合计' : '币种处理方式未登记或无法识别',
    typeof value.max_rows === 'number' && Number.isInteger(value.max_rows) && value.max_rows > 0 ? `单次资料上限：${value.max_rows} 行` : '单次资料行数上限未登记',
    value.claim === 'OBSERVATIONAL_NOT_CAUSAL' ? '结果描述观察到的变化，不构成因果判断' : '结论适用边界未登记或无法识别',
  ];
}
export function documentRuleMeaning(rule: Definition): string {
  if (rule.kind === 'REQUIRED_SECTION') return `要求存在「${definitionText(rule.section)}」章节`;
  if (rule.kind === 'SINGLE_VALUE_FIELD') return `「${definitionText(rule.section)}」章节中的「${definitionText(rule.field)}」须为单一字段值`;
  return '尚未识别此规则类型，请核对结构化定义';
}
