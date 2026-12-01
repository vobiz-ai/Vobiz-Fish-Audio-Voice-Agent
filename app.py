"""Vobiz + Gemini Live + Fish Audio voice agent: HTTP and WebSocket entry points.

Routes
    GET|POST  /answer            the number's answer URL: returns the <Stream> document
    POST      /transfer/{secret} <Dial> XML that hands the caller to TRANSFER_NUMBER
    WS        /media/{secret}    bidirectional audio, one socket per call
    POST      /hangup            call-ended webhook (logged; signature checked when a token is set)
    GET       /health            resolved configuration (no secrets)
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import logging
from contextlib import asynccontextmanager
from html import escape
from urllib.parse import parse_qsl

from dotenv import load_dotenv
from fastapi import FastAPI, Request, Response, WebSocket

import config as config_module
from bridge import Call, transfer_xml
from config import Config
from fish_tts import WarmTTS

log = logging.getLogger("app")


def valid_signature(url: str, nonce: str, signature: str, auth_token: str) -> bool:
    """Vobiz signs every callback: X-Vobiz-Signature-V3 = base64(HMAC-SHA256(auth token,
    callback URL without its query string + "." + X-Vobiz-Signature-V3-Nonce))."""
    if not (nonce and signature and auth_token):
        return False
    digest = hmac.new(auth_token.encode(), f"{url.split('?')[0]}.{nonce}".encode(), hashlib.sha256)
    return hmac.compare_digest(base64.b64encode(digest.digest()).decode(), signature)


def create_app(cfg: Config, tts: WarmTTS | None = None, live_factory=None) -> FastAPI:
    tts = tts or WarmTTS(cfg.fish_url, cfg.fish_api_key, cfg.tts_model, cfg.voice_id,
                          cfg.tts_sample_rate, cfg.tts_latency, cfg.tts_min_chunk,
                          cfg.tts_flush_after, cfg.tts_speed)
    active: set[Call] = set()
    secret_path = cfg.stream_secret or "stream"

    def signed(request: Request) -> bool:
        if not cfg.vobiz_auth_token:
            return True  # signature checks are off until VOBIZ_AUTH_TOKEN is set
        return valid_signature(f"https://{cfg.public_hostname}{request.url.path}",
                               request.headers.get("x-vobiz-signature-v3-nonce", ""),
                               request.headers.get("x-vobiz-signature-v3", ""),
                               cfg.vobiz_auth_token)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        tts.prime()  # the first caller's greeting should not wait for a socket either
        yield
        await tts.close()

    app = FastAPI(title="Vobiz + Gemini Live + Fish Audio voice agent", lifespan=lifespan)

    @app.api_route("/answer", methods=["GET", "POST"])
    async def answer(request: Request) -> Response:
        if not signed(request):
            log.warning("/answer refused: the Vobiz signature did not match")
            return Response(status_code=403)
        host = escape(cfg.public_hostname)
        # keepCallAlive holds the call open for the stream; bidirectional needs audioTrack=inbound.
        xml = (
            '<?xml version="1.0" encoding="UTF-8"?>\n<Response>\n'
            '  <Stream bidirectional="true" audioTrack="inbound" keepCallAlive="true"'
            ' contentType="audio/x-mulaw;rate=8000">\n'
            f"    wss://{host}/media/{secret_path}\n"
            "  </Stream>\n</Response>\n"
        )
        return Response(content=xml, media_type="text/xml")

    @app.api_route("/transfer/{secret}", methods=["GET", "POST"])
    async def transfer(secret: str, request: Request) -> Response:
        """Vobiz fetches this after the agent asks it to move the caller: XML that dials the human."""
        if (not cfg.transfer_number or not hmac.compare_digest(secret.encode(), secret_path.encode())
                or not signed(request)):
            return Response(status_code=403)
        return Response(content=transfer_xml(cfg), media_type="text/xml")

    @app.websocket("/media/{secret}")
    async def media(websocket: WebSocket, secret: str) -> None:
        # Checked before accept(): an accepted socket opens billed Gemini and Fish Audio sessions.
        if not hmac.compare_digest(secret.encode(), secret_path.encode()):
            await websocket.close(code=1008)
            return
        if len(active) >= cfg.max_calls:
            log.warning("call refused: MAX_CALLS=%d reached", cfg.max_calls)
            await websocket.close(code=1013)
            return
        await websocket.accept()
        call = Call(websocket, cfg, tts, live_factory(cfg) if live_factory else None)
        active.add(call)
        try:
            await call.run()
        finally:
            active.discard(call)

    @app.post("/hangup")
    async def hangup(request: Request) -> Response:
        form = dict(parse_qsl((await request.body()).decode()))
        if not signed(request):  # this webhook only logs, so a bad signature is logged, not acted on
            log.warning("/hangup: the Vobiz signature did not match")
        log.info("hangup: call=%s duration=%s cause=%s", form.get("CallUUID"),
                 form.get("Duration"), form.get("HangupCause"))
        return Response(status_code=204)

    @app.get("/health")
    async def health() -> dict:
        return {
            "status": "ok",
            "active_calls": len(active),
            "pipeline": cfg.pipeline,
            **({"stt_model": cfg.stt_model, "stt_turn_mode": cfg.stt_turn_mode, "stt_eager": cfg.stt_eager,
                "llm_models": list(cfg.llm_models), "llm_parallel": cfg.llm_parallel}
               if cfg.pipeline == "fish" else {"live_model": cfg.live_model, "silence_ms": cfg.silence_ms}),
            "tts_model": cfg.tts_model,
            "voice_id": cfg.voice_id,
            "tts_speed": cfg.tts_speed,
            "fish_url": cfg.fish_url,
            "stream_secret": "set" if cfg.stream_secret else "UNSET",
            "signature_check": "on" if cfg.vobiz_auth_token else "off",
            "max_call_s": cfg.max_call_s,
            "log_transcripts": cfg.log_transcripts,
        }

    return app


def _build() -> FastAPI:
    load_dotenv()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    cfg = config_module.load()
    if not cfg.stream_secret:
        log.warning("STREAM_SECRET is unset: anyone who knows the hostname can open billed sessions")
    if not cfg.vobiz_auth_token:
        log.warning("VOBIZ_AUTH_TOKEN is unset: Vobiz webhook signatures are not checked")
    return create_app(cfg)


def __getattr__(name: str):  # `uvicorn app:app` builds lazily so tests can import this module
    if name == "app":
        globals()["app"] = _build()
        return globals()["app"]
    raise AttributeError(name)


if __name__ == "__main__":
    import uvicorn

    load_dotenv()
    c = config_module.load()
    uvicorn.run(_build(), host=c.bind_host, port=c.http_port, log_level="warning")
