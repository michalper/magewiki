from decimal import Decimal
from types import SimpleNamespace

from app.agent.loop import Source, _collect_sources, _turn_cost


def _usage(prompt_tokens=100, completion_tokens=50) -> SimpleNamespace:
    return SimpleNamespace(prompt_tokens=prompt_tokens, completion_tokens=completion_tokens)


def test_turn_cost_uses_litellms_own_cost(monkeypatch):
    monkeypatch.setattr("app.analyzer.pricing.litellm.completion_cost", lambda **k: 0.0021)

    response = SimpleNamespace(usage=_usage())
    tokens_in, tokens_out, cost = _turn_cost(response, "anthropic/claude-haiku-5-5")

    assert (tokens_in, tokens_out) == (100, 50)
    assert cost == Decimal("0.0021")


def test_turn_cost_falls_back_when_litellm_raises(monkeypatch):
    def _raise(**k):
        raise RuntimeError("no pricing data")

    monkeypatch.setattr("app.analyzer.pricing.litellm.completion_cost", _raise)
    monkeypatch.setattr("app.analyzer.pricing.compute_cost_usd", lambda model, tin, tout: Decimal("0.0005"))

    response = SimpleNamespace(usage=_usage())
    _tin, _tout, cost = _turn_cost(response, "m")

    assert cost == Decimal("0.0005")


def test_turn_cost_respects_a_real_zero_cost_from_litellm(monkeypatch):
    """A legitimately reported cost of exactly 0 (free-tier/cached completion)
    must not be treated as "no cost info" and silently replaced with a
    recomputed, possibly nonzero cost -- found by a whole-project code
    review. Only a missing/negative value should fall back to the price
    table (covered by test_turn_cost_falls_back_when_litellm_raises above)."""
    monkeypatch.setattr("app.analyzer.pricing.litellm.completion_cost", lambda **k: 0)
    monkeypatch.setattr("app.analyzer.pricing.compute_cost_usd", lambda model, tin, tout: Decimal("0.0006"))

    response = SimpleNamespace(usage=_usage())
    _tin, _tout, cost = _turn_cost(response, "m")

    assert cost == Decimal(0)


def test_collect_sources_ignores_a_result_with_no_module_id():
    sources: dict[tuple, Source] = {}
    _collect_sources("search_modules", {}, {"results": [{"module_name": "No Id"}]}, sources)
    assert sources == {}


def test_collect_sources_search_modules():
    sources: dict[tuple, Source] = {}
    result = {"results": [{"module_id": 1, "module_name": "Vendor_A", "relative_path": "Foo.php"}]}
    _collect_sources("search_modules", {}, result, sources)
    assert sources == {(1, "Foo.php"): Source(module_id=1, module_name="Vendor_A", relative_path="Foo.php")}


def test_collect_sources_get_module_found():
    sources: dict[tuple, Source] = {}
    _collect_sources("get_module", {}, {"found": True, "module_id": 2, "name": "Vendor_B"}, sources)
    assert sources == {(2, None): Source(module_id=2, module_name="Vendor_B", relative_path=None)}


def test_collect_sources_get_module_not_found():
    sources: dict[tuple, Source] = {}
    _collect_sources("get_module", {}, {"found": False}, sources)
    assert sources == {}


def test_collect_sources_get_dependencies():
    sources: dict[tuple, Source] = {}
    args = {"module_id": 3}
    _collect_sources("get_dependencies", args, {"found": True, "module_name": "Vendor_C"}, sources)
    assert sources == {(3, None): Source(module_id=3, module_name="Vendor_C", relative_path=None)}


def test_collect_sources_find_by_event():
    sources: dict[tuple, Source] = {}
    result = {"results": [{"module_id": 4, "module_name": "Vendor_D"}]}
    _collect_sources("find_by_event", {}, result, sources)
    assert sources == {(4, None): Source(module_id=4, module_name="Vendor_D", relative_path=None)}


def test_collect_sources_find_by_fact():
    sources: dict[tuple, Source] = {}
    result = {"kind": "db_table", "results": [{"module_id": 5, "module_name": "Vendor_E"}], "truncated": False}
    _collect_sources("find_by_fact", {"kind": "db_table", "query": "x"}, result, sources)
    assert sources == {(5, None): Source(module_id=5, module_name="Vendor_E", relative_path=None)}


