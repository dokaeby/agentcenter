/** 스킬 주제 분류 — name+description 키워드 규칙.
 *  workmateboard v2/features/skills/topics.ts 이식(verbatim). */

/* ---------------- 주제 분류 ---------------- */

interface TopicDef {
  key: string;
  ko: string;
  en: string;
  /** 소문자 substring 매칭 키워드 (name + description 대상) */
  kw: string[];
}

export const TOPICS: TopicDef[] = [
  {
    key: "security",
    ko: "보안",
    en: "Security",
    kw: ["보안", "취약점", "security", "pentest", "redteam", "red-team", "red team", "burp", "bugcrowd", "hunt", "owasp", "cve", "exploit", "apk", "android"],
  },
  {
    key: "spec",
    ko: "스펙",
    en: "Spec Kit",
    kw: ["speckit", "spec-kit", "specify", "spec kit"],
  },
  {
    key: "cloud",
    ko: "클라우드",
    en: "Cloud",
    kw: ["cloud", "aws", "gcp", "azure", "vercel", "render", "deploy", "배포", "vps", "kubernetes", "k8s", "docker", "infra", "terraform", "iam"],
  },
  {
    key: "web",
    ko: "웹",
    en: "Web",
    kw: ["웹", "web", "frontend", "프론트", "ui/ux", "ux", "디자인", "design", "css", "tailwind", "react", "html", "웹사이트"],
  },
  {
    key: "writing",
    ko: "글쓰기",
    en: "Writing",
    kw: ["글쓰기", "article", "beautiful", "report", "essay", "writing", "번역", "블로그", "리포트"],
  },
  {
    key: "automation",
    ko: "자동화",
    en: "Automation",
    kw: ["자동화", "routine", "cron", "schedule", "스케줄", "automate", "workflow"],
  },
  {
    key: "data",
    ko: "데이터",
    en: "Data",
    kw: ["데이터", "data", "분석", "chart", "그래프", "visualization", "metric", "sql"],
  },
  {
    key: "mobile",
    ko: "모바일",
    en: "Mobile",
    kw: ["android", "apk", "ios", "mobile", "adb", "emulator", "모바일"],
  },
  {
    key: "devtools",
    ko: "개발도구",
    en: "DevTools",
    // "cli"/"test" 단독은 paperclip·latest 등에 오탐 — 구체 키워드만 사용
    kw: ["git", "github", "debug", "디버그", "command line", "terminal", "터미널", "lint", "빌드", "개발도구", "vscode", "code review", "pytest", "unittest"],
  },
  {
    key: "agent",
    ko: "에이전트",
    en: "Agent",
    kw: ["에이전트", "agent", "paperclip", "coding", "assistant", "어시스턴트"],
  },
];

export const OTHER_TOPIC = "other";
export const TOPIC_COUNT = TOPICS.length + 1; // + other

/** name + description의 키워드 규칙으로 주제를 분류. 첫 매칭 우선, 없으면 "other".
 *  짧은 ASCII 키워드(≤4자)는 단어 경계 매칭 — "git"이 digital/legitimate에 오탐하지 않도록. */
export function classifyTopic(name: string, description?: string): string {
  const text = `${name} ${(description || "").slice(0, 300)}`.toLowerCase();
  const bounded = new Map<string, RegExp>();
  const isBoundaryKw = (k: string) => /^[a-z0-9]{1,4}$/.test(k);
  const match = (k: string): boolean => {
    if (!isBoundaryKw(k)) return text.includes(k);
    let re = bounded.get(k);
    if (!re) {
      re = new RegExp(`(^|[^a-z0-9])${k.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}([^a-z0-9]|$)`);
      bounded.set(k, re);
    }
    return re.test(text);
  };
  for (const tp of TOPICS) {
    if (tp.kw.some(match)) return tp.key;
  }
  return OTHER_TOPIC;
}
