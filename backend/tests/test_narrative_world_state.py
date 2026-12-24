from dataclasses import astuple

import pytest

from app.services.narrative_world_state import (
    ProjectionBudget,
    decide_story_director,
    dialogue_eligibility,
    normalize_dialogue_context,
    normalize_dialogue_result,
    normalize_world_proposal,
    normalize_world_proposals,
    normalize_world_state,
)


def test_empty_world_state_is_safe_and_bounded():
    state = normalize_world_state({})
    assert state.actors == ()
    assert decide_story_director(state).action_budget == 0


def test_world_state_limits_multi_actor_data_and_preserves_belief_stance():
    state = normalize_world_state({
        "turn": 7,
        "tension": 0.8,
        "actors": [
            {"name": "甲", "available": True, "needs": [{"name": "安全", "urgency": 0.9}],
             "goals": [{"goal": "护送乙", "priority": 0.8}],
             "beliefs": [{"fact_id": "f1", "claim": "门后有敌人", "stance": "misbelieves"}]},
            {"name": "乙", "available": False, "needs": [{"name": "饥饿", "urgency": 1.0}]},
            {"name": "丙", "available": True, "needs": [{"name": "休息", "urgency": 0.2}]},
        ],
    }, budget=ProjectionBudget(max_actors=2, max_needs_per_actor=1))
    assert [actor.name for actor in state.actors] == ["甲", "丙"]
    assert state.actors[0].beliefs[0].stance == "misbelieves"
    assert len(state.actors[0].needs) == 1


def test_zero_limits_drop_even_the_first_record_without_dropping_cooldowns():
    actor = {
        "name": "甲", "needs": [{"name": "休息"}], "goals": [{"text": "回家"}],
        "relations": [{"target": "乙"}], "memories": [{"summary": "旧事"}],
        "beliefs": [{"fact_id": "f", "claim": "门锁了", "stance": "knows"}],
        "cooldown_keys": ["guard"],
    }
    raw = {"actors": [actor], "incidents": [{"id": "bell", "source": "E1"}], "history": ["旧事"]}
    assert not normalize_world_state(raw, budget=ProjectionBudget(max_actors=0)).actors
    state = normalize_world_state(raw, budget=ProjectionBudget(
        max_needs_per_actor=0, max_goals_per_actor=0, max_relations_per_actor=0,
        max_beliefs_per_actor=0, max_memories_per_actor=0, max_incidents=0, max_history_items=0,
    ))
    first = state.actors[0]
    assert not any((first.needs, first.goals, first.relations, first.beliefs, first.memories,
                    state.incidents, state.history))
    assert decide_story_director(state, cooldown_keys=["guard"]).action_budget == 0


@pytest.mark.parametrize("limit", [0, 1, 8, 30, 60])
def test_shared_text_budget_includes_nested_values_and_never_shortens_identifiers(limit):
    def width(value):
        if isinstance(value, tuple):
            return sum(width(item) for item in value)
        return len(value) if isinstance(value, str) else 0

    raw = {
        "location": "南城", "scene": "停电", "history": ["旧事" * 20],
        "actors": [{"name": "李青", "cooldown_keys": ["a"], "goals": [{"text": "寻找同伴"}]}],
        "incidents": [{"id": "blackout", "source": "E1", "eligible_actors": ["李青"]}],
        "facts": [{"id": "gate", "subject": "大门", "predicate": "方向", "object": "向南"}],
    }
    state = normalize_world_state(raw, budget=ProjectionBudget(max_text_chars=limit))
    assert width(astuple(state)) <= limit
    if limit >= 8:
        assert state.actors[0].name == "李青" and state.actors[0].cooldown_keys == ("a",)
    assert all(row.incident_id == "blackout" and row.eligible_actors == ("李青",)
               for row in state.incidents)


