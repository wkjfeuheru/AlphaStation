import { useState } from 'react'
import { StatusBadge, Skeleton } from '../components/ui'
import { useQuery } from '@tanstack/react-query'
import { api, errorMessage, provenance, type Provenance } from '../api'
import type { SourceTarget } from './ResearchPane'

export function SourcesPanel({turnId,planId,target}:{turnId:string|null;planId?:string;target?:SourceTarget|null}) {
  const resultRef=target?.resultId
  const selected=target?.ref
  const scopePlan=target?.turnId&&!resultRef?undefined:planId
  const linked=useQuery({queryKey:['result-evidence',resultRef],enabled:!!resultRef&&!!selected,
    queryFn:()=>api<{items:{id:string;availability:string;source?:string;version?:string;period?:string;locator?:Record<string,unknown>;missing?:string[];excerpt?:string}[]}>(
      '/api/v1/result-versions/'+resultRef+'/evidence')})
  const evidence=linked.data?.items.find(item=>item.id===selected)
  const direct=useQuery({queryKey:['evidence',selected],enabled:!!selected?.startsWith('ev_')&&!resultRef,
    queryFn:()=>api<Evidence>('/api/v1/evidence/'+selected)})
  const query = useQuery({
    queryKey: ['provenance',scopePlan,turnId],
    queryFn: () => scopePlan?api<{items:Provenance[]}>('/api/v1/plans/'+scopePlan+'/provenance'):provenance.list(turnId!),
    enabled: !selected && !target?.calculation && !!(turnId||scopePlan),
  })
  if(target?.calculation)return <CalculationDetails id={target.calculation} resultId={resultRef}/>
  if(selected){
    if(resultRef && (linked.error||(!linked.isPending&&!evidence)))return <p role="alert">此引用不属于当前结果版本，或当前无法读取。</p>
    if(evidence)return <div className="panel-block"><EvidenceSummary item={{...evidence,origin:evidence.source,source_version:evidence.version}}/>
      {evidence.availability==='available'&&selected.startsWith('prv_')&&<details><summary>技术详情</summary><ProvenanceDetail id={selected}/></details>}</div>
    if(resultRef)return <p>正在定位当前结果版本的证据…</p>
    if(selected.startsWith('prv_'))return <ProvenanceDetail id={selected}/>
    if(direct.error)return <p role="alert">{errorMessage(direct.error)}</p>
    if(direct.data)return <EvidenceSummary item={direct.data}/>
    return <p>正在读取证据…</p>
  }
  if (!turnId&&!planId) return <div className="empty" style={{ padding: 36 }}><div className="big">选择一条回答</div><p className="tiny">点击引用可定位对应证据。</p></div>
  if (query.isError) return <p role="alert">{errorMessage(query.error)}</p>
  if (query.isPending) return <Skeleton rows={4}/>
  if (!query.data.items.length) return <div className="empty" style={{ padding: 36 }}><div className="big">这次没有来源记录</div><p className="tiny">普通对话不会创建取数来源。失败的调用会标成错误，而不是成功。</p></div>
  return <div className="panel-block">{query.data.items.map(item=><ProvenanceRecord key={item.id} item={item}/>)}</div>
}

function CalculationDetails({id,resultId}:{id:string;resultId?:string}) {
  const data=useQuery({queryKey:['calculation',id,resultId],queryFn:()=>api<{
    language?:string;input_refs:string[];environment?:string;input_fingerprint?:string;parameters?:Record<string,unknown>;assumptions?:string[];code_ref?:{artifact_id:string;content_hash:string};output_refs?:{artifact_id:string;content_hash:string}[]
  }>('/api/v1/calculations/'+encodeURIComponent(id)+(resultId?'?result_version_id='+resultId:''))})
  if(data.error)return <p role="alert">{errorMessage(data.error)}</p>
  if(!data.data)return <p>正在定位计算证据…</p>
  return <section className="panel-block"><h3>计算证据</h3>
    <p>执行语言：{data.data.language||'未记录'}</p>
    <p>参数及口径：{data.data.parameters?JSON.stringify(data.data.parameters):'未记录'}</p>
    <p>计算假设：{data.data.assumptions?.join("；") || (data.data.assumptions ? "未声明额外假设" : "未记录")}</p>
    {data.data.code_ref&&<p>代码版本 {data.data.code_ref.artifact_id} · {data.data.code_ref.content_hash}</p>}
    {data.data.output_refs?.map(output=><p key={output.artifact_id}>计算产物 {output.artifact_id} · {output.content_hash}</p>)}
    {data.data.input_refs.map(ref=><details key={ref}><summary>输入 {ref}</summary>
      {ref.startsWith('ev_')||ref.startsWith('prv_')?<SourcesPanel turnId={null} target={{ref}}/>:<p>已关联冻结输入。</p>}</details>)}
    <details><summary>技术详情</summary><p>执行环境：{data.data.environment||'未记录'}</p>
    <p>输入指纹：{data.data.input_fingerprint||'未记录'}</p></details>
  </section>
}

