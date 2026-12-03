/** SVG 차트 공통 컴포넌트 — recharts 등 외부 의존 없이 직접 렌더링. */

export interface ChartSeries {
  name: string;
  color: string;
  /** null은 "미수집" — 선을 끊고(area 미적용) 0으로 위장하지 않는다. */
  values: (number | null)[];
}

interface LineChartProps {
  labels: string[];
  series: ChartSeries[];
  max: number;
  height?: number;
  /** y축 눈금 라벨 포맷 */
  formatY?: (v: number) => string;
}

const PAD_L = 34;
const PAD_R = 10;
const PAD_T = 10;
const PAD_B = 22;

export function LineChart({
  labels,
  series,
  max,
  height = 190,
  formatY = (v) => String(Math.round(v)),
}: LineChartProps) {
  const W = 560;
  const H = height;
  const iw = W - PAD_L - PAD_R;
  const ih = H - PAD_T - PAD_B;
  const n = Math.max(...series.map((s) => s.values.length), labels.length, 2);
  const safeMax = max > 0 ? max : 1;

  const x = (i: number) => PAD_L + (i / (n - 1)) * iw;
  const y = (v: number) => PAD_T + ih - (v / safeMax) * ih;

  const pathFor = (values: (number | null)[]) => {
    let d = "";
    let pen = false;
    values.forEach((v, i) => {
      if (v == null) {
        pen = false;
        return;
      }
      d += `${pen ? "L" : "M"} ${x(i).toFixed(1)} ${y(v).toFixed(1)} `;
      pen = true;
    });
    return d.trim();
  };

  const ticks = [0, 0.2, 0.4, 0.6, 0.8, 1].map((t) => t * max);

  return (
    <svg className="chart-svg" viewBox={`0 0 ${W} ${H}`} role="img" aria-hidden="true">
      <defs>
        {series.map((item) => <linearGradient key={item.name} id={`area-${item.name}`} x2="0%" y2="100%">
          <stop stopColor={item.color} stopOpacity=".56" />
          <stop offset="1" stopColor={item.color} stopOpacity=".05" />
        </linearGradient>)}
      </defs>
      {ticks.map((t) => (
        <g key={t}>
          <line className="chart-grid" x1={PAD_L} x2={W - PAD_R} y1={y(t)} y2={y(t)} />
          <text className="chart-axis-label" x={PAD_L - 6} y={y(t) + 3} textAnchor="end">
            {formatY(t)}
          </text>
        </g>
      ))}
      <path className="chart-axis" d={`M${PAD_L} ${PAD_T}V${y(0)}H${W - PAD_R}`} />
      {labels.map((l, i) =>
        l ? (
          <text key={i} className="chart-axis-label" x={x(i)} y={H - 6} textAnchor="middle">
            {l}
          </text>
        ) : null,
      )}
      {series.map((s) => {
        const d = pathFor(s.values);
        const hasNull = s.values.some((v) => v == null);
        const areaD = hasNull
          ? ""
          : `${d} L ${x(s.values.length - 1)} ${y(0)} H ${x(0)} Z`;
        return (
          <g key={s.name}>
            {areaD ? <path d={areaD} fill={`url(#area-${s.name})`} /> : null}
            <path className="chart-line" d={d} stroke={s.color} />
          </g>
        );
      })}
    </svg>
  );
}

interface DonutProps {
  segments: { name: string; pct: number; color: string }[];
  size?: number;
  thickness?: number;
  centerTop?: string;
  centerBottom?: string;
}

export function Donut({
  segments,
  size = 128,
  thickness = 16,
  centerTop = "",
  centerBottom = "",
}: DonutProps) {
  const r = (size - thickness) / 2;
  const c = 2 * Math.PI * r;
  let offset = 0;
  return (
    <div className="donut-wrap" style={{ width: size, height: size }}>
      <svg width={size} height={size} viewBox={`0 0 ${size} ${size}`} role="img" aria-hidden="true">
        <g transform={`rotate(-90 ${size / 2} ${size / 2})`}>
          <circle
            cx={size / 2}
            cy={size / 2}
            r={r}
            fill="none"
            stroke="rgba(255,255,255,0.06)"
            strokeWidth={thickness}
          />
          {segments.map((s) => {
            const len = (s.pct / 100) * c;
            const el = (
              <circle
                key={s.name}
                cx={size / 2}
                cy={size / 2}
                r={r}
                fill="none"
                stroke={s.color}
                strokeWidth={thickness}
                strokeDasharray={`${len} ${c - len}`}
                strokeDashoffset={-offset}
                strokeLinecap="butt"
              />
            );
            offset += len;
            return el;
          })}
        </g>
      </svg>
      <div className="donut-center">
        <span>{centerBottom}</span>
        <strong>{centerTop}</strong>
      </div>
    </div>
  );
}