def test_fact_turn_interval_matches_real_store_and_has_independent_limit(tmp_path):
    from app.services import temporal_fact_store as store

    def record(turn, direction, supersedes_id=None):
        return store.record(
            str(tmp_path), "story", subject="门", predicate="朝向", object_=direction,
            valid_from_turn=turn, evidence="图纸", source="user", supersedes_id=supersedes_id,
        )

    old = record(2, "向南")
    record(5, "向西", old["id"])
    store.seal_from_turn(str(tmp_path), "story", turn=7)
    rows = store.timeline(str(tmp_path), "story")
    for turn in (1, 2, 4, 5, 7):
        state = normalize_world_state({"turn": turn, "facts": rows}, budget=ProjectionBudget(
            max_incidents=0, max_facts=1,
        ))
        assert [f.fact_id for f in state.facts] == [
            r["id"] for r in store.as_of(str(tmp_path), "story", turn)
        ]
    assert not normalize_world_state({"turn": 2, "facts": rows}, budget=ProjectionBudget(max_facts=0)).facts


def test_actor_beliefs_are_local_and_visible_at_this_turn_only():
    fact = {"fact_id": "gate", "claim": "门开着", "stance": "misbelieves"}
    state = normalize_world_state({"turn": 3, "actors": [{"name": "甲", "beliefs": [
        {**fact, "character": "乙"}, {**fact, "witnessed_at": 4}, {**fact, "witnessed_at": -1},
        {**fact, "witnessed_at": 3},
    ]}]}, budget=ProjectionBudget(max_beliefs_per_actor=1))
    assert [(b.character, b.witnessed_at, b.stance) for b in state.actors[0].beliefs] == [
        ("甲", 3, "misbelieves"),
    ]
    assert state.facts == ()


def test_rank_before_cropping_preserves_urgent_actor_and_recent_memories():
    state = normalize_world_state({"turn": 5, "actors": [
        {"name": "甲"},
        {"name": "乙", "available": "false", "needs": [{"name": "求援", "urgency": 1}]},
        {"name": "丙", "needs": [{"name": "钱"}, {"name": "水", "urgency": .9}],
         "goals": [{"text": "旧事"}, {"text": "取水", "priority": .8}],
         "memories": [{"summary": "旧事", "turn": 1}, {"summary": "新事", "turn": 5},
                      {"summary": "未来", "turn": 6}, {"summary": "约定", "turn": 2, "permanent": True}]},
    ], "history": ["旧的", "新的"]}, budget=ProjectionBudget(
        max_actors=1, max_needs_per_actor=1, max_goals_per_actor=1, max_memories_per_actor=2,
        max_history_items=1,
    ))
    actor = state.actors[0]
    assert (actor.name, actor.needs[0].name, actor.goals[0].text) == ("丙", "水", "取水")
    assert [m.summary for m in actor.memories] == ["约定", "新事"]
    assert state.history == ("新的",)


def test_expired_goal_does_not_affect_actor_priority():
    state = normalize_world_state({"turn": 7, "actors": [{
        "name": "甲", "available": True, "needs": [{"name": "普通", "urgency": .1}],
        "goals": [{"text": "已过期", "priority": 1.0, "deadline_turn": 2}],
    }, {"name": "乙", "available": True, "needs": [{"name": "紧急", "urgency": .5}]}]})
    assert state.actors[0].goals == ()
    assert decide_story_director(state, max_actions=1).eligible_actors == ("乙",)


def test_story_director_keeps_all_cutoff_ties_but_batch_budget_stays_one():
    state = normalize_world_state({
        "actors": [
            {"name": "甲", "needs": [{"name": "目标", "urgency": 0.6}]},
            {"name": "乙", "needs": [{"name": "目标", "urgency": 0.6}]},
        ],
    })

    first = decide_story_director(state, max_actions=1)
    second = decide_story_director(state, max_actions=1)
    assert set(first.eligible_actors) == {"甲", "乙"}
    assert first.eligible_actors == second.eligible_actors
    assert first.action_budget == 1

    accepted = normalize_world_proposals(
        [{"kind": "npc", "actor": "甲", "intent": "甲的实际提案", "basis": "本轮情节"}],
        decision=first,
    )
    assert [proposal.actor for proposal in accepted] == ["甲"]
    one = normalize_world_proposals(
        [
            {"kind": "npc", "actor": "乙", "intent": "乙的提案", "basis": "本轮情节"},
            {"kind": "npc", "actor": "甲", "intent": "甲的提案", "basis": "本轮情节"},
        ],
        decision=first,
    )
    assert len(one) == 1


