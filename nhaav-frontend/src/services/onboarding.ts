import { apiClient } from './apiClient';

export type OnboardingNextStep =
  | 'verify_email'
  | 'complete_profile'
  | 'awaiting_review'
  | 'pay_subscription'
  | 'pay_listing'
  | 'done';

/** The half of the gate this role pays for. */
export type PaymentStatus = 'none' | 'pending' | 'approved' | 'rejected';

export interface OnboardingStatus {
  email_verified: boolean;
  verification_status: string;
  verification_approved: boolean;
  /** Stage 1: the admin approved the account/business details. */
  account_verified: boolean;
  /** Why stage 1 was last rejected — shown so the account can correct it. */
  account_rejection_reason: string | null;
  documents_count: number;
  /**
   * True once the profile carries a company name, a company description and one
   * contact with a name and a phone number — the fields the setup box asks for.
   */
  profile_completed: boolean;
  /** API field names still missing from the profile (empty when complete). */
  profile_missing: string[];
  /**
   * Billing state. For a CLIENT this is also an ACCESS gate: the platform fee
   * (monthly or annual) must be paid and verified by an admin before the
   * marketplace opens.
   */
  subscription_active: boolean;
  /** True when this account pays the CLIENT platform fee (clients only). */
  payment_required: boolean;
  /** A bank transfer is submitted and waiting for an admin to verify it. */
  payment_submitted: boolean;
  /** Vendors: showcase time is bought per listing, not with a subscription. */
  listing_payment_required: boolean;
  /** Vendors: a paid listing window is running right now. */
  listing_payment_active: boolean;
  /** Vendors: a listing transfer is waiting for an admin decision. */
  listing_payment_submitted: boolean;
  /** Stage 2, whichever surface this role pays on. */
  payment_approved: boolean;
  /** Pending / approved / rejected state of the newest transfer. */
  payment_status: PaymentStatus;
  /** Why the last transfer was rejected — shown so proof can be corrected. */
  payment_rejection_reason: string | null;
  /**
   * True once the email is verified, an admin approved the ACCOUNT DETAILS and
   * the payment half is verified (platform fee for a client, a running paid
   * listing window for a vendor).
   */
  marketplace_unlocked: boolean;
  next_step: OnboardingNextStep;
  /** Why the account is still restricted (`account_details_pending`, ...). */
  restriction_reasons: string[];
  is_admin: boolean;
  /** Route a locked account is confined to. */
  locked_home: string;
}

/**
 * Onboarding / marketplace-access state for the signed-in account.
 *
 * Backed by GET /access/onboarding, which is identity-only on the server (no
 * access-entitlement gate), so it answers even while the account is locked —
 * the exact case the frontend guard must detect.
 */
export const onboardingService = {
  getStatus: async (): Promise<OnboardingStatus> => {
    const response = await apiClient.get('/access/onboarding');
    return response.data as OnboardingStatus;
  },
};
