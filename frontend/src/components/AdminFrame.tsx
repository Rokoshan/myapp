import { useEffect, useRef } from 'react'

// Same-origin iframe for a backend admin page: drop its own padding and grow with its content
// so it reads as part of the portal page.
export function AdminFrame({ src, title }: { src: string; title: string }) {
  const frame = useRef<HTMLIFrameElement>(null)
  const observer = useRef<ResizeObserver | null>(null)
  useEffect(() => () => observer.current?.disconnect(), [])
  const fit = () => {
    const doc = frame.current?.contentDocument
    if (!doc?.body || !frame.current) return
    doc.body.style.padding = '0'
    doc.body.style.background = 'transparent'
    // The body's own height, not documentElement.scrollHeight: that never drops below the frame's current
    // height, so the frame would not shrink when the content gets shorter (e.g. switching to a short tab).
    const resize = () => { if (frame.current) frame.current.style.height = `${Math.ceil(doc.body.getBoundingClientRect().height)}px` }
    observer.current?.disconnect()
    observer.current = new ResizeObserver(resize)
    observer.current.observe(doc.body)
    resize()
  }
  return <iframe ref={frame} className="admin-frame" title={title} src={src} onLoad={fit} />
}
