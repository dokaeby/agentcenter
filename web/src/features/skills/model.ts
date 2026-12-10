/** SkillManager 순수 로직 — 필터·주제 집계·표시 포맷.
 *  jobMate v2/features/skills의 분류/필터 책임을 agentcenter 계약
 *  (machine_id 포함, 서버측 q/source/enabled 필터)에 맞게 정리했다. */

import { fmtTime } from "../../components/common";
import { getLang, localeTag } from "../../i18n";
import type { SkillItem, SkillSource } from "./api";
import { classifyTopic, groupOf, OTHER_TOPIC, TOPICS, TOPIC_GROUPS } from "./topics";

/** 행/선택 키 — 같은 이름의 스킬이 머신·소스를 달리할 수 있어 복합키. */
export function skillKey(it: SkillItem): string {
  return `${it.machine_id ?? ""}${it.source_id} ${it.name}`;
}

/** 상세 데이터 캐시는 동일 항목을 재조회하는 동안에만 사용한다. */
export function resolveSkillDetail(
  selectedKey: string | null, current: SkillItem | null, cached: SkillItem | null,
  loading: boolean, error: boolean,
): SkillItem | null {
  if (!selectedKey || error) return null;
  if (current) return current;
  return loading && cached && skillKey(cached) === selectedKey ? cached : null;
}

/** enabled는 서버가 생략할 수 있으므로 undefined를 활성으로 본다(jobMate 규약 동일). */
export function skillEnabled(it: SkillItem): boolean {
  return it.enabled !== false;
}

export function skillTopic(it: SkillItem): string {
  return classifyTopic(it.name, it.description);
}

/* ---------------- 주제 집계 (barchart/테스트 공용) ---------------- */

export interface TopicStat {
  key: string;
  total: number;
  enabled: number;
  disabled: number;
  bySource: Map<string, number>;
}

/** 그룹별 통계 — 총계 내림차순, "기타"는 항상 마지막. */
export function groupStats(items: SkillItem[]): TopicStat[] {
  const byGroup = new Map<string, TopicStat>();
  for (const it of items) {
    const g = groupOf(skillTopic(it));
    let row = byGroup.get(g);
    if (!row) {
      row = { key: g, total: 0, enabled: 0, disabled: 0, bySource: new Map() };
      byGroup.set(g, row);
    }
    row.total += 1;
    if (skillEnabled(it)) row.enabled += 1;
    else row.disabled += 1;
    row.bySource.set(it.source_id, (row.bySource.get(it.source_id) ?? 0) + 1);
  }
  return [...byGroup.values()].sort((a, b) =>
    a.key === "other" ? 1 : b.key === "other" ? -1 : b.total - a.total,
  );
}

/* ---------------- 4×3 그룹 아틀라스 (12개 주제 그룹) ---------------- */

export const GROUP_ATLAS_COLS = 4;
export const GROUP_ATLAS_ROWS = 3;
export const GROUP_ATLAS_CELLS = GROUP_ATLAS_COLS * GROUP_ATLAS_ROWS;

/** 그룹 키 → GROUP_HEX 색상 — TOPIC_GROUPS 순서 인덱스, 미등록은 기타 색. */
export function groupHex(key: string): string {
  const i = TOPIC_GROUPS.findIndex((g) => g.key === key);
  return GROUP_HEX[i < 0 ? TOPIC_GROUPS.length - 1 : i % GROUP_HEX.length];
}

/** 아틀라스 슬롯 — TOPIC_GROUPS 고정 순서 12칸을 채운다. 데이터가 없는
 *  그룹도 0으로 포함해 격자가 항상 4×3이다. */
export function groupAtlasCells(items: SkillItem[]): TopicStat[] {
  const stats = new Map(groupStats(items).map((row) => [row.key, row]));
  return TOPIC_GROUPS.map(
    (g) =>
      stats.get(g.key) ?? {
        key: g.key,
        total: 0,
        enabled: 0,
        disabled: 0,
        bySource: new Map(),
      },
  );
}

const TOPIC_LABEL: Record<string, { ko: string; en: string }> = {
  ...Object.fromEntries(TOPICS.map((tp) => [tp.key, { ko: tp.ko, en: tp.en }])),
  [OTHER_TOPIC]: { ko: "기타", en: "Other" },
};

/** 주제 키 → 표시 라벨 — 현재 언어(getLang)에 따라 TOPICS 정의를 선택. */
export function topicLabel(key: string): string {
  const l = TOPIC_LABEL[key] ?? TOPIC_LABEL[OTHER_TOPIC];
  return getLang() === "en" ? l.en : l.ko;
}

const GROUP_LABEL: Record<string, { ko: string; en: string }> = Object.fromEntries(
  TOPIC_GROUPS.map((g) => [g.key, { ko: g.ko, en: g.en }]),
);

