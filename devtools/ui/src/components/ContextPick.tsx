import { useRef, useState } from 'react'
import type { KeyboardEvent } from 'react'

/** A quiet button of the composer's top row: the current choice and a menu. */
export function ContextPick({
  label,
  icon,
  value,
  options,
  onChange,
  disabled = false,
  up = false,
}: {
  label: string
  icon: string
  value: string
  options: { id: string; label: string; note?: string }[]
  onChange: (id: string) => void
  disabled?: boolean
  /** Open upwards: the composer sits at the bottom of a running chat. */
  up?: boolean
}) {
  const [open, setOpen] = useState(false)
  const button = useRef<HTMLButtonElement | null>(null)
  const menu = useRef<HTMLDivElement | null>(null)
  const current = options.find((option) => option.id === value)?.label ?? value

  const close = () => {
    setOpen(false)
    button.current?.focus()
  }
  const onKeyDown = (event: KeyboardEvent) => {
    if (!open) return
    if (event.key === 'Escape') {
      event.preventDefault()
      close()
    } else if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
      event.preventDefault()
      const items = Array.from(menu.current?.querySelectorAll('button') ?? [])
      const at = items.indexOf(document.activeElement as HTMLButtonElement)
      const next = event.key === 'ArrowDown' ? at + 1 : at <= 0 ? items.length - 1 : at - 1
      items[next % items.length]?.focus()
    }
  }

  return (
    <div className="context-pick" onKeyDown={onKeyDown}>
      <button
        ref={button}
        type="button"
        className="context-item"
        aria-haspopup="menu"
        aria-expanded={open}
        aria-label={`${label}: ${current}`}
        title={label}
        disabled={disabled}
        onClick={() => setOpen((now) => !now)}
      >
        <i className={`ph ${icon}`} />
        <span className="ellipsis">{current}</span>
        <i className="ph ph-caret-down" />
      </button>
      {open && (
        <>
          <div className="context-backdrop" onClick={close} />
          <div ref={menu} className="context-menu" data-up={up ? '1' : '0'} role="menu" aria-label={label}>
            {options.map((option) => (
              <button
                key={option.id}
                type="button"
                role="menuitemradio"
                aria-checked={option.id === value}
                onClick={() => {
                  onChange(option.id)
                  close()
                }}
              >
                <span>
                  <strong className="ellipsis">{option.label}</strong>
                  {option.note && <em className="ellipsis">{option.note}</em>}
                </span>
                {option.id === value && <i className="ph ph-check" />}
              </button>
            ))}
          </div>
        </>
      )}
    </div>
  )
}
