import {RememberedDetails} from './RememberedDetails';

import {semanticAdvice,type Citation} from './documentSemanticAdvice';
const object=(v:unknown):v is Record<string,unknown>=>Boolean(v)&&typeof v==='object'&&!Array.isArray(v);
function Citations({items}:{items:Citation[]}){return <>{items.map((c,i)=><blockquote key={i}><p>{c.documentId} · 第 {c.startLine}{c.endLine===c.startLine?'':`–${c.endLine}`} 行</p><p>{c.quote}</p></blockquote>)}</>}
export function DocumentSemanticAdviceView({review,viewKey}:{review:unknown;viewKey?:string}){
 if(!object(review)||!Object.hasOwn(review,'semanticReview'))return null;
 const a=semanticAdvice(review);
 if(!a)return <p role="alert">补充建议的来源或格式尚未核实，请查看原报告。</p>;
 return <section className="document-business-result" aria-label="补充语义建议"><p className="document-eyebrow">补充建议 · 模型判断</p><h3>围绕本次目标的补充核对</h3><p>{a.state==='NOT_ASSESSED'?'此次未完成语义评估。':a.state==='NO_ADDITIONAL_ISSUE_IDENTIFIED_BY_MODEL'?'模型未提出额外问题，不代表语义没有遗漏。':'以下建议需结合实际业务确认。'}</p><p>引文已核对原文；这不证明建议正确，也不改变正式规则或业务接受状态。</p>{a.findings.map((f,i)=><article key={i} className="document-finding"><p>{f.statement}</p><RememberedDetails viewKey={viewKey} name={`semantic-finding:${i}`} summary="查看原文依据"><Citations items={f.citations}/></RememberedDetails></article>)}{a.criterionSuggestions.length>0&&<RememberedDetails viewKey={viewKey} name="semantic-criteria" summary="建议核对标准（尚未采用）">{a.criterionSuggestions.map((c,i)=><article key={i}><h4>{c.criterion}</h4><p>{c.rationale}</p><Citations items={c.citations}/></article>)}</RememberedDetails>}{a.limitations.map((l,i)=><p key={i} className="document-limitation">{l}</p>)}</section>;
}
