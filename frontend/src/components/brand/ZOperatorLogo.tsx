import React from 'react';

interface ZOperatorLogoProps {
  compact?: boolean;
  size?: 'sm' | 'md' | 'lg';
}

export const ZOperatorLogo: React.FC<ZOperatorLogoProps> = ({
  compact = false,
  size = 'md',
}) => {
  const iconDim = size === 'sm' ? 'h-8 w-8' : size === 'lg' ? 'h-11 w-11' : 'h-9 w-9';

  return (
    <div className="inline-flex items-center gap-3 select-none">
      <div
        className={`${iconDim} relative flex items-center justify-center rounded-xl bg-gradient-to-br from-[#13221b] via-[#0b130f] to-[#070908] border border-emerald-500/30 shadow-[0_0_24px_-6px_rgba(16,185,129,0.45)]`}
      >
        <svg
          viewBox="0 0 32 32"
          fill="none"
          className="h-5 w-5"
          aria-hidden="true"
        >
          <defs>
            <linearGradient id="zop-grad" x1="4" y1="4" x2="28" y2="28" gradientUnits="userSpaceOnUse">
              <stop offset="0%" stopColor="#A7F3D0" />
              <stop offset="50%" stopColor="#10B981" />
              <stop offset="100%" stopColor="#059669" />
            </linearGradient>
          </defs>
          {/* Outer octagonal frame */}
          <path
            d="M9.5 3.5H22.5L28.5 9.5V22.5L22.5 28.5H9.5L3.5 22.5V9.5L9.5 3.5Z"
            stroke="url(#zop-grad)"
            strokeOpacity="0.45"
            strokeWidth="1.4"
          />
          {/* Precision Z-vector */}
          <path
            d="M9.5 10.5H22.5L10.5 21.5H22.5"
            stroke="url(#zop-grad)"
            strokeWidth="2.4"
            strokeLinecap="round"
            strokeLinejoin="round"
          />
          {/* Autonomous node dot */}
          <circle cx="22.5" cy="10.5" r="2" fill="#6EE7B7" />
        </svg>
      </div>

      {!compact && (
        <div className="flex flex-col leading-none">
          <div className="flex items-center gap-1.5">
            <span className="font-display text-[15px] font-bold tracking-tight text-white">
              Z-Operator
            </span>
            <span className="rounded-md border border-emerald-500/25 bg-emerald-500/10 px-1.5 py-0.5 font-mono text-[10px] font-medium uppercase tracking-wider text-emerald-300">
              v2
            </span>
          </div>
          <span className="mt-1 text-[11px] font-medium tracking-wide text-zinc-400">
            Autonomous Browser Engine
          </span>
        </div>
      )}
    </div>
  );
};