def test_story_director_blocks_unavailable_and_cooldown_and_recovery_incidents():
    state = normalize_world_state({
        "tension": 0.8, "recovery": 0.9,
        "actors": [
            {"name": "甲", "available": True, "needs": [{"name": "安全", "urgency": 1}]},
            {"name": "乙", "available": False},
            {"name": "丙", "available": True, "cooldown_keys": ["guard"]},
        ],
        "incidents": [
            {"id": "raid", "source": "E1", "cooldown_key": "raid", "eligible_actors": ["甲"]},
        ],
    })
    decision = decide_story_director(state, cooldown_keys=["guard"], max_actions=2)
    assert decision.eligible_actors == ("甲",)
    assert ("乙", "unavailable") in decision.blocked_actors
    assert ("丙", "cooldown") in decision.blocked_actors
    assert decision.recovery_window is True
    assert decision.incident_budget == 0
    assert ("raid", "recovery_window") in decision.blocked_incidents


def test_events_disabled_forces_zero_incident_budget_even_with_evidence():
    state = normalize_world_state({
        "tension": .9, "recovery": 0,
        "actors": [{"name": "甲", "available": True, "cooldown_keys": []}],
        "incidents": [{"id": "raid", "source": "E1", "eligible_actors": ["甲"]}],
    })
    decision = decide_story_director(state, events_enabled=False)
    assert decision.incident_budget == 0
    assert decision.eligible_incidents == ()
    assert ("raid", "events_disabled") in decision.blocked_incidents


def test_world_proposal_requires_evidence_actor_budget_and_event_source():
    state = normalize_world_state({"actors": [{"name": "甲", "available": True}]})
    decision = decide_story_director(state, max_actions=1)
    assert normalize_world_proposal(
        {"kind": "npc", "actor": "甲", "intent": "敲门", "basis": "她想确认门后情况"},
        decision=decision,
    ) is not None
    assert normalize_world_proposal(
        {"kind": "npc", "actor": "乙", "intent": "离开", "basis": "无"},
        decision=decision,
    ) is None
    assert normalize_world_proposal(
        {"kind": "event", "actor": "甲", "who": "甲", "intent": "登门", "source": "E9", "basis": "书中记录"},
        decision=decision, allowed_event_sources=["E1"],
    ) is None


def _event_decision(*, recovery=0, cooldown=(), limit=1, second_source="E2"):
    state = normalize_world_state({
        "tension": .9, "recovery": recovery,
        "actors": [{"name": "甲"}, {"name": "乙"}],
        "incidents": [
            {"id": "bell", "source": "E1", "eligible_actors": ["甲"], "cooldown_key": "rings"},
            {"id": "knock", "source": second_source, "eligible_actors": ["甲", "乙"]},
        ],
    })
    return decide_story_director(state, max_actions=2, max_incidents=limit, cooldown_keys=cooldown)


def _event(decision, **changes):
    proposal = {
        "kind": "event", "who": "甲", "intent": "鸣钟", "source": "E1", "basis": "章程",
        **changes,
    }
    return normalize_world_proposal(proposal, decision=decision, allowed_event_sources=["E1", "E2"])