/** 12개 그룹 키 → 표시 라벨 — 현재 언어(getLang)에 따라 선택. */
export function groupLabel(key: string): string {
  const l = GROUP_LABEL[key] ?? GROUP_LABEL.other;
  return getLang() === "en" ? l.en : l.ko;
}

/* ---------------- 필터 ---------------- */

export interface SkillFilters {
  topic?: string;
  q?: string;
  source?: string;
  /** "all" | "true" | "false" */
  enabled?: string;
}

/** 서버 필터와 동일 규칙의 클라이언트측 재적용 — 방어적 이중 필터.
 *  q는 name/description/relpath 소문자 부분일치. */
export function applyFilters(items: SkillItem[], f: SkillFilters): SkillItem[] {
  const needle = (f.q ?? "").trim().toLowerCase();
  return items.filter((it) => {
    if (f.topic && skillTopic(it) !== f.topic) return false;
    if (f.source && it.source_id !== f.source) return false;
    if (f.enabled === "true" && !skillEnabled(it)) return false;
    if (f.enabled === "false" && skillEnabled(it)) return false;
    if (needle) {
      const hay = `${it.name} ${it.description ?? ""} ${it.relpath ?? ""}`.toLowerCase();
      if (!hay.includes(needle)) return false;
    }
    return true;
  });
}

/* ---------------- KPI ---------------- */

/** Topic chips count the currently reported, otherwise-filtered inventory; selection is applied afterwards. */
export function skillTopicChoices(items: SkillItem[]): { topic: string; count: number }[] {
  const counts = new Map<string, number>();
  for (const item of items) {
    const topic = skillTopic(item);
    counts.set(topic, (counts.get(topic) ?? 0) + 1);
  }
  return [...counts].map(([topic, count]) => ({ topic, count }))
    .sort((a, b) => b.count - a.count || a.topic.localeCompare(b.topic));
}

export interface SkillKpis {
  total: number;
  enabled: number;
  disabled: number;
  sources: number;
  opsPending: number;
}

export function skillKpis(items: SkillItem[], sources: SkillSource[], opsPending: number): SkillKpis {
  let enabled = 0;
  for (const it of items) if (skillEnabled(it)) enabled += 1;
  return {
    total: items.length,
    enabled,
    disabled: items.length - enabled,
    sources: sources.length,
    opsPending,
  };
}

/* ---------------- 포맷 ---------------- */

export function fmtSize(bytes: number | null | undefined): string {
  const n = Number(bytes);
  if (!isFinite(n) || n < 0) return "–";
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
  return `${(n / 1024 / 1024).toFixed(1)} MB`;
}

/** mtime — jobMate와 동일하게 파싱 불가/없음은 "–", 유효하면 공통 fmtTime. */
export function fmtMtime(iso: string | null | undefined): string {
  if (!iso || Number.isNaN(Date.parse(iso))) return "–";
  return fmtTime(iso);
}

/** 테이블 셀용 축약 형식 — 초/타임존 생략해 한 줄로 들어가게 한다. */
export function fmtMtimeShort(iso: string | null | undefined): string {
  if (!iso || Number.isNaN(Date.parse(iso))) return "–";
  return new Date(iso).toLocaleString(localeTag(), {
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  });
}

/** 소스 라벨 — machine_name이 있으면 "name (id)" 형태, 아니면 id. */
export function sourceLabel(src: SkillSource): string {
  if (src.machine_name && src.machine_name !== src.id) {
    return `${src.id} · ${src.machine_name}`;
  }
  return src.id;
}

/* ---------------- 그룹/소스 색상 (barchart/graph3d 공용) ---------------- */

/** 그룹별 고정 팔레트 — TOPIC_GROUPS 순서의 12색. */
export const GROUP_HEX = [
  "#2563eb", "#7c3aed", "#059669", "#d97706", "#dc2626", "#0891b2",
  "#db2777", "#4f46e5", "#ca8a04", "#0d9488", "#ea580c", "#64748b",
];

/** 소스별 고정 팔레트 — 어두운 대시보드 배경에서 구분되는 채도 있는 색.
 *  jobMate는 CSS var 기반이었으나 agentcenter는 고정 색 체계라 hex로 통일. */
export const SOURCE_HEX = [
  "#4f8ff7", "#8b5cf6", "#22c55e", "#f59e0b", "#ef4444", "#06b6d4",
  "#ec4899", "#84cc16", "#f97316", "#a78bfa", "#34d399", "#facc15",
];

/** 소스 id → 색상 hex. id 정렬 후 순환 배정 — 같은 소스 집합은 항상 같은 색. */
export function assignSourceColors(sourceIds: string[]): Map<string, string> {
  const map = new Map<string, string>();
  [...sourceIds].sort().forEach((id, i) => {
    map.set(id, SOURCE_HEX[i % SOURCE_HEX.length]);
  });
  return map;
}
