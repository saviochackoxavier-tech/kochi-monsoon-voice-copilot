"""Voice co-pilot: bilingual intent, tool calls and the Gemini Live frames."""

from __future__ import annotations

import asyncio
from typing import Any, Dict, List

from app import config
from app.services import gemini_live, voice_bridge, voice_service

MALAYALAM = "വൈറ്റിലയിൽ നിന്ന് ഫോർട്ട് കൊച്ചിയിലേക്ക് സ്കൂട്ടർ"
MANGLISH = "vyttila ninnu fort kochi vare scooter"


class FakeTransport:
    """Scripted Live API transport, standing in for the upstream socket."""

    def __init__(self, frames: List[Dict[str, Any]]) -> None:
        self.frames = list(frames)
        self.sent: List[Dict[str, Any]] = []
        self.closed = False

    async def send_json(self, payload: Dict[str, Any]) -> None:
        self.sent.append(payload)

    async def receive(self) -> Dict[str, Any]:
        if self.frames:
            return self.frames.pop(0)
        await asyncio.Event().wait()
        raise AssertionError("unreachable")

    async def close(self) -> None:
        self.closed = True


def _drain(ws, count: int) -> List[Dict[str, Any]]:
    events = []
    for _ in range(count):
        events.append(ws.receive_json())
    return events


def test_english_malayalam_and_manglish_intents() -> None:
    english = voice_service.parse_intent("Vyttila to Fort Kochi in a scooter")
    assert (english["intent"], english["origin"], english["destination"], english["vehicle"]) == (
        "route",
        "Vyttila",
        "Fort Kochi",
        "scooter",
    )
    assert english["language"] == "en"

    malayalam = voice_service.parse_intent(MALAYALAM)
    assert malayalam["intent"] == "route"
    assert malayalam["origin"] == "Vyttila"
    assert malayalam["destination"] == "Fort Kochi"
    assert malayalam["vehicle"] == "scooter"
    assert malayalam["language"] == "ml"

    manglish = voice_service.parse_intent(MANGLISH)
    assert manglish["intent"] == "route"
    assert manglish["origin"] == "Vyttila"
    assert manglish["destination"] == "Fort Kochi"
    assert manglish["language"] == "manglish"


def test_clearance_and_brief_intents() -> None:
    clearance = voice_service.parse_intent("Can my scooter pass MG Road?")
    assert clearance["intent"] == "clearance"
    assert clearance["vehicle"] == "scooter"

    brief = voice_service.parse_intent("Hazard brief Vyttila to Fort Kochi")
    assert brief["intent"] == "brief"
    assert (brief["origin"], brief["destination"]) == ("Vyttila", "Fort Kochi")


def test_spoken_text_switches_language() -> None:
    route = {
        "intent": "route",
        "origin": "Vyttila",
        "destination": "Fort Kochi",
        "vehicle_label": "SUV / BUS",
        "minutes": 28.0,
        "mode": "amphibious",
        "reachable": True,
        "water_minutes": 18.0,
        "wait_minutes": 10.0,
    }
    english = voice_service.spoken(route, "en")
    assert "28" in english and "minutes" in english
    assert "മിനിറ്റ്" in voice_service.spoken(route, "ml")
    assert "ninnu" in voice_service.spoken(route, "manglish")


def test_voice_status_documents_tools_and_audio_policy(client) -> None:
    status = client.get("/api/v1/voice/status").json()
    assert status["tools"] == [
        "plot_commute_route",
        "vehicle_wading_limit",
        "civic_hazard_brief",
        "gauge_water_height",
        "flood_forecast",
        "submerged_hazard",
    ]
    assert status["languages"] == ["en", "ml", "manglish"]
    assert status["raw_audio_stored"] is False
    assert status["latency"]["budget_ms"] == config.VOICE_LATENCY_BUDGET_MS


