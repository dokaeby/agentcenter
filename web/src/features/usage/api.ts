/** UsagePage 전용 API 경로 빌더와 응답 타입. */

export interface UsageBucket {
  records: number;
  input_tokens: number | null;
  output_tokens: number | null;
  cached_tokens: number | null;
  total_tokens?: number | null;
  share?: number | null;
  cost_by_currency: Record<string, string>;
}

export interface UsageDay extends UsageBucket {
  date: string;
}

export interface ProviderGroup extends UsageBucket {
  key: string;
  label: string;
  family: string;
}

export interface ModelGroup extends UsageBucket {
  key: string;
}

export interface ProviderDay {
  date: string;
  tokens: Record<string, number>;
  other: number;
}

export interface UsageTrend {
  window: number;
  observed_days: number;
  last_days: number;
  prev_days: number;
  last_tokens: number;
  prev_tokens: number | null;
  last_avg: number | null;
  prev_avg: number | null;
  delta_pct: number | null;
  daily_avg: number | null;
  month_projection: number | null;
}

export interface UsageSummary {
  days: number;
  since: string;
  totals: UsageBucket;
  daily: UsageDay[];
  by_provider: ProviderGroup[];
  by_model: ModelGroup[];
  providers_daily: ProviderDay[];
  trend: UsageTrend;
}

export const USAGE_POLL_MS = 60000;

export const usageApi = {
  summary(days: number): string {
    return `/api/v1/usage/summary?days=${days}`;
  },
};
