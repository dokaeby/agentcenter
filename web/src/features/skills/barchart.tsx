/** 스킬 주제별 막대그래프 — 주제별 스킬 수를 소스별 스택 막대로 표시.
 *  workmateboard v2/features/skills/barchart.tsx 이식 — Tailwind 대신
 *  agentcenter styles.css 클래스 사용, 색상은 model.assignSourceColors. */
import { useMemo } from "react";
import { t } from "../../i18n";
import type { SkillItem } from "./api";
import { assignSourceColors, topicLabel, topicStats } from "./model";

export function SkillsBarChart({ items }: { items: SkillItem[] }) {
  const { rows, sourceColors, maxTotal, total } = useMemo(() => {
    const rows = topicStats(items);
    const sourceIds = new Set<string>();
    for (const it of items) sourceIds.add(it.source_id);
    return {
      rows,
      sourceColors: assignSourceColors([...sourceIds]),
      maxTotal: Math.max(1, ...rows.map((r) => r.total)),
      total: items.length,
    };
  }, [items]);

  if (!items.length) {
    return <p className="empty">{t("skills.empty")}</p>;
  }

  return (
    <section className="panel skills-panel">
      <header className="panel-head">
        <h2>{t("skills.graph.topics")}</h2>
        <small>{t("skills.graph.total")} {total}</small>
      </header>
      <div className="panel-body skill-bars">
        {rows.map((row) => {
          const pct = (row.total / maxTotal) * 100;
          const segments = [...row.bySource.entries()].sort((a, b) => b[1] - a[1]);
          return (
            <div key={row.key} className="skill-bar-row">
              <div className="skill-bar-label">
                <span className="skill-bar-name" title={topicLabel(row.key)}>
                  {topicLabel(row.key)}
                </span>
                <span className="skill-bar-count">
                  {row.total}
                  {row.disabled > 0 && <span className="skill-bar-off"> ({row.disabled})</span>}
                </span>
              </div>
              <div
                className="skill-bar-track"
                title={`${topicLabel(row.key)}: ${row.total} (${t("skills.graph.enabledShort")} ${row.enabled} / ${t("skills.graph.disabledShort")} ${row.disabled})`}
              >
                <div
                  className="skill-bar-fill"
                  style={{ width: `${Math.max(pct, row.total > 0 ? 2 : 0)}%` }}
                >
                  {segments.map(([sid, cnt]) => (
                    <div
                      key={sid}
                      className="skill-bar-seg"
                      style={{
                        width: `${(cnt / row.total) * 100}%`,
                        backgroundColor: sourceColors.get(sid),
                      }}
                      title={`${sid}: ${cnt}`}
                    />
                  ))}
                </div>
                <span className="skill-bar-total">{row.total}</span>
              </div>
            </div>
          );
        })}

        {/* 소스 범례 */}
        <div className="skill-bar-legend">
          {[...sourceColors.entries()].map(([sid, color]) => {
            const cnt = items.filter((i) => i.source_id === sid).length;
            return (
              <span key={sid} className="skill-bar-legend-item">
                <i style={{ backgroundColor: color }} />
                {sid} · {cnt}
              </span>
            );
          })}
        </div>
      </div>
    </section>
  );
}
