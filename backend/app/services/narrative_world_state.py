"""剧情世界状态的纯合同与确定性校验。

本模块只负责回合级只读投影、世界行动提案和谈话结果的规范化。
不读文件、不调用模型、不写持久状态。持久化属主仍是 character_state、
character_belief、narrative_store 和聊天快照。
"""
from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, is_dataclass, replace
from math import isfinite
from typing import Any, TypeVar

from app.services import character_belief

T = TypeVar("T")
PROPOSAL_KINDS = frozenset({"npc", "event", "user_action"})
MAX_RELATION_DELTA = 5.0


def _text(value: object, limit: int = 240) -> str:
    return value.strip()[:max(0, limit)] if isinstance(value, str) else ""


def _key(value: object, limit: int = 120) -> str:
    """身份、来源和冷却键不可截断后再拿去匹配。"""
    key = value.strip() if isinstance(value, str) else ""
    return key if len(key) <= limit else ""


def _flag(value: object) -> bool:
    if isinstance(value, str):
        return value.strip().casefold() in {"1", "true"}
    return value is True or (type(value) is int and value == 1)


def _number(value: object, *, default: float = 0.0,
            lower: float = -1e9, upper: float = 1e9) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return default
    try:
        number = float(value)
    except (ValueError, OverflowError):
        return default
    if not isfinite(number):
        return default
    return max(lower, min(upper, number))


def _integer(value: object, *, default: int = 0, lower: int = 0,
             upper: int = 10**9) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return default
    if isinstance(value, float) and not value.is_integer():
        return default
    try:
        number = int(value)
    except (ValueError, OverflowError):
        return default
    return max(lower, min(upper, number))


def _mapping(value: object) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _items(value: object) -> Sequence[Any]:
    return value if isinstance(value, (list, tuple)) else ()


def _history(raw: object, limit: int, width: int = 300) -> tuple[str, ...]:
    """按时间顺序返回最近的不同片段。"""
    recent = dict.fromkeys(text for row in reversed(_items(raw)) if (text := _text(row, width)))
    return tuple(reversed(tuple(recent)[:_integer(limit)]))


@dataclass(frozen=True)
class ProjectionBudget:
    """世界投影的确定性上限。"""

    max_actors: int = 8
    max_needs_per_actor: int = 4
    max_goals_per_actor: int = 4
    max_relations_per_actor: int = 8
    max_beliefs_per_actor: int = 8
    max_memories_per_actor: int = 4
    max_incidents: int = 8
    max_history_items: int = 8
    max_text_chars: int = 12_000
    max_facts: int = 8


@dataclass(frozen=True)
class NeedView:
    name: str
    value: float = 0.0
    urgency: float = 0.0


@dataclass(frozen=True)
class GoalView:
    text: str
    priority: float = 0.0
    stage: str = ""
    deadline_turn: int | None = None

@dataclass(frozen=True)
class RelationView:
    target: str
    affinity: float = 0.0
    trust: float = 0.0
    fear: float = 0.0
    obligation: float = 0.0


@dataclass(frozen=True)
class BeliefView:
    """单个角色对事实的认知，不能与 WorldFactView 混用。"""

    character: str
    fact_id: str
    claim: str
    stance: str
    confidence: float = 0.0
    witnessed_at: int = 0
    evidence: str = ""


@dataclass(frozen=True)
class MemoryView:
    event_id: str
    summary: str
    weight: float = 0.0
    turn: int = 0
    permanent: bool = False


@dataclass(frozen=True)
class WorldFactView:
    fact_id: str
    subject: str
    predicate: str
    object: str
    evidence: str = ""
    valid_from_turn: int = 0
    valid_to_turn: int | None = None


@dataclass(frozen=True)
class ActorStateView:
    name: str
    location: str = ""
    activity: str = ""
    available: bool | None = True
    needs: tuple[NeedView, ...] = ()
    goals: tuple[GoalView, ...] = ()
    relations: tuple[RelationView, ...] = ()
    beliefs: tuple[BeliefView, ...] = ()
    memories: tuple[MemoryView, ...] = ()
    cooldown_keys: tuple[str, ...] = ()
    cooldown_known: bool = True

    @property
    def priority(self) -> float:
        return (max((need.urgency for need in self.needs), default=0.0)
                + max((goal.priority for goal in self.goals), default=0.0))


