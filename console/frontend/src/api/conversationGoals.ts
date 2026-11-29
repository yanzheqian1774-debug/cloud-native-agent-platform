import {conversationRequest} from './privateConversation';
export type CurrentWork={version:'conversation-current-work.v1';canContinue:boolean;originator:{principalId:string}|null;reason:string};
export function canContinueCurrentWork(value:unknown,principal:string){
 if(!value||typeof value!=='object')return false;
 const v=value as Partial<CurrentWork>;
 return v.version==='conversation-current-work.v1'&&v.canContinue===true&&v.originator?.principalId===principal&&['CURRENT_WORK_OWNER','NO_CURRENT_WORK'].includes(String(v.reason));
}
export type ConversationGoal={goalId:string;goalDigest:string;rootMessageId:string;title:string;createdAt:string};
export type GoalReference=Pick<ConversationGoal,'goalId'|'goalDigest'>;
export type GoalPage={items:ConversationGoal[];hasMore:boolean;nextCursor:string|null};
export type GoalReceipt={conversationId:string;commandId:string;state:'NOT_RECORDED'}|({conversationId:string;commandId:string;state:'RECORDED'}&GoalReference);
export type GoalJournal<T=unknown>={currentWork?:CurrentWork;version:number;state:T|null;goalId:string;goalDigest:string;rootMessageId:string;goalMode:'INDEPENDENT_GOAL'};
export const goalPath=(chat:string)=>'/'+encodeURIComponent(chat)+'/goals';
export const conversationJourneyPath=(chat:string,goal?:GoalReference|null)=>goal?goalPath(chat)+'/'+encodeURIComponent(goal.goalId)+'/journey':'/'+encodeURIComponent(chat)+'/journey';
export function verifyGoalReference(goal:GoalReference){if(typeof goal.goalId!=='string'||!goal.goalId||!/^[a-f0-9]{64}$/.test(goal.goalDigest))throw Error('CONVERSATION_GOAL_REFERENCE_INVALID');return goal}
export function verifyGoalJournal<T>(journal:GoalJournal<T>,goal:GoalReference){if(journal.goalId!==goal.goalId||journal.goalDigest!==goal.goalDigest||journal.goalMode!=='INDEPENDENT_GOAL'||typeof journal.rootMessageId!=='string'||!journal.rootMessageId||'fixedWorkSource' in journal||!Number.isSafeInteger(journal.version)||journal.version<0)throw Error('CONVERSATION_GOAL_JOURNAL_MISMATCH');return journal}
export async function readGoals(chat:string,cursor?:string){const page=await conversationRequest<GoalPage>(goalPath(chat)+(cursor?'?'+new URLSearchParams({cursor}):''));if(!Array.isArray(page.items)||page.items.length>20||typeof page.hasMore!=='boolean'||(page.hasMore&&(typeof page.nextCursor!=='string'||!page.nextCursor))||new Set(page.items.map(x=>x.goalId)).size!==page.items.length)throw Error('CONVERSATION_GOALS_INVALID');for(const goal of page.items){verifyGoalReference(goal);if(!goal.rootMessageId||typeof goal.title!=='string'||!Number.isFinite(Date.parse(goal.createdAt)))throw Error('CONVERSATION_GOAL_INVALID')}return page}
export async function readGoalReceipt(chat:string,commandId:string){const receipt=await conversationRequest<GoalReceipt>(goalPath(chat)+'?'+new URLSearchParams({commandId}));if(receipt.conversationId!==chat||receipt.commandId!==commandId||!['RECORDED','NOT_RECORDED'].includes(receipt.state))throw Error('CONVERSATION_GOAL_RECEIPT_MISMATCH');if(receipt.state==='RECORDED')verifyGoalReference(receipt);return receipt}
export async function createGoal(chat:string,csrf:string,body:{commandId:string;messageId:string;expectedConversationVersion:number}){const value=await conversationRequest<GoalReference&{replayed:boolean}>(goalPath(chat),csrf,body);verifyGoalReference(value);if(typeof value.replayed!=='boolean')throw Error('CONVERSATION_GOAL_RECEIPT_MISMATCH');return value}

export async function readConversationJournal<T>(chat:string,goal?:GoalReference|null){const journal=await conversationRequest<GoalJournal<T>>(conversationJourneyPath(chat,goal));return goal?verifyGoalJournal(journal,goal):journal}
export async function saveConversationJournal<T>(chat:string,csrf:string,body:{expectedVersion:number;state:T},goal?:GoalReference|null){const journal=await conversationRequest<GoalJournal<T>>(conversationJourneyPath(chat,goal),csrf,body);return goal?verifyGoalJournal(journal,goal):journal}
