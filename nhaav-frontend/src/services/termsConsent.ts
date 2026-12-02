/**
 * Terms & Conditions acceptance, in one place.
 *
 * The consent bar writes it, the login form reads it: Sign In stays disabled
 * (with a visible reason) until the visitor has ticked the box and accepted,
 * instead of looking enabled and silently doing nothing.
 *
 * The value is a timestamp in localStorage, not a credential. When storage is
 * unavailable (private mode, embedded webview) it is treated as NOT accepted,
 * which is the safe direction.
 */
export const TERMS_CONSENT_KEY = 'nhaav_terms_consent';

const listeners = new Set<() => void>();

const emit = (): void => {
  listeners.forEach((listener) => {
    try {
      listener();
    } catch {
      // A broken subscriber must not stop the others from updating.
    }
  });
};

/** True once the visitor has accepted the Terms on this browser. */
export const hasAcceptedTerms = (): boolean => {
  try {
    return Boolean(window.localStorage.getItem(TERMS_CONSENT_KEY));
  } catch {
    return false;
  }
};

/** Record acceptance (with a timestamp) and notify the UI. */
export const acceptTerms = (): void => {
  try {
    window.localStorage.setItem(TERMS_CONSENT_KEY, new Date().toISOString());
  } catch {
    // Persisting failed; the caller still dismisses the bar for this session.
  }
  emit();
};

/**
 * Subscribe to acceptance changes, including ones made in another tab.
 * Returns the unsubscribe function.
 */
export const subscribeTermsConsent = (listener: () => void): (() => void) => {
  listeners.add(listener);
  const onStorage = (event: StorageEvent): void => {
    if (event.key === TERMS_CONSENT_KEY) listener();
  };
  window.addEventListener('storage', onStorage);
  return () => {
    listeners.delete(listener);
    window.removeEventListener('storage', onStorage);
  };
};
