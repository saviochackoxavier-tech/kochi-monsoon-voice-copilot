"""WebSocket bridge between the browser voice bar and the commute tools.

Frames from the browser (JSON text):
    {"type": "start", "language": "en|ml|manglish|auto", "vehicle": "suv"}
    {"type": "text", "text": "..."}          typed or transcribed command
    {"type": "interrupt"}                    barge-in
    {"type": "stop"}

Binary frames are 16-bit mono PCM at 16 kHz.  They are forwarded to Gemini and
never persisted; in local mode they are dropped after one notice.
"""

from __future__ import annotations

import asyncio
import json
import time
from typing import Any, Awaitable, Callable, Dict, List, Optional

from app import config
from app.services import gemini_live, voice_service

Emit = Callable[[Dict[str, Any]], Awaitable[None]]


class VoiceBridge:
    def __init__(
        self,
        emit: Emit,
        session_factory: Optional[Callable[..., gemini_live.GeminiLiveSession]] = None,
    ) -> None:
        self.emit = emit
        self._session_factory = session_factory or (lambda **kwargs: gemini_live.GeminiLiveSession(**kwargs))
        self.mode = "local"
        self.reason = ""
        self.language = "auto"
        self.vehicle = "suv"
        self.session: Optional[gemini_live.GeminiLiveSession] = None
        self._pump: Optional[asyncio.Task] = None
        self._muted = False
        self._audio_notice_sent = False
        self._turns = 0

    # ------------------------------------------------------------- lifecycle

    async def start(self, payload: Dict[str, Any]) -> None:
        self.language = str(payload.get("language") or "auto")
        self.vehicle = str(payload.get("vehicle") or "suv")
        self.reason = ""
        if config.GEMINI_API_KEY and gemini_live.available():
            try:
                session = self._session_factory(
                    language=self.language, vehicle=self.vehicle
                )
                await session.connect()
                self.session = session
                self.mode = "gemini"
                self._pump = asyncio.create_task(self._pump_events())
            except Exception as exc:  # noqa: BLE001 - fall back, never drop the call
                self.session = None
                self.mode = "local"
                self.reason = f"gemini unavailable: {exc}"
        else:
            self.mode = "local"
            self.reason = (
                "GEMINI_API_KEY is not configured"
                if not config.GEMINI_API_KEY
                else "websockets client is not installed"
            )
        await self.emit(
            {
                "type": "ready",
                "mode": self.mode,
                "reason": self.reason,
                "language": self.language,
                "vehicle": self.vehicle,
                "tools": list(voice_service.TOOL_NAMES),
                "latency_budget_ms": config.VOICE_LATENCY_BUDGET_MS,
            }
        )

    async def close(self) -> None:
        if self._pump is not None:
            self._pump.cancel()
            try:
                await self._pump
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
            self._pump = None
        if self.session is not None:
            try:
                await self.session.close()
            except Exception:  # noqa: BLE001
                pass
            self.session = None

    # --------------------------------------------------------------- inbound

    async def handle(self, message: Any) -> None:
        if isinstance(message, (bytes, bytearray)):
            await self._audio(bytes(message))
            return
        try:
            payload = json.loads(message)
        except (TypeError, ValueError):
            await self.emit({"type": "error", "message": "malformed frame"})
            return
        kind = payload.get("type")
        if kind == "start":
            await self.start(payload)
        elif kind == "text":
            await self._text(str(payload.get("text") or ""))
        elif kind == "interrupt":
            await self._interrupt()
        elif kind == "stop":
            await self.close()
        else:
            await self.emit({"type": "error", "message": f"unknown frame {kind!r}"})

    async def _audio(self, pcm: bytes) -> None:
        if not pcm:
            return
        if self.session is not None:
            await self.session.send_audio(pcm)
            return
        if not self._audio_notice_sent:
            self._audio_notice_sent = True
            await self.emit(
                {
                    "type": "notice",
                    "message": "AUDIO NEEDS GEMINI LIVE · TYPE OR DICTATE A COMMAND",
                }
            )

    async def _interrupt(self) -> None:
        self._muted = True
        if self.session is not None:
            await self.session.interrupt()
        await self.emit({"type": "interrupted"})

    # ---------------------------------------------------------------- turns

    async def _text(self, text: str) -> None:
        text = text.strip()
        if not text:
            return
        self._turns += 1
        self._muted = False
        if self.session is not None:
            await self.session.send_text(text)
            return
        await self._local_turn(text)

    async def _local_turn(self, text: str) -> None:
        started = time.perf_counter()
        parsed = voice_service.parse_intent(text, default_vehicle=self.vehicle)
        await self.emit(
            {
                "type": "transcript",
                "role": "user",
                "text": parsed["text"],
                "language": parsed["language"],
            }
        )
        if parsed["intent"] == "help":
            await self.emit(
                {
                    "type": "co-pilot",
                    "text": voice_service.help_text(parsed["language"]),
                    "language": parsed["language"],
                }
            )
            return

        tool, arguments = self._tool_for(parsed)
        try:
            result = await voice_service.execute_tool_call(
                tool, arguments, vehicle=parsed["vehicle"]
            )
        except Exception as exc:  # noqa: BLE001 - speak the failure, keep the link
            await self.emit(
                {
                    "type": "co-pilot",
                    "text": f"QUERY FAILED · {exc}",
                    "language": parsed["language"],
                }
            )
            return

        spoken = voice_service.spoken(result, parsed["language"])
        await self.emit(
            {"type": "co-pilot", "text": spoken, "language": parsed["language"]}
        )
        if result["intent"] == "route":
            await self.emit(
                {
                    "type": "route",
                    "origin": result["origin"],
                    "destination": result["destination"],
                    "vehicle": result["vehicle"],
                    "minutes": result["minutes"],
                    "mode": result["mode"],
                    "advisory": result["advisory"],
                    "path": result["path"],
                    "source": "voice",
                    "language": parsed["language"],
                }
            )
        else:
            await self.emit(
                {"type": "tool", "name": tool, "result": result, "language": parsed["language"]}
            )
        voice_service.record_latency((time.perf_counter() - started) * 1000.0)

    def _tool_for(self, parsed: Dict[str, Any]):
        if parsed["intent"] == "route":
            return "plot_commute_route", {
                "origin": parsed["origin"],
                "destination": parsed["destination"],
                "vehicle": parsed["vehicle"],
            }
        if parsed["intent"] == "clearance":
            return "vehicle_wading_limit", {"vehicle": parsed["vehicle"]}
        if parsed["intent"] == "sonar":
            return "submerged_hazard", {"node": parsed["origin"]}
        return "civic_hazard_brief", {
            "origin": parsed["origin"],
            "destination": parsed["destination"],
        }

    # ---------------------------------------------------------- gemini events

    async def _pump_events(self) -> None:
        session = self.session
        if session is None:
            return
        try:
            async for event in session.events():
                if event["type"] == "tool-call":
                    await self._run_calls(event["calls"])
                    continue
                if event["type"] == "turn-complete":
                    self._muted = False
                elif self._muted and event["type"] in {"audio", "text"}:
                    continue
                await self.emit(event)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            await self.emit({"type": "notice", "message": f"VOICE LINK CLOSED · {exc}"})

    async def _run_calls(self, calls: List[Dict[str, Any]]) -> None:
        started = time.perf_counter()
        responses = []
        for call in calls:
            name = str(call.get("name") or "")
            arguments = call.get("args") or {}
            try:
                result = await voice_service.execute_tool_call(
                    name, arguments, vehicle=self.vehicle
                )
            except Exception as exc:  # noqa: BLE001
                result = {"error": str(exc)}
            responses.append({"id": call.get("id"), "name": name, "response": result})
            if name == "plot_commute_route" and result.get("intent") == "route":
                await self.emit(
                    {
                        "type": "route",
                        "origin": result["origin"],
                        "destination": result["destination"],
                        "vehicle": result["vehicle"],
                        "minutes": result["minutes"],
                        "mode": result["mode"],
                        "advisory": result["advisory"],
                        "path": result["path"],
                        "source": "gemini",
                        "language": self.language,
                    }
                )
        if self.session is not None:
            await self.session.tool_response(responses)
        voice_service.record_latency((time.perf_counter() - started) * 1000.0)
