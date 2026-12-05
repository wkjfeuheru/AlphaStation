import { FormEvent, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { Icon } from '../components/icons'
import { Skeleton } from '../components/ui'
import { api, errorMessage, Page } from '../api'

type Member = {id:string;email:string;display_name:string;role:string;status:string}
const roles:[string,string][]=[['member','研究员'],['approver','审批人'],['admin','管理员']]
const roleTone:Record<string,string>={admin:'violet',approver:'blue',member:'idle'}
const roleClass=(role:string)=>role==='member'?'chip outline':('chip '+(roleTone[role]||'outline'))
const avatarClass=(role:string)=>role==='admin'?' c':role==='approver'?' b':''

export function Members({embedded=false}:{embedded?:boolean}){
  const [cursor,setCursor]=useState(''),[previous,setPrevious]=useState<string[]>([])
  const client=useQueryClient()
  const current=client.getQueryData<{account_enabled:boolean;user:Member}>(['identity'])
  const list=useQuery({queryKey:['members',cursor],queryFn:()=>api<Page<Member>>('/api/v1/members?cursor='+cursor)})
  const [notice,setNotice]=useState<{text:string;bad:boolean}|null>(null)
  const manage=current?.account_enabled && current.user.role==='admin'
  async function create(event:FormEvent<HTMLFormElement>){
    event.preventDefault()
    const form=event.currentTarget
    const data=new FormData(form)
    try {
      await api('/api/v1/members',{method:'POST',body:JSON.stringify({email:data.get('email'),display_name:data.get('name'),password:data.get('password'),role:data.get('role')})})
      form.reset();setNotice({text:'成员已创建',bad:false});await list.refetch()
    } catch(e){setNotice({text:errorMessage(e),bad:true})}
  }
  async function change(id:string,field:string,value:string){
    try{await api('/api/v1/members/'+id,{method:'PATCH',body:JSON.stringify({[field]:value})})
      await list.refetch();setNotice({text:'成员已更新',bad:false})}catch(e){setNotice({text:errorMessage(e),bad:true})}
  }
  const content=<>
    <section className="card card-table">
      <div className="card-head"><div className="card-title"><Icon name="shield"/>成员与权限
        <span className="card-sub">{manage?'管理员可调整角色与状态':'仅管理员可管理成员'}</span></div>
        {list.data&&<span className="chip outline">{list.data.items.length} 位成员</span>}</div>
      {list.isPending&&<Skeleton rows={4}/>}
      {list.error&&<div className="card-pad"><div className="notice red" role="alert"><Icon name="alert"/><span>{errorMessage(list.error)}</span></div></div>}
      {list.data?.items.map(m=><div className="stage-row" key={m.id}>
        <span className="member-cell"><span className={'member-avatar'+avatarClass(m.role)}>{m.display_name.slice(0,1)}</span>
          <span className="who"><span className="nm">{m.display_name}{m.id===current?.user.id&&<span className="chip outline" style={{marginLeft:6,height:'18px',fontSize:'9.5px'}}>我</span>}</span>
            <span className="em">{m.email}</span></span></span>
        <span className={'badge '+(m.status==='active'?'ok':'idle')}><span className="d"/>{m.status==='active'?'启用':'停用'}</span>
        {manage&&m.id!==current.user.id?<><select className="role-select" aria-label={'调整 '+m.display_name+' 的角色'} value={m.role} onChange={e=>change(m.id,'role',e.target.value)}>
          {roles.map(([k,v])=><option value={k} key={k}>{v}</option>)}</select>
          <button className="btn xs subtle" onClick={()=>change(m.id,'status',m.status==='active'?'disabled':'active')}>{m.status==='active'?'停用':'启用'}</button></>
          :<span className={roleClass(m.role)}>{roles.find(x=>x[0]===m.role)?.[1]||m.role}</span>}
      </div>)}
      {list.data&&!list.data.items.length&&<div className="empty"><span className="empty-ico"><Icon name="shield"/></span>
        <div className="big">暂无成员</div><p>添加成员后，可将审批请求指派给他们。</p></div>}
      <div className="list-foot">{previous.length>0&&<button className="btn sm subtle" onClick={()=>{setCursor(previous.at(-1)!);setPrevious(previous.slice(0,-1))}}>上一页</button>}
        {list.data?.next_cursor&&<button className="btn sm" onClick={()=>{setPrevious([...previous,cursor]);setCursor(list.data!.next_cursor!)}}>下一页</button>}
        {cursor&&<button className="btn sm ghost" onClick={()=>{setCursor('');setPrevious([])}}>返回首页</button>}</div>
    </section>
    {manage&&<section className="card card-pad" style={{marginTop:16}}>
      <div className="card-title"><Icon name="plus"/>添加成员</div>
      <p className="tiny" style={{marginTop:4}}>初始口令至少 12 位，创建后由成员自行保管。</p>
      <form className="member-form" onSubmit={create}>
        <div className="form-grid-2">
          <label className="field"><span>邮箱</span><input name="email" type="email" required autoComplete="off"/></label>
          <label className="field"><span>显示名</span><input name="name" required autoComplete="off"/></label>
          <label className="field"><span>初始口令</span><input name="password" type="password" minLength={12} required autoComplete="new-password" placeholder="至少 12 位"/></label>
          <label className="field"><span>角色</span><select name="role">{roles.map(([k,v])=><option value={k} key={k}>{v}</option>)}</select></label>
        </div>
        <button className="btn primary" style={{marginTop:12}}>添加成员</button>
      </form>
    </section>}
    {notice&&<div className={'notice '+(notice.bad?'red':'')} style={{marginTop:12}} role={notice.bad?'alert':'status'}>
      <Icon name={notice.bad?'alert':'checkCircle'}/><span>{notice.text}</span></div>}
  </>
  return embedded?content:<main className="page">
    <header className="page-head"><div><div className="eyebrow"><Icon name="shield"/>系统</div><h1>成员</h1>
      <div className="head-sub">管理本机账号的角色与状态，审批请求将指派给审批人或管理员。</div></div></header>
    {content}</main>
}