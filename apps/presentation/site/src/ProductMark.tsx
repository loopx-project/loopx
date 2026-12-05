import { useId } from "react";

export function ProductMark() {
  const gradientId = useId();
  return (
    <span className="product-mark" aria-hidden="true">
      <svg viewBox="0 0 800 800" fill="none">
        <defs>
          <linearGradient id={gradientId} x1="112" y1="240" x2="688" y2="560" gradientUnits="userSpaceOnUse">
            <stop offset="0%" stopColor="#38bdf8" />
            <stop offset="50%" stopColor="#6366f1" />
            <stop offset="100%" stopColor="#8b5cf6" />
          </linearGradient>
        </defs>
        <path
          d="M 116 400 C 116 226, 310 226, 400 400 C 490 574, 684 574, 684 400 C 684 226, 490 226, 400 400 C 310 574, 116 574, 116 400 Z"
          stroke={`url(#${gradientId})`}
          strokeWidth="76"
          strokeLinecap="round"
          strokeLinejoin="round"
        />
        <circle cx="400" cy="400" r="25" fill="#4338ca" />
        <circle cx="190" cy="304" r="18" fill="#0ea5e9" />
        <circle cx="610" cy="496" r="18" fill="#7c3aed" />
      </svg>
    </span>
  );
}
