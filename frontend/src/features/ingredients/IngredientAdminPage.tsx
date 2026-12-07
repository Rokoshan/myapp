import { useEffect, useRef } from 'react'

// Same-origin iframe: drop its own padding and grow with its content so it reads as part of the portal page.
export function IngredientAdminPage() {
  const frame = useRef<HTMLIFrameElement>(null)
  const observer = useRef<ResizeObserver | null>(null)
  useEffect(() => () => observer.current?.disconnect(), [])
  const fit = () => {
    const doc = frame.current?.contentDocument
    if (!doc?.body || !frame.current) return
    doc.body.style.padding = '0'
    doc.body.style.background = 'transparent'
    const resize = () => { if (frame.current) frame.current.style.height = `${doc.documentElement.scrollHeight}px` }
    observer.current?.disconnect()
    observer.current = new ResizeObserver(resize)
    observer.current.observe(doc.body)
    resize()
  }
  return <iframe ref={frame} className="ingredient-frame" title="Ingredients" src="/admin/ingredients" onLoad={fit} />
}
