import type { ComponentProps } from 'react'
import { Icon } from './Icon'

/** A native select with the launcher's own arrow, so the text never runs under it. */
export function Select(props: ComponentProps<'select'>) {
  return (
    <span className="bl-select">
      <select {...props} />
      <Icon name="chevron" />
    </span>
  )
}