@dataclass(frozen=True)
class IncidentView:
    incident_id: str
    source: str
    category: str = "misc"
    stakes: str = ""
    cooldown_key: str = ""
    eligible_actors: tuple[str, ...] = ()


@dataclass(frozen=True)
class WorldStateProjection:
    turn: int = 0
    location: str = ""
    scene: str = ""
    tension: float | None = 0.0
    recovery: float | None = 0.0
    actors: tuple[ActorStateView, ...] = ()
    facts: tuple[WorldFactView, ...] = ()
    incidents: tuple[IncidentView, ...] = ()
    history: tuple[str, ...] = ()
    evidence: tuple[tuple[str, str], ...] = ()
    crop_stats: tuple[int, int, int] = (0, 0, 0)


@dataclass(frozen=True)
class StoryDirectorDecision:
    action_budget: int = 0
    incident_budget: int = 0
    eligible_actors: tuple[str, ...] = ()
    selected_incidents: tuple[IncidentView, ...] = ()
    blocked_actors: tuple[tuple[str, str], ...] = ()
    blocked_incidents: tuple[tuple[str, str], ...] = ()
    uncertain_actors: tuple[tuple[str, str], ...] = ()
    recovery_window: bool = False
    active_cooldowns: tuple[str, ...] = ()
    allow_unlisted_actors: bool = False

    @property
    def eligible_incidents(self) -> tuple[str, ...]:
        return tuple(row.incident_id for row in self.selected_incidents)


@dataclass(frozen=True)
class WorldProposal:
    kind: str
    actor: str
    intent: str
    goal: str = ""
    need: str = ""
    precondition: str = ""
    target: str = ""
    cost: str = ""
    risk: str = ""
    difficulty: int = 50
    min_affinity: float = 0.0
    basis: str = ""
    who: str = ""
    source: str = ""
    timing: str = ""
    stakes: str = ""
    cooldown_key: str = ""
    incident_id: str = ""


@dataclass(frozen=True)
class ProposalBatchResult:
    """一轮提案的确定性结果，扣额和去重均发生在纯合同层。"""

    accepted: tuple[WorldProposal, ...] = ()
    rejected: tuple[tuple[int, str], ...] = ()
    action_budget_remaining: int = 0
    incident_budget_remaining: int = 0


@dataclass(frozen=True)
class DialogueContext:
    speaker: str
    recipient: str = ""
    location: str = ""
    activity: str = ""
    same_location: bool = False
    shared_activity: bool = False
    speaker_available: bool | None = True
    recipient_available: bool | None = True
    cooldown_active: bool = False
    trigger: str = ""
    relationship: RelationView | None = None
    speaker_beliefs: tuple[BeliefView, ...] = ()
    recipient_beliefs: tuple[BeliefView, ...] = ()
    memories: tuple[MemoryView, ...] = ()
    events: tuple[str, ...] = ()
    history: tuple[str, ...] = ()


@dataclass(frozen=True)
class DialogueEligibility:
    allowed: bool
    reason: str


@dataclass(frozen=True)
class DialogueResult:
    reply: str = ""
    thought: str = ""
    relation_delta: float = 0.0
    memory_event: str = ""
    next_intent: str = ""
    silent: bool = True


def _need(value: object) -> NeedView | None:
    item = _mapping(value)
    name = _text(item.get("name") or item.get("need"), 80)
    if not name:
        return None
    return NeedView(
        name=name,
        value=_number(item.get("value"), lower=0.0, upper=1.0),
        urgency=_number(item.get("urgency"), lower=0.0, upper=1.0),
    )


def _goal(value: object) -> GoalView | None:
    item = _mapping(value)
    text = _text(item.get("text") or item.get("goal"), 240)
    if not text:
        return None
    deadline = item.get("deadline_turn")
    return GoalView(
        text=text,
        priority=_number(item.get("priority"), lower=0.0, upper=1.0),
        stage=_text(item.get("stage"), 80),
        deadline_turn=(
            _integer(deadline, lower=0) if deadline is not None else None
        ),
    )


