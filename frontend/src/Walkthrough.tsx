import { useEffect, useState } from 'react'
import { ArrowRight, ChevronLeft, ChevronRight, Pause, Play, RotateCcw } from 'lucide-react'
import type { LucideIcon } from 'lucide-react'

type Chapter = {
  id: string
  title: string
  icon: LucideIcon
  steps: readonly string[]
}

export function Walkthrough<T extends Chapter>({ chapters, navigate }: {
  chapters: readonly T[]
  navigate: (page: T['id']) => void
}) {
  const [index, setIndex] = useState(0)
  const [playing, setPlaying] = useState(false)
  const chapter = chapters[index]
  const Icon = chapter.icon
  const last = index === chapters.length - 1

  useEffect(() => {
    if (!playing) return
    const timer = window.setTimeout(() => {
      if (last) setPlaying(false)
      else setIndex(index + 1)
    }, 10_000)
    return () => window.clearTimeout(timer)
  }, [index, last, playing])

  function jump(next: number) {
    setPlaying(false)
    setIndex(next)
  }

  return <section className="panel tour" aria-labelledby="tour-title">
    <header><h2 id="tour-title">Application walkthrough</h2>
      <p>Play the guided tour or choose a chapter to see what to do and where to find it.</p>
    </header>
    <div className="tour-layout">
      <div className="tour-player">
        <div className="tour-scene" aria-live={playing ? 'off' : 'polite'}>
          <div className="tour-location"><span>Sidebar</span><ChevronRight size={14} aria-hidden="true"/><strong>{chapter.title}</strong></div>
          <div className="tour-chapter" key={chapter.id}>
            <Icon size={28} aria-hidden="true"/>
            <h3>{chapter.title}</h3>
            <ol>{chapter.steps.map(step => <li key={step}>{step}</li>)}</ol>
            <button className="button" onClick={() => navigate(chapter.id)}>Open {chapter.title}<ArrowRight size={16} aria-hidden="true"/></button>
          </div>
        </div>
        <progress aria-label="Walkthrough progress" value={index + 1} max={chapters.length}/>
        <div className="tour-controls">
          <button className="button primary" onClick={() => {
            if (last && !playing) setIndex(0)
            setPlaying(!playing)
          }}>
            {playing ? <Pause size={16} aria-hidden="true"/> : <Play size={16} aria-hidden="true"/>}
            {playing ? 'Pause tour' : last ? 'Replay tour' : 'Play tour'}
          </button>
          <button className="icon-button" aria-label="Previous chapter" disabled={!index} onClick={() => jump(index - 1)}><ChevronLeft size={17}/></button>
          <button className="icon-button" aria-label="Next chapter" disabled={last} onClick={() => jump(index + 1)}><ChevronRight size={17}/></button>
          <button className="icon-button" aria-label="Restart tour" disabled={!index && !playing} onClick={() => jump(0)}><RotateCcw size={16}/></button>
          <span className="muted">{index + 1} of {chapters.length}</span>
        </div>
      </div>
      <nav className="tour-playlist" aria-label="Walkthrough chapters">
        {chapters.map(({ id, title, icon: ItemIcon }, position) =>
          <button key={id} aria-current={position === index ? 'step' : undefined} onClick={() => jump(position)}>
            <ItemIcon size={16} aria-hidden="true"/>{title}
          </button>)}
      </nav>
    </div>
  </section>
}
