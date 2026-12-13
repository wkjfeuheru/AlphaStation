import { useEffect, useRef } from 'react'
import { api } from './index'

type Frame = Record<string, unknown> & {event_id?:string;seq?:number}
type Snapshot = {event_cursor:string;snapshot_seq:number}
type Hooks = {onFrame:(type:string,frame:Frame)=>void;onSnapshot?:(snapshot:Snapshot)=>void;onReconnect?:()=>void}

export const researchEvents = [
  'constraints.updated','constraints.waiting','plan.created','plan.started','plan.running','plan.waiting','plan.pending','plan.recovering',
  'plan.succeeded','plan.failed','plan.cancelling','plan.cancelled','plan.changed','plan.change_rejected',
  'route.selected','route.changed','route.waiting','task.ready','task.running','task.waiting','task.succeeded',
  'task.failed','task.cancelled','task_run.started','task_run.succeeded','task_run.failed',
  'agent.dispatched','tool.result','sandbox.status_changed','supplement.received','supplement.applied',
  'result.created','review.started','review.repair_started','review.completed','delivery.action_required',
  'delivery.action_resolved','delivery.completed','export.completed','export.failed',
] as const

export function useEventChannel(path:string|null,snapshotPath:string|null,types:readonly string[],hooks:Hooks) {
  const callbacks=useRef(hooks)
  callbacks.current=hooks
  const names=types.join(',')
  useEffect(()=>{
    if(!path)return
    let stopped=false, retries=0, lastSeq=0, reconnectErrors=0
    let source:EventSource|null=null
    let timer:ReturnType<typeof setTimeout>|null=null
    function again() {
      if(stopped||timer!==null)return
      source?.close()
      source=null
      timer=setTimeout(()=>{timer=null;void connect()},Math.min(8000,500*2**Math.min(retries++,4)))
    }
    async function connect() {
      try {
        const snapshot=snapshotPath?await api<Snapshot>(snapshotPath):null
        if(stopped)return
        lastSeq=snapshot?.snapshot_seq??0
        if(snapshot)callbacks.current.onSnapshot?.(snapshot)
        const join=path!.includes('?')?'&':'?'
        const listener=new EventSource(path!+(snapshot?.event_cursor?join+'cursor='+encodeURIComponent(snapshot.event_cursor):''))
        source=listener
        listener.onopen=()=>{retries=0;reconnectErrors=0;callbacks.current.onReconnect?.()}
        listener.onerror=()=>{
          reconnectErrors+=1
          if(listener.readyState===EventSource.CLOSED||reconnectErrors>=2)again()
        }
        for(const name of names.split(',')) listener.addEventListener(name,event=>{
          if(stopped||source!==listener)return
          let frame:Frame
          try {frame=JSON.parse((event as MessageEvent).data)} catch {return}
          if(frame.event_id && typeof frame.seq==='number' && name!=='agent.token') {
            if(frame.seq<=lastSeq)return
            lastSeq=frame.seq
          }
          callbacks.current.onFrame(name,frame)
        })
      } catch {again()}
    }
    void connect()
    return ()=>{stopped=true;source?.close();if(timer!==null)clearTimeout(timer)}
  },[path,snapshotPath,names])
}