def _relation(value: object) -> RelationView | None:
    item = _mapping(value)
    target = _key(item.get("target"))
    if not target:
        return None
    return RelationView(
        target=target,
        affinity=_number(item.get("affinity"), lower=-100.0, upper=100.0),
        trust=_number(item.get("trust"), lower=-1.0, upper=1.0),
        fear=_number(item.get("fear"), lower=0.0, upper=1.0),
        obligation=_number(item.get("obligation"), lower=-1.0, upper=1.0),
    )


def _beliefs(raw: object, owner: str, turn: int | None, limit: int) -> tuple[BeliefView, ...]:
    """输入为角色认知库的当前记录。无署名的嵌套项只归所属角色。"""
    result: list[BeliefView] = []
    for row in map(_mapping, _items(raw)):
        if not owner or _key(row.get("character", owner)) != owner:
            continue
        witnessed = _integer(row.get("witnessed_at", 0), default=-1, lower=-1)
        if witnessed < 0 or (turn is not None and witnessed > turn):
            continue
        fact_id = _key(row.get("fact_id"))
        claim = _text(row.get("claim"))
        stance = _key(row.get("stance")).lower()
        if fact_id and claim and stance in character_belief.STANCES:
            result.append(BeliefView(
                owner, fact_id, claim, stance, _number(row.get("confidence"), lower=0, upper=1),
                witnessed, _text(row.get("evidence")),
            ))
    result.sort(key=lambda view: view.witnessed_at, reverse=True)
    return _unique(result, lambda b: b.fact_id, limit)


def _memories(raw: object, turn: int | None, limit: int) -> tuple[MemoryView, ...]:
    result: list[MemoryView] = []
    for value in _items(raw):
        row = _mapping(value)
        summary = _text(value if isinstance(value, str) else row.get("summary") or row.get("text"), 300)
        when = _integer(row.get("turn", 0), default=-1, lower=-1)
        if not summary or when < 0 or (turn is not None and when > turn):
            continue
        event_id = _key(row.get("event_id") or row.get("id")) or summary
        result.append(MemoryView(event_id, summary, _number(row.get("weight"), lower=0, upper=1),
                                 when, _flag(row.get("permanent"))))
    result.sort(key=lambda view: (view.permanent, view.turn, view.weight), reverse=True)
    return _unique(result, lambda m: m.event_id, limit)


def _unique(rows: Iterable[T], key: Callable[[T], str], limit: int) -> tuple[T, ...]:
    """按输入优先级、实体标识去重，零配额不取任何记录。"""
    selected: dict[str, T] = {}
    count = _integer(limit)
    for row in rows:
        if len(selected) >= count:
            break
        selected.setdefault(key(row), row)
    return tuple(selected.values())


def _actor(value: object, turn: int, budget: ProjectionBudget) -> ActorStateView | None:
    item = _mapping(value)
    name = _key(item.get("name"))
    if not name:
        return None
    needs = sorted((n for raw in _items(item.get("needs")) if (n := _need(raw))),
                   key=lambda n: n.urgency, reverse=True)
    goals = sorted((g for raw in _items(item.get("goals"))
                    if (g := _goal(raw))
                    and (g.deadline_turn is None or g.deadline_turn >= turn)),
                   key=lambda g: g.priority, reverse=True)
    relations = (r for raw in _items(item.get("relations")) if (r := _relation(raw)))
    return ActorStateView(
        name=name,
        location=_text(item.get("location"), 160),
        activity=_text(item.get("activity"), 160),
        available=(
            None if item.get("available") is None else _flag(item["available"])
        ) if "available" in item else True,
        needs=_unique(needs, lambda n: n.name, budget.max_needs_per_actor),
        goals=_unique(goals, lambda g: g.text, budget.max_goals_per_actor),
        relations=_unique(relations, lambda r: r.target, budget.max_relations_per_actor),
        beliefs=_beliefs(item.get("beliefs"), name, turn, budget.max_beliefs_per_actor),
        memories=_memories(item.get("memories"), turn, budget.max_memories_per_actor),
        cooldown_keys=tuple(dict.fromkeys(k for s in _items(item.get("cooldown_keys")) if (k := _key(s)))),
        cooldown_known=(
            _flag(item["cooldown_known"])
            if "cooldown_known" in item else True
        ),
    )


