/** 스킬 원통 행렬 — three.js WebGL. 행=12개 주제 그룹, 열=소스,
 *  원통 높이=스킬 수(행 색=그룹). 원통 위 값 라벨, 행/열 축 라벨.
 *  밝은 리포트 차트 스타일 — 그라데이션 원통, 드래그 회전·휠 줌, 호버 툴팁. */
import { useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import * as THREE from "three";
import { t } from "../../i18n";
import type { SkillItem } from "./api";
import { TOPIC_GROUPS } from "./topics";
import {
  cylCellKey, cylMatrix, GROUP_HEX, groupLabel,
} from "./model";

const SPACING = 0.95;
const RADIUS = 0.32;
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

/** 원통용 세로 그라데이션 텍스처 — 위 밝게·아래 진하게 (리포트 차트 질감). */
function makeCylTexture(hex: string): THREE.CanvasTexture {
  const cv = document.createElement("canvas");
  cv.width = 4; cv.height = 128;
  const ctx = cv.getContext("2d")!;
  const col = new THREE.Color(hex);
  const top = col.clone().lerp(new THREE.Color("#ffffff"), 0.55);
  const bottom = col.clone().lerp(new THREE.Color("#000000"), 0.22);
  const g = ctx.createLinearGradient(0, 0, 0, 128);
  g.addColorStop(0, `#${top.getHexString()}`);
  g.addColorStop(0.45, hex);
  g.addColorStop(1, `#${bottom.getHexString()}`);
  ctx.fillStyle = g;
  ctx.fillRect(0, 0, 4, 128);
  const tex = new THREE.CanvasTexture(cv);
  tex.colorSpace = THREE.SRGBColorSpace;
  return tex;
}

export function SkillsCylMatrix({ items }: Props) {
  const mx = useMemo(() => cylMatrix(items), [items]);
  const mountRef = useRef<HTMLDivElement>(null);
  const tipRef = useRef<HTMLDivElement | null>(null);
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
    const camera = new THREE.PerspectiveCamera(40, 1, 0.1, 500);
    const renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true });
    renderer.setPixelRatio(Math.min(window.devicePixelRatio, 2));
    mount.appendChild(renderer.domElement);

    scene.add(new THREE.AmbientLight(0xffffff, 0.85));
    const dir = new THREE.DirectionalLight(0xffffff, 0.75);
    dir.position.set(4, 10, 6);
    scene.add(dir);
    const fill = new THREE.DirectionalLight(0xffffff, 0.3);
    fill.position.set(-6, 4, -4);
    scene.add(fill);

    const group = new THREE.Group();
    scene.add(group);

    const geo = new THREE.CylinderGeometry(RADIUS, RADIUS, 1, 28);
    geo.translate(0, 0.5, 0);
    const texCache = new Map<string, THREE.CanvasTexture>();
    const textureFor = (hex: string) => {
      let tex = texCache.get(hex);
      if (!tex) { tex = makeCylTexture(hex); texCache.set(hex, tex); }
      return tex;
    };
    const meshes: { mesh: THREE.Mesh }[] = [];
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
      rowAnchors.push({ key: row.key, pos: new THREE.Vector3(x0 - SPACING, 0.4, z) });
      mx.cols.forEach((src, ci) => {
        const x = x0 + ci * SPACING;
        const cell = mx.cells.get(cylCellKey(row.key, src));
        const count = cell?.count ?? 0;
        const h = count === 0 ? MIN_H * 0.6
          : MIN_H + ((MAX_H - MIN_H) * count) / Math.max(mx.max, 1);
        const hex = groupColor.get(row.key) ?? "#888888";
        const mat = new THREE.MeshStandardMaterial({
          map: textureFor(hex),
          roughness: 0.35, metalness: 0.05,
          transparent: count === 0, opacity: count === 0 ? 0.12 : 1,
        });
        const mesh = new THREE.Mesh(geo, mat);
        mesh.position.set(x, 0, z);
        mesh.scale.y = h;
        const anchor: CellAnchor = {
          key: cylCellKey(row.key, src), pos: new THREE.Vector3(x, h + 0.22, z),
          count, enabled: cell?.enabled ?? 0, group: row.key, source: src,
        };
        mesh.userData.anchor = anchor;
        group.add(mesh);
        meshes.push({ mesh });
        anchors.push(anchor);
      });
    });
    mx.cols.forEach((src, ci) => {
      colAnchors.push({ key: src, pos: new THREE.Vector3(x0 + ci * SPACING, 0.05, z0 - SPACING * 0.85) });
    });

    // 카메라 — 우측으로 ~30° 기울인 원근 (참고 차트 구도)
    let radius = Math.max(cols, rows) * SPACING * 0.8 + 6;
    let yaw = -0.52;
    let pitch = 0.6;
    const applyCam = () => {
      camera.position.set(
        Math.sin(yaw) * Math.cos(pitch) * radius,
        Math.sin(pitch) * radius + 1.2,
        Math.cos(yaw) * Math.cos(pitch) * radius,
      );
      camera.lookAt(0, 0.7, 0);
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
        pitch = Math.min(1.2, Math.max(0.2, pitch + (e.clientY - py) * 0.006));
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
      const placed: Array<{ l: number; t: number; r: number; b: number }> = [];
      const place = (el: HTMLDivElement | undefined, v: THREE.Vector3, hideOnOverlap = false) => {
        if (!el) return;
        tmp.copy(v).applyMatrix4(group.matrixWorld).project(camera);
        const w = mount.clientWidth, h = mount.clientHeight;
        const x = (tmp.x * 0.5 + 0.5) * w;
        const y = (-tmp.y * 0.5 + 0.5) * h;
        // 라벨이 캔버스 경계에서 잘리지 않게 클램프, 중심이 밖이면 숨김.
        const lw = el.offsetWidth, lh = el.offsetHeight;
        const mx = lw / 2 + 3, my = lh / 2 + 3;
        const cx = Math.min(Math.max(x, mx), Math.max(mx, w - mx));
        const cy = Math.min(Math.max(y, my), Math.max(my, h - my));
        el.style.transform = `translate(${cx.toFixed(1)}px, ${cy.toFixed(1)}px) translate(-50%,-50%)`;
        let hidden = tmp.z > 1 || x < 0 || x > w || y < 0 || y > h;
        if (!hidden) {
          const l = cx - lw / 2, t = cy - lh / 2, r = cx + lw / 2, b = cy + lh / 2;
          if (hideOnOverlap && placed.some((p) => l < p.r && r > p.l && t < p.b && b > p.t)) hidden = true;
          else placed.push({ l, t, r, b });
        }
        el.style.opacity = hidden ? "0" : "1";
      };
      // 행 → 열 → 셀 순으로 배치하고, 겹치는 라벨은 숨겨 판독 가능한 것만 남긴다.
      for (const r of rowAnchors) place(rowRefs.current.get(r.key), r.pos, true);
      for (const c of colAnchors) place(colRefs.current.get(c.key), c.pos, true);
      for (const a of anchors) place(cellRefs.current.get(a.key), a.pos, true);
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
      texCache.forEach((tx) => tx.dispose());
      meshes.forEach((m) => (m.mesh.material as THREE.Material).dispose());
      renderer.dispose();
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [mx, groupColor]);

  // 툴팁 실제 크기 기준 경계 클램프.
  useLayoutEffect(() => {
    const el = tipRef.current;
    const host = mountRef.current;
    if (!el || !host || !hover) return;
    const pad = 6;
    const maxLeft = Math.max(pad, host.clientWidth - el.offsetWidth - pad);
    const maxTop = Math.max(pad, host.clientHeight - el.offsetHeight - pad);
    el.style.left = `${Math.min(Math.max(pad, hover.x + 14), maxLeft)}px`;
    el.style.top = `${Math.min(Math.max(pad, hover.y + 14), maxTop)}px`;
  }, [hover]);

  if (mx.cols.length === 0) {
    return <p className="empty">{t("skills.cyl.empty")}</p>;
  }

  return (
    <div className="graph3d cylmatrix">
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
            <span className="graph3d-label-count">{r.total}</span>
          </div>
        ))}
        {mx.cols.map((src) => (
          <div
            key={`c-${src}`}
            className="graph3d-label cyl-col-label"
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
      <div className="graph3d-legend cyl-legend">
        {mx.rows.filter((r) => r.total > 0).map((r) => (
          <span key={r.key} className="graph3d-legend-item">
            <i style={{ background: groupColor.get(r.key) }} />
            {groupLabel(r.key)}
          </span>
        ))}
      </div>
      <div className="graph3d-hint">{t("skills.cyl.hint")}</div>
      {hover && (
        <div
          ref={tipRef}
          className="cyl-tip"
          style={{ left: hover.x + 14, top: hover.y + 14 }}
        >
          <div className="cyl-tip-name">{`${groupLabel(hover.anchor.group)} × ${hover.anchor.source}`}</div>
          <div className="cyl-tip-sub">{t("skills.cyl.cellInfo", { n: hover.anchor.count, en: hover.anchor.enabled })}</div>
        </div>
      )}
    </div>
  );
}
