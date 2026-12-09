"""기존 수집기 상태 → pc_collector 소스별 상태 이식 (B07).

pc_collector는 소스별로 `<state_dir>/<source>.json`을 쓰고 세션 키에 도구 접두어가
없다. 기존 통합 수집기(local_agent)는 `<tool>:<id>` 키로 한 파일에 담는다.
이식하지 않으면 새 수집기가 기준선 없이 시작해 누적 사용량을 전부 다시 보낸다.

- 기본은 미리보기(dry-run)다. 아무 파일도 쓰지 않는다. `--apply`일 때만 쓴다.
- 원본 상태 파일은 읽기만 한다(수정·삭제 없음).
- 대상 파일이 이미 있으면 거부한다. 덮어쓰려면 `--force`(기존 파일은 .bak-<시각>으로 보존).
- Devin 키(`devin:`)는 이식하지 않는다(보류 방침).
- 통합 상태의 `codex:` 키는 토큰 기준선이 없어 이식하지 않는다(전용 Codex 상태가 기준).
- 통합 상태 옆의 `<이름>_local.json`(실행 추적용 소형 상태)이 있으면 `local_agent_local.json`으로 같이 옮긴다.

사용 예:
  python scripts/migrate_collector_state.py --local-agent STATE.json \\
      --codex CODEX_STATE.json --dest DIR            # 미리보기
  ... --apply                                         # 실제 쓰기
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

# 접두어 → pc_collector 소스 이름. 나머지(local:…)는 local_agent로 둔다.
PREFIX_SOURCE = {"claude": "claude", "gemini": "gemini"}
# codex: 는 통합 상태가 세션 존재만 추적하고 토큰 기준선이 없다(WSL 실측) — 전용 codex 상태가 기준이다.
SKIP_PREFIX = {"devin", "codex"}


def _load(path: Path) -> dict:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("sessions"), dict):
        raise SystemExit(f"상태 형식이 아님(sessions 객체 없음): {path}")
    return data


def split_local_agent(data: dict) -> tuple[dict[str, dict], list[str]]:
    """통합 상태를 소스별 문서로 나눈다. (문서들, 건너뛴 키 목록)."""
    meta = {k: v for k, v in data.items() if k != "sessions"}
    parts: dict[str, dict] = {
        name: {**meta, "sessions": {}} for name in ("claude", "gemini", "local_agent")
    }
    skipped: list[str] = []
    for key, val in data["sessions"].items():
        prefix, sep, rest = key.partition(":")
        if sep and prefix in SKIP_PREFIX:
            skipped.append(key)
        elif sep and prefix in PREFIX_SOURCE:
            parts[PREFIX_SOURCE[prefix]]["sessions"][rest] = val
        else:
            parts["local_agent"]["sessions"][key] = val
    return parts, skipped


def build(local_agent: Path | None, codex: Path | None) -> tuple[dict[str, dict], list[str]]:
    docs: dict[str, dict] = {}
    skipped: list[str] = []
    if local_agent:
        docs, skipped = split_local_agent(_load(local_agent))
    if codex:
        docs["codex"] = _load(codex)  # Codex는 접두어 없는 키 그대로 복사
    return docs, skipped


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--local-agent", type=Path, help="기존 local_agent 상태 파일")
    ap.add_argument("--codex", type=Path, help="기존 codex 수집기 상태 파일")
    ap.add_argument("--dest", type=Path, required=True, help="pc_collector 상태 폴더")
    ap.add_argument("--apply", action="store_true", help="실제로 쓴다(없으면 미리보기)")
    ap.add_argument("--force", action="store_true", help="대상 파일이 있어도 백업 후 덮어씀")
    args = ap.parse_args(argv)

    if not args.local_agent and not args.codex:
        ap.error("--local-agent 또는 --codex 중 하나는 필요하다")
    for p in (args.local_agent, args.codex):
        if p and not p.is_file():
            raise SystemExit(f"원본 상태 파일이 없다: {p}")

    docs, skipped = build(args.local_agent, args.codex)
    sidecars: dict[str, str] = {}
    if args.local_agent:
        side = args.local_agent.with_name(f"{args.local_agent.stem}_local.json")
        if side.is_file():
            sidecars["local_agent_local.json"] = side.read_text(encoding="utf-8")
    mode = "APPLY" if args.apply else "DRY-RUN(쓰지 않음)"
    print(f"[{mode}] 대상 폴더: {args.dest}")
    conflicts = []
    for name, doc in docs.items():
        target = args.dest / f"{name}.json"
        exists = target.exists()
        if exists:
            conflicts.append(target)
        print(f"  {name}.json: 세션 {len(doc['sessions'])}개" + (" (대상 파일 이미 있음)" if exists else ""))
    for name in sidecars:
        t = args.dest / name
        print(f"  {name}: 실행 추적 상태" + (" (대상 파일 이미 있음)" if t.exists() else ""))
        if t.exists():
            conflicts.append(t)
    if skipped:
        print(f"  건너뜀(Devin 보류·codex: 접두어): {len(skipped)}개")
    if conflicts and not args.force:
        print("거부: 대상 파일이 이미 있다. 덮어쓰려면 --force.", file=sys.stderr)
        return 2
    if not args.apply:
        return 0

    args.dest.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%dT%H%M%S")
    for name, doc in docs.items():
        target = args.dest / f"{name}.json"
        if target.exists():
            target.rename(target.with_name(f"{target.name}.bak-{stamp}"))
        tmp = target.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
        tmp.replace(target)
    for name, text in sidecars.items():
        target = args.dest / name
        if target.exists():
            target.rename(target.with_name(f"{target.name}.bak-{stamp}"))
        target.write_text(text, encoding="utf-8")
    print("완료. 수집기가 꺼져 있는 상태에서 옮겨야 한다(실행 중이면 덮어써짐).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