def _fact(value: object, turn: int) -> WorldFactView | None:
    item = _mapping(value)
    fact_id = _key(item.get("fact_id") or item.get("id"))
    subject = _text(item.get("subject"), 120)
    predicate = _text(item.get("predicate"), 120)
    obj = _text(item.get("object"))
    if not fact_id or not subject or not predicate or not obj:
        return None
    # temporal_fact_store.as_of 采用闭区间，封口可能产生负数结束回合。
    start = _integer(item.get("valid_from_turn", 0), default=-1, lower=-1)
    until = item.get("valid_to_turn", item.get("valid_until_turn"))
    end = _integer(until, default=-1, lower=-1) if until is not None else None
    if not 0 <= start <= turn or (end is not None and end < turn):
        return None
    return WorldFactView(fact_id, subject, predicate, obj, _text(item.get("evidence")), start, end)


def _incident(value: object) -> IncidentView | None:
    item = _mapping(value)
    incident_id = _key(item.get("incident_id") or item.get("id"))
    source = _key(item.get("source"), 240)
    if not incident_id or not source:
        return None
    eligible = item.get("eligible_actors", ())
    actors = tuple(dict.fromkeys(_key(name) for name in _items(eligible)))
    if not isinstance(eligible, (list, tuple)) or "" in actors:
        return None
    return IncidentView(
        incident_id=incident_id,
        source=source,
        category=_text(item.get("category") or "misc", 80),
        stakes=_text(item.get("stakes")),
        cooldown_key=_key(item.get("cooldown_key")),
        eligible_actors=actors,
    )


def _width(value: object) -> int:
    if isinstance(value, str):
        return len(value)
    if is_dataclass(value):
        return sum(_width(item) for item in vars(value).values())
    return sum(_width(item) for item in _items(value))


def normalize_world_state(value: object, *, budget: ProjectionBudget | None = None) -> WorldStateProjection:
    """按回合与归属筛选，再按数量、总文本字符数裁剪。准入条件整体保留。"""
    item = _mapping(value)
    budget = budget or ProjectionBudget()
    turn = _integer(item.get("turn"))
    remaining = _integer(budget.max_text_chars)

    def fits(record: object) -> bool:
        nonlocal remaining
        cost = _width(record)
        if cost > remaining:
            return False
        remaining -= cost
        return True

    def take(records: Iterable[T]) -> tuple[T, ...]:
        return tuple(record for record in records if fits(record))

    candidates = [a for s in _items(item.get("actors")) if (a := _actor(s, turn, budget))]
    candidates.sort(key=lambda a: (a.available is True, a.priority), reverse=True)
    actors = _unique(candidates, lambda a: a.name, budget.max_actors)
    # 先保留资格所需的角色名与冷却键，再分配可选资料的额度。
    actors = tuple(actor for actor in actors if fits((actor.name, actor.cooldown_keys)))
    facts = [f for s in _items(item.get("facts")) if (f := _fact(s, turn))]
    facts.sort(key=lambda f: f.valid_from_turn, reverse=True)
    incidents = [i for s in _items(item.get("incidents")) if (i := _incident(s))]
    location = _text(item.get("location"), 160)
    scene = _text(item.get("scene"), 1000)
    selected_facts = take(_unique(facts, lambda f: f.fact_id, budget.max_facts))
    selected_incidents = take(_unique(incidents, lambda i: i.incident_id, budget.max_incidents))
    selected_actors = tuple(replace(
        a, location=a.location if fits(a.location) else "", activity=a.activity if fits(a.activity) else "",
        needs=take(a.needs), goals=take(a.goals), beliefs=take(a.beliefs), relations=take(a.relations),
        memories=take(a.memories),
    ) for a in actors)
    tension = _number(item["tension"], lower=0.0, upper=1.0) if "tension" in item else None
    recovery = _number(item["recovery"], lower=0.0, upper=1.0) if "recovery" in item else None
    evidence = tuple(sorted(
        (str(key), _text(raw, 80) or "unknown")
        for key, raw in _mapping(item.get("evidence")).items()
        if isinstance(key, str)
    ))
    if _width(evidence) > remaining:
        evidence = ()
    else:
        remaining -= _width(evidence)
    provided_crop_stats = _mapping(item.get("crop_stats"))
    def crop_count(name: str, computed: int) -> int:
        if name in provided_crop_stats:
            return max(0, _integer(provided_crop_stats[name]))
        return max(0, computed)
    crop_stats = (
        crop_count("actors_dropped", len(candidates) - len(selected_actors)),
        crop_count("facts_dropped", len(facts) - len(selected_facts)),
        crop_count("incidents_dropped", len(incidents) - len(selected_incidents)),
    )
    return WorldStateProjection(
        turn=turn,
        location=location if fits(location) else "",
        scene=scene if fits(scene) else "",
        tension=tension,
        recovery=recovery,
        actors=selected_actors, facts=selected_facts, incidents=selected_incidents,
        history=take(reversed(_history(item.get("history"), budget.max_history_items)))[::-1],
        evidence=evidence,
        crop_stats=crop_stats,
    )


