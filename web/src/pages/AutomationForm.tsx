import { useEffect, useState } from 'react'
import { errorMessage, type Workspace } from '../api'
import { frequencies, nextTime, type Automation, type AutomationConfig, type Frequency } from '../api/automations'
import { Modal } from '../components/ui'

export function AutomationForm({ item, spaces, initialWorkspace, moreSpaces, save, close }: {
  item?: Automation; spaces: Workspace[]; initialWorkspace: string; moreSpaces: React.ReactNode
  save: (workspace: string, config: AutomationConfig) => Promise<void>; close: () => void
}) {
  const [workspace,setWorkspace] = useState(item?.workspace_id || initialWorkspace)
  const [name,setName] = useState(item?.name || '')
  const [instructions,setInstructions] = useState(item?.instructions || '')
  const [repeat,setRepeat] = useState(item?.schedule_type!=='once')
  const [frequency,setFrequency] = useState<Frequency>(item && item.schedule_type!=='once' ? item.schedule_type : 'daily')
  const c = item?.schedule_config
  const [time,setTime] = useState(c?.time || '09:00')
  const [date,setDate] = useState(c?.date || '')
  const [days,setDays] = useState(c?.weekdays || [1])
  const [day,setDay] = useState(c?.day || 1)
  const [end,setEnd] = useState<AutomationConfig['end_type']>(item?.end_type || 'never')
  const [until,setUntil] = useState(item?.end_date || '')
  const [count,setCount] = useState(String(item?.max_runs || 10))
  const [error,setError] = useState('')
  const [pending,setPending] = useState(false)
  const [now,setNow] = useState(Date.now)
  useEffect(()=>{
    const timer=setInterval(()=>setNow(Date.now()),10000)
    return ()=>clearInterval(timer)
  },[])
  const today = new Date(now+8*3600000).toISOString().slice(0,10)
  const selected=workspace || (spaces.length===1 ? spaces[0].id : '')
  const config:AutomationConfig = {
    name:name.trim(), instructions:instructions.trim(), timezone:'Asia/Shanghai',
    status:item?.status==='paused' ? 'paused' : 'active',
    schedule_type:repeat ? frequency : 'once',
    schedule_config:!repeat ? {time,date} : frequency==='weekly' ? {time,weekdays:days}
      : frequency==='monthly' ? {time,day} : {time},
    end_type:repeat ? end : 'never',
    end_date:repeat && end==='date' ? until : null,
    max_runs:repeat && end==='count' ? Number(count) : null,
  }
  const preview=nextTime(config,now)
  const validCount=config.max_runs===null || (Number.isInteger(config.max_runs) && config.max_runs>(item?.run_count||0) && config.max_runs<=2147483647)
  const enabled=selected && config.name && config.instructions && preview && validCount
  async function submit() {
    if (!enabled || pending) return
    setPending(true); setError('')
    try { await save(selected,config) }
    catch (e) { setError(errorMessage(e)) }
    finally { setPending(false) }
  }
  return <Modal title="设置定时任务" onClose={()=>{if(!pending)close()}} footer={<>
    <button className="btn" disabled={pending} onClick={close}>取消</button>
    <button className="btn primary" disabled={pending || !enabled} onClick={()=>void submit()}>
      {pending?'保存中…':!item?'创建':item.status==='draft'?'确认并启用':'保存修改'}
    </button>
  </>}>
    <div className="automation-form">
      {!item && <label className="field"><span>工作区</span>
        <select value={selected} onChange={e=>setWorkspace(e.target.value)} required>
          <option value="">选择执行任务的工作区</option>
          {spaces.map(ws=><option key={ws.id} value={ws.id}>{ws.name}</option>)}
        </select></label>}
      {!item && moreSpaces}
      <label className="field"><span>任务名称 *</span>
        <input value={name} maxLength={100} required placeholder="请输入任务名称" onChange={e=>setName(e.target.value)}/>
      </label>
      <textarea rows={4} aria-label="任务说明" value={instructions} placeholder="说明…" required
        maxLength={10000} onChange={e=>setInstructions(e.target.value)}/>
      <div className="schedule-panel">
        <div><span>重复执行任务</span>
          <button type="button" className="schedule-switch" role="switch" aria-label="重复执行任务"
            aria-checked={repeat} onClick={()=>setRepeat(!repeat)}><span/></button>
        </div>
        {repeat ? <>
          <label>重复<select value={frequency} onChange={e=>setFrequency(e.target.value as Frequency)}>
            {Object.entries(frequencies).filter(([k])=>k!=='once').map(([k,v])=><option key={k} value={k}>{v}</option>)}
          </select></label>
          {frequency==='weekly' && <div className="schedule-days">
            {Array.from('一二三四五六日',(label,i)=><button key={i} type="button" aria-label={'星期'+label}
              aria-pressed={days.includes(i+1)} onClick={()=>setDays(days.includes(i+1)
                ? days.filter(d=>d!==i+1) : [...days,i+1].sort())}>{label}</button>)}
          </div>}
          {frequency==='monthly' && <label>每月日期<select value={day} onChange={e=>setDay(+e.target.value)}>
            {Array.from({length:31},(_,i)=><option key={i} value={i+1}>{i+1} 日</option>)}
          </select></label>}
        </> : <label>日期<input type="date" min={today} value={date} onChange={e=>setDate(e.target.value)}/></label>}
        <label>时间<span>中国时间 <input type="time" value={time} onChange={e=>setTime(e.target.value)}/></span></label>
        {repeat && <>
          <label>结束重复<select value={end} onChange={e=>setEnd(e.target.value as AutomationConfig['end_type'])}>
            <option value="never">永不</option><option value="date">指定日期</option><option value="count">指定次数</option>
          </select></label>
          {end==='date' && <label>结束日期（含当日）<input type="date" min={today} value={until} onChange={e=>setUntil(e.target.value)}/></label>}
          {end==='count' && <label>总执行次数<input type="number" min={(item?.run_count||0)+1} value={count} onChange={e=>setCount(e.target.value)}/></label>}
        </>}
      </div>
      <small aria-live="polite">{!validCount ? '总次数须为大于已执行次数的正整数' : !preview ? '请选择有效的执行日期和时间' :
        (config.status==='paused'?'已暂停，当前规则下次触发时间为 ':'下次执行 ')+preview+' · 每次执行将新建对话'}
        {repeat && frequency==='monthly' && day>28 && '，无对应日期的月份跳过'}
        {repeat && frequency==='weekdays' && '，工作日为周一至周五'}
      </small>
      {error && <p className="notice red" role="alert">{error}</p>}
    </div>
  </Modal>
}
