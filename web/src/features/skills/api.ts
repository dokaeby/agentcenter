/** SkillManager 전용 API 경로 빌더와 응답 타입. */

export interface Asset {
  id: string;
  name: string;
  provider: string;
  license: string;
  description_ko: string | null;
  latest_version: { source_ref: string } | null;
}

export const SKILLS_LIMIT = 30;

export const skillsApi = {
  assets(params: { query?: string; cursor?: string } = {}): string {
    const query = new URLSearchParams({
      type: "skill",
      query: params.query ?? "",
      limit: String(SKILLS_LIMIT),
    });
    if (params.cursor) query.set("cursor", params.cursor);
    return `/api/v1/assets?${query.toString()}`;
  },
};
