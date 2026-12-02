/** SVG 차트 공통 컴포넌트 — recharts 등 외부 의존 없이 직접 렌더링. */

export interface ChartSeries {
  name: string;
  color: string;
  values: number[];
}

interface LineChartProps {
  labels: string[];
  series: ChartSeries[];
  max: number;
  height?: number;
  /** y축 눈금 라벨 포맷 */
  formatY?: (v: number) => string;
  /** 영역 채우기를 적용할 시리즈 index (비용 차트용) */
  areaIndex?: number;
  areaGradientId?: string;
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
  areaIndex = -1,
  areaGradientId = "areaGrad",
}: LineChartProps) {
  const W = 560;
  const H = height;
  const iw = W - PAD_L - PAD_R;
  const ih = H - PAD_T - PAD_B;
  const n = Math.max(...series.map((s) => s.values.length), labels.length, 2);
  const safeMax = max > 0 ? max : 1;

  const x = (i: number) => PAD_L + (i / (n - 1)) * iw;
  const y = (v: number) => PAD_T + ih - (v / safeMax) * ih;

  const pathFor = (values: number[]) =>
    values.map((v, i) => `${i === 0 ? "M" : "L"} ${x(i).toFixed(1)} ${y(v).toFixed(1)}`).join(" ");

  const ticks = [0, 0.25, 0.5, 0.75, 1].map((t) => t * max);
  const labelEvery = Math.ceil(labels.length / 8);

  return (
    <svg className="chart-svg" viewBox={`0 0 ${W} ${H}`} role="img" aria-hidden="true">
      <defs>
        {areaIndex >= 0 && (
          <linearGradient id={areaGradientId} x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stopColor={series[areaIndex].color} stopOpacity="0.35" />
            <stop offset="100%" stopColor={series[areaIndex].color} stopOpacity="0.02" />
          </linearGradient>
        )}
      </defs>
      {ticks.map((t) => (
        <g key={t}>
          <line className="chart-grid" x1={PAD_L} x2={W - PAD_R} y1={y(t)} y2={y(t)} />
          <text className="chart-axis-label" x={PAD_L - 6} y={y(t) + 3} textAnchor="end">
            {formatY(t)}
          </text>
        </g>
      ))}
      {labels.map((l, i) =>
        i % labelEvery === 0 ? (
          <text key={i} className="chart-axis-label" x={x(i)} y={H - 6} textAnchor="middle">
            {l}
          </text>
        ) : null,
      )}
      {series.map((s, si) => {
        const d = pathFor(s.values);
        const areaD =
          areaIndex === si
            ? `${d} L ${x(s.values.length - 1).toFixed(1)} ${y(0).toFixed(1)} L ${x(0).toFixed(1)} ${y(0).toFixed(1)} Z`
            : null;
        return (
          <g key={s.name}>
            {areaD && <path className="chart-area" d={areaD} fill={`url(#${areaGradientId})`} />}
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
                strokeDasharray={`${Math.max(len - 1.5, 0.5)} ${c - len + 1.5}`}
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
        <span className="big num">{centerTop}</span>
        <span className="small">{centerBottom}</span>
      </div>
    </div>
  );
}
