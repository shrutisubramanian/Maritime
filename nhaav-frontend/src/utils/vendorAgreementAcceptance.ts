export type VendorRole = 'provider' | 'supplier';

const STORAGE_KEY = 'nhaav_vendor_agreement_acceptance_v1';

interface StoredAcceptance {
  role: VendorRole;
  acceptedAt: string;
}

export function isVendorRole(value: string | null | undefined): value is VendorRole {
  return value === 'provider' || value === 'supplier';
}

export function saveVendorAgreementAcceptance(role: VendorRole): void {
  try {
    const record: StoredAcceptance = {
      role,
      acceptedAt: new Date().toISOString(),
    };
    window.sessionStorage.setItem(STORAGE_KEY, JSON.stringify(record));
  } catch {
    // Storage can be unavailable in private browsing modes. The register
    // page will simply ask for acceptance again.
  }
}

export function hasVendorAgreementAcceptance(role: VendorRole): boolean {
  try {
    const raw = window.sessionStorage.getItem(STORAGE_KEY);
    if (!raw) return false;
    const parsed = JSON.parse(raw) as Partial<StoredAcceptance> | null;
    return parsed?.role === role && typeof parsed.acceptedAt === 'string';
  } catch {
    return false;
  }
}

export function clearVendorAgreementAcceptance(): void {
  try {
    window.sessionStorage.removeItem(STORAGE_KEY);
  } catch {
    // Nothing to clear when storage is unavailable.
  }
}
