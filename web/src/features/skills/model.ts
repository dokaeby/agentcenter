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

/** 주제별 통계 — 총계 내림차순, "기타"는 항상 마지막(jobMate 정렬 규칙). */
export function topicStats(items: SkillItem[]): TopicStat[] {
  const byTopic = new Map<string, TopicStat>();
  for (const it of items) {
    const tp = skillTopic(it);
    let row = byTopic.get(tp);
    if (!row) {
      row = { key: tp, total: 0, enabled: 0, disabled: 0, bySource: new Map() };
      byTopic.set(tp, row);
    }
    row.total += 1;
    if (skillEnabled(it)) row.enabled += 1;
    else row.disabled += 1;
    row.bySource.set(it.source_id, (row.bySource.get(it.source_id) ?? 0) + 1);
  }
  return [...byTopic.values()].sort((a, b) =>
    a.key === OTHER_TOPIC ? 1 : b.key === OTHER_TOPIC ? -1 : b.total - a.total,
  );
}

/* ---------------- 5×5 주제 아틀라스 ---------------- */

export const ATLAS_COLS = 5;
export const ATLAS_ROWS = 5;
export const ATLAS_CELLS = ATLAS_COLS * ATLAS_ROWS;

/** 아틀라스 슬롯 — 분류 배열 순서(5개씩 5행) 그대로 25칸을 채운다.
 *
 *  데이터가 없는 주제도 0으로 포함해 격자 모양이 항상 5×5로 유지된다.
 *  (이전 구현은 등장한 주제만 채워 빈 칸이 생겼다.) */
export function atlasCells(items: SkillItem[]): (TopicStat | null)[] {
  const stats = new Map(topicStats(items).map((row) => [row.key, row]));
  const order = [...TOPICS.map((tp) => tp.key), OTHER_TOPIC].slice(0, ATLAS_CELLS);
  const cells: (TopicStat | null)[] = order.map(
    (key) => stats.get(key) ?? { key, total: 0, enabled: 0, disabled: 0, bySource: new Map() },
  );
  while (cells.length < ATLAS_CELLS) cells.push(null);
  return cells;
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

/* ---------------- 소스 색상 (barchart/graph3d 공용) ---------------- */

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

/* ---------------- 원통 행렬 (주제 그룹 × 소스) ---------------- */

/** 그룹별 고정 팔레트 — 원통 행 색상. 밝은 차트 배경에서 구분되는 선명한 12색. */
export const GROUP_HEX = [
  "#2563eb", "#7c3aed", "#059669", "#d97706", "#dc2626", "#0891b2",
  "#db2777", "#4f46e5", "#ca8a04", "#0d9488", "#ea580c", "#64748b",
];

export interface CylRow {
  key: string;
  total: number;
  enabled: number;
}

export interface CylCell {
  count: number;
  enabled: number;
}

export interface CylMatrix {
  /** 그룹 행 — 총계 내림차순, "기타"는 항상 마지막. */
  rows: CylRow[];
  /** 소스 열 — 총계 내림차순(동률은 id 오름차순). */
  cols: string[];
  /** `${group}|${source}` → 셀 값. 없는 조합은 0 취급. */
  cells: Map<string, CylCell>;
  max: number;
}

export function cylCellKey(group: string, source: string): string {
  return `${group}|${source}`;
}

/** 주제 그룹 × 소스 원통 행렬 집계 — 12개 그룹 전부 행에 포함(0이어도). */
export function cylMatrix(items: SkillItem[]): CylMatrix {
  const rows = new Map<string, CylRow>();
  const colTotals = new Map<string, number>();
  const cells = new Map<string, CylCell>();
  for (const g of TOPIC_GROUPS) rows.set(g.key, { key: g.key, total: 0, enabled: 0 });
  for (const it of items) {
    const g = groupOf(skillTopic(it));
    const row = rows.get(g) ?? rows.get("other")!;
    const key = cylCellKey(g, it.source_id);
    const cell = cells.get(key) ?? { count: 0, enabled: 0 };
    cell.count += 1;
    if (skillEnabled(it)) {
      cell.enabled += 1;
      row.enabled += 1;
    }
    cells.set(key, cell);
    row.total += 1;
    colTotals.set(it.source_id, (colTotals.get(it.source_id) ?? 0) + 1);
  }
  const sortedRows = [...rows.values()].sort((a, b) =>
    a.key === "other" ? 1 : b.key === "other" ? -1 : b.total - a.total,
  );
  const cols = [...colTotals.keys()].sort(
    (a, b) => (colTotals.get(b)! - colTotals.get(a)!) || a.localeCompare(b),
  );
  let max = 0;
  for (const c of cells.values()) if (c.count > max) max = c.count;
  return { rows: sortedRows, cols, cells, max };
}
