import React from 'react';
import type { LucideIcon } from 'lucide-react';

interface EmptyStateProps {
  icon: LucideIcon;
  title: string;
  description: string;
  action?: React.ReactNode;
  compact?: boolean;
}

export const EmptyState: React.FC<EmptyStateProps> = ({
  icon: Icon,
  title,
  description,
  action,
  compact = false,
}) => {
  return (
    <div
      className={`flex flex-col items-center justify-center text-center ${
        compact ? 'py-8 px-4' : 'py-14 px-6'
      }`}
    >
      <div className="mb-3.5 flex h-11 w-11 items-center justify-center rounded-xl border border-emerald-500/20 bg-emerald-500/[0.07] text-emerald-300">
        <Icon className="h-5 w-5" />
      </div>
      <h3 className="font-display text-sm font-semibold text-zinc-100">{title}</h3>
      <p className="mt-1.5 max-w-md text-xs leading-relaxed text-zinc-400">{description}</p>
      {action && <div className="mt-4">{action}</div>}
    </div>
  );
};
