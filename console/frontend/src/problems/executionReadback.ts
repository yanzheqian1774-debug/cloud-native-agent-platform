import type {ExecutionView} from '../api/preparedExecution';

// Readback quiescence never means business success, evaluation eligibility or
// permission to replay. Explicit refresh/focus can observe an owner's recovery.
export function executionReadbackQuiescent(state?:string):boolean{
 return ['SUCCEEDED','FAILED','CANCELLED','CANCELED','UNKNOWN','RECOVERY_REQUIRED'].includes(state??'');
}

export function awaitingAutomaticEvaluation(view:ExecutionView):boolean{
 return Boolean(view.automation?.evaluation==='AUTOMATIC'&&!view.outcome&&view.progress&&['SUCCEEDED','FAILED','CANCELLED'].includes(view.progress.state)&&Date.parse(view.automation.authorizationExpiresAt)>Date.now());
}
