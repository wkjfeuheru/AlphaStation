import { Icon } from '../components/icons'

export function PlaceholderPage({ title, detail }: { title: string; detail: string }) {
  return <div className="page">
    <div className="page-head"><div>
      <div className="eyebrow"><Icon name="info" />后续阶段</div>
      <h1>{title}</h1>
      <div className="head-sub">{detail}</div>
    </div></div>
    <div className="empty" style={{ padding: 48 }}>
      <div className="big">{title}尚未在本阶段接通</div>
      <p className="muted small">导航入口保留，便于后续阶段继续联调。当前请使用工作区完成文件与线程管理。</p>
    </div>
  </div>
}
