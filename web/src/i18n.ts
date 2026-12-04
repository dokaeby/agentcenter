/** 표시 언어(ko/en) — 시간 표기 등 로케일 의존 포맷의 단일 기준.
 *
 * App이 useState로 구독해 토글 시 전체를 리렌더하고, 순수 함수
 * (fmtTime/model 집계)는 getLang()으로 현재값을 읽는다. 저장은
 * localStorage — 서버 프로필 없이 브라우저별 선호를 유지한다.
 */
export type Lang = "ko" | "en";

const KEY = "agentcenter-lang";
let current: Lang = "ko";

try {
  const saved = window.localStorage.getItem(KEY);
  if (saved === "ko" || saved === "en") current = saved;
} catch {
  // localStorage 접근 불가(프라이빗 모드 등) — 기본값 유지
}

export function getLang(): Lang {
  return current;
}

export function setLang(lang: Lang): void {
  current = lang;
  try {
    window.localStorage.setItem(KEY, lang);
  } catch {
    // 저장 실패해도 이번 세션 표시는 유지
  }
}

/** toLocaleString 계열에 넘길 BCP-47 태그. */
export function localeTag(): string {
  return current === "en" ? "en-US" : "ko-KR";
}
