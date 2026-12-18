import React, { useEffect, useState } from 'react';
import { Navigate, Outlet, useLocation } from 'react-router-dom';
import { useAuth } from '../hooks/useAuth';
import { onboardingService, OnboardingStatus } from '../services/onboarding';

/**
 * Onboarding guard.
 *
 * A fresh account is confined to its PROFILE, its VERIFICATION documents, the
 * payment screens and its own dashboard/listings until BOTH admin checks pass:
 * the account details first, then the payment (the backend enforces the same
 * rule on the marketplace, requests, quotation and job APIs with a 403).
 *
 *   * a CLIENT pays the platform fee (monthly or annual);
 *   * a VENDOR pays per listing (₹1,000 + GST / ₹10,000 + GST), so it needs its
 *     dashboard, its listing management and its listing creation screen to
 *     reach the listings it must pay for.
 *
 * The whitelist below is deliberately explicit, not a prefix of "everything a
 * vendor can open": LISTING LIFECYCLE and PAYMENT surfaces are onboarding
 * (the steps that earn access), while DISCOVERY and BUSINESS surfaces — the
 * marketplace, procurement, requests, quotations, jobs, orders, other companies'
 * profiles — stay behind the backend gate.
 *
 * Everything else redirects to /profile.
 *
 * Admins are exempt — they operate the review surfaces.
 */
const ALLOWED_WHEN_LOCKED = [
  '/profile',
  '/company-profile',
  '/verification',
  '/documents',
  '/payments',
  '/dashboard',
  // Vendor listing lifecycle: create, pay for, manage — the steps that earn
  // marketplace access. Each one loads identity-only APIs (services/mine,
  // listing-fees/*), so nothing here exposes marketplace discovery.
  '/provider-dashboard',
  '/provider/services',
  '/add-service',
  '/supplier-dashboard',
  '/supplier/catalog',
  '/supplier/add-listing',
];

const isAllowed = (pathname: string): boolean =>
  ALLOWED_WHEN_LOCKED.some(
    (path) => pathname === path || pathname.startsWith(`${path}/`)
  );

export const OnboardingGate: React.FC = () => {
  const location = useLocation();
  const { isAuthenticated } = useAuth();
  const [status, setStatus] = useState<OnboardingStatus | null>(null);
  const [checked, setChecked] = useState(false);

  useEffect(() => {
    if (!isAuthenticated) {
      setChecked(true);
      return;
    }
    let active = true;
    // Re-check on navigation so unlocking (approval + payment) takes effect
    // without a manual reload.
    onboardingService
      .getStatus()
      .then((s) => {
        if (active) {
          setStatus(s);
          setChecked(true);
        }
      })
      .catch(() => {
        // Fail OPEN on a transient network error: never trap a legitimate user
        // on the profile page because a status call failed. The backend still
        // enforces the real rule on every gated API.
        if (active) setChecked(true);
      });
    return () => {
      active = false;
    };
  }, [isAuthenticated, location.pathname]);

  if (!checked) {
    return (
      <div
        style={{
          minHeight: '60vh',
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'center',
          backgroundColor: 'var(--bg-primary)',
          color: 'var(--accent-primary)',
        }}
      >
        <div style={{ display: 'flex', flexDirection: 'column', alignItems: 'center', gap: '1rem' }}>
          <div
            style={{
              width: 40,
              height: 40,
              border: '3px solid var(--accent-primary)',
              borderTopColor: 'transparent',
              borderRadius: '50%',
              animation: 'spin 1s linear infinite',
            }}
          />
          <span style={{ fontSize: '0.9rem', color: 'var(--text-muted)' }}>Checking your account…</span>
        </div>
      </div>
    );
  }

  // Admins are exempt, and the client platform-fee flow is already covered by
  // /payments. Everything else follows the two-stage backend verdict.
  const locked = status ? !status.marketplace_unlocked : false;
  if (locked && !isAllowed(location.pathname)) {
    return <Navigate to={status?.locked_home || '/profile'} replace />;
  }

  return <Outlet />;
};
