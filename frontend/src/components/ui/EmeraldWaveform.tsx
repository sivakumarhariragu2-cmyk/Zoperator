import React from 'react';
import { motion } from 'framer-motion';

interface EmeraldWaveformProps {
  active?: boolean;
}

const BARS = [0.35, 0.7, 0.5, 0.9, 0.6, 0.85, 0.4, 0.75, 0.45, 0.65, 0.3];

export const EmeraldWaveform: React.FC<EmeraldWaveformProps> = ({ active = false }) => {
  return (
    <div
      className="flex h-6 items-center gap-[3px]"
      aria-label={active ? 'Live execution waveform active' : 'Execution waveform idle'}
    >
      {BARS.map((height, idx) => (
        <motion.span
          key={idx}
          className={`w-[2.5px] rounded-full ${
            active ? 'bg-emerald-400' : 'bg-emerald-500/35'
          }`}
          animate={
            active
              ? {
                  height: [
                    `${Math.round(height * 10)}px`,
                    `${Math.round(height * 22)}px`,
                    `${Math.round(height * 8)}px`,
                  ],
                  opacity: [0.55, 1, 0.55],
                }
              : {
                  height: `${Math.round(height * 12)}px`,
                  opacity: 0.4,
                }
          }
          transition={
            active
              ? {
                  duration: 1.1 + (idx % 4) * 0.18,
                  repeat: Infinity,
                  ease: 'easeInOut',
                  delay: idx * 0.06,
                }
              : { duration: 0.3 }
          }
        />
      ))}
    </div>
  );
};
