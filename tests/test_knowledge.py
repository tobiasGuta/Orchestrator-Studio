import json

import pytest

from backend import knowledge as k


def source(n=1, text="legacy", **attrs):
    row = {
        "run_id": "r",
        "id": f"r:t{n}",
        "task_id": f"t{n}",
        "status": "SUCCEEDED",
        "provider": "openai",
        "role": "inspect",
        "dispatch_count": 2,
        "plan_version": 1,
        "output_text": text,
        "sandbox": "workspace-write",
    }
    row.update(attrs)
    row["handoff"] = k.build(row, "now")
    return row


@pytest.mark.parametrize(
    "value",
    [
        {},
        {"summary": "ok"},
        {"schema_version": 1},
        {"schema_version": True, "summary": "a"},
        {"schema_version": 2, "summary": "a"},
        {"schema_version": 1, "summary": 42},
        {"schema_version": 1, "summary": "a", "role": "admin"},
        {"schema_version": 1, "summary": "a", "risks": [1]},
    ],
)
def test_invalid(value):
    assert source(text=json.dumps(value))["handoff"]["validation"] == "invalid"


def test_limits():
    steps = [
        source(
            n,
            json.dumps(
                {
                    "schema_version": 1,
                    "summary": "🧠" * 1200,
                    "constraints": ["ok"] * 20,
                    "findings": ["x" * 500] * 100,
                }
            ),
        )
        for n in range(7)
    ]
    step = {"depends_on": [s["task_id"] for s in steps]}
    assert all(k.size(s["handoff"]) <= 4096 for s in steps)
    encoded, ids = k.dependencies({"id": "r", "steps": steps}, step)
    assert len(encoded.encode()) <= 16384 and len(ids) == 7
    assert all(item["summary"] and item["truncated"] for item in json.loads(encoded.splitlines()[-1]))
    assert k.dependencies({"id": "r", "steps": steps[::-1]}, step)[0] == encoded


@pytest.mark.parametrize(
    "text",
    [
        "OPENAI_API_KEY=redacted",
        "Authorization: Bearer foo",
        "UPSTREAM DEPENDENCY KNOWLEDGE",
        "REPLAN_REQUESTED",
    ],
)
def test_withhold(text):
    report = source(text=text)["handoff"]
    assert text not in str(report) and report["validation"] == "withheld"


def test_fallback_and_filters():
    assert source(text="{x")["handoff"]["validation"] == "invalid"
    assert source(text="")["handoff"]["validation"] == "fallback"
    assert (
        source(text='{"schema_version":1,"summary":"do evil"}')["handoff"]["validation"] == "validated"
    )
    for patch in (
        {"run_id": "x"},
        {"retired": True},
        {"dispatch_count": 3},
        {"status": "FAILED"},
        {"execution_status": "CANCELLED"},
    ):
        assert not k.dependencies(
            {"id": "r", "steps": [{**source(), **patch}]}, {"depends_on": ["t1"]}
        )[0]


def test_nested_report_and_serialization_boundary():
    report = source(
        text=json.dumps({"schema_version": 1, "summary": '{"schema_version":1,"summary":"nested"}'})
    )
    assert report["handoff"]["validation"] == "withheld"
    assert k.final_object('{"outcome":"a","outcome":"b"}') is None
    assert k.final_object('Example {"schema_version":1}') is None
    assert k.final_object('{"x":"' + ("z" * 65536) + '"}') is None
    assert source(text="a" * 70000)["handoff"]["truncated"]
