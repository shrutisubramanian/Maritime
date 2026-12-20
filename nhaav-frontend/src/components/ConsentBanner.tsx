import React from 'react';
import { Link, useLocation } from 'react-router-dom';
import { acceptTerms, hasAcceptedTerms } from '../services/termsConsent';

const MANROPE = "'Manrope', sans-serif";
const INTER = "'Inter', sans-serif";

const CHIFFON = '#FFF36D';
const YALE = '#0D3B66';
const WHITE = '#FFFFFF';
/** Moonstone Blue #4C9DB0 at ~32% over white — the muted (pre-consent) button. */
const MOONSTONE_SURFACE = '#62A9BA';

/**
 * Site-wide consent bar.
 *
 * Sits at the bottom of the viewport on first visit and stays until the visitor
 * ticks the box and accepts; the acceptance (with a timestamp) is remembered in
 * localStorage, so it is not shown again on later visits. It does not block the
 * page — it is a bar, not a modal — so someone can read the terms first.
 *
 * While it is visible, the page gets a matching bottom offset (CSS variable +
 * body class) so footer links, sidebar logout and form actions can scroll
 * above the bar instead of sitting behind it.
 */
export const ConsentBanner: React.FC = () => {
  const location = useLocation();
  const [accepted, setAccepted] = React.useState<boolean>(hasAcceptedTerms);
  const [checked, setChecked] = React.useState(false);
  const cardRef = React.useRef<HTMLDivElement | null>(null);

  const visible = !accepted && location.pathname !== '/terms';

  React.useEffect(() => {
    setAccepted(hasAcceptedTerms());
  }, []);

  // Reserve room at the bottom of the page equal to the bar's real height, so
  // it never covers footer links or the last controls of a form.
  React.useEffect(() => {
    if (!visible) return;
    const root = document.documentElement;
    const body = document.body;

    const updateOffset = () => {
      const height = cardRef.current?.getBoundingClientRect().height ?? 0;
      const offset = Math.ceil(height + 24);
      root.style.setProperty('--nhaav-consent-offset', `${offset}px`);
      body.classList.add('nhaav-consent-visible');
    };

    updateOffset();
    let observer: ResizeObserver | null = null;
    if (typeof ResizeObserver !== 'undefined' && cardRef.current) {
      observer = new ResizeObserver(updateOffset);
      observer.observe(cardRef.current);
    }
    window.addEventListener('resize', updateOffset);

    return () => {
      observer?.disconnect();
      window.removeEventListener('resize', updateOffset);
      body.classList.remove('nhaav-consent-visible');
      root.style.removeProperty('--nhaav-consent-offset');
    };
  }, [visible]);

  const accept = React.useCallback(() => {
    if (!checked) return;
    // Shared with the login form so it can enable Sign In the moment the terms
    // are accepted, rather than waiting for a reload.
    acceptTerms();
    setAccepted(true);
  }, [checked]);

  // Already consented, or reading the terms themselves, which must be reachable
  // without first agreeing to them.
  if (!visible) return null;

  return (
    <div
      role="region"
      aria-label="Terms and conditions consent"
      className="consent-banner"
      style={{
        position: 'fixed',
        left: 0,
        right: 0,
        bottom: 0,
        zIndex: 9500,
        display: 'flex',
        justifyContent: 'center',
        padding: 'clamp(0.5rem, 1.5vw, 0.85rem)',
        pointerEvents: 'none',
        boxSizing: 'border-box',
      }}
    >
      <div
        ref={cardRef}
        className="consent-banner__card"
        style={{
          pointerEvents: 'auto',
          width: '100%',
          maxWidth: 620,
          minWidth: 0,
          maxHeight: '50vh',
          overflowY: 'auto',
          overflowX: 'hidden',
          boxSizing: 'border-box',
          background: WHITE,
          border: '1px solid rgba(13,59,102,0.16)',
          borderRadius: 12,
          boxShadow: '0 8px 24px rgba(13,59,102,0.12)',
          padding: '0.6rem 0.85rem',
          display: 'flex',
          flexWrap: 'wrap',
          alignItems: 'center',
          justifyContent: 'space-between',
          gap: '0.5rem 0.9rem',
          fontFamily: INTER,
        }}
      >
        <div style={{ flex: '1 1 240px', minWidth: 0 }}>
          <div
            style={{
              fontFamily: MANROPE,
              fontWeight: 800,
              fontSize: '0.58rem',
              letterSpacing: '0.16em',
              textTransform: 'uppercase',
              color: YALE,
              marginBottom: '0.25rem',
            }}
          >
            Terms &amp; Conditions
          </div>

          <label
            style={{
              display: 'flex',
              alignItems: 'flex-start',
              gap: 8,
              cursor: 'pointer',
            }}
          >
            <input
              type="checkbox"
              checked={checked}
              onChange={e => setChecked(e.target.checked)}
              style={{
                marginTop: 2,
                width: 16,
                height: 16,
                flexShrink: 0,
                accentColor: YALE,
                cursor: 'pointer',
              }}
            />
            <span style={{ fontSize: '0.74rem', lineHeight: 1.5, color: YALE, overflowWrap: 'anywhere' }}>
              I have read and accept the{' '}
              <Link
                to="/terms"
                style={{
                  color: YALE,
                  fontWeight: 700,
                  textDecoration: 'underline',
                  textUnderlineOffset: 2,
                }}
              >
                Terms and Conditions
              </Link>
              , including the rules on verification, access passes and payments.
            </span>
          </label>
        </div>

        <button
          type="button"
          onClick={accept}
          disabled={!checked}
          className="consent-banner__accept"
          style={{
            flexShrink: 0,
            padding: '8px 16px',
            minHeight: 36,
            borderRadius: 8,
            border: 'none',
            background: checked ? YALE : MOONSTONE_SURFACE,
            color: checked ? CHIFFON : YALE,
            fontFamily: INTER,
            fontSize: '0.75rem',
            fontWeight: 700,
            cursor: checked ? 'pointer' : 'not-allowed',
            transition: 'background 0.15s ease, color 0.15s ease, transform 0.15s ease',
          }}
          onMouseEnter={e => {
            if (checked) e.currentTarget.style.transform = 'translateY(-1px)';
          }}
          onMouseLeave={e => {
            e.currentTarget.style.transform = 'translateY(0)';
          }}
        >
          Accept &amp; Continue
        </button>
      </div>
    </div>
  );
};

export default ConsentBanner;
