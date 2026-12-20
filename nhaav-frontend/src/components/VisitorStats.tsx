import React from 'react';
import { TrendingUp, Users } from 'lucide-react';
import {
  VISITOR_STATS_PREVIEW,
  getSimulatedVisitorStats,
} from '../constants/visitorStats';

const YALE = '#0D3B66';
const TEAL = '#4C9DB0';

const manrope = "'Manrope', sans-serif";
const inter = "'Inter', sans-serif";

function useCountUp(target: number, duration = 1300): number {
  const [value, setValue] = React.useState(0);

  React.useEffect(() => {
    const reduceMotion =
      typeof window !== 'undefined' &&
      typeof window.matchMedia === 'function' &&
      window.matchMedia('(prefers-reduced-motion: reduce)').matches;

    if (reduceMotion) {
      setValue(target);
      return;
    }

    let frame = 0;
    const start = performance.now();

    const step = (now: number) => {
      const progress = Math.min((now - start) / duration, 1);
      const eased = 1 - Math.pow(1 - progress, 3);
      setValue(Math.round(target * eased));
      if (progress < 1) {
        frame = requestAnimationFrame(step);
      }
    };

    frame = requestAnimationFrame(step);
    return () => cancelAnimationFrame(frame);
  }, [target, duration]);

  return value;
}

const StatItem: React.FC<{
  icon: React.ReactNode;
  label: string;
  value: number;
}> = ({ icon, label, value }) => {
  const animated = useCountUp(value);

  return (
    <div
      style={{
        display: 'flex',
        alignItems: 'center',
        gap: '0.9rem',
        minWidth: 0,
      }}
    >
      <span
        aria-hidden="true"
        style={{
          width: 42,
          height: 42,
          borderRadius: 12,
          background: 'rgba(76, 157, 176, 0.16)',
          color: YALE,
          display: 'inline-flex',
          alignItems: 'center',
          justifyContent: 'center',
          flexShrink: 0,
        }}
      >
        {icon}
      </span>
      <div style={{ minWidth: 0 }}>
        <div
          style={{
            fontFamily: inter,
            fontSize: '0.68rem',
            fontWeight: 700,
            letterSpacing: '0.14em',
            textTransform: 'uppercase',
            color: TEAL,
            marginBottom: '0.2rem',
          }}
        >
          {label}
        </div>
        <div
          data-stat={label === 'Visitors Today' ? 'visitorsToday' : 'totalVisits'}
          style={{
            fontFamily: manrope,
            fontSize: 'clamp(1.45rem, 3vw, 1.9rem)',
            fontWeight: 800,
            letterSpacing: '-0.03em',
            lineHeight: 1.1,
            color: YALE,
            fontVariantNumeric: 'tabular-nums',
          }}
        >
          {animated.toLocaleString('en-IN')}
        </div>
      </div>
    </div>
  );
};

/**
 * Lightweight homepage statistics strip.
 *
 * Development-only preview. The values are simulated, so this component must
 * never render in a production build: the guard reads Vite's build-time
 * `import.meta.env.DEV`, which is `false` in `vite build` (production).
 */
export const VisitorStats: React.FC = () => {
  if (!import.meta.env.DEV || !VISITOR_STATS_PREVIEW.previewEnabled) {
    return null;
  }

  const stats = getSimulatedVisitorStats();

  return (
    <section
      aria-label="Platform activity"
      style={{
        background: '#FFF36D',
        padding: 'clamp(1.5rem, 3vw, 2.25rem) 0 0',
        fontFamily: inter,
      }}
    >
      <div
        style={{
          maxWidth: 1200,
          margin: '0 auto',
          padding: '0 clamp(1.5rem, 4vw, 2.5rem)',
        }}
      >
        <div
          style={{
            background: 'rgba(255, 255, 255, 0.82)',
            border: '1px solid rgba(13, 59, 102, 0.14)',
            borderRadius: 20,
            padding: 'clamp(1rem, 2.2vw, 1.35rem) clamp(1.15rem, 3vw, 1.75rem)',
            boxShadow: '0 10px 28px rgba(13, 59, 102, 0.07)',
            display: 'flex',
            flexWrap: 'wrap',
            alignItems: 'center',
            justifyContent: 'space-between',
            gap: '1.1rem 2rem',
          }}
        >
          <div style={{ minWidth: 200, flex: '1 1 220px' }}>
            <div
              style={{
                display: 'inline-flex',
                alignItems: 'center',
                gap: 8,
                padding: '4px 10px',
                borderRadius: 999,
                background: 'rgba(76, 157, 176, 0.14)',
                color: YALE,
                fontSize: '0.62rem',
                fontWeight: 700,
                letterSpacing: '0.14em',
                textTransform: 'uppercase',
                marginBottom: '0.45rem',
              }}
            >
              Platform activity
            </div>
            <div
              style={{
                fontFamily: manrope,
                fontSize: '0.95rem',
                fontWeight: 700,
                color: YALE,
                lineHeight: 1.35,
              }}
            >
              Maritime community activity
            </div>
          </div>

          <div
            style={{
              display: 'flex',
              flexWrap: 'wrap',
              gap: '1.15rem clamp(1.5rem, 4vw, 3.25rem)',
              alignItems: 'center',
            }}
          >
            <StatItem
              icon={<Users size={20} strokeWidth={2.1} />}
              label="Visitors Today"
              value={stats.visitorsToday}
            />
            <StatItem
              icon={<TrendingUp size={20} strokeWidth={2.1} />}
              label="Total Visits"
              value={stats.totalVisits}
            />
          </div>
        </div>
      </div>
    </section>
  );
};

export default VisitorStats;