def test_event_validates_selected_id_source_actor_and_cooldown_together():
    decision = _event_decision()
    event = _event(decision)
    assert event and event.incident_id == "bell" and event.actor == event.who == "甲"
    assert event.cooldown_key == "rings"
    assert _event(decision, incident_id="bell") == event
    assert _event(decision, actor="乙") is None
    assert _event(decision, actor="乙", who="乙") is None
    assert _event(decision, incident_id="knock") is None
    assert _event(decision, source="E2") is None
    assert _event(decision, cooldown_key="different") is None
    assert _event(_event_decision(limit=0)) is None
    assert _event(_event_decision(recovery=.9)) is None
    assert _event(_event_decision(cooldown=("rings",))) is None
    assert _event(_event_decision(second_source="E1", limit=2)) is None
    assert _event(_event_decision(second_source="E1", limit=2), incident_id="bell") == event


def test_batch_proposals_deduplicate_npc_and_event_but_keep_user_action_independent():
    decision = _event_decision(limit=1)
    rows = [
        {"kind": "npc", "actor": "甲", "intent": "敲门", "basis": "目标"},
        {"kind": "npc", "actor": "甲", "intent": "离开", "basis": "目标"},
        {"kind": "event", "who": "甲", "intent": "鸣钟", "source": "E1", "basis": "章程"},
        {"kind": "event", "who": "甲", "intent": "再次鸣钟", "source": "E1", "basis": "章程"},
        {"kind": "user_action", "intent": "用户推门", "basis": "用户明确要求"},
    ]
    accepted = normalize_world_proposals(
        rows, decision=decision, allowed_event_sources=["E1", "E2"],
    )
    assert [(item.kind, item.intent) for item in accepted] == [
        ("npc", "敲门"), ("event", "鸣钟"), ("user_action", "用户推门"),
    ]


def test_user_action_is_retained_when_npc_budget_is_zero():
    state = normalize_world_state({"actors": [], "incidents": []})
    decision = decide_story_director(state, max_actions=0, max_incidents=0)
    accepted = normalize_world_proposals(
        [{"kind": "user_action", "intent": "推门", "basis": "用户明确要求"}],
        decision=decision,
    )
    assert len(accepted) == 1 and accepted[0].actor == "用户"


def test_event_budget_is_independent_from_npc_action_budget():
    decision = _event_decision(limit=1)
    decision = type(decision)(
        action_budget=0, incident_budget=decision.incident_budget,
        eligible_actors=(), selected_incidents=decision.selected_incidents,
        blocked_actors=decision.blocked_actors, blocked_incidents=decision.blocked_incidents,
        recovery_window=decision.recovery_window, active_cooldowns=decision.active_cooldowns,
    )
    accepted = normalize_world_proposals(
        [{"kind": "event", "who": "甲", "intent": "鸣钟", "source": "E1", "basis": "章程"}],
        decision=decision, allowed_event_sources=["E1"],
    )
    assert len(accepted) == 1 and accepted[0].kind == "event"


def test_invalid_inputs_never_become_names_cooldown_exemptions_or_nonfinite_scores():
    state = normalize_world_state({
        "turn": float("inf"), "tension": "nan", "recovery": object(),
        "actors": [{"name": True}, {"name": "甲"}, {"name": "乙", "available": "false"}],
        "incidents": [{"id": "e", "source": "E1", "eligible_actors": "乙"}],
    })
    assert state.turn == state.tension == state.recovery == 0
    assert state.incidents == ()
    decision = decide_story_director(state, max_actions=2, cooldown_keys=[None, 2, "knock"])
    assert decision.eligible_actors == ("甲",)
    proposal = {"actor": "甲", "intent": "敲门", "basis": "访客登记"}
    assert normalize_world_proposal({**proposal, "basis": []}, decision=decision) is None
    assert normalize_world_proposal({**proposal, "cooldown_key": "knock"}, decision=decision) is None
    user = normalize_world_proposal({**proposal, "kind": "user_action"}, decision=decision)
    assert user and user.actor == "用户"


