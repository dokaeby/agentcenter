import type { SkillOpRecord } from "../features/skills/api";

// Imported only behind import.meta.env.DEV. Never an API fallback.
export const trashPreviewItems: SkillOpRecord[] = [
  ["문서 요약 도우미", "회의록과 프로젝트 문서를 간단하게 정리하는 임시 카드입니다."],
  ["코드 리뷰 체크리스트", "변경 사항의 가독성·오류 처리·테스트 항목을 확인하는 미리보기입니다."],
  ["긴 이름의 스킬 카드와 여러 줄 설명 배치 확인용", "내용이 길어져도 제목과 설명이 자연스럽게 줄바꿈되고 오른쪽 복구·삭제 버튼이 겹치지 않는지 확인하기 위한 임시 데이터입니다."],
].map(([name, description], index) => ({
  id: `preview-${index}`, op: "uninstall", status: "done", machine_id: "preview-device",
  created_at: "2026-12-10T03:00:00Z", payload: { name, description, source_id: "preview-source" },
  result: { trashed: `preview-${index}`, backup_id: String(index + 1).repeat(32) },
}));
