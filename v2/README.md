# AgentCenter v2 (collector-fed dashboard)

로컬 수집기가 `/api/v1`로 전달한 데이터를 그대로 보여주는 **빌드 없는 정적 대시보드**.
FastAPI가 `/v2`에 마운트한다(`src/agentcenter/api/app.py`).

```
v2/
├── index.html   # 레이아웃 (js/app.js를 module로 로드)
├── js/
│   ├── app.js       # 진입점 — 폴링·인증 상태·패널 오케스트레이션
│   ├── api.js       # fetch 경계 (401/403 구분)
│   ├── constants.js # 폴링 주기·활성 상태
│   ├── format.js    # 라벨/이스케이프/시각·숫자 포맷 (DOM 없음)
│   └── render.js    # 패널별 DOM 렌더
└── styles.css   # 다크 테마
```

## 표시 데이터 (모두 수집기 유래)

| 패널 | API | 수집기 경로 |
|---|---|---|
| 수집기 상태 | `/machines`, `/machines/{id}` | heartbeat + `POST /connectors/self/status` |
| 에이전트 | `/agents` | 이벤트 투영 + 연결 상태 |
| 실행 | `/runs` | `events/batch` (session/run 상태) |
| 스킬 인벤토리 | `/skills` | `POST /connectors/self/skills/sync` |
| 최근 이벤트 | `/events` | `events/batch` |

## 실행

```bash
uv run uvicorn agentcenter.api.app:app --port 8000
open http://127.0.0.1:8000/v2/
```

- OIDC 로그인 세션이 필요하다. 미로그인 시 401을 감지해 로그인 링크를 표시하고 폴링을 멈춘다.
- 15초마다 자동 갱신하며, 탭이 숨겨지면 폴링을 건너뛴다.

## 의도적으로 하지 않은 것

- 빌드 도구/프레임워크 없음 — 수집기 연동 확인용 경량 뷰.
- 인라인 편집·승인 등 쓰기 기능 없음(읽기 전용).
