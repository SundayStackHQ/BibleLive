import { useEffect, useState, type RefObject } from 'react'

/**
 * The loading mark: one leaf turns right to left, then rests for the last fifth of the loop.
 * It fades in after a moment, so a short wait shows none. `small` sits beside a line of text.
 */
export function SingleLeaf({ small }: { small?: boolean }) {
  const right = 'M64 53 C76 36 93 33 110 42'
  const left = 'M64 53 C52 36 35 33 18 42'
  return (
    <svg className="bl-leaf" data-small={small} viewBox="0 0 128 80" aria-hidden="true">
      <path d="M18 50 Q41 39 64 58 Q87 39 110 50" opacity=".6" strokeWidth="1.5" />
      <path d={left + right} />
      <path className="bl-turn" d={right} />
    </svg>
  )
}

// All curves share the spine at x=250. The quadratic's midpoint control
// keeps x linear so the live bars can follow the same arch without measuring the DOM.
function page(depth: number) {
  const width = 193 - 14 * depth
  const spine = 140 + 22 * depth
  const rise = 68 - 38 * depth
  const control = spine - 10.5 - 2 * rise
  return {
    path: `M${250 - width} ${spine - 21} Q${250 - width / 2} ${control} 250 ${spine} Q${250 + width / 2} ${control} ${250 + width} ${spine - 21}`,
    heightAt: (u: number) => spine - 21 * u - 4 * u * (1 - u) * rise,
    width,
  }
}

const pages = Array.from({ length: 11 }, (_, i) => page(i / 10).path)
const ridge = page(0.35)
const bars = Array.from({ length: 52 }, (_, i) => {
  const position = (i - 25.5) / 26
  const u = Math.abs(position)
  return {
    left: `${50 + (position * ridge.width) / 5}%`,
    bottom: `${100 - (ridge.heightAt(u) + 9) / 2.3}%`,
    height: `${(18 + 32 * u * (1 - u) * (2 + Math.cos(i * 2.4))) / 2.3}%`,
  }
})

const TURN_SECONDS = 2.6
const TURN_STEPS = 32
const STEPS = Array.from({ length: TURN_STEPS + 1 }, (_, i) => i / TURN_STEPS)

/**
 * The top page's spine-to-edge curve at one moment of its turn, from resting on the right
 * (0) to resting on the left (1). The edge leads and the middle follows, so the page bends.
 */
function turned(progress: number) {
  const ease = (t: number) => {
    const u = Math.min(1, Math.max(0, t))
    return u * u * (3 - 2 * u)
  }
  const edge = Math.PI * ease(progress)
  const middle = Math.PI * ease(progress - 0.1)
  return {
    control: `${(250 + 96.5 * Math.cos(middle)).toFixed(1)} ${(-6.5 + 62 * Math.sin(middle)).toFixed(1)}`,
    edge: `${(250 + 193 * Math.cos(edge)).toFixed(1)} ${(119 - 98 * Math.sin(edge)).toFixed(1)}`,
  }
}

// One turn takes the first three quarters of the loop, then the book rests. A few sheets
// follow the first closely: together with the tint between them they read as paper.
const turnAt = (time: number, sheet: number) => turned((time - sheet * 0.022) / 0.72)
const sheets = [0, 1, 2, 3].map(sheet =>
  STEPS.map(time => {
    const { control, edge } = turnAt(time, sheet)
    return `M250 140Q${control} ${edge}`
  }).join(';')
)
const paper = STEPS.map(time => {
  const first = turnAt(time, 0)
  const last = turnAt(time, 3)
  return `M250 140Q${first.control} ${first.edge}L${last.edge}Q${last.control} 250 140Z`
}).join(';')

/** Its own <svg>, mounted per start: the animation clock begins at 0 with the turn. */
function PageTurn() {
  const loop = { dur: `${TURN_SECONDS}s`, repeatCount: 'indefinite' }
  return (
    <svg className="bl-flip" viewBox="0 0 500 230">
      <g opacity="0">
        <animate attributeName="opacity" values="0;1;1;0;0" keyTimes="0;.08;.7;.84;1" {...loop} />
        <path className="bl-paper">
          <animate attributeName="d" values={paper} {...loop} />
        </path>
        {sheets.map((values, i) => (
          <path key={i} opacity={1 - i * 0.24} strokeWidth={i ? 1.2 : 2.2}>
            <animate attributeName="d" values={values} {...loop} />
          </path>
        ))}
      </g>
    </svg>
  )
}

const TURN_FADE_MS = 500

export function OpenPages({
  waveRef,
  listening,
  starting,
  stopping,
}: {
  waveRef: RefObject<HTMLDivElement>
  /** The session hears the microphone: the top pages become the live waveform. */
  listening: boolean
  /** The session is starting: a page keeps turning. */
  starting: boolean
  /** The wave settles and the book comes back, with nothing else moving meanwhile. */
  stopping: boolean
}) {
  const [turning, setTurning] = useState(starting)
  useEffect(() => {
    if (starting) {
      setTurning(true)
      return
    }
    // Let a page in mid-turn fade out (launcher.css) instead of vanishing.
    const timer = window.setTimeout(() => setTurning(false), TURN_FADE_MS)
    return () => window.clearTimeout(timer)
  }, [starting])

  return (
    <div
      className="bl-art"
      data-listening={listening}
      data-starting={starting}
      data-quiet={starting || stopping}
      aria-hidden="true"
    >
      <svg viewBox="0 0 500 230">
        <g className="bl-gilding">
          <g className="bl-page">
            <path d={pages[0]} opacity=".95" strokeWidth="1.9" />
            <path className="bl-glint" d={pages[0]} pathLength="100" />
          </g>
          {pages.slice(1, 7).map((path, i) => (
            <path
              className="bl-page"
              key={path}
              d={path}
              opacity={0.84 - i * 0.11}
              style={{ animationDelay: `${(i + 1) * -0.28}s` }}
            />
          ))}
        </g>
        {pages.slice(7).map((path, i) => (
          <path
            className="bl-page"
            key={path}
            d={path}
            opacity={0.44 - i * 0.09}
            strokeWidth="1.2"
            style={{ animationDelay: `${(i + 7) * -0.28}s` }}
          />
        ))}
      </svg>
      {turning && <PageTurn />}
      <div className="bl-wave" ref={waveRef}>
        {bars.map((style, i) => (
          <span key={i} style={style} />
        ))}
      </div>
    </div>
  )
}
