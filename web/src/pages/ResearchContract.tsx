export type ConstraintValidation = {
  revision:number;result_revision?:number|null
  checks:{constraint_id:string;status:'passed'|'violated'|'unverified';reason:string}[]
}
export type ResearchContractState = {
  revision:number;status:string;narrative_summary:string;ambiguities:string[]
  exact_constraints:{id:string;field:string;values:string[];quote:string;source_id:string}[]
  last_validation?:ConstraintValidation
}

export function ConstraintChecks({validation}:{validation?:ConstraintValidation|null}) {
  if(!validation)return null
  const labels={passed:'满足',violated:'不满足',unverified:'尚未验证'}
  return <section aria-label="研究条件验收" className="panel-block">
    <h3>研究条件验收</h3>
    <p className="tiny">当前条件版本：{validation.revision}
      {validation.result_revision!=null&&` · 结果采用版本：${validation.result_revision}`}</p>
    {validation.checks.length?<ul>{validation.checks.map(check=><li key={check.constraint_id}>
      <strong>{labels[check.status]}</strong> · {check.reason}
    </li>)}</ul>:<p className="tiny">本次没有额外的精确条件需要验收。</p>}
  </section>
}

export function ResearchContract({contract}:{contract?:ResearchContractState|null}) {
  if(!contract)return null
  return <section aria-label="研究条件" className="panel-block">
    <h3>研究条件 · v{contract.revision}</h3>
    {contract.narrative_summary&&<details><summary>研究背景</summary><p>{contract.narrative_summary}</p></details>}
    <h4>已生效条件</h4>
    {contract.exact_constraints.length?<ul>{contract.exact_constraints.map(item=><li key={item.id}>
      <span style={{whiteSpace:'pre-wrap'}}>{item.quote}</span>
      <small className="muted"> · {item.source_id.startsWith('supplement:')?'来自补充要求':'来自研究请求'}</small>
    </li>)}</ul>:<p className="tiny">{contract.status==='ready'?'未指定额外精确条件。':'条件尚未准备完成。'}</p>}
    {contract.status!=='ready'&&<div role="status" className="notice amber">
      <div><strong>{contract.status==='clarify'?'新要求待澄清':'新要求待处理'}</strong>
        <ul>{contract.ambiguities.map((question,index)=><li key={index}>{question}</li>)}</ul>
        <p>请通过补充要求说明或更正条件；原有条件在修改生效前保留。</p>
      </div>
    </div>}
    <ConstraintChecks validation={contract.last_validation}/>
  </section>
}