def test_dialogue_context_keeps_two_belief_views_and_requires_shared_context():
    context = normalize_dialogue_context({
        "speaker": "甲", "recipient": "乙", "same_location": True,
        "speaker_available": True, "recipient_available": True,
        "speaker_beliefs": [{"fact_id": "door", "claim": "门锁着", "stance": "knows"}],
        "recipient_beliefs": [{"fact_id": "door", "claim": "门开着", "stance": "misbelieves"}],
        "events": ["昨夜争吵"],
    })
    assert context.speaker_beliefs[0].claim != context.recipient_beliefs[0].claim
    assert dialogue_eligibility(context).allowed is True
    blocked = normalize_dialogue_context({"speaker": "甲", "recipient": "乙"})
    assert dialogue_eligibility(blocked).reason == "availability_unknown"


def test_dialogue_rejects_same_participant_or_missing_availability_evidence():
    same = normalize_dialogue_context({
        "speaker": "甲", "recipient": "甲", "same_location": True,
        "speaker_available": True, "recipient_available": True, "trigger": "问候",
    })
    unknown = normalize_dialogue_context({
        "speaker": "甲", "recipient": "乙", "same_location": True, "trigger": "问候",
    })
    assert dialogue_eligibility(same).reason == "same_participant"
    assert dialogue_eligibility(unknown).reason == "availability_unknown"


def test_dialogue_filters_private_and_future_beliefs_and_keeps_structured_memories():
    fact = {"fact_id": "f", "claim": "画藏起来了", "stance": "conceals", "character": "甲"}
    raw = {
        "turn": 5, "speaker": "甲", "recipient": "乙", "same_location": "true",
        "speaker_available": True, "recipient_available": True,
        "speaker_beliefs": [fact, {**fact, "fact_id": "other", "character": "乙"}],
        "recipient_beliefs": [fact, {**fact, "character": "乙", "witnessed_at": 6}],
        "memories": [{"event_id": "m1", "summary": "约定", "turn": 2, "permanent": "false"},
                     {"event_id": "m2", "summary": "合作", "turn": 5}, "问候"],
        "cooldown_active": "false", "history": ["旧", "新"],
    }
    context = normalize_dialogue_context(raw, max_memories=2, max_history=1)
    assert [b.character for b in context.speaker_beliefs] == ["甲"]
    assert context.recipient_beliefs == ()
    assert [(m.event_id, m.summary, m.permanent) for m in context.memories] == [
        ("m2", "合作", False), ("m1", "约定", False),
    ]
    assert context.history == ("新",)
    assert dialogue_eligibility(context).allowed
    assert not dialogue_eligibility(normalize_dialogue_context({**raw, "same_location": "false"})).allowed
    assert not dialogue_eligibility(normalize_dialogue_context({**raw, "recipient_available": "0"})).allowed
    assert not dialogue_eligibility(normalize_dialogue_context(raw, max_memories=0)).allowed
    assert normalize_dialogue_context({"memories": ["问候"]}).memories[0].summary == "问候"


@pytest.mark.parametrize("reply", ["[NO_MESSAGE]", "no_message", "", None, {}, []])
def test_silence_has_no_writable_dialogue_side_effects(reply):
    result = normalize_dialogue_result({
        "reply": reply, "thought": "沉默", "relation_delta": 99,
        "memory_event": "共同守夜", "next_intent": "下次解释",
    })
    assert result.silent is True
    assert result.reply == result.memory_event == result.next_intent == ""
    assert result.relation_delta == 0
    assert normalize_dialogue_result({"reply": "[NO_MESSAGE]"}, max_chars=3).silent


@pytest.mark.parametrize(("delta", "expected"), [(99, 5), (-99, -5), (True, 0), ("NaN", 0), ("2.5", 2.5)])
def test_real_reply_has_bounded_relation_delta(delta, expected):
    result = normalize_dialogue_result({
        "reply": "谢谢你。", "relation_delta": delta, "memory_event": "守夜",
    })
    assert not result.silent and result.memory_event == "守夜"
    assert result.relation_delta == expected
