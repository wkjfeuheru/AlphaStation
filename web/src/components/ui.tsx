import { type ReactNode, useEffect, useId, useLayoutEffect, useRef, useState } from 'react'
import { Icon } from './icons'

let toastHandler: ((text: string, tone?: string) => void) | null = null

export function Skeleton({ rows = 4 }: { rows?: number }) {
  return <div className="sk-rows" aria-hidden="true">{Array.from({ length: rows }, (_, i) => <div className="sk sk-line" key={i} />)}</div>
}

export function toast(text: string, tone = 'ok') {
  toastHandler?.(text, tone)
}

export function ToastHost() {
  const [items, setItems] = useState<{ id: number; text: string; tone: string }[]>([])
  useEffect(() => {
    toastHandler = (text, tone = 'ok') => {
      const id = Date.now() + Math.random()
      setItems((current) => [...current, { id, text, tone }])
      setTimeout(() => setItems((current) => current.filter((item) => item.id !== id)), 3600)
    }
    return () => { toastHandler = null }
  }, [])
  return <div className="toasts" aria-live="polite">{items.map((item) =>
    <div key={item.id} className={'toast ' + (item.tone === 'ok' ? '' : item.tone)}>
      <span className="t-ico"><Icon name={item.tone === 'error' ? 'alert' : 'checkCircle'} /></span>
      <div className="t-body">{item.text}</div>
    </div>)}</div>
}

function DialogLayer({ titleId, onClose, children }: {titleId:string; onClose:()=>void; children:ReactNode}) {
  const ref = useRef<HTMLDialogElement>(null)
  useLayoutEffect(() => {
    const dialog = ref.current!
    dialog.showModal()
    return () => dialog.close()
  }, [])
  return <dialog ref={ref} className="dialog-layer" aria-modal="true" aria-labelledby={titleId}
    onCancel={event => { event.preventDefault(); onClose() }}
    onKeyDown={event => {
      if (event.key !== 'Tab' || event.defaultPrevented) return
      const controls = Array.from(event.currentTarget.querySelectorAll<HTMLElement>(
        'button, [href], input, select, textarea, summary, [tabindex], [contenteditable="true"]',
      )).filter(el => el.tabIndex >= 0 && !el.matches(':disabled') && !el.closest('[inert]')
        && el.getClientRects().length > 0 && getComputedStyle(el).visibility !== 'hidden')
      const first = controls[0], last = controls[controls.length - 1]
      if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last?.focus() }
      if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first?.focus() }
    }}>{children}</dialog>
}

export function Modal({ title, subtitle, children, onClose, footer }: {
  title: string; subtitle?: string; children: ReactNode; onClose: () => void; footer?: ReactNode
}) {
  const titleId = useId()
  return <DialogLayer titleId={titleId} onClose={onClose}><div className="overlay" onMouseDown={(event) => { if (event.target === event.currentTarget) onClose() }}>
    <div className="modal">
      <div className="modal-head">
        <div><div id={titleId} className="mh-t">{title}</div>{subtitle ? <div className="mh-s">{subtitle}</div> : null}</div>
        <button className="mini-icon-btn" type="button" aria-label="关闭" onClick={onClose}><Icon name="x" /></button>
      </div>
      <div className="modal-body">{children}</div>
      {footer ? <div className="modal-foot">{footer}</div> : null}
    </div>
  </div></DialogLayer>
}

export function Drawer({ title, subtitle, children, footer, onClose }: {
  title: string; subtitle?: ReactNode; children: ReactNode; footer?: ReactNode; onClose: () => void
}) {
  const titleId = useId()
  return <DialogLayer titleId={titleId} onClose={onClose}>
    <div className="drawer-overlay" onClick={onClose} />
    <aside className="drawer">
      <div className="drawer-head">
        <div><div id={titleId} className="dh-t">{title}</div>{subtitle ? <div className="dh-s">{subtitle}</div> : null}</div>
        <button className="mini-icon-btn" type="button" aria-label="关闭" onClick={onClose}><Icon name="x" /></button>
      </div>
      <div className="drawer-body">{children}</div>
      {footer ? <div className="drawer-foot">{footer}</div> : null}
    </aside>
  </DialogLayer>
}