def test_voice_journey_english_tool_call_and_latency(client) -> None:
    with client.websocket_connect("/api/v1/voice/bridge") as ws:
        ws.send_json({"type": "start", "language": "en", "vehicle": "suv"})
        ready = ws.receive_json()
        assert ready["type"] == "ready"
        assert ready["mode"] == "local"
        assert ready["tools"] == list(voice_service.TOOL_NAMES)

        ws.send_json({"type": "text", "text": "Vyttila to Fort Kochi in a scooter"})
        events = _drain(ws, 3)
        assert [event["type"] for event in events] == ["transcript", "co-pilot", "route"]
        route = events[2]
        assert (route["origin"], route["destination"], route["vehicle"]) == (
            "Vyttila",
            "Fort Kochi",
            "scooter",
        )
        assert route["minutes"] == 28.0
        assert route["mode"] == "amphibious"
        assert "Water Metro" in events[1]["text"]

    latency = client.get("/api/v1/voice/status").json()["latency"]
    assert latency["samples"] >= 1
    assert latency["within_budget"] is True


def test_voice_journey_malayalam_and_manglish(client) -> None:
    with client.websocket_connect("/api/v1/voice/bridge") as ws:
        ws.send_json({"type": "start", "language": "ml", "vehicle": "suv"})
        ws.receive_json()
        ws.send_json({"type": "text", "text": MALAYALAM})
        events = _drain(ws, 3)
        assert events[0]["language"] == "ml"
        assert "മിനിറ്റ്" in events[1]["text"]
        assert (events[2]["origin"], events[2]["destination"]) == ("Vyttila", "Fort Kochi")

    with client.websocket_connect("/api/v1/voice/bridge") as ws:
        ws.send_json({"type": "start", "language": "auto", "vehicle": "suv"})
        ws.receive_json()
        ws.send_json({"type": "text", "text": MANGLISH})
        events = _drain(ws, 3)
        assert events[0]["language"] == "manglish"
        assert "ninnu" in events[1]["text"]
        assert events[2]["vehicle"] == "scooter"


def test_clearance_and_brief_tool_journeys(client) -> None:
    with client.websocket_connect("/api/v1/voice/bridge") as ws:
        ws.send_json({"type": "start", "language": "en", "vehicle": "scooter"})
        ws.receive_json()
        ws.send_json({"type": "text", "text": "What is my scooter wading limit?"})
        events = _drain(ws, 3)
        assert events[2]["type"] == "tool"
        assert events[2]["name"] == "vehicle_wading_limit"
        assert events[2]["result"]["wading_mm"] == 150

        ws.send_json({"type": "text", "text": "Hazard brief Vyttila to Fort Kochi"})
        events = _drain(ws, 3)
        assert events[2]["type"] == "tool"
        assert events[2]["name"] == "civic_hazard_brief"
        assert events[2]["result"]["brief_no"].startswith("KCH-")


def test_barge_in_interrupts_and_the_next_turn_still_routes(client) -> None:
    with client.websocket_connect("/api/v1/voice/bridge") as ws:
        ws.send_json({"type": "start", "language": "en", "vehicle": "suv"})
        ws.receive_json()
        ws.send_json({"type": "interrupt"})
        interrupt = ws.receive_json()
        assert interrupt["type"] == "interrupted"

        ws.send_json({"type": "text", "text": "Vyttila to Fort Kochi"})
        events = _drain(ws, 3)
        assert events[-1]["type"] == "route"
        assert events[-1]["minutes"] == 28.0


def test_binary_audio_is_dropped_with_a_notice_in_local_mode(client) -> None:
    with client.websocket_connect("/api/v1/voice/bridge") as ws:
        ws.send_json({"type": "start", "language": "en", "vehicle": "suv"})
        ws.receive_json()
        ws.send_bytes(b"\x00\x01" * 160)
        notice = ws.receive_json()
        assert notice["type"] == "notice"
        assert "GEMINI LIVE" in notice["message"]


def test_gemini_setup_frame_declares_tools_and_modalities() -> None:
    session = gemini_live.GeminiLiveSession(api_key="test-key", language="ml", vehicle="sedan")
    setup = session.setup_frame()["setup"]
    assert setup["model"] == f"models/{config.GEMINI_LIVE_MODEL}"
    assert setup["generationConfig"]["responseModalities"] == ["AUDIO"]
    declarations = setup["tools"][0]["functionDeclarations"]
    assert [item["name"] for item in declarations] == list(voice_service.TOOL_NAMES)
    assert "Malayalam" in setup["systemInstruction"]["parts"][0]["text"]
    assert setup["inputAudioTranscription"] == {}
    assert session.url().endswith("key=test-key")