def decide_story_director(
    state: WorldStateProjection, *, max_actions: int = 1, max_incidents: int = 1,
    cooldown_keys: Sequence[object] = (), events_enabled: bool = True,
    presence_known: bool = True, allow_unknown_evidence: bool = False,
    unavailable_actors: Sequence[tuple[str, str]] = (),
) -> StoryDirectorDecision:
    """按角色可行动状态、需求/目标优先级、张力和冷却决定本轮预算。"""
    blocked_actors = dict(unavailable_actors)
    uncertain_actors: list[tuple[str, str]] = []
    eligible: list[tuple[float, str]] = []
    active_cooldowns = {key for raw in _items(cooldown_keys) if (key := _key(raw))}
    for actor in state.actors:
        actor_cooldowns = set(actor.cooldown_keys)
        if actor.available is None:
            uncertain_actors.append((actor.name, "availability_unknown"))
        if not actor.cooldown_known:
            uncertain_actors.append((actor.name, "cooldown_unknown"))
        if actor.available is False:
            blocked_actors[actor.name] = "unavailable"
            continue
        if active_cooldowns.intersection(actor_cooldowns):
            blocked_actors[actor.name] = "cooldown"
            continue
        if actor.name not in blocked_actors:
            eligible.append((actor.priority, actor.name))
    eligible.sort(key=lambda pair: (-pair[0], pair[1]))
    action_limit = _integer(max_actions)
    if eligible and action_limit:
        # 同分角色都保留为本轮候选，让 World Agent 依据实际提案选中其中一人。
        # 真正的批量扣额仍由 validate_world_proposals 以 action_budget 限制。
        cutoff = eligible[min(action_limit, len(eligible)) - 1][0]
        eligible_actors = tuple(name for score, name in eligible if score >= cutoff)
    else:
        eligible_actors = ()
    allow_unlisted = allow_unknown_evidence and not presence_known

    recovery_window = state.recovery is not None and state.recovery >= 0.75
    blocked_incidents: list[tuple[str, str]] = []
    selected: list[IncidentView] = []
    for incident in state.incidents:
        if not events_enabled:
            reason = "events_disabled"
        elif incident.cooldown_key in active_cooldowns:
            reason = "cooldown"
        elif recovery_window:
            reason = "recovery_window"
        elif state.tension is not None and state.tension < 0.45:
            reason = "tension_low"
        elif not allow_unknown_evidence and state.recovery is None:
            reason = "recovery_unknown"
        elif not allow_unknown_evidence and state.tension is None:
            reason = "tension_unknown"
        elif incident.eligible_actors and set(incident.eligible_actors) <= blocked_actors.keys():
            reason = "no_eligible_actor"
        elif not allow_unknown_evidence and (not eligible_actors or (
                incident.eligible_actors and set(incident.eligible_actors).isdisjoint(eligible_actors))):
            reason = "no_eligible_actor"
        elif not allow_unknown_evidence and len(selected) >= _integer(max_incidents):
            reason = "budget"
        else:
            selected.append(incident)
            continue
        blocked_incidents.append((incident.incident_id, reason))

    return StoryDirectorDecision(
        action_budget=action_limit if allow_unlisted else min(action_limit, len(eligible)),
        incident_budget=min(_integer(max_incidents), len(selected)),
        eligible_actors=eligible_actors,
        selected_incidents=tuple(selected),
        active_cooldowns=tuple(sorted(active_cooldowns)),
        blocked_actors=tuple(blocked_actors.items()),
        blocked_incidents=tuple(blocked_incidents),
        uncertain_actors=tuple(uncertain_actors),
        recovery_window=recovery_window,
        allow_unlisted_actors=allow_unlisted,
    )


