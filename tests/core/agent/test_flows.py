"""Agent 交互、Conversation Behavior 与 RunFlow 测试。"""

from __future__ import annotations

import unittest
from datetime import datetime, timezone

from core.agent.behaviors.conversation import ConversationBehavior
from core.agent.contracts import (
    AgentObservation,
    AgentObservationType,
    AgentRunRequestEventData,
    AgentStepResult,
    FailEffect,
    FinishEffect,
    MemoryQueryEffect,
    ReplyEffect,
)
from core.agent.deliveries.memory import MemoryDelivery, MemoryQueryBinding
from core.agent.deliveries.reply import ReplyBinding
from core.agent.dispatcher import AgentDispatcher
from core.agent.interaction import InteractionPolicy
from core.agent.interaction_flow import InteractionFlow
from core.agent.run_flow import RunFlow
from core.agent.runtime import AgentRuntime
from core.agent.state import ConversationState
from core.common import (
    Content, InteractionSignals, OutputRoute, SceneInfo, SceneType, SourceInfo,
)
from core.context import (
    ContextActorRef, ContextActorType, ContextEntryRecord, ContextEntryType,
    ContextPreparedEventData,
)
from core.memory.contracts import (
    MemoryErrorInfo, MemoryQueryFailedEventData, MemoryQueryResult,
)
from core.memory.models import Fact, MemoryItem, MemoryScopeKind, MemoryScopeRef, Provenance
from core.model import ModelMessage, ModelResponse


class RecordingFlow:
    def __init__(self, payload: object) -> None:
        self.payload = payload
        self.emitted: list[tuple[str, object]] = []

    def emit(self, event_type: str, payload: object) -> None:
        self.emitted.append((event_type, payload))


class StubResponder:
    persona_id = "sena"

    def __init__(self) -> None:
        self.messages: tuple[object, ...] = ()

    async def generate(
        self,
        messages: tuple[object, ...],
        *,
        temperature: float | None = None,
    ) -> ModelResponse:
        self.messages = messages
        return ModelResponse(text="你好", model="test-model")


class RecordingBehavior:
    def __init__(self) -> None:
        self.observations: list[AgentObservation] = []

    async def step(self, state: object, observation: AgentObservation) -> AgentStepResult:
        self.observations.append(observation)
        if observation.kind is AgentObservationType.STARTED:
            return AgentStepResult(state, (
                MemoryQueryEffect(query="偏好", request_key="preferences"),
                MemoryQueryEffect(query="计划", request_key="plans"),
            ))
        return AgentStepResult(state, (FinishEffect(),) if len(self.observations) == 3 else ())


def _prepared(
    *,
    scene_type: SceneType = SceneType.PRIVATE,
    directed_to_agent: bool = False,
    is_bot: bool = False,
) -> ContextPreparedEventData:
    return ContextPreparedEventData(
        session_id="session_1",
        trigger_event_id="event_1",
        trigger_entry_id="entry_1",
        entries=(ContextEntryRecord(
            entry_id="entry_1", session_id="session_1", sequence=1,
            entry_type=ContextEntryType.USER_MESSAGE,
            actor=ContextActorRef(ContextActorType.USER, "user_1", "Alice"),
            content=Content.from_text("你好"), source_event_id="event_1",
            created_at=datetime(2026, 9, 10, tzinfo=timezone.utc),
        ),),
        summaries=(),
        output_route=OutputRoute(
            adapter_type="discord", platform="discord", body_id="discord_bot",
        ),
        source=SourceInfo(
            platform_user_id="platform_user_1",
            display_name="Alice",
            principal_id="user_1",
            is_bot=is_bot,
        ),
        scene=SceneInfo(
            platform="discord", scene_type=scene_type, scene_id="scene_1",
            account_namespace="sena_bot", scene_name="Alice 的聊天",
        ),
        interaction=InteractionSignals(mentioned_agent=directed_to_agent),
        reply_to_message_id="message_1",
    )


def _state(prepared: ContextPreparedEventData | None = None) -> ConversationState:
    prepared = prepared or _prepared()
    return ConversationState(
        user_text="你好",
        entries=prepared.entries,
        summaries=prepared.summaries,
        source=prepared.source,
        scene=prepared.scene,
        reply_to_message_id=prepared.reply_to_message_id,
    )


