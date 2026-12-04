import type { components } from "../../contracts/openapi/m-ranked-v1-client";

export const PLATFORM_VALUES = ["all", "telegram", "vk", "max", "rutube"] as const;
export const PERIOD_VALUES = ["3h", "1d", "7d", "30d"] as const;

export type Platform = (typeof PLATFORM_VALUES)[number];
export type Period = (typeof PERIOD_VALUES)[number];
export type MetricValue = number | string | null;

export type Metrics = components["schemas"]["Metrics"];

export type OverviewItem = components["schemas"]["OverviewRow"];

export type OverviewStatus =
  | "no_account"
  | "all_accounts_disabled"
  | "last_poll_failed"
  | "polling"
  | "awaiting_first_poll"
  | "connected";

export type OverviewMetric = components["schemas"]["OverviewMetric"];

export type OverviewAccount = components["schemas"]["OverviewAccount"];

export type OverviewPage = components["schemas"]["OverviewPage"];

export type InstitutionView = components["schemas"]["Institution"];

export type CounterMetric = components["schemas"]["CounterMetric"];

export type LegacyPublicationType = "posts" | "platform_posts";
export type LegacyAccountType = "channels" | "platform_accounts";

export type AccountView = components["schemas"]["Account"];

export const ACCOUNT_PUBLICATION_LIMIT = 100;
export const INSTITUTION_ACCOUNT_LIMIT = 50;
export const FULL_PUBLICATION_HISTORY_LIMIT = 3_000;

export type SortDirection = "asc" | "desc";

export type FindingsRequest = Omit<import("./findings").ParsedFindingsQuery, "source"> & {
  source?: import("./findings").FindingsSource;
  anomalies: "exclude" | "include";
  limit?: number;
  cursor?: string;
};

export type FindingsPage = components["schemas"]["Findings"];
export type Finding = components["schemas"]["Finding"];
export type AnomalousFindingsPage = components["schemas"]["AnomalousFindings"];
export type AnomalousPost = components["schemas"]["AnomalousPost"];
export type AnomalousSource = NonNullable<AnomalousFindingsPage["source"]>;
export type PostAccountFindings = components["schemas"]["PostAccountFindings"];
export type FindingGroup = components["schemas"]["FindingGroup"];
export type FindingInstitution = components["schemas"]["FindingInstitution"];

export type PublicationView = components["schemas"]["Publication"];

export type ApiProblem = Partial<components["schemas"]["Problem"]>;

export type PublicationListItem = components["schemas"]["PublicationListItem"];
export type PublicationHistory = components["schemas"]["PublicationHistory"];
export type HistorySnapshot = components["schemas"]["HistorySnapshot"];
export type CollectorCoverage = components["schemas"]["CollectorCoverage"];
export type CollectorGap = components["schemas"]["CollectorGap"];
export type PublicationAnomalyAnalysis = components["schemas"]["PublicationAnomalyAnalysis"];
export type PublicationPromotion = NonNullable<PublicationAnomalyAnalysis["promotion"]>;
export type AccountAnomalyLevels = components["schemas"]["AccountAnomalyLevels"];
export type AccountTailProfile = components["schemas"]["AccountTailProfile"];
export type AccountAnomalyFindings = components["schemas"]["AccountAnomalyFindings"];
export type AccountAnomalyFinding = components["schemas"]["AccountAnomalyFinding"];
export type AnomalySignal = components["schemas"]["AnomalySignal"];
export type RatingForecast = components["schemas"]["RatingForecast"];
export type RatingForecastRow = components["schemas"]["RatingForecastRow"];
export type RatingForecastCell = components["schemas"]["RatingForecastCell"];
export type RatingForecastMonths = components["schemas"]["RatingForecastMonths"];
export type OwnRating = components["schemas"]["OwnRating"];
export type OwnRatingRow = components["schemas"]["OwnRatingRow"];
export type OwnRatingPlatform = components["schemas"]["OwnRatingPlatform"];
export type RatingClean = components["schemas"]["RatingClean"];
export type RatingCleanRow = components["schemas"]["RatingCleanRow"];
export type RatingCleanPlatform = components["schemas"]["RatingCleanPlatform"];
export type RatingCategory = keyof RatingForecastRow["categories"];
