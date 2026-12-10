"""Gemini Live API client: bidi audio, transcriptions and function calling.

A transport is injectable so the bridge protocol is testable without a key; the
real transport is a thin ``websockets`` wrapper that imports lazily.
"""

from __future__ import annotations

import asyncio
import base64
import json
import time
from typing import Any, AsyncIterator, Dict, List, Optional, Protocol

from app import config
from app.services import voice_service

SYSTEM_INSTRUCTION = """You are the Kochi Monsoon Co-Pilot, a hands-free voice assistant for
commuters in Kochi, Kerala. Reply in the language the commuter used: English, Malayalam
or Manglish (Malayalam written in Latin script). Keep replies under two short sentences and
always speak the advised minutes.

Use the tools for every factual answer:
- plot_commute_route(origin, destination, vehicle) for any route, timing or detour question.
- vehicle_wading_limit(vehicle) for wading depth, clearance or "can my scooter pass" questions.
- civic_hazard_brief(origin, destination) for hazard briefs and civic risk summaries.

Never guess a route, tide, depth or risk value. If the commuter's origin or destination is
unclear, ask for it. Vehicles are scooter, hatchback, sedan, suv and bus."""


class LiveUnavailable(RuntimeError):
    """The upstream Live API cannot be reached or is not configured."""


def available() -> bool:
    try:
        import websockets  # noqa: F401
    except ImportError:
        return False
    return True


class Transport(Protocol):
    async def send_json(self, payload: Dict[str, Any]) -> None: ...

    async def receive(self) -> Dict[str, Any]: ...

    async def close(self) -> None: ...


class WebSocketTransport:
    """Minimal ``websockets`` transport used in production."""

    def __init__(self, url: str) -> None:
        self.url = url
        self._socket: Any = None

    async def connect(self) -> None:
        try:
            from websockets.asyncio.client import connect
        except ImportError as exc:  # pragma: no cover - guarded by available()
            raise LiveUnavailable("websockets client is not installed") from exc
        self._socket = await connect(self.url, max_size=2 ** 23, open_timeout=10)

    async def send_json(self, payload: Dict[str, Any]) -> None:
        await self._socket.send(json.dumps(payload))

    async def receive(self) -> Dict[str, Any]:
        raw = await self._socket.recv()
        if isinstance(raw, bytes):
            raw = raw.decode("utf-8")
        return json.loads(raw)

    async def close(self) -> None:
        if self._socket is not None:
            await self._socket.close()


