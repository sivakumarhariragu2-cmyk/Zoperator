import React from 'react';

export type BadgeTone = 'emerald' | 'mint' | 'amber' | 'rose' | 'neutral';

interface StatusBadgeProps {
  label: string;
  tone?: BadgeTone;
  pulse?: boolean;
  className?: string;
}

const TONE_STYLES: Record<BadgeTone, string> = {
  emerald: 'border-emerald-500/30 bg-emerald-500/12 text-emerald-300',
  mint: 'border-emerald-300/30 bg-emerald-300/10 text-emerald-200',
  amber: 'border-amber-400/30 bg-amber-400/10 text-amber-200',
  rose: 'border-rose-500/30 bg-rose-500/10 text-rose-300',
  neutral: 'border-white/10 bg-white/[0.04] text-zinc-300',
};

const DOT_STYLES: Record<BadgeTone, string> = {
  emerald: 'bg-emerald-400',
  mint: 'bg-emerald-200',
  amber: 'bg-amber-400',
  rose: 'bg-rose-400',
  neutral: 'bg-zinc-400',
};

export const StatusBadge: React.FC<StatusBadgeProps> = ({
  label,
  tone = 'neutral',
  pulse = false,
  className = '',
}) => {
  return (
    <span
      className={`inline-flex items-center gap-1.5 rounded-full border px-2.5 py-0.5 text-[11px] font-medium tracking-wide ${TONE_STYLES[tone]} ${className}`}
    >
      <span className="relative flex h-1.5 w-1.5">
        {pulse && (
          <span
            className={`absolute inline-flex h-full w-full animate-ping rounded-full opacity-75 ${DOT_STYLES[tone]}`}
          />
        )}
        <span className={`relative inline-flex h-1.5 w-1.5 rounded-full ${DOT_STYLES[tone]}`} />
      </span>
      {label}
    </span>
  );
};
