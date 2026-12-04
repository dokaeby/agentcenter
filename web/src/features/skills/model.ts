import { t } from "../../i18n";
import type { Asset } from "./api";

/** SkillManager 순수 로직 — 카탈로그 행 표시값 결정. */

/** 테이블 행의 5개 셀 값(컬럼 순서: 스킬/제공자/버전/라이선스/설명). */
export function assetRow(asset: Asset): string[] {
  return [
    asset.name,
    asset.provider || "–",
    asset.latest_version?.source_ref || "–",
    asset.license || t("common.unknown"),
    asset.description_ko || "–",
  ];
}