def map_server_message(frame: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Translate one upstream frame into zero or more bridge events."""
    if "setupComplete" in frame:
        return [{"type": "setup-complete"}]
    if "toolCall" in frame:
        calls = frame["toolCall"].get("functionCalls") or []
        return [
            {
                "type": "tool-call",
                "calls": [
                    {"id": call.get("id"), "name": call.get("name"), "args": call.get("args") or {}}
                    for call in calls
                ],
            }
        ]
    if "goAway" in frame:
        return [{"type": "go-away"}]
    content = frame.get("serverContent")
    if not content:
        return []
    events: List[Dict[str, Any]] = []
    if content.get("interrupted"):
        events.append({"type": "interrupted"})
    transcription = content.get("inputTranscription") or {}
    if transcription.get("text"):
        events.append({"type": "transcript", "role": "user", "text": transcription["text"]})
    output = content.get("outputTranscription") or {}
    if output.get("text"):
        events.append(
            {"type": "transcript", "role": "co-pilot", "text": output["text"]}
        )
    for part in (content.get("modelTurn") or {}).get("parts") or []:
        inline = part.get("inlineData") or {}
        if inline.get("data"):
            events.append(
                {
                    "type": "audio",
                    "data": inline["data"],
                    "mime_type": inline.get("mimeType", "audio/pcm;rate=24000"),
                }
            )
        elif part.get("text"):
            events.append({"type": "text", "text": part["text"]})
    if content.get("turnComplete"):
        events.append({"type": "turn-complete"})
    return events


class GeminiLiveSession:
    def __init__(
        self,
        *,
        api_key: Optional[str] = None,
        model: Optional[str] = None,
        endpoint: Optional[str] = None,
        language: str = "en",
        vehicle: str = "suv",
        transport: Optional[Transport] = None,
        setup_timeout_s: float = 10.0,
    ) -> None:
        self.api_key = api_key if api_key is not None else config.GEMINI_API_KEY
        self.model = model or config.GEMINI_LIVE_MODEL
        self.endpoint = endpoint or config.GEMINI_LIVE_ENDPOINT
        self.language = language
        self.vehicle = vehicle
        self.transport = transport
        self.setup_timeout_s = setup_timeout_s
        self.ready = False

    def url(self) -> str:
        separator = "&" if "?" in self.endpoint else "?"
        return f"{self.endpoint}{separator}key={self.api_key}"

    def setup_frame(self) -> Dict[str, Any]:
        language = "auto-detect English, Malayalam or Manglish" if self.language == "auto" else self.language
        return {
            "setup": {
                "model": f"models/{self.model}",
                "generationConfig": {"responseModalities": ["AUDIO"]},
                "systemInstruction": {
                    "parts": [
                        {
                            "text": (
                                SYSTEM_INSTRUCTION
                                + f"\nCommuter language preference: {language}."
                                + f"\nDefault vehicle: {self.vehicle}."
                            )
                        }
                    ]
                },
                "tools": [{"functionDeclarations": voice_service.VOICE_TOOLS}],
                "inputAudioTranscription": {},
                "outputAudioTranscription": {},
            }
        }

    async def connect(self) -> None:
        if not self.api_key:
            raise LiveUnavailable("GEMINI_API_KEY is not configured")
        if self.transport is None:
            transport = WebSocketTransport(self.url())
            await transport.connect()
            self.transport = transport
        else:
            connector = getattr(self.transport, "connect", None)
            if connector is not None:
                await connector()
        assert self.transport is not None
        await self.transport.send_json(self.setup_frame())
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self.setup_timeout_s
        while True:
            remaining = deadline - loop.time()
            if remaining <= 0:
                raise LiveUnavailable("gemini setup timed out")
            frame = await asyncio.wait_for(self.transport.receive(), remaining)
            if "setupComplete" in frame:
                self.ready = True
                return

    async def send_text(self, text: str) -> None:
        if self.transport is None:
            raise LiveUnavailable("session is not connected")
        await self.transport.send_json(
            {
                "clientContent": {
                    "turns": [{"role": "user", "parts": [{"text": text}]}],
                    "turnComplete": True,
                }
            }
        )

    async def send_audio(self, pcm: bytes) -> None:
        if self.transport is None:
            raise LiveUnavailable("session is not connected")
        await self.transport.send_json(
            {
                "realtimeInput": {
                    "audio": {
                        "data": base64.b64encode(pcm).decode("ascii"),
                        "mimeType": "audio/pcm;rate=16000",
                    }
                }
            }
        )

    async def interrupt(self) -> None:
        """Barge-in: activityStart interrupts the model's current response."""
        if self.transport is None:
            return
        await self.transport.send_json({"realtimeInput": {"activityStart": {}}})
        await self.transport.send_json({"realtimeInput": {"activityEnd": {}}})

    async def tool_response(self, responses: List[Dict[str, Any]]) -> None:
        if self.transport is None:
            raise LiveUnavailable("session is not connected")
        await self.transport.send_json(
            {"toolResponse": {"functionResponses": responses}}
        )

    async def close(self) -> None:
        self.ready = False
        if self.transport is not None:
            await self.transport.close()

    async def events(self) -> AsyncIterator[Dict[str, Any]]:
        if self.transport is None:
            return
        while True:
            frame = await self.transport.receive()
            for event in map_server_message(frame):
                yield event


async def smoke_test(
    *, prompt: str = "Vyttila to Fort Kochi in a scooter", timeout_s: float = 15.0
) -> Dict[str, Any]:
    """One live turn: connect, ask, and time the first answer from the model.

    Every failure mode returns a described result instead of raising, so a spent
    quota can never surface as an unhandled API error during a recorded demo.
    """
    report: Dict[str, Any] = {
        "ok": False,
        "mode": "local",
        "model": config.GEMINI_LIVE_MODEL,
        "prompt": prompt,
        "target_ms": config.VOICE_ROUNDTRIP_TARGET_MS,
        "setup_ms": None,
        "rtt_ms": None,
        "events": [],
    }
    if not config.GEMINI_API_KEY:
        report["reason"] = "GEMINI_API_KEY is not configured"
        return report
    if not available():
        report["reason"] = "websockets client is not installed"
        return report

    session = GeminiLiveSession(
        language="en", vehicle="scooter", setup_timeout_s=min(10.0, timeout_s)
    )
    started = time.perf_counter()
    try:
        await session.connect()
        report["setup_ms"] = round((time.perf_counter() - started) * 1000, 1)
        sent = time.perf_counter()
        await session.send_text(prompt)
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout_s
        while True:
            remaining = deadline - loop.time()
            if remaining <= 0:
                raise asyncio.TimeoutError
            assert session.transport is not None
            frame = await asyncio.wait_for(session.transport.receive(), remaining)
            events = map_server_message(frame)
            for event in events:
                if event["type"] in {"audio", "text", "tool-call", "turn-complete"}:
                    report["events"].append(event["type"])
            if any(
                event["type"] in {"audio", "text", "tool-call"} for event in events
            ):
                report["rtt_ms"] = round((time.perf_counter() - sent) * 1000, 1)
                report["ok"] = True
                report["mode"] = "gemini"
                report["within_target"] = report["rtt_ms"] <= report["target_ms"]
                break
    except asyncio.TimeoutError:
        report["reason"] = "no model answer before the smoke timeout"
    except Exception as exc:  # noqa: BLE001 - describe, never raise
        detail = str(exc) or exc.__class__.__name__
        report["reason"] = detail
        report["quota_limited"] = "429" in detail or "quota" in detail.lower() or "resource_exhausted" in detail.lower()
    finally:
        try:
            await session.close()
        except Exception:  # noqa: BLE001
            pass
    return report