export function ProvenanceDetail({id}:{id:string}) {
  const query=useQuery({queryKey:['source-record',id],queryFn:()=>provenance.get(id)})
  if(query.error) return <p role="alert">{errorMessage(query.error)}</p>
  return query.data ? <ProvenanceRecord item={query.data}/> : <p>正在读取来源记录…</p>
}

function ProvenanceRecord({item}:{item:Provenance}) {
  const [selected,setSelected]=useState('')
  const detail=useQuery({queryKey:['evidence',selected],enabled:!!selected,
    queryFn:()=>api<Evidence>('/api/v1/evidence/'+selected)})
  const status=({ok:'成功',empty:'无匹配数据',unavailable:'数据不可用',error:'调用失败'} as Record<string,string>)[item.status]||item.status
  return <article className="msec" style={{ marginBottom: 10 }}>
    <div className="row wrap"><strong className="grow">{item.source}</strong>
      <StatusBadge tone={item.status==='ok'?'ok':item.status==='error'?'bad':'wait'}>{status}</StatusBadge>
    </div>
    <p className="tiny muted">{item.tool}{item.cache_hit ? ' · 缓存' : ''}</p>
    {item.review_limit&&<p role="status">{item.review_limit}</p>}
    <p>{item.as_of||'来源时间未提供'}</p><p>{item.locator||'原文位置未提供'}</p>
    <pre className="code-block" style={{ maxHeight: 180, overflow: 'auto' }}>{item.snippet || '无摘录'}</pre>
    <details><summary>技术详情</summary><div className="kv-grid">
      <div><div className="k">记录</div><div className="v">{item.id}</div></div>
      <div><div className="k">Plan / TaskRun</div><div className="v">{item.plan_id || '—'} / {item.task_run_id || '—'}</div></div>
      <div><div className="k">as_of</div><div className="v">{item.as_of || '—'}</div></div>
      <div><div className="k">fetched_at</div><div className="v">{item.fetched_at || '—'}</div></div>
      <div><div className="k">结果哈希</div><div className="v">{item.result_hash || '—'}</div></div>
      <div><div className="k">定位</div><div className="v">{item.locator || '—'}</div></div>
      <div><div className="k">时点质量</div><div className="v">{item.pit_quality || '—'}</div></div>
    </div>
    <p className="tiny" style={{ marginTop: 8 }}>参数 {JSON.stringify(item.params_redacted || {})}</p>
    </details>
    {item.warnings?.length ? <p className="tiny">{item.warnings.join('；')}</p> : null}
    {!!item.evidence_ids?.length&&<div>
      <label>定位证据<select value={selected} onChange={event=>setSelected(event.target.value)}>
        <option value="">选择证据条目</option>
        {item.evidence_ids.map((id,index)=><option key={id} value={id}>第 {index+1} 条</option>)}
      </select></label>
      {detail.error&&<p role="alert">{errorMessage(detail.error)}</p>}
      {detail.data&&<EvidenceSummary item={detail.data}/>}
    </div>}
  </article>
}

export type Evidence = {id:string;availability:string;excerpt?:string;cells?:string[];raw_value?:string;
  source_version?:string;provider?:string;origin?:string;period?:string;published_at?:string;
  observed_at?:string;known_at?:string;locator?:Record<string,unknown>;missing?:string[];limitations?:string[]}

export function EvidenceSummary({item}:{item:Evidence}){
  return <section className="evidence" aria-label="证据详情">
    {item.availability!=='available'?<p role="status">{item.limitations?.join('、')||'证据暂不可复核'}</p>:<>
      {item.missing?.includes('locator')&&<p role="status">定位不足，无法复核引用的具体内容。</p>}
      <p>定位 {JSON.stringify(item.locator||{})} · 版本 {item.source_version||'未提供'}</p>
      {(item.origin||item.provider)&&<p>出处 {item.origin||'未提供'} · 提供方 {item.provider||'未提供'}</p>}
      {(item.period||item.observed_at||item.published_at)&&<p>期间 {item.period||'—'} · 观测 {item.observed_at||'—'} · 披露 {item.published_at||'—'} · 历史可知 {item.known_at||'待核验'}</p>}
      <blockquote>{item.excerpt||item.cells?.join(' · ')||item.raw_value}</blockquote>
    </>}
  </section>
}