def test_gemini_session_maps_audio_transcripts_and_tool_calls() -> None:
    frames = [
        {"setupComplete": {}},
        {
            "serverContent": {
                "inputTranscription": {"text": "Vyttila to Fort Kochi"},
                "outputTranscription": {"text": "Routing now."},
                "modelTurn": {"parts": [{"inlineData": {"data": "AAAA", "mimeType": "audio/pcm;rate=24000"}}]},
                "turnComplete": True,
            }
        },
        {
            "toolCall": {
                "functionCalls": [
                    {"id": "c1", "name": "plot_commute_route", "args": {"origin": "Vyttila"}}
                ]
            }
        },
    ]
    transport = FakeTransport(frames)

    async def scenario():
        session = gemini_live.GeminiLiveSession(api_key="test-key", transport=transport)
        await session.connect()
        await session.send_text("hello")
        await session.send_audio(b"\x00\x00")
        await session.interrupt()
        await session.tool_response([{"id": "c1", "name": "x", "response": {"ok": True}}])
        events = []
        async for event in session.events():
            events.append(event)
            if event["type"] == "tool-call":
                break
        await session.close()
        return events

    events = asyncio.run(scenario())
    assert [event["type"] for event in events] == [
        "transcript",
        "transcript",
        "audio",
        "turn-complete",
        "tool-call",
    ]
    assert events[4]["calls"][0]["name"] == "plot_commute_route"
    assert transport.sent[0]["setup"]["model"].startswith("models/")
    assert transport.sent[1]["clientContent"]["turns"][0]["parts"][0]["text"] == "hello"
    assert transport.sent[2]["realtimeInput"]["audio"]["mimeType"] == "audio/pcm;rate=16000"
    assert transport.sent[3]["realtimeInput"]["activityStart"] == {}
    assert transport.sent[5]["toolResponse"]["functionResponses"][0]["response"] == {"ok": True}
    assert transport.closed is True


def test_bridge_executes_a_gemini_tool_call_and_answers_with_the_route(db, monkeypatch) -> None:
    monkeypatch.setattr(config, "GEMINI_API_KEY", "test-key")
    frames = [
        {"setupComplete": {}},
        {"serverContent": {"inputTranscription": {"text": "Vyttila to Fort Kochi"}}},
        {
            "toolCall": {
                "functionCalls": [
                    {
                        "id": "call-1",
                        "name": "plot_commute_route",
                        "args": {"origin": "Vyttila", "destination": "Fort Kochi", "vehicle": "suv"},
                    }
                ]
            }
        },
        {"serverContent": {"turnComplete": True}},
    ]
    transport = FakeTransport(frames)

    async def scenario():
        emitted: List[Dict[str, Any]] = []

        async def emit(payload: Dict[str, Any]) -> None:
            emitted.append(payload)

        def factory(**kwargs):
            return gemini_live.GeminiLiveSession(api_key="test-key", transport=transport, **kwargs)

        bridge = voice_bridge.VoiceBridge(emit, session_factory=factory)
        await bridge.start({"language": "en", "vehicle": "suv"})
        for _ in range(30):
            if any(event["type"] == "route" for event in emitted):
                break
            await asyncio.sleep(0.02)
        await bridge.close()
        return emitted

    emitted = asyncio.run(scenario())
    assert emitted[0]["type"] == "ready"
    assert emitted[0]["mode"] == "gemini"
    assert any(event["type"] == "route" and event["minutes"] == 28.0 for event in emitted)
    assert any(event["type"] == "transcript" and event["role"] == "user" for event in emitted)
    responses = [frame for frame in transport.sent if "toolResponse" in frame]
    assert responses[0]["toolResponse"]["functionResponses"][0]["response"]["minutes"] == 28.0


def test_gemini_without_a_key_falls_back_to_local_mode(client, monkeypatch) -> None:
    monkeypatch.setattr(config, "GEMINI_API_KEY", "")
    with client.websocket_connect("/api/v1/voice/bridge") as ws:
        ws.send_json({"type": "start", "language": "en", "vehicle": "suv"})
        ready = ws.receive_json()
        assert ready["mode"] == "local"
        assert "GEMINI_API_KEY" in ready["reason"]
