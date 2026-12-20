/**
 * Preview-only visitor statistics.
 *
 * These values are simulated and are used only for local design previews.
 * The homepage component is hidden in production (`import.meta.env.DEV` is
 * false in a production build) until genuine statistics are available. Change
 * the preview configuration here only.
 */
export interface VisitorStatsPreviewConfig {
  previewEnabled: boolean;
  launchDate: string;
  visitorsTodayBase: number;
  dailyVisitorGrowth: number;
  totalVisitsBase: number;
  dailyTotalGrowth: number;
}

export const VISITOR_STATS_PREVIEW: VisitorStatsPreviewConfig = {
  previewEnabled: true,
  // Counts start at 88 visitors today and 500 total visits on 16 Dec 2026 and
  // grow a little each day. totalVisitsBase is 412 because the total adds
  // today's visitors on top (412 + 88 = 500 today).
  launchDate: '2026-12-16',
  visitorsTodayBase: 88,
  dailyVisitorGrowth: 3,
  totalVisitsBase: 412,
  dailyTotalGrowth: 30,
};

export interface SimulatedVisitorStats {
  visitorsToday: number;
  totalVisits: number;
}

/** Deterministic simulated growth so previews show both daily and cumulative movement. */
export function getSimulatedVisitorStats(
  now: Date = new Date(),
  config: VisitorStatsPreviewConfig = VISITOR_STATS_PREVIEW,
): SimulatedVisitorStats {
  const launch = new Date(`${config.launchDate}T00:00:00`);
  const today = new Date(now.getFullYear(), now.getMonth(), now.getDate());
  const daysSinceLaunch = Math.max(
    0,
    Math.floor((today.getTime() - launch.getTime()) / 86_400_000),
  );

  const visitorsToday = config.visitorsTodayBase + daysSinceLaunch * config.dailyVisitorGrowth;
  const totalVisits =
    config.totalVisitsBase +
    daysSinceLaunch * config.dailyTotalGrowth +
    visitorsToday;

  return { visitorsToday, totalVisits };
}