def normalize_world_proposal(
    value: object, *, decision: StoryDirectorDecision,
    allowed_event_sources: Sequence[str] = (),
) -> WorldProposal | None:
    """校验单条 World Agent 提案，失败返回 None。"""
    item = _mapping(value)
    kind = _key(item.get("kind", "npc"), 24).lower()
    if kind not in PROPOSAL_KINDS:
        return None
    actor = _key(item.get("actor"))
    who = _key(item.get("who"))
    if (item.get("actor") and not actor) or (item.get("who") and not who):
        return None
    intent = _text(item.get("intent"), 300)
    basis = _text(item.get("basis") or item.get("evidence"), 300)
    if not intent or not basis:
        return None
    cooldown = _key(item.get("cooldown_key"))
    if kind != "user_action" and (cooldown in decision.active_cooldowns or (item.get("cooldown_key") and not cooldown)):
        return None
    if kind == "user_action":
        actor = "用户"
    elif kind == "npc":
        if not decision.action_budget or actor in dict(decision.blocked_actors):
            return None
        if not decision.allow_unlisted_actors and actor not in decision.eligible_actors:
            return None
    source = _key(item.get("source"), 240)
    incident_id = ""
    if kind == "event":
        if decision.recovery_window or not source or source not in _items(allowed_event_sources):
            return None
        if actor and who and actor != who:
            return None
        actor = who = actor or who
        # 老提案只含 source。先确认入选事件唯一，再校验事件指定的参与者。
        raw_id = item.get("incident_id", item.get("id"))
        matches = [row for row in decision.selected_incidents
                   if row.source == source and (raw_id is None or row.incident_id == _key(raw_id))]
        if not decision.incident_budget or len(matches) != 1:
            return None
        selected = matches[0]
        if who in dict(decision.blocked_actors) or (selected.eligible_actors and who not in selected.eligible_actors):
            return None
        if cooldown and cooldown != selected.cooldown_key:
            return None
        incident_id, cooldown = selected.incident_id, selected.cooldown_key
    elif kind == "npc" and (not actor or (who and who != actor)):
        return None
    return WorldProposal(
        kind=kind,
        actor=actor,
        intent=intent,
        goal=_text(item.get("goal"), 240),
        need=_text(item.get("need"), 120),
        precondition=_text(item.get("precondition"), 240),
        target=_text(item.get("target"), 120),
        cost=_text(item.get("cost"), 180),
        risk=_text(item.get("risk"), 180),
        difficulty=_integer(item.get("difficulty"), default=50, lower=1, upper=100),
        min_affinity=_number(item.get("min_affinity"), lower=-100.0, upper=100.0),
        basis=basis,
        who=who,
        source=source,
        timing=_text(item.get("timing"), 80),
        stakes=_text(item.get("stakes"), 240),
        cooldown_key=cooldown, incident_id=incident_id,
    )


def validate_world_proposals(
    values: object, *, decision: StoryDirectorDecision,
    allowed_event_sources: Sequence[str] = (),
) -> ProposalBatchResult:
    """按本轮额度批量校验提案，并按行动者/事件实体去重。

    该函数只返回确定性合同结果，不调用裁判、模型或持久化。重复提案和超额
    提案都会被拒绝，后续提案不能重新获得已经消费的额度。
    """
    rows = _items(values)
    accepted: list[WorldProposal] = []
    rejected: list[tuple[int, str]] = []
    used_actions: set[tuple[str, str]] = set()
    used_user_actions: set[str] = set()
    used_incidents: set[str] = set()
    actions_left = _integer(decision.action_budget)
    incidents_left = _integer(decision.incident_budget)
    for index, raw in enumerate(rows):
        proposal = normalize_world_proposal(
            raw, decision=decision, allowed_event_sources=allowed_event_sources,
        )
        if proposal is None:
            rejected.append((index, "invalid"))
            continue
        if proposal.kind == "user_action":
            key = proposal.intent
            if key in used_user_actions:
                rejected.append((index, "duplicate_user_action"))
                continue
            used_user_actions.add(key)
        elif proposal.kind == "event":
            key = proposal.incident_id or proposal.source
            if key in used_incidents:
                rejected.append((index, "duplicate_incident"))
                continue
            if incidents_left <= 0:
                rejected.append((index, "incident_budget"))
                continue
            used_incidents.add(key)
            incidents_left -= 1
        else:
            action_key = (proposal.kind, proposal.actor)
            if action_key in used_actions:
                rejected.append((index, "duplicate_actor"))
                continue
            if actions_left <= 0:
                rejected.append((index, "action_budget"))
                continue
            used_actions.add(action_key)
            actions_left -= 1
        accepted.append(proposal)
    return ProposalBatchResult(
        accepted=tuple(accepted), rejected=tuple(rejected),
        action_budget_remaining=actions_left,
        incident_budget_remaining=incidents_left,
    )