def test_collect_sources_find_by_class_covers_every_result_key():
    sources: dict[tuple, Source] = {}
    result = {
        "defined_in": [{"module_id": 1, "module_name": "A"}],
        "overridden_by": [{"module_id": 2, "module_name": "B"}],
        "plugins_targeting_it": [{"module_id": 3, "module_name": "C"}],
        "is_a_plugin_for": [{"module_id": 4, "module_name": "D"}],
        "injected_by": [{"module_id": 5, "module_name": "E"}],
    }
    _collect_sources("find_by_class", {}, result, sources)
    assert {k[0] for k in sources} == {1, 2, 3, 4, 5}


def test_collect_sources_recommend_module_cleanup_covers_both_lists():
    sources: dict[tuple, Source] = {}
    result = {
        "merge_candidates": [
            {"module_a_id": 1, "module_a_name": "A", "module_b_id": 2, "module_b_name": "B"}
        ],
        "deprecation_candidates": [{"module_id": 3, "name": "C"}],
    }
    _collect_sources("recommend_module_cleanup", {}, result, sources)
    assert {k[0] for k in sources} == {1, 2, 3}


def test_collect_sources_find_module_version_drift_covers_every_store():
    sources: dict[tuple, Source] = {}
    result = {
        "modules": [
            {
                "name": "Vendor_Module",
                "stores": [
                    {"module_id": 1, "repo_root": "/a"},
                    {"module_id": 2, "repo_root": "/b"},
                ],
            }
        ],
    }
    _collect_sources("find_module_version_drift", {}, result, sources)
    assert {k[0] for k in sources} == {1, 2}


def test_collect_sources_get_removal_impact_covers_target_and_impacted():
    sources: dict[tuple, Source] = {}
    result = {
        "found": True,
        "module_id": 1,
        "module_name": "Vendor_Target",
        "impacted_modules": [
            {"module_id": 2, "module_name": "Vendor_Dependent", "hop": 1, "relation": "sequence"}
        ],
        "direct_code_dependents": [{"module_id": 3, "module_name": "Vendor_CodeUser"}],
    }
    _collect_sources("get_removal_impact", {}, result, sources)
    assert {k[0] for k in sources} == {1, 2, 3}


def test_collect_sources_get_removal_impact_not_found():
    sources: dict[tuple, Source] = {}
    _collect_sources("get_removal_impact", {}, {"found": False}, sources)
    assert sources == {}


def test_collect_sources_unknown_tool_name_is_a_no_op():
    sources: dict[tuple, Source] = {}
    _collect_sources("some_future_tool", {}, {"anything": True}, sources)
    assert sources == {}


def test_collect_sources_module_level_tools_cite_the_module():
    for tool in ("get_module_findings", "get_module_history"):
        sources: dict = {}
        _collect_sources(tool, {"module_id": 7}, {"found": True, "module_name": "Vendor_G"}, sources)
        assert sources[(7, None)].module_name == "Vendor_G"


def test_collect_sources_dependency_graph_uses_the_center_label():
    sources: dict = {}
    _collect_sources("get_module_dependency_graph", {"module_id": 8}, {"found": True, "center_label": "Vendor_H"}, sources)
    assert sources[(8, None)].module_name == "Vendor_H"


def test_collect_sources_find_similar_modules_cites_the_module_and_each_match():
    sources: dict = {}
    result = {"found": True, "module_name": "Vendor_I", "similar": [{"module_id": 10, "name": "Vendor_J"}]}
    _collect_sources("find_similar_modules", {"module_id": 9}, result, sources)
    assert set(sources) == {(9, None), (10, None)}


def test_collect_sources_module_level_tool_not_found():
    sources: dict = {}
    _collect_sources("get_module_findings", {"module_id": 7}, {"found": False}, sources)
    assert sources == {}


def test_collect_sources_find_duplicate_module_pairs():
    sources: dict = {}
    pair = {"module_a_id": 11, "module_a_name": "Vendor_K", "module_b_id": 12, "module_b_name": "Vendor_L"}
    _collect_sources("find_duplicate_module_pairs", {}, {"pairs": [pair]}, sources)
    assert set(sources) == {(11, None), (12, None)}