class InteractionTests(unittest.IsolatedAsyncioTestCase):
    def test_policy_handles_bot_direct_and_group_inputs(self) -> None:
        policy = InteractionPolicy()

        self.assertFalse(policy.decide(_prepared(is_bot=True)).participate)
        self.assertTrue(policy.decide(_prepared()).participate)
        self.assertFalse(
            policy.decide(_prepared(scene_type=SceneType.GROUP)).participate
        )
        self.assertTrue(
            policy.decide(
                _prepared(
                    scene_type=SceneType.GROUP,
                    directed_to_agent=True,
                )
            ).participate
        )

    async def test_participating_input_creates_conversation_run(self) -> None:
        prepared = _prepared()
        flow = RecordingFlow(prepared)

        await InteractionFlow(InteractionPolicy()).handle_context_prepared(flow)

        self.assertEqual(len(flow.emitted), 1)
        event_type, request = flow.emitted[0]
        self.assertEqual(event_type, "agent.run.requested")
        self.assertIsInstance(request, AgentRunRequestEventData)
        self.assertEqual(request.session_id, "session_1")
        self.assertEqual(request.behavior_type, "conversation")
        self.assertEqual(request.behavior_state.user_text, "你好")
        self.assertEqual(request.behavior_state, _state(prepared))
        self.assertEqual(
            request.delivery_bindings,
            (
                ReplyBinding(
                    route=prepared.output_route,
                    scene=prepared.scene,
                    context_session_id=prepared.session_id,
                    source_event_id=prepared.trigger_event_id,
                ),
                MemoryQueryBinding(
                    requester=prepared.source,
                    session_id=prepared.session_id,
                    scene=prepared.scene,
                ),
            ),
        )


class ConversationBehaviorTests(unittest.IsolatedAsyncioTestCase):
    async def test_started_observation_requests_semantic_memory_query(self) -> None:
        responder = StubResponder()
        behavior = ConversationBehavior(responder)
        state = _state()

        result = await behavior.step(
            state,
            AgentObservation(kind=AgentObservationType.STARTED),
        )

        self.assertEqual(len(result.effects), 1)
        effect = result.effects[0]
        self.assertIsInstance(effect, MemoryQueryEffect)
        self.assertEqual(effect, MemoryQueryEffect(query="你好", request_key="context_memories"))
        self.assertEqual(result.next_state, state)

    async def test_empty_memory_result_continues_to_semantic_reply(self) -> None:
        responder = StubResponder()
        behavior = ConversationBehavior(responder)
        state = _state()
        memory_result = MemoryQueryResult(
            query_id="query_1",
            memory_space_id="sena",
            user_id="user_1",
            session_id="session_1",
            group_id="",
            memories=[],
        )

        result = await behavior.step(
            state,
            AgentObservation(
                kind=AgentObservationType.EXTERNAL_RESULT,
                payload=memory_result,
                request_key="context_memories",
            ),
        )

        self.assertEqual(result.next_state.memories, ())
        self.assertEqual(result.next_state.entries, state.entries)
        self.assertEqual(result.next_state.summaries, state.summaries)
        self.assertEqual(responder.messages, (ModelMessage("user", "你好"),))
        self.assertEqual(len(result.effects), 2)
        self.assertIsInstance(result.effects[0], ReplyEffect)
        self.assertEqual(result.effects[0].text, "你好")
        self.assertEqual(result.effects[0].reply_to_message_id, "message_1")
        self.assertIsInstance(result.effects[1], FinishEffect)

    async def test_memory_result_preserves_items_and_supplies_model_context(self) -> None:
        responder = StubResponder()
        state = _state()
        memory = MemoryItem(
            item_id="alice_coffee_preference", memory_space_id="sena",
            scopes=frozenset({MemoryScopeRef(MemoryScopeKind.USER, "user_1")}),
            payload=Fact(
                content="Alice 喜欢咖啡",
                provenance=(Provenance("context_entry", "entry_coffee"),),
                recorded_at=datetime(2026, 9, 9, tzinfo=timezone.utc),
            ),
        )
        memory_result = MemoryQueryResult(
            query_id="query_1", memory_space_id="sena", user_id="user_1",
            session_id="session_1", group_id="", memories=[memory],
        )

        result = await ConversationBehavior(responder).step(
            state,
            AgentObservation(
                kind=AgentObservationType.EXTERNAL_RESULT, payload=memory_result,
                request_key="context_memories",
            ),
        )

        self.assertEqual(result.next_state.memories, (memory,))
        self.assertEqual(result.next_state.entries, state.entries)
        self.assertEqual(result.next_state.scene, state.scene)
        self.assertEqual(len(responder.messages), 2)
        self.assertEqual(responder.messages[0].role, "system")
        self.assertIn("Alice 喜欢咖啡", responder.messages[0].content)
        self.assertEqual(responder.messages[1], ModelMessage("user", "你好"))
        self.assertEqual(len(result.effects), 2)
        self.assertIsInstance(result.effects[0], ReplyEffect)
        self.assertEqual(result.effects[0].text, "你好")
        self.assertIsInstance(result.effects[1], FinishEffect)

    async def test_memory_query_failure_still_generates_reply(self) -> None:
        responder = StubResponder()
        state = _state()
        failure = MemoryQueryFailedEventData(
            query_id="query_1", memory_space_id="sena",
            error=MemoryErrorInfo(code="query_failed", message="查询失败"),
        )

        result = await ConversationBehavior(responder).step(
            state,
            AgentObservation(
                kind=AgentObservationType.EXTERNAL_RESULT,
                payload=failure, resolution_status="failed",
                request_key="context_memories",
            ),
        )

        self.assertEqual(result.next_state.memories, ())
        self.assertEqual(responder.messages, (ModelMessage("user", "你好"),))
        self.assertEqual(result.effects, (
            ReplyEffect(
                text="你好", reply_to_message_id="message_1",
            ),
            FinishEffect(),
        ))

    async def test_unrelated_query_must_not_trigger_conversation_reply(self) -> None:
        responder = StubResponder()
        state = _state()
        payload = MemoryQueryResult(
            query_id="other_query", memory_space_id="sena", user_id="user_1",
            session_id="session_1", group_id="", memories=[],
        )
        for key in (None, "other_memories"):
            with self.subTest(request_key=key):
                result = await ConversationBehavior(responder).step(
                    state, AgentObservation(
                        kind=AgentObservationType.EXTERNAL_RESULT,
                        payload=payload, request_key=key,
                    ),
                )

                self.assertEqual(result.next_state, state)
                self.assertEqual(responder.messages, ())
                failure, = result.effects
                self.assertIsInstance(failure, FailEffect)
                self.assertEqual(failure.code, "observation_unsupported")


