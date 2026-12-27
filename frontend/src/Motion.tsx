import { memo, useId, useLayoutEffect, useRef } from 'react'
import { gsap } from 'gsap'

// Match the OS preference live and undo every animation on route changes.
// Full-viewport hosts (e.g. <main> at 100dvh) pass y: 0 so entrance fades never
// translate the page taller than the viewport and flash a window scrollbar.
export function useEntrance(selector: string, key: string | boolean, { y = 15 }: { y?: number } = {}) {
  const root = useRef<HTMLDivElement>(null)
  useLayoutEffect(() => {
    const host = root.current
    if (!host) return
    const match = gsap.matchMedia()
    match.add('(prefers-reduced-motion: no-preference)', () => {
      const targets = host.querySelectorAll(selector)
      if (!targets.length) return
      const vars: gsap.TweenVars = {
        autoAlpha: 0, duration: .48, ease: 'power3.out',
        stagger: { amount: Math.min(.26, targets.length * .055) },
        clearProps: 'transform,opacity,visibility',
      }
      if (y) vars.y = y
      gsap.from(targets, vars)
    })
    return () => match.revert()
  }, [selector, key, y])
  return root
}

export function animateIcon(event: React.MouseEvent | React.FocusEvent) {
  if (matchMedia('(prefers-reduced-motion: reduce)').matches) return
  const icon = (event.target as Element).closest('button,a')?.querySelector('svg')
  if (!icon || icon.matches('.art svg') || gsap.isTweening(icon) || gsap.isTweening(icon.children)) return
  if (icon.matches('.lucide-library, .mark, .lucide-audio-lines')) {
    gsap.fromTo(icon.children, {y: 2}, {y: -1, duration: .16, stagger: .05, repeat: 1, yoyo: true, clearProps: 'transform'})
    return
  }
  const rotation = icon.matches('.lucide-settings,.lucide-sun,.lucide-refresh-cw,.lucide-orbit,.lucide-plus') ? 90 : 0
  gsap.fromTo(icon, { scale: .85, y: 2, rotation: -rotation }, {
    scale: 1, y: 0, rotation: 0, duration: .55, ease: 'elastic.out(1,.5)', clearProps: 'transform',
  })
}

export function Mark() {
  return <svg className="mark" viewBox="0 0 40 40" fill="currentColor" aria-hidden="true">
    <path d="M2 9 20 1l18 8-18 8z"/>
    <path d="M2 15l18 8 18-8v6l-18 8L2 21z" opacity=".78"/>
    <path d="M2 26l18 8 18-8v5l-18 8L2 31z" opacity=".48"/>
  </svg>
}

// Render a family of closed curves once. Only the enclosing layer moves.
function strands(variant: number, count: number) {
  const {sin, cos, PI} = Math
  return Array.from({length: count}, (_, i) => {
    const p = i / count * PI * 2
    let path = ''
    for (let j = 0; j < 180; j++) {
      const t = j * PI / 90
      const twist = p + t * 2
      const radius = 112 + 41 * cos(twist) + 20 * sin(3*t)
      let x = radius * cos(t)
      let y = radius * sin(t) * .74 + 56 * sin(twist) + 30 * cos(2*t)
      if (variant === 1) {
        x = 140 * cos(t) + 30 * cos(p + t)
        y = 77 * sin(2*t) + 44 * sin(p + t)
      } else if (variant === 2) {
        x = 116 * cos(t) + 42 * cos(p + 3*t)
        y = 110 * sin(t) + 53 * sin(p + 3*t)
      } else if (variant === 3) {
        x = 52 * (sin(t) + 2 * sin(2*t)) + 27 * cos(3*t + p)
        y = 52 * (cos(t) - 2 * cos(2*t)) + 28 * sin(3*t + p)
      }
      path += (j ? 'L' : 'M') + x.toFixed(1) + ' ' + y.toFixed(1)
    }
    return <path key={i} d={path + 'Z'} opacity={.32 + .3 * cos(p) ** 2}/>
  })
}

// Four distinct covers share immutable path data even across long course lists.
const covers = new Map<number, React.ReactElement[]>()
function cover(variant: number) {
  if (!covers.has(variant)) covers.set(variant, strands(variant, 42))
  return covers.get(variant)
}

export const Sculpture = memo(function Sculpture({variant = 0, small = false}: {variant?: number; small?: boolean}) {
  const gradient = useId()
  const ref = useRef<HTMLDivElement>(null)
  useLayoutEffect(() => {
    const host = ref.current!
    const layer = host.querySelector('svg')!
    const target: HTMLElement = small ? host.closest('a') ?? host : host
    const media = gsap.matchMedia()
    media.add('(prefers-reduced-motion: no-preference)', () => {
      if (!small) {
        gsap.from(layer, {rotation: -30, scale: .78, opacity: 0, duration: 1.25, ease: 'power3.out'})
        gsap.to(layer, {rotation: '+=360', duration: 100, ease: 'none', repeat: -1, delay: 1.25})
      }
      const tilt = gsap.quickTo(layer, 'rotationY', {duration: .55})
      const turn = gsap.quickTo(layer, 'rotationX', {duration: .55})
      function move(e: PointerEvent) {
        if (e.pointerType !== 'mouse') return
        const box = target.getBoundingClientRect()
        tilt(((e.clientX - box.left) / box.width - .5) * 40)
        turn((.5 - (e.clientY - box.top) / box.height) * 40)
      }
      function reset() { tilt(0); turn(0) }
      target.addEventListener('pointermove', move)
      target.addEventListener('pointerleave', reset)
      return () => {
        target.removeEventListener('pointermove', move)
        target.removeEventListener('pointerleave', reset)
      }
    })
    return () => media.revert()
  }, [small])
  return <div ref={ref} className={'art shape-' + variant} aria-hidden="true">
    <svg viewBox="-200 -200 400 400" fill="none">
      <defs><linearGradient id={gradient} x1="0" y1=".15" x2="1" y2=".88">
        {['#667aff','#b6eaff','#9472ff','#5545ff','#e3dfff','#8e75ff'].map((color,i) =>
          <stop offset={i/5} stopColor={color} key={color}/>)}
      </linearGradient></defs>
      <g stroke={`url(#${gradient})`} strokeWidth={small ? 1.25 : .65}>
        {small ? cover(variant) : strands(variant, 92)}
      </g>
    </svg>
  </div>
})
