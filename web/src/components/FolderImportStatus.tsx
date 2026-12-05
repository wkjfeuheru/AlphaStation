import { useState } from 'react'
import { toast } from './ui'
import { useQueryClient } from '@tanstack/react-query'
import { importPickedFolder, type PickedFolder } from '../api/localFolder'

export function useFolderImports() {
  const [jobs,setJobs] = useState<{key:string; workspace:string; folder:PickedFolder; busy:boolean}[]>([])
  const cache=useQueryClient()
  async function run(workspace:string,folder:PickedFolder,key:string=crypto.randomUUID()) {
    setJobs(rows=>[...rows.filter(row=>row.key!==key),{key,workspace,folder,busy:true}])
    const remaining = await importPickedFolder(workspace, folder)
    if (!remaining.files.length) toast(folder.name+" · 已导入 "+folder.files.length+" 个文件")
    setJobs(rows=>[...rows.filter(row=>row.key!==key),...(remaining.files.length ?
      [{key,workspace,folder:remaining,busy:false}] : [])])
    await Promise.all([['workspace',workspace],['workspaces'],['files',workspace]].map(queryKey=>cache.invalidateQueries({queryKey})))
  }
  const status = jobs.map(job=><section className="notice amber" key={job.key} role="status">
    <div>工作区已保存 · {job.folder.name} · {job.busy ? '正在导入' : '待重试 '+job.folder.files.length+' 个文件'}
      {!job.busy && <><details><summary>查看未导入文件</summary>{job.folder.files.map(item=><div key={item.path}>{item.path}</div>)}</details>
        <button type="button" className="btn" onClick={()=>void run(job.workspace,job.folder,job.key)}>重试未导入文件</button></>}
    </div></section>)
  return {run,status}
}
