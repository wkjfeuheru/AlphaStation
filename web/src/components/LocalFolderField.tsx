import { Icon } from './icons'
import { pickLocalFolder, type PickedFolder } from '../api/localFolder'
import { toast } from './ui'

export function LocalFolderField({
  value,
  onChange,
  currentRoot,
  locked,
}: {
  value: PickedFolder | null
  onChange: (next: PickedFolder | null) => void
  currentRoot?: string | null
  locked?: boolean
}) {
  async function choose() {
    try {
      const picked = await pickLocalFolder()
      if (!picked) return
      onChange(picked)
      if (picked.skipped && picked.files.length === 0) {
        toast('该目录没有可导入的研究文件（支持 PDF / Word / Excel / 文本 / 图片）', 'warn')
      } else if (picked.skipped) {
        toast('已忽略 ' + picked.skipped + ' 个不支持或隐藏的文件', 'warn')
      }
    } catch (error) {
      toast(error instanceof Error ? error.message : '无法打开本机目录选择器', 'error')
    }
  }
  const summary = value
    ? value.name + ' · ' + value.files.length + ' 个文件'
    : currentRoot || '使用隔离卷'
  return <div className="field">
    <label>本机目录（可选）</label>
    <div className="local-folder">
      <span className="local-folder-ico"><Icon name="folder" /></span>
      <div className="grow">
        <div className="local-folder-name">{summary}</div>
        {value?.skipped ? <div className="local-folder-meta">已忽略 {value.skipped} 个文件</div> : null}
      </div>
      {value ? <button className="btn sm ghost" type="button" onClick={() => onChange(null)}>清除</button> : null}
      {locked && !value ? null : <button className="btn sm" type="button" onClick={() => void choose()}>
        <Icon name="folder" />{value ? '重选' : '选择目录'}
      </button>}
    </div>
    <span className="hint">{locked && !value
      ? '已有会话或产物，根目录已锁定。仍可在工作区文件树中上传。'
      : '不选则使用隔离卷。选择后把该文件夹中的研究文件导入工作区，无需填写路径。'}</span>
  </div>
}
