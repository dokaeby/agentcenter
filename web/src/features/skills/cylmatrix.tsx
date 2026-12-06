/** 스킬 원통 행렬 — three.js WebGL. 행=12개 주제 그룹, 열=소스,
 *  원통 높이=스킬 수(행 색=그룹). 값 라벨은 원통 위 HTML 오버레이.
 *  드래그 회전 / 휠 줌 / 호버 툴팁. graph3d.tsx의 씬·레이블 패턴 재사용. */
import { useEffect, useMemo, useRef, useState } from "react";
import * as THREE from "three";
import { t } from "../../i18n";
import type { SkillItem } from "./api";
import { TOPIC_GROUPS } from "./topics";
import {
  cylCellKey, cylMatrix, GROUP_HEX, groupLabel,
} from "./model";

const SPACING = 0.95;
const RADIUS = 0.34;
const MAX_H = 3.0;
const MIN_H = 0.1;

interface CellAnchor {
  key: string;
  pos: THREE.Vector3;
  count: number;
  enabled: number;
  group: string;
  source: string;
}

interface Props {
  items: SkillItem[];
}

export function SkillsCylMatrix({ items }: Props) {
  const mx = useMemo(() => cylMatrix(items), [items]);
  const mountRef = useRef<HTMLDivElement>(null);
  const cellRefs = useRef(new Map<string, HTMLDivElement>());
  const rowRefs = useRef(new Map<string, HTMLDivElement>());
  const colRefs = useRef(new Map<string, HTMLDivElement>());
  const [hover, setHover] = useState<{ x: number; y: number; anchor: CellAnchor } | null>(null);

  const groupColor = useMemo(() => {
    const m = new Map<string, string>();
    TOPIC_GROUPS.forEach((g, i) => m.set(g.key, GROUP_HEX[i % GROUP_HEX.length]));
    return m;
  }, []);

  useEffect(() => {
    const mount = mountRef.current;
    if (!mount || mx.cols.length === 0 || mx.rows.length === 0) return;

    const scene = new THREE.Scene();
    const camera = new THREE.PerspectiveCamera(42, 1, 0.1, 500);
    const renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true });
    renderer.setPixelRatio(Math.min(window.devicePixelRatio, 2));
    mount.appendChild(renderer.domElement);

    scene.add(new THREE.AmbientLight(0xffffff, 0.75));
    const dir = new THREE.DirectionalLight(0xffffff, 0.9);
    dir.position.set(4, 10, 6);
    scene.add(dir);

    const group = new THREE.Group();
    scene.add(group);

    const geo = new THREE.CylinderGeometry(RADIUS, RADIUS, 1, 24);
    geo.translate(0, 0.5, 0);
    const meshes: { mesh: THREE.Mesh; anchor: CellAnchor }[] = [];
    const anchors: CellAnchor[] = [];
    const rowAnchors: { key: string; pos: THREE.Vector3 }[] = [];
    const colAnchors: { key: string; pos: THREE.Vector3 }[] = [];
    const raycaster = new THREE.Raycaster();
    const pointer = new THREE.Vector2();
    let hovered: CellAnchor | null = null;

    const rows = mx.rows.length;
    const cols = mx.cols.length;
    const x0 = -((cols - 1) * SPACING) / 2;
    const z0 = -((rows - 1) * SPACING) / 2;

    mx.rows.forEach((row, ri) => {
      const z = z0 + ri * SPACING;
      rowAnchors.push({ key: row.key, pos: new THREE.Vector3(x0 - SPACING * 0.9, 0.4, z) });
      mx.cols.forEach((src, ci) => {
        const x = x0 + ci * SPACING;
        const cell = mx.cells.get(cylCellKey(row.key, src));
        const count = cell?.count ?? 0;
        const h = count === 0 ? MIN_H * 0.7
          : MIN_H + ((MAX_H - MIN_H) * count) / Math.max(mx.max, 1);
        const color = new THREE.Color(groupColor.get(row.key) ?? "#888888");
        const mat = new THREE.MeshStandardMaterial({
          color, roughness: 0.45, metalness: 0.15,
          transparent: count === 0, opacity: count === 0 ? 0.18 : 1,
          emissive: color, emissiveIntensity: count === 0 ? 0 : 0.12,
        });
        const mesh = new THREE.Mesh(geo, mat);
        mesh.position.set(x, 0, z);
        mesh.scale.y = h;
        mesh.userData.anchor = { key: cylCellKey(row.key, src), pos: new THREE.Vector3(x, h + 0.18, z), count, enabled: cell?.enabled ?? 0, group: row.key, source: src } satisfies CellAnchor;
        group.add(mesh);
        meshes.push({ mesh, anchor: mesh.userData.anchor as CellAnchor });
        anchors.push(mesh.userData.anchor as CellAnchor);
      });
    });
    mx.cols.forEach((src, ci) => {
      colAnchors.push({ key: src, pos: new THREE.Vector3(x0 + ci * SPACING, 0.1, z0 - SPACING * 0.9) });
    });
    // 바닥 그리드
    const grid = new THREE.GridHelper(Math.max(cols, rows) * SPACING + 3, Math.max(cols, rows) * 2, 0x1d3a4a, 0x10222e);
    grid.position.y = -0.01;
    group.add(grid);

    // 카메라 — 행렬이 잘 보이는 약간 높은 각도
    let radius = Math.max(cols, rows) * SPACING * 0.85 + 6;
    scene.fog = new THREE.Fog(0x07151e, radius * 0.8, radius * 1.6);
    let yaw = 0;
    let pitch = 0.62;
    const applyCam = () => {
      camera.position.set(
        Math.sin(yaw) * Math.cos(pitch) * radius,
        Math.sin(pitch) * radius + 1.5,
        Math.cos(yaw) * Math.cos(pitch) * radius,
      );
      camera.lookAt(0, 0.8, 0);
    };
    applyCam();

    const resize = () => {
      const w = mount.clientWidth, h = mount.clientHeight;
      renderer.setSize(w, h);
      camera.aspect = w / h;
      camera.updateProjectionMatrix();
    };
    resize();
    const ro = new ResizeObserver(resize);
    ro.observe(mount);

    // 드래그 회전 / 휠 줌
    let dragging = false, px = 0, py = 0;
    const onDown = (e: PointerEvent) => { dragging = true; px = e.clientX; py = e.clientY; };
    const onUp = () => { dragging = false; };
    const onMove = (e: PointerEvent) => {
      if (dragging) {
        yaw -= (e.clientX - px) * 0.008;
        pitch = Math.min(1.25, Math.max(0.25, pitch + (e.clientY - py) * 0.006));
        px = e.clientX; py = e.clientY;
        applyCam();
        return;
      }
      const rect = mount.getBoundingClientRect();
      pointer.set(((e.clientX - rect.left) / rect.width) * 2 - 1, -((e.clientY - rect.top) / rect.height) * 2 + 1);
      raycaster.setFromCamera(pointer, camera);
      const hit = raycaster.intersectObjects(meshes.map((m) => m.mesh), false)[0];
      const a = hit ? (hit.object.userData.anchor as CellAnchor) : null;
      if (a !== hovered) {
        hovered = a;
        mount.style.cursor = a ? "pointer" : "grab";
        setHover(a ? { x: e.clientX - rect.left, y: e.clientY - rect.top, anchor: a } : null);
      } else if (a) {
        setHover((h) => h ? { ...h, x: e.clientX - rect.left, y: e.clientY - rect.top } : h);
      }
    };
    const onLeave = () => { hovered = null; setHover(null); };
    const onWheel = (e: WheelEvent) => {
      e.preventDefault();
      radius = Math.min(40, Math.max(6, radius * (1 + Math.sign(e.deltaY) * 0.08)));
      applyCam();
    };
    mount.addEventListener("pointerdown", onDown);
    window.addEventListener("pointerup", onUp);
    mount.addEventListener("pointermove", onMove);
    mount.addEventListener("pointerleave", onLeave);
    mount.addEventListener("wheel", onWheel, { passive: false });

    const tmp = new THREE.Vector3();
    let raf = 0;
    const tick = () => {
      renderer.render(scene, camera);
      group.updateMatrixWorld();
      const place = (el: HTMLDivElement | undefined, v: THREE.Vector3) => {
        if (!el) return;
        tmp.copy(v).applyMatrix4(group.matrixWorld).project(camera);
        const w = mount.clientWidth, h = mount.clientHeight;
        el.style.transform = `translate(${(tmp.x * 0.5 + 0.5) * w}px, ${(-tmp.y * 0.5 + 0.5) * h}px) translate(-50%,-50%)`;
        el.style.opacity = tmp.z > 1 ? "0" : "1";
      };
      for (const a of anchors) place(cellRefs.current.get(a.key), a.pos);
      for (const r of rowAnchors) place(rowRefs.current.get(r.key), r.pos);
      for (const c of colAnchors) place(colRefs.current.get(c.key), c.pos);
      raf = requestAnimationFrame(tick);
    };
    tick();

    return () => {
      cancelAnimationFrame(raf);
      ro.disconnect();
      mount.removeEventListener("pointerdown", onDown);
      window.removeEventListener("pointerup", onUp);
      mount.removeEventListener("pointermove", onMove);
      mount.removeEventListener("pointerleave", onLeave);
      mount.removeEventListener("wheel", onWheel);
      mount.removeChild(renderer.domElement);
      geo.dispose();
      meshes.forEach((m) => (m.mesh.material as THREE.Material).dispose());
      renderer.dispose();
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [mx, groupColor]);

  if (mx.cols.length === 0) {
    return <p className="empty">{t("skills.cyl.empty")}</p>;
  }

  const rowTotal = new Map(mx.rows.map((r) => [r.key, r.total]));

  return (
    <div className="graph3d">
      <div className="graph3d-mount" ref={mountRef} />
      <div className="graph3d-labels">
        {mx.rows.map((r) => (
          <div
            key={`r-${r.key}`}
            className="graph3d-label cyl-row-label"
            ref={(el) => { if (el) rowRefs.current.set(r.key, el); else rowRefs.current.delete(r.key); }}
            style={{ borderColor: groupColor.get(r.key) }}
          >
            {groupLabel(r.key)}
            <span className="graph3d-label-count">{rowTotal.get(r.key) ?? 0}</span>
          </div>
        ))}
        {mx.cols.map((src) => (
          <div
            key={`c-${src}`}
            className="graph3d-label"
            ref={(el) => { if (el) colRefs.current.set(src, el); else colRefs.current.delete(src); }}
          >
            {src}
          </div>
        ))}
        {mx.rows.flatMap((r) =>
          mx.cols.map((src) => {
            const key = cylCellKey(r.key, src);
            const c = mx.cells.get(key);
            if (!c || c.count === 0) return null;
            return (
              <div
                key={key}
                className="graph3d-label cyl-cell-label"
                ref={(el) => { if (el) cellRefs.current.set(key, el); else cellRefs.current.delete(key); }}
              >
                {c.count}
              </div>
            );
          }),
        )}
      </div>
      <div className="graph3d-legend">
        {mx.rows.filter((r) => r.total > 0).map((r) => (
          <span key={r.key} className="graph3d-legend-item">
            <i style={{ background: groupColor.get(r.key) }} />
            {groupLabel(r.key)}
          </span>
        ))}
      </div>
      <div className="graph3d-hint">{t("skills.cyl.hint")}</div>
      {hover && (
        <div className="graph3d-tip" style={{ left: hover.x + 14, top: hover.y + 14 }}>
          <div className="graph3d-tip-name">{`${groupLabel(hover.anchor.group)} × ${hover.anchor.source}`}</div>
          <div className="graph3d-tip-sub">{t("skills.cyl.cellInfo", { n: hover.anchor.count, en: hover.anchor.enabled })}</div>
        </div>
      )}
    </div>
  );
}
