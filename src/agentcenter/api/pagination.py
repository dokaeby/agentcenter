"""Cursor-based (keyset) pagination helpers — jobMate pagination.py 이식.

목록 API 공통 표준: `?cursor=<opaque>&limit=<n>` 요청, 응답에 `next_cursor`.
커서는 (정렬키 컬럼..., id) 복합 키를 JSON→base64url로 인코딩한 불투명
문자열이다 — 값 자체는 SQL에 들어가지 않고 store 계층이 `?` 파라미터
바인딩으로 비교하므로 인젝션 위험이 없다.

응답 shape 규칙(06_API §1):
- `{items: [...]}` 형태의 엔드포인트는 `next_cursor` 필드를 추가한다.
- 배열을 그대로 반환하는 엔드포인트는 바디 shape 유지를 위해
  `X-Next-Cursor` 응답 헤더로 커서를 전달한다.
"""

from __future__ import annotations

import base64
import json
from collections.abc import Callable, Sequence

# 비정상 대형 커서/비정상 파트로 인한 디코드 비용·메모리 남용 방지.
_MAX_CURSOR_LEN = 4096
_MAX_PART_LEN = 512
_MAX_PARTS = 8


def cursor_encode(*parts: str) -> str:
    """keyset 커서 인코딩 — 정렬키 값 + id 복합 키의 불투명 문자열.

    parts는 store의 ORDER BY 컬럼 순서와 동일하게 넘긴다
    (예: DESC 목록은 (created_at, id), 3키 목록은 (ts, updated_at, id)).
    빈 문자열 파트도 허용 — NULL 정렬키를 ''로 정규화한 경우에 사용한다."""
    payload = json.dumps([str(p) for p in parts], ensure_ascii=False, separators=(",", ":"))
    return base64.urlsafe_b64encode(payload.encode("utf-8")).decode("ascii").rstrip("=")


def cursor_decode(cursor: str, *, parts: int) -> tuple[str, ...] | None:
    """cursor_decode — `parts`개 문자열 튜플로 복원. 형식이 아니면 None.

    라우터는 None이면 422로 변환한다. 아리티(개수)가 다르거나 문자열이
    아닌 파트가 있으면 None — store까지 전달되지 않는다."""
    if not cursor or len(cursor) > _MAX_CURSOR_LEN or parts < 1 or parts > _MAX_PARTS:
        return None
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        raw = base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8")
        arr = json.loads(raw)
    except Exception:
        return None
    if not isinstance(arr, list) or len(arr) != parts:
        return None
    if not all(isinstance(p, str) and len(p) <= _MAX_PART_LEN for p in arr):
        return None
    return tuple(arr)


def next_cursor[T](rows: Sequence[T], size: int, key: Callable[[T], tuple[str, ...]]) -> str | None:
    """페이지 조회 결과(+1 peek 행 포함 가능)에서 다음 페이지 커서 계산.

    rows는 `size + 1`개까지 fetch된 상태를 가정한다: len(rows) > size이면
    다음 페이지가 존재하며, 페이지 마지막 행(rows[size-1])의 키로 커서를
    만든다. has_more가 없거나 size가 유효하지 않으면 None.
    """
    if size < 1 or len(rows) <= size:
        return None
    return cursor_encode(*key(rows[size - 1]))