def normalize_world_proposals(
    values: object, *, decision: StoryDirectorDecision,
    allowed_event_sources: Sequence[str] = (),
) -> tuple[WorldProposal, ...]:
    """批量提案的简洁兼容入口，返回已去重且已扣额的提案。"""
    return validate_world_proposals(
        values, decision=decision, allowed_event_sources=allowed_event_sources,
    ).accepted


def normalize_dialogue_context(value: object, *, max_memories: int = 4,
                               max_history: int = 8, max_beliefs: int = 8) -> DialogueContext:
    """说话双方独立筛选。无回合号的旧输入只核归属，不推测当前回合。"""
    item = _mapping(value)
    speaker, recipient = _key(item.get("speaker")), _key(item.get("recipient"))
    turn = _integer(item["turn"]) if "turn" in item else None
    relationship = _relation(item.get("relationship"))
    return DialogueContext(
        speaker=speaker,
        recipient=recipient,
        location=_text(item.get("location"), 160),
        activity=_text(item.get("activity"), 160),
        same_location=_flag(item.get("same_location")),
        shared_activity=_flag(item.get("shared_activity")),
        speaker_available=(
            _flag(item["speaker_available"]) if "speaker_available" in item else None
        ),
        recipient_available=(
            _flag(item["recipient_available"]) if "recipient_available" in item else None
        ),
        cooldown_active=_flag(item.get("cooldown_active")),
        trigger=_text(item.get("trigger")),
        relationship=relationship if relationship and relationship.target == recipient else None,
        speaker_beliefs=_beliefs(item.get("speaker_beliefs"), speaker, turn, max_beliefs),
        recipient_beliefs=_beliefs(item.get("recipient_beliefs"), recipient, turn, max_beliefs),
        memories=_memories(item.get("memories"), turn, max_memories),
        events=_history(item.get("events"), max_memories),
        history=_history(item.get("history"), max_history, 500),
    )


def dialogue_eligibility(context: DialogueContext) -> DialogueEligibility:
    """判断谈话是否具备确定性触发资格。"""
    if not context.speaker or not context.recipient:
        return DialogueEligibility(False, "missing_participant")
    if context.speaker == context.recipient:
        return DialogueEligibility(False, "same_participant")
    if context.speaker_available is None or context.recipient_available is None:
        return DialogueEligibility(False, "availability_unknown")
    if not context.speaker_available or not context.recipient_available:
        return DialogueEligibility(False, "participant_unavailable")
    if context.cooldown_active:
        return DialogueEligibility(False, "cooldown")
    if not context.same_location and not context.shared_activity:
        return DialogueEligibility(False, "no_shared_context")
    if not (context.trigger or context.relationship or context.memories or context.events):
        return DialogueEligibility(False, "no_reason")
    return DialogueEligibility(True, "eligible")


def normalize_dialogue_result(value: object, *, relation_limit: float = MAX_RELATION_DELTA,
                              max_chars: int = 1200) -> DialogueResult:
    """归一化模型谈话结果并限制关系变化幅度。"""
    item = _mapping(value)
    raw = item.get("reply")
    reply = _text(raw, _integer(max_chars))
    if not reply or _text(raw).casefold() in {"[no_message]", "no_message"} or _flag(item.get("silent")):
        return DialogueResult()
    limit = abs(_number(relation_limit, lower=-MAX_RELATION_DELTA, upper=MAX_RELATION_DELTA))
    return DialogueResult(
        reply=reply,
        thought=_text(item.get("thought"), _integer(max_chars)),
        relation_delta=_number(item.get("relation_delta"), lower=-limit, upper=limit),
        memory_event=_text(item.get("memory_event"), 300),
        next_intent=_text(item.get("next_intent"), 240),
        silent=False,
    )
