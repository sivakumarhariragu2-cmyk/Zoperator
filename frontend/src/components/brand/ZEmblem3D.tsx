import React from 'react';
import { motion } from 'framer-motion';

interface ZEmblem3DProps {
  active?: boolean;
}

/**
 * Sculptural 3D-faceted geometric Z emblem with animated orbital rings.
 */
export const ZEmblem3D: React.FC<ZEmblem3DProps> = ({ active = false }) => {
  return (
    <div
      className="relative flex h-32 w-32 sm:h-36 sm:w-36 shrink-0 items-center justify-center select-none"
      aria-hidden="true"
    >
      {/* Outer orbital ring */}
      <motion.svg
        viewBox="0 0 160 160"
        className="absolute inset-0 h-full w-full"
        animate={{ rotate: 360 }}
        transition={{
          duration: active ? 16 : 34,
          repeat: Infinity,
          ease: 'linear',
        }}
      >
        <circle
          cx="80"
          cy="80"
          r="72"
          fill="none"
          stroke="rgba(16, 185, 129, 0.16)"
          strokeWidth="1"
          strokeDasharray="6 6"
        />
        <circle
          cx="80"
          cy="8"
          r="2.5"
          fill="#6EE7B7"
          fillOpacity="0.85"
        />
      </motion.svg>

      {/* Inner counter-rotating orbital ring */}
      <motion.svg
        viewBox="0 0 160 160"
        className="absolute inset-0 h-full w-full"
        animate={{ rotate: -360 }}
        transition={{
          duration: active ? 11 : 24,
          repeat: Infinity,
          ease: 'linear',
        }}
      >
        <circle
          cx="80"
          cy="80"
          r="58"
          fill="none"
          stroke="rgba(110, 231, 183, 0.22)"
          strokeWidth="1"
          strokeDasharray="48 140"
          strokeLinecap="round"
        />
        <circle
          cx="138"
          cy="80"
          r="2"
          fill="#10B981"
        />
      </motion.svg>

      {/* 3D Geometric Z Emblem */}
      <motion.div
        initial={{ scale: 0.96, opacity: 0 }}
        animate={{ scale: 1, opacity: 1 }}
        transition={{ duration: 0.45, ease: [0.16, 1, 0.3, 1] }}
        className="relative flex h-20 w-20 sm:h-24 sm:w-24 items-center justify-center rounded-2xl border border-emerald-500/30 bg-gradient-to-br from-[#131d18] via-[#0b110e] to-[#060807] shadow-[0_14px_32px_-12px_rgba(0,0,0,0.9),inset_0_1px_0_rgba(167,243,208,0.14)]"
      >
        <svg viewBox="0 0 64 64" fill="none" className="h-12 w-12 sm:h-14 sm:w-14">
          <defs>
            <linearGradient id="z3d-top" x1="12" y1="12" x2="52" y2="24" gradientUnits="userSpaceOnUse">
              <stop offset="0%" stopColor="#A7F3D0" />
              <stop offset="100%" stopColor="#10B981" />
            </linearGradient>
            <linearGradient id="z3d-diag" x1="48" y1="16" x2="16" y2="48" gradientUnits="userSpaceOnUse">
              <stop offset="0%" stopColor="#6EE7B7" />
              <stop offset="55%" stopColor="#10B981" />
              <stop offset="100%" stopColor="#047857" />
            </linearGradient>
            <linearGradient id="z3d-bottom" x1="12" y1="44" x2="52" y2="52" gradientUnits="userSpaceOnUse">
              <stop offset="0%" stopColor="#059669" />
              <stop offset="100%" stopColor="#34D399" />
            </linearGradient>
          </defs>

          {/* Back 3D extrusion shadow */}
          <path
            d="M17 17H49L21 47H51"
            stroke="#022C22"
            strokeWidth="7.5"
            strokeLinecap="round"
            strokeLinejoin="round"
            transform="translate(2.5, 2.5)"
          />

          {/* Top bar facet */}
          <path
            d="M15 16H49L43 22H15V16Z"
            fill="url(#z3d-top)"
          />

          {/* Diagonal 3D ribbon facet */}
          <path
            d="M49 16L22 48H14L41 16H49Z"
            fill="url(#z3d-diag)"
          />

          {/* Bottom bar facet */}
          <path
            d="M21 42H49V48H15L21 42Z"
            fill="url(#z3d-bottom)"
          />

          {/* Specular edge highlight */}
          <path
            d="M15 16H49L22 48H49"
            stroke="#ECFDF5"
            strokeOpacity="0.35"
            strokeWidth="0.9"
            strokeLinecap="round"
            strokeLinejoin="round"
          />
        </svg>
      </motion.div>
    </div>
  );
};
