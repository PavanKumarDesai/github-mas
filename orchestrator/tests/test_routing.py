from mas.graph import route_after_qa, route_after_verifier


def test_qa_routes_to_verifier_on_approval():
    state = {"qa_result": {"verdict": "approved"}, "qa_retries": 0, "max_retries": 3, "total_steps": 3, "max_total_steps": 20}
    assert route_after_qa(state) == "verifier"


def test_qa_test_error_routes_back_to_qa_until_max_retries():
    state = {
        "qa_result": {"verdict": "rejected"},
        "qa_failure_kind": "test_error",
        "qa_test_fix_retries": 1,
        "qa_retries": 0,
        "max_retries": 3,
        "total_steps": 4,
        "max_total_steps": 20,
    }
    assert route_after_qa(state) == "qa"

    exhausted = {**state, "qa_test_fix_retries": 3}
    assert route_after_qa(exhausted) == "escalate_human"


def test_qa_routes_back_to_implementor_until_max_retries():
    state = {"qa_result": {"verdict": "rejected"}, "qa_retries": 2, "max_retries": 3, "total_steps": 5, "max_total_steps": 20}
    assert route_after_qa(state) == "implementor"

    exhausted = {**state, "qa_retries": 3}
    assert route_after_qa(exhausted) == "escalate_human"


def test_verifier_routes_to_publish_on_approval():
    state = {"verifier_result": {"verdict": "approved"}, "plan_retries": 0, "max_retries": 3, "total_steps": 4, "max_total_steps": 20}
    assert route_after_verifier(state) == "publish_pr"


def test_verifier_routes_back_to_planner_until_max_retries():
    state = {"verifier_result": {"verdict": "rejected"}, "plan_retries": 1, "max_retries": 3, "total_steps": 6, "max_total_steps": 20}
    assert route_after_verifier(state) == "planner"

    exhausted = {**state, "plan_retries": 3}
    assert route_after_verifier(exhausted) == "escalate_human"


def test_total_steps_safety_fuse_escalates():
    state = {"qa_result": {"verdict": "approved"}, "qa_retries": 0, "max_retries": 3, "total_steps": 20, "max_total_steps": 20}
    assert route_after_qa(state) == "escalate_human"
    assert route_after_verifier(state) == "escalate_human"
