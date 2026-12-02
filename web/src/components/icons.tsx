/** 인라인 SVG 아이콘 — 일관된 stroke 스타일, 이모지/유니코드 글리프 금지. */

interface IconProps {
  size?: number;
}

export function LogoMark({ size = 34 }: IconProps) {
  return (
    <svg
      className="brand-mark"
      width={size}
      height={size}
      viewBox="0 0 40 40"
      fill="none"
      aria-hidden="true"
    >
      <defs>
        <linearGradient id="logoGrad" x1="4" y1="4" x2="36" y2="36">
          <stop offset="0%" stopColor="#00e5ff" />
          <stop offset="100%" stopColor="#0080a0" />
        </linearGradient>
      </defs>
      <path
        d="M20 3 34 11v18L20 37 6 29V11L20 3Z"
        stroke="url(#logoGrad)"
        strokeWidth="2"
        fill="rgba(0,229,255,0.08)"
      />
      <circle cx="20" cy="20" r="5.5" fill="url(#logoGrad)" />
      <circle cx="20" cy="20" r="2" fill="#000613" />
      <path d="M20 8v5M20 27v5M8.5 15l4.3 2.5M27.2 22.5l4.3 2.5M8.5 25l4.3-2.5M27.2 17.5l4.3-2.5" stroke="#00e5ff" strokeWidth="1.6" strokeLinecap="round" opacity="0.8" />
    </svg>
  );
}

export function BellIcon({ size = 18 }: IconProps) {
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d="M18 8a6 6 0 0 0-12 0c0 7-3 9-3 9h18s-3-2-3-9" />
      <path d="M13.7 21a2 2 0 0 1-3.4 0" />
    </svg>
  );
}

export function CheckIcon({ size = 12 }: IconProps) {
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="3" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d="M20 6 9 17l-5-5" />
    </svg>
  );
}

export function ArrowRightIcon({ size = 13 }: IconProps) {
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d="M5 12h14M13 6l6 6-6 6" />
    </svg>
  );
}
