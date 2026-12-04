/** 표시 언어(ko/en) — UI 문자열·시간 표기 로케일의 단일 기준.
 *
 * App이 useState로 구독해 토글 시 전체를 리렌더하고, 순수 함수
 * (fmtTime/model 집계/라벨 맵)는 getLang()/t()로 현재값을 읽는다.
 * 저장은 localStorage — 서버 프로필 없이 브라우저별 선호를 유지한다.
 *
 * 사전은 ./ko.ts(기준)와 ./en.ts — 키는 ko.ts를 기준으로 parity를 맞춘다.
 * labelMap()은 Record형 라벨 맵을 getter로 만들어 접근 시점에 t()를
 * 호출하게 한다 — 모듈 로드 시점에 언어가 굳지 않고 토글에 반응한다.
 */
import { ko } from "./ko";
import { en } from "./en";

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

const dicts: Record<Lang, Record<string, string>> = { ko, en };

/** UI 문자열 조회 — {var} 플레이스홀더를 vars로 치환한다.
 *  en에 키가 없으면 ko로, ko에도 없으면 키 자체를 반환한다. */
export function t(key: string, vars?: Record<string, string | number>): string {
  let s = dicts[current][key] ?? dicts.ko[key] ?? key;
  if (vars) {
    for (const [name, value] of Object.entries(vars)) {
      s = s.replaceAll(`{${name}}`, String(value));
    }
  }
  return s;
}

/** 상태값 → 표시 라벨 Record를 만든다. 각 프로퍼티는 getter라
 *  접근 시점의 언어로 t()를 평가한다(렌더 중 접근 → 토글에 반응).
 *  미등록 키는 undefined — 호출부의 `?? raw` 폴백이 그대로 동작한다. */
export function labelMap<K extends string>(
  keys: readonly K[],
  prefix: string,
): Record<K, string> {
  const map = {} as Record<K, string>;
  for (const key of keys) {
    Object.defineProperty(map, key, {
      enumerable: true,
      configurable: true,
      get: () => t(`${prefix}.${key}`),
    });
  }
  return map;
}
