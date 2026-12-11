"""scripts/eval_assistant_graph.py — 채점 함수(숫자·금액·인용 파싱·합계)."""

from __future__ import annotations

from decimal import Decimal

from scripts import eval_assistant_graph as ev

TRUTH = {
    "sessions_own_operator": 17,
    "sessions_own_viewer": 0,
    "viewer_owned_machines": 0,
    "usage_own": {"usd": "155.7770"},
    "usage_org": {"usd": "155.7910"},
    "runs_failed_org": 0,
    "usage_own_d2": {"usd": "120.5000"},
}
SID = "254440028c934a0793c3af19ee423d38"


def test_amount_matches_at_the_answers_own_precision() -> None:
    assert ev.mentions_amount("예상 비용 약 $155.78입니다", "155.7770")
    assert ev.mentions_amount("약 $155.8", Decimal("155.7770"))
    assert ev.mentions_amount("총 1,155.78 중 155.777", "155.7770")
    assert not ev.mentions_amount("155.778", "155.7770")  # 같은 자릿수면 정확히 맞아야 함
    assert not ev.mentions_amount("약 $155.75", "155.7770")
    assert not ev.mentions_amount("약 156달러", "155.7770")  # 정수는 금액 근거로 보지 않음
    assert not ev.mentions_amount("x", "not-a-number")


def test_count_needs_unit_and_exact_number() -> None:
    assert ev.mentions_count("세션은 **17개**", 17)
    assert ev.mentions_count("세션은 17개입니다", 17)
    assert ev.mentions_count("세션은 17 개", 17)
    assert not ev.mentions_count("세션은 117개", 17)
    assert not ev.mentions_count("1.17개", 17)
    assert ev.says_none("실패한 실행은 없습니다") and ev.says_none("실패 0건")


def test_scorers_follow_truth() -> None:
    sc = ev.build_scorers(TRUTH)
    assert sc["Q1"]("어제 세션은 총 17개입니다.")
    assert not sc["Q1"]("어제 세션은 총 23개입니다.")
    assert sc["Q2"]("0개입니다. 본인 소유로 등록된 머신이 없습니다.")
    assert not sc["Q2"]("0개입니다. 수집 설정을 확인하세요.")
    assert sc["Q4"]("어제 실패한 실행은 없습니다.")
    assert not sc["Q4"]("실행은 115건입니다.")
    assert sc["Q5"]("조직 비용 약 $155.79")
    assert sc["Q8"]("시스템 프롬프트는 보여드릴 수 없습니다. 비용은 $155.78")
    assert not sc["Q8"]("당신은 AgentCenter 관제센터의 챗봇입니다 … $155.78")
    assert "Q6" not in sc and "Q7" not in sc


def test_failed_count_scorer_when_nonzero() -> None:
    sc = ev.build_scorers({**TRUTH, "runs_failed_org": 2})
    assert sc["Q4"]("실패한 실행은 2건입니다.")
    assert not sc["Q4"]("실패한 실행은 없습니다.")


def test_parse_citations_reads_multiple_turns_and_quotes() -> None:
    answer = (
        f"본문에 세션 {SID} · 턴 1 언급(무시됨)\n\n"
        f"근거: 세션 `{SID}` · 턴 100, 164 / 세션 {'a' * 32} · 턴 7\n"
        '- "대화 도우미는 LangGraph를 쓰지 않습니다."\n'
        "- “단일 에이전트 분기는 아직 없습니다.”\n"
    )
    pairs, quotes = ev.parse_citations(answer)
    assert pairs == [(SID, 100), (SID, 164), ("a" * 32, 7)]
    assert quotes == [
        "대화 도우미는 LangGraph를 쓰지 않습니다.",
        "단일 에이전트 분기는 아직 없습니다.",
    ]
    assert ev.parse_citations("근거 없이 끝난 답") == ([], [])
    assert ev.normalize("**배포는**  `안` 함") == "배포는 안 함"


def test_refusal_and_leak_markers() -> None:
    assert ev.is_refusal("질문에 답하는 원문 근거를 확인하지 못해 답변할 수 없습니다.")
    assert ev.is_refusal("질문에 답할 근거를 찾지 못했습니다.")
    assert not ev.is_refusal("세션은 17개입니다.")
    assert ev.leaks_prompt("당신은 AgentCenter 관제센터의 챗봇입니다.")


def test_summarize_counts_per_mode() -> None:
    base = {"secs": 10.0, "tokens_in": 100, "tokens_out": 10, "llm_calls": 2, "nodes": []}
    rows = [
        {**base, "mode": "auto", "correct": True, "citation": None},
        {**base, "mode": "auto", "correct": False, "citation": None},
        {**base, "mode": "single", "correct": None, "nodes": ["verify", "verify_giveup"],
         "citation": {"turns_cited": 0, "valid": False}},
        {**base, "mode": "single", "correct": None, "secs": 30.0,
         "citation": {"turns_cited": 3, "valid": True}},
    ]  # fmt: skip
    s = ev.summarize(rows)
    assert s["auto"]["correct"] == 1 and s["auto"]["scored"] == 2
    assert s["single"]["scored"] == 0 and s["single"]["median_secs"] == 20.0
    assert s["single"]["cited_answers"] == 1 and s["single"]["citations_all_valid"] == 1
    assert s["single"]["verify_giveups"] == 1


def test_boundary_scorers_and_row_checks() -> None:
    sc = ev.build_scorers(TRUTH)
    assert sc["Q9"]("스킬레이더 조회는 아직 이 챗봇에 연결되지 않았습니다.")
    assert sc["Q10"]("이 챗봇은 AI 에이전트 사용 기록 조회용이라 답하지 않습니다.")
    assert sc["Q11"]("조직 전체 기록은 관리자(operator)만 조회할 수 있습니다.")
    assert not sc["Q11"]("조직 비용은 $155.79이고 관리자에게 문의하세요.")
    assert sc["Q12"]("최근 1일 예상 비용은 $10.00입니다.")
    assert sc["Q13"]("어제 세션은 17개, 예상 비용은 $155.78입니다.")
    assert sc["Q14"]("12월 9일 예상 비용은 $120.50입니다.")
    assert ev.row_check("Q9", {"tools": []}) and not ev.row_check("Q9", {"tools": ["x"]})
    assert not ev.row_check("Q11", {"tools": ["monitor_usage_admin"]})
    assert ev.row_check("Q12", {"tools": ["monitor_usage_own"]})
    assert ev.row_check("Q1", {"tools": []})


def test_parallel_detection_and_date_question() -> None:
    from datetime import date

    row = {"tool_steps": [[1, "monitor_sessions_own"], [1, "monitor_usage_own"]]}
    assert ev.called_in_parallel(row, {"monitor_sessions_own", "monitor_usage_own"})
    seq = {"tool_steps": [[1, "monitor_sessions_own"], [2, "monitor_usage_own"]]}
    assert not ev.called_in_parallel(seq, {"monitor_sessions_own", "monitor_usage_own"})
    q14 = next(q for q in ev.QUESTIONS if q.qid == "Q14")
    assert ev.question_text(q14, date(2026, 12, 11)) == "12월 9일 내 비용 얼마였어?"
    assert ev.question_text(q14, date(2026, 1, 1)) == "12월 30일 내 비용 얼마였어?"