class RunFlowTests(unittest.IsolatedAsyncioTestCase):
    async def test_run_dispatches_queries_and_routes_out_of_order_results_by_key(self) -> None:
        prepared = _prepared()
        request = AgentRunRequestEventData(
            run_id="run_1",
            session_id=prepared.session_id,
            behavior_type="test",
            behavior_state={},
            delivery_bindings=(MemoryQueryBinding(
                requester=prepared.source, session_id=prepared.session_id, scene=prepared.scene,
            ),),
        )
        behavior = RecordingBehavior()
        runtime = AgentRuntime({"test": behavior})
        dispatcher = AgentDispatcher(runtime, {MemoryQueryEffect: MemoryDelivery("sena")})
        runs = RunFlow(runtime, dispatcher)
        flow = RecordingFlow(request)

        await runs.handle_run_requested(flow)

        self.assertEqual(behavior.observations, [AgentObservation(AgentObservationType.STARTED)])
        self.assertEqual([event for event, _ in flow.emitted], ["memory.query.requested"] * 2)
        preferences, plans = (payload for _, payload in flow.emitted)
        self.assertEqual((preferences.query_text, plans.query_text), ("偏好", "计划"))
        self.assertNotEqual(preferences.query_id, plans.query_id)

        failure = MemoryQueryFailedEventData(
            query_id=plans.query_id, memory_space_id="sena",
            error=MemoryErrorInfo(code="query_failed", message="查询失败"),
        )
        failed_flow = RecordingFlow(failure)
        await runs.handle_memory_query_failed(failed_flow)
        self.assertEqual(failed_flow.emitted, [])
        self.assertEqual(behavior.observations[1], AgentObservation(
            kind=AgentObservationType.EXTERNAL_RESULT, payload=failure,
            resolution_status="failed", request_key="plans",
        ))

        success = MemoryQueryResult(
            query_id=preferences.query_id, memory_space_id="sena", user_id="user_1",
            session_id=prepared.session_id, group_id="", memories=[],
        )
        result_flow = RecordingFlow(success)
        await runs.handle_memory_query_result(result_flow)
        self.assertEqual(behavior.observations[2], AgentObservation(
            kind=AgentObservationType.EXTERNAL_RESULT, payload=success,
            resolution_status="completed", request_key="preferences",
        ))
        (event, completed), = result_flow.emitted
        self.assertEqual(event, "agent.run.completed")
        self.assertEqual(completed.agent_run_id, request.run_id)

        await runs.handle_memory_query_result(result_flow)
        self.assertEqual(len(behavior.observations), 3)
        self.assertEqual(len(result_flow.emitted), 1)


if __name__ == "__main__":
    unittest.main()
