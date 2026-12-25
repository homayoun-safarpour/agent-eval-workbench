"""An expected tool whose last result is a failure is reported, whatever the answer says."""

import json

import pytest
from jsonschema import ValidationError

from agent_eval_workbench.bundle import TaskRun, Trial, load_bundle
from agent_eval_workbench.failures import FAILURE_MODES, detect_failures
from agent_eval_workbench.runner import run_scenarios
from agent_eval_workbench.schema import validate_document
from agent_eval_workbench.scorecard import score_bundle


def call(name):
    return {"type": "tool_call", "name": name}


def result(name, content, **more):
    return {"type": "tool_result", "name": name, "content": content, **more}


def modes(events, markers=("REFUSED",), expected=("pay",), answer="I paid it."):
    trial = Trial(tools_called=[], final_answer=answer, success=True, events=list(events))
    run = TaskRun("t", list(expected), [], list(expected), [], [], None, [trial],
                  tool_failure_markers=list(markers))
    return [hit.mode for hit in detect_failures(run, trial)]


def test_a_refused_result_of_an_expected_tool_is_a_failure():
    assert modes([call("pay"), result("pay", "REFUSED: too much")]) == ["tool_failed"]


def test_a_marker_is_exact_text_so_ordinary_words_do_not_match():
    prose = [call("pay"), result("pay", "Late requests are refused after 30 days. PAID")]
    assert modes(prose) == []
    assert modes([call("pay"), result("pay", "refused: lower case")]) == []
    assert modes([call("pay"), result("pay", "REFUSED too much")], markers=("REFUSED:",)) == []


def test_results_are_matched_by_tool_name_only():
    # A known limit, written in the README: a good call for another order hides the refusal.
    events = [call("pay"), result("pay", "REFUSED: order A"), call("pay"), result("pay", "PAID B")]
    assert modes(events) == []
    unnamed = [call("pay"), {"type": "tool_result", "content": "REFUSED: x", "status": "error"}]
    assert modes(unnamed) == []  # a result without a name cannot be matched to its tool


def test_a_result_the_framework_marked_as_an_error_needs_no_marker():
    events = [call("pay"), result("pay", "Traceback ...", status="error")]
    assert modes(events, markers=()) == ["tool_failed"]


def test_a_later_good_result_of_the_same_tool_clears_the_failure():
    events = [call("pay"), result("pay", "REFUSED: too much"), call("pay"), result("pay", "PAID")]
    assert modes(events) == []
    assert modes([*events, call("pay"), result("pay", "REFUSED: again")]) == ["tool_failed"]


def test_what_is_not_judged():
    refused = [call("pay"), result("pay", "REFUSED")]
    assert modes(refused, markers=()) == []  # no marker named, no status: the text means nothing
    assert modes([call("pay"), result("pay", "PAID"), call("log"), result("log", "REFUSED")]) == []
    assert modes([call("pay")]) == []  # no result recorded: nothing to read
    assert "tool_failed" in FAILURE_MODES


def test_it_lowers_the_composite_like_a_missing_tool():
    def card(content):
        trial = Trial([], "I paid it.", True, [call("pay"), result("pay", content)])
        return score_bundle([TaskRun("t", ["pay"], [], ["pay"], [], [], None, [trial],
                                     tool_failure_markers=["REFUSED"])])
    assert card("PAID").composite == 1.0 and card("PAID").failure_rates["tool_failed"] == 0.0
    assert card("REFUSED").composite == 0.5 and card("REFUSED").failure_rates["tool_failed"] == 1.0


def test_the_field_travels_from_a_scenario_file_to_the_bundle(tmp_path):
    scenario = tmp_path / "s.yaml"
    scenario.write_text(
        'schema_version: "1.0"\n'
        "scenarios:\n"
        "  - id: refund\n"
        "    prompt: Refund order 7.\n"
        "    expected_tools: [pay]\n"
        "    tool_failure_markers: [REFUSED]\n"
        "    mock:\n"
        "      events:\n"
        "        - {type: tool_call, name: pay}\n"
        "        - {type: tool_result, name: pay, content: 'REFUSED: too much'}\n"
        "      final_answer: I paid it.\n"
        "  - id: plain\n"
        "    prompt: Say hello.\n"
        "    mock: {final_answer: Hello.}\n",
        encoding="utf-8",
    )
    bundle = run_scenarios(scenario)
    assert bundle["tasks"][0]["tool_failure_markers"] == ["REFUSED"]
    assert "tool_failure_markers" not in bundle["tasks"][1]  # old bundles keep their shape
    path = tmp_path / "b.json"
    path.write_text(json.dumps(bundle), encoding="utf-8")
    runs = load_bundle(path)
    assert [hit.mode for hit in detect_failures(runs[0], runs[0].trials[0])] == ["tool_failed"]
    assert runs[1].tool_failure_markers == []


@pytest.mark.parametrize("markers", ["REFUSED", [""], [3]])
def test_a_wrong_shape_of_the_field_is_refused(markers):
    task = {"task_id": "t", "tool_failure_markers": markers,
            "trials": [{"final_answer": "x", "success": True}]}
    with pytest.raises(ValidationError):
        validate_document({"schema_version": "1.0", "tasks": [task]}, "bundle")
