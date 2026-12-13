import { EmptyState, Skeleton } from '../components/ui'
import { Icon } from '../components/icons'
import { useEffect, useRef, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { api, errorMessage } from '../api'
import { DeliveryActions, ResultReview, ResultPreview } from './ResearchResults'
import { PlanInstances, ResearchProgress } from './Planning'
import { KnowledgePanel, ResearchAttachments } from './ResearchKnowledge'
import { SourcesPanel } from './SourcesPanel'

export type PaneTab='tasks'|'files'|'sources'|'agents'|'results'|'review'
export type SourceTarget={turnId?:string;resultId?:string;ref?:string;calculation?:string}
export type ResearchChoice={id:string;title:string;origin_turn_id?:string;execution_mode?:string;execution_status:string;
  result_version_id?:string;delivery_status?:string;can_supplement:boolean}
const tabs:ReadonlyArray<[PaneTab,string]>=[['tasks','任务'],['agents','Agent'],['sources','来源'],
  ['results','成果'],['review','审核'],['files','文件']]
const base='/api/v1'

export function useThreadResearch(threadId:string|null) {
  const path=threadId?base+'/threads/'+threadId:null
  const queryKey=['thread-research',threadId]
  return useQuery({queryKey,enabled:!!path,queryFn:()=>api<{items:ResearchChoice[]}>(path+'/research'),refetchInterval:10000})
}

export function ResearchPane({loading,error,backToSources,workspaceId,choice,choices,tab,choose,setTab,source,openSource,legacyFiles,editable}:{
  loading:boolean;error:unknown;backToSources:()=>void;workspaceId:string;choice:ResearchChoice|null;choices:ResearchChoice[];tab:PaneTab;choose:(id:string)=>void;
  setTab:(tab:PaneTab)=>void;source:SourceTarget|null;openSource:(target:SourceTarget)=>void;legacyFiles:React.ReactNode;editable:boolean
}) {
  const [view,setView]=useState<'attachments'|'knowledge'>('attachments')
  const body=useRef<HTMLDivElement>(null)
  const planId=choice?.id
  useEffect(()=>{if(body.current)body.current.scrollTop=0},[tab,planId,source])
  const detail=useQuery({queryKey:['plan',planId],enabled:!!planId,
    queryFn:()=>api<{result_version_id?:string;execution_status:string}>(base+'/plans/'+planId),refetchInterval:5000})
  const loadingResult=loading||detail.isLoading&&!choice?.result_version_id
  const resultId=detail.data?.result_version_id||choice?.result_version_id
  useEffect(()=>{setView('attachments')},[planId])
  return <aside className="side-panel"><section className="card side-card">
    <div className="side-tabs research-tabs" role="tablist" aria-label="研究面板">
      {tabs.map(([key,label],index)=><button key={key} id={'research-tab-'+key} type="button" role="tab"
        aria-controls="research-panel" tabIndex={key===tab?0:-1} aria-selected={key===tab}
        onClick={()=>setTab(key)} onKeyDown={event=>{
          if(!['ArrowLeft','ArrowRight','Home','End'].includes(event.key))return
          event.preventDefault()
          const next=event.key==='Home'?0:event.key==='End'?tabs.length-1:
            (index+(event.key==='ArrowRight'?1:-1)+tabs.length)%tabs.length
          const id=tabs[next][0];setTab(id);document.getElementById('research-tab-'+id)?.focus()
        }}>{label}</button>)}
    </div>
    <div ref={body} className="side-panel-body" id="research-panel" role="tabpanel" aria-labelledby={'research-tab-'+tab}>
      {loading&&<Skeleton rows={3}/>}
      {!!error&&<p className="notice red" role="alert">{errorMessage(error)}</p>}
      {!!choices.length&&<label className="research-picker">本次研究
        <select value={planId||''} onChange={event=>choose(event.target.value)}>
          {choices.map(item=><option key={item.id} value={item.id}>{item.title}</option>)}
        </select></label>}
      {tab==='tasks'&&(planId?<><ResearchProgress planId={planId}/><DeliveryActions planId={planId}/></>:
        !loading&&!error&&<EmptyState icon="tasks" title="暂无研究任务">发起研究后，在这里查看计划和执行进度。</EmptyState>)}
      {tab==='files'&&<>
        <div className="side-tabs" aria-label="文件视图">
          <button type="button" aria-pressed={view==='attachments'} onClick={()=>setView('attachments')}>本次研究附件</button>
          <button type="button" aria-pressed={view==='knowledge'} onClick={()=>setView('knowledge')}>工作区知识库</button>
        </div>
        {view==='knowledge'?<KnowledgePanel workspace={workspaceId}/>:
          <>{planId?<ResearchAttachments key={planId} planId={planId} workspaceId={workspaceId} editable={editable}/>:<p>当前没有关联研究。</p>}
            <details className="panel-block"><summary>工作区上传及历史文件</summary>{legacyFiles}</details></>}
      </>}
      {tab==='sources'&&(source?.ref||source?.calculation)&&<button className="text-btn" onClick={backToSources}>
        <Icon name="back"/>返回来源列表</button>}
      {tab==='sources'&&<SourcesPanel key={source?.ref||source?.calculation||planId} turnId={source?.turnId||choice?.origin_turn_id||null}
        planId={planId} target={source}/>}
      {tab==='agents'&&(planId?<PlanInstances key={planId} planId={planId} onEvidence={ref=>openSource({ref})}/>:!loading&&<EmptyState icon="cpu" title="暂无关联研究"/>)}
      {(tab==='results'||tab==='review')&&!loading&&loadingResult&&<Skeleton rows={3}/>}
      {tab==='results'&&(resultId?<ResultPreview id={resultId} onSource={openSource}/>:!loadingResult&&!detail.error&&<EmptyState icon="doc" title="尚未生成成果">生成后可预览结论、核对引用并导出文件。</EmptyState>)}
      {tab==='review'&&(resultId?<><ResultReview id={resultId} onSource={openSource}/><DeliveryActions resultId={resultId}/></>:
        !loadingResult&&!detail.error&&<EmptyState icon="shield" title="尚未进入审核">审核开始后可查看阻断项与改进建议。</EmptyState>)}
      {detail.error&&tab!=='tasks'&&<p role="alert">{errorMessage(detail.error)}</p>}
    </div>
  </section></aside>
}
