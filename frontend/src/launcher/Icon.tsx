// Drawn on a 24-unit grid inside the same 18-unit box (3 to 21), so that they look one size.
const paths = {
  archive: 'M3 4h18v4H3zM5 8v12h14V8m-10 4h6',
  external: 'M14 3h7v7m0-7L11 13m10 1v6H3V4h7',
  refresh: 'M3 10a9 9 0 0 1 15-4l3 3m0-6v6h-6M21 14a9 9 0 0 1-15 4l-3-3m0 6v-6h6',
  language:
    'M3 6h10M8 3v3m3.5 0c0 4.5-3.5 8-8 10.5m1-8c1 2.8 3.5 5.2 6.5 7M12 21l4.5-11L21 21m-7.3-4h5.6',
  mic: 'M9 6a3 3 0 0 1 6 0v5a3 3 0 0 1-6 0V6Zm-4 5a7 7 0 0 0 14 0m-7 7v3m-3 0h6',
  warning: 'M12 3 2 21h20L12 3Zm0 6v5m0 3v.1',
  monitor: 'M3 4h18v12H3zM8 21h8m-4-5v5',
  identify: 'M3 4h18v12H3zM8 21h8m-4-5v5m-2-11 2-2v5',
  speech: 'M3 10v4m4-7v10m5-14v18m5-14v10m4-7v4',
  network: 'M9 3h6v5H9zM3 16h6v5H3zm12 0h6v5h-6zM6 16v-4h12v4m-6-8v4',
  sliders: 'M3 6h6m4 0h8M3 12h12m4 0h2M3 18h3m4 0h11M9 3v6m6 0v6m-9 0v6',
  terminal: 'm4 6 6 6-6 6m9 0h7',
  folder: 'M3 18V5h6l2 2h10v3M3 18l4-8h15l-3 8H3Z',
  copy: 'M8 8h12v13H8zM4 16V3h12',
  arrowDown: 'M12 4v15m-6-6 6 6 6-6',
  chevron: 'm6 9 6 6 6-6',
  check: 'm4 12 5 5 11-11',
  key: 'M10.7 13.3 21 3m-4 4 3 3m-5-1 2 2M7.5 21a4.5 4.5 0 1 1 0-9 4.5 4.5 0 0 1 0 9Z',
  qr: 'M4 4h6v6H4zm10 0h6v6h-6zM4 14h6v6H4zm10 0h2v2h-2zm4 0h2v2h-2zm-4 4h2v2h-2zm4 0h2v2h-2zM7 7h0m10 0h0M7 17h0',
} as const

export function Icon({ name }: { name: keyof typeof paths }) {
  return (
    <svg
      className="bl-icon"
      aria-hidden="true"
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.8"
      strokeLinecap="round"
      strokeLinejoin="round"
    >
      <path d={paths[name]} />
    </svg>
  )
}
