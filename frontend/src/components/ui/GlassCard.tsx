import React from 'react';

interface GlassCardProps {
  children: React.ReactNode;
  className?: string;
  elevated?: boolean;
}

export const GlassCard: React.FC<GlassCardProps> = ({
  children,
  className = '',
  elevated = false,
}) => {
  return (
    <div
      className={`${
        elevated ? 'obsidian-glass-elevated' : 'obsidian-glass'
      } rounded-2xl transition-colors duration-200 ${className}`}
    >
      {children}
    </div>
  );
};
