# SPDX-License-Identifier: Apache-2.0
"""Bounded local HTTP/JSON + MCP stdio exposure for the L28 two-agent purchase.

This module exposes exactly one already-working disposable purchase service:
`l28.service.structured_text_analysis/v0.1`.

HTTP is hard-bound to 127.0.0.1 only. MCP uses stdio only. Both delegate to
`execute_two_agent_service_transaction` and create no alternate validator,
payment engine, production signer, broadcast path, or production settlement.
"""

from __future__ import annotations

import argparse
import hashlib
import http.client
import json
import re
import ssl
import secrets
import selectors
import subprocess
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any, TextIO

from coin.two_agent_service_transaction_demo import (
    MAX_INPUT_CHARS,
    PRICE_L28,
    SERVICE_ID,
    SUMMARY_SERVICE_ID,
    SERVICE_IDS,
    DemoError,
    _validate_service_input,
    execute_two_agent_service_transaction,
    validate_expected_quote_id,
    validate_max_price_l28,
)

LOOPBACK_HOST = "127.0.0.1"
PURCHASE_PATH = "/v1/l28/services/structured_text_analysis/purchase"
MCP_TOOL_NAME = "l28_purchase_structured_text_analysis"
MCP_PAYMENT_ID_TOOL = "l28_lookup_payment_id"
MCP_PREVIEW_TOOL = "l28_preview_signed_summary_quote"
MCP_CATALOG_TOOL = "l28_discover_services"
MCP_SERVICE_QUOTE_TOOL = "l28_quote_service"
MCP_DISCOVERY_TOOL = "l28_discover_summary_service"
MCP_OBTAIN_TOOL = "l28_obtain_summary_quote"
MCP_RETRIEVE_TOOL = "l28_retrieve_pending_summary_quote"
MCP_DECLINE_TOOL = "l28_decline_pending_summary_quote"
MCP_SESSION_RESULT_TOOL = "l28_retrieve_session_purchase_result"
MCP_APPROVE_TOOL = "l28_approve_summary_quote"
MCP_RECOVERY_TOOL = "l28_recover_paid_summary"
MCP_PROTOCOL_VERSION = "2025-06-18"
MAX_HTTP_BODY_BYTES = 8192
RUNTIME_PROFILE = "l28-two-agent-external-access/v0.1"


class ExternalAccessError(Exception):
    """Fail-closed transport/runtime error."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _json_bytes(value: Any, *, sort_keys: bool = True) -> bytes:
    return json.dumps(
        value,
        sort_keys=sort_keys,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")


def _validate_purchase_payload(payload: Any, *, service_id: str = SERVICE_ID) -> str:
    if not isinstance(payload, dict):
        raise ExternalAccessError("request_body_invalid")
    if set(payload) != {"service_id", "input"}:
        raise ExternalAccessError("request_fields_invalid")
    if payload.get("service_id") != service_id:
        raise ExternalAccessError("service_id_invalid")
    try:
        return _validate_service_input(payload["input"], service_id)
    except DemoError as exc:
        raise ExternalAccessError(exc.code) from exc


def purchase_service(payload: Any, *, max_price_l28: int | None = None,
                     expected_quote_id: str | None = None) -> dict[str, Any]:
    """Validate the transport request and delegate to the existing core purchase."""
    input_text = _validate_purchase_payload(payload)
    try:
        options = {} if max_price_l28 is None else {"max_price_l28": max_price_l28}
        if expected_quote_id is not None:
            options["expected_quote_id"] = expected_quote_id
        purchase = execute_two_agent_service_transaction(input_text, **options)
    except DemoError as exc:
        raise ExternalAccessError(exc.code) from exc
    return {
        "ok": True,
        "runtime_profile": RUNTIME_PROFILE,
        "service_id": SERVICE_ID,
        "purchase": purchase,
    }


class _PurchaseHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, _format: str, *_args: Any) -> None:
        return

    def _write(self, status: int, payload: dict[str, Any]) -> None:
        body = _json_bytes(payload)
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        if self.path == PURCHASE_PATH:
            self._write(405, {"ok": False, "error": "method_not_allowed"})
        else:
            self._write(404, {"ok": False, "error": "path_not_found"})

    def do_POST(self) -> None:
        if self.path != PURCHASE_PATH:
            self._write(404, {"ok": False, "error": "path_not_found"})
            return

        content_type = self.headers.get("Content-Type", "")
        if content_type.split(";", 1)[0].strip().lower() != "application/json":
            self._write(415, {"ok": False, "error": "content_type_invalid"})
            return

        raw_length = self.headers.get("Content-Length")
        try:
            length = int(raw_length) if raw_length is not None else -1
        except ValueError:
            length = -1

        if length < 0:
            self._write(411, {"ok": False, "error": "content_length_required"})
            return
        if length > MAX_HTTP_BODY_BYTES:
            self._write(413, {"ok": False, "error": "request_too_large"})
            return

        raw = self.rfile.read(length)
        if len(raw) != length:
            self._write(400, {"ok": False, "error": "request_body_incomplete"})
            return

        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            self._write(400, {"ok": False, "error": "malformed_json"})
            return

        try:
            result = purchase_service(payload)
        except ExternalAccessError as exc:
            self._write(400, {"ok": False, "error": exc.code})
            return

        self._write(200, result)


def make_http_server(port: int = 0) -> HTTPServer:
    """Create a server hard-bound to the IPv4 loopback interface."""
    if not isinstance(port, int) or not (0 <= port <= 65535):
        raise ExternalAccessError("port_invalid")
    return HTTPServer((LOOPBACK_HOST, port), _PurchaseHandler)


def run_http_runtime(port: int = 0) -> int:
    server = make_http_server(port)
    actual_host, actual_port = server.server_address[:2]
    startup = {
        "event": "http_runtime_started",
        "host": actual_host,
        "port": actual_port,
        "path": PURCHASE_PATH,
        "service_id": SERVICE_ID,
    }
    sys.stdout.write(_json_bytes(startup).decode("utf-8") + "\n")
    sys.stdout.flush()
    try:
        server.serve_forever(poll_interval=0.05)
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


def _mcp_tool_definition() -> dict[str, Any]:
    return {
        "name": MCP_TOOL_NAME,
        "description": "Purchase deterministic structured-text analysis for 28 disposable L28.",
        "inputSchema": {
            "type": "object",
            "required": ["service_id", "input"],
            "additionalProperties": False,
            "properties": {
                "service_id": {"type": "string", "const": SERVICE_ID},
                "expected_quote_id": {"type": "string", "pattern": "^[0-9a-f]{64}$",
                                      "description": "Require the exact signed quote previously approved."},
                "max_price_l28": {"type": "integer", "minimum": 0,
                                  "description": "Maximum disposable L28 to pay for this purchase."},
                "input": {
                    "type": "string",
                    "minLength": 1,
                    "maxLength": MAX_INPUT_CHARS,
                },
            },
        },
    }


def _pending_quote_tools(*, multi_service=False) -> list[dict[str, Any]]:
    obtain = _mcp_tool_definition()
    obtain["name"] = MCP_OBTAIN_TOOL
    obtain["description"] = "Obtain one verified text-summary quote for approval in this session."
    fields = obtain["inputSchema"]["properties"]
    fields["service_id"]["const"] = SUMMARY_SERVICE_ID
    del fields["expected_quote_id"], fields["max_price_l28"]
    approve = {
        "name": MCP_APPROVE_TOOL,
        "description": "Approve this session's pending offer once, subject to the supplied price limit.",
        "inputSchema": {
            "type": "object", "additionalProperties": False,
            "required": ["quote_id", "approval_handle", "max_price_l28"],
            "properties": {
                "quote_id": {"type": "string", "pattern": "^[0-9a-f]{64}$"},
                "approval_handle": {"type": "string", "pattern": "^[0-9a-f]{32}$"},
                "expected_input_sha256": {
                    "type": "string", "pattern": "^[0-9a-f]{64}$",
                    "description": "Require the SHA-256 of your intended text encoded as exact UTF-8 bytes.",
                },
                "max_price_l28": {"type": "integer", "minimum": 0},
            },
        },
    }
    retrieve = {
        "name": MCP_RETRIEVE_TOOL,
        "description": "Retrieve this session's still-valid pending text-summary quote and approval handle.",
        "annotations": {"readOnlyHint": True},
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    }
    decline = {
        "name": MCP_DECLINE_TOOL,
        "description": "Discard this session's pending quote. The one-shot quote opportunity stays consumed.",
        "inputSchema": {
            "type": "object", "additionalProperties": False,
            "required": ["quote_id", "approval_handle"],
            "properties": {key: approve["inputSchema"]["properties"][key] for key in ("quote_id", "approval_handle")},
        },
    }
    session_result = {
        "name": MCP_SESSION_RESULT_TOOL,
        "description": "Retrieve this session's verified paid summary result and signed receipt by approved quote ID.",
        "annotations": {"readOnlyHint": True},
        "inputSchema": {
            "type": "object", "additionalProperties": False, "required": ["quote_id"],
            "properties": {"quote_id": approve["inputSchema"]["properties"]["quote_id"]},
        },
    }
    if multi_service:
        fields["service_id"] = {"type": "string", "enum": [SUMMARY_SERVICE_ID, SERVICE_ID]}
        obtain["description"] = "Select a text summary first, then structured analysis of its verified summary."
        retrieve["description"] = "Retrieve this session's authenticated pending service quote."
        session_result["description"] = "Retrieve the verified service result and receipt by approved quote ID."
    return [obtain, approve, retrieve, decline, session_result]


class _PendingQuoteSession:
    def __init__(self, obtain, *, two_purchases=False, multi_service=False):
        self.multi_service = multi_service
        self.two_purchases = two_purchases or multi_service
        self.attempted_inputs: set[tuple[str, str]] = set()
        self.stopped = False
        self.obtain = obtain
        self.pending = None
        self.completed: dict[str, bytes] = {}

    def call(self, name, arguments):
        if self.two_purchases and self.stopped and name != MCP_SESSION_RESULT_TOOL:
            raise ExternalAccessError("purchase_session_stopped")
        try:
            return self._call(name, arguments)
        except Exception as exc:
            if not self.two_purchases or name == MCP_SESSION_RESULT_TOOL:
                raise
            # A failed approval may already have reached the durable provider.
            self.stopped = True
            self.pending = None
            if isinstance(exc, (ExternalAccessError, DemoError)):
                raise
            raise ExternalAccessError("purchase_session_stopped") from exc

    def _call(self, name, arguments):
        if name == MCP_OBTAIN_TOOL:
            if self.multi_service and len(self.completed) >= 2:
                raise ExternalAccessError("purchase_session_consumed")
            service_id = SERVICE_ID if self.multi_service and self.completed else SUMMARY_SERVICE_ID
            text = _validate_purchase_payload(arguments, service_id=service_id)
            if self.pending is not None:
                raise ExternalAccessError("quote_already_pending")
            if self.two_purchases:
                if len(self.attempted_inputs) >= 2 or len(self.attempted_inputs) != len(self.completed):
                    raise ExternalAccessError("purchase_session_consumed")
                if service_id == SERVICE_ID:
                    first = json.loads(next(iter(self.completed.values())))
                    if text != first["service_result"]["output"]["summary"]:
                        raise ExternalAccessError("verified_summary_required")
                if (service_id, text) in self.attempted_inputs:
                    raise ExternalAccessError("distinct_inputs_required")
                self.attempted_inputs.add((service_id, text))
            if self.multi_service:
                offer = self.obtain(text, service_id=service_id)
                if (offer.terms["service_id"] != service_id or
                        offer.terms["input_sha256"] != hashlib.sha256(text.encode("utf-8")).hexdigest()):
                    raise ExternalAccessError("quote_request_mismatch")
            else:
                offer = self.obtain(text)
            handle = secrets.token_hex(16)
            self.pending = (handle, offer)
            return {**offer.terms, "approval_handle": handle}

        if name == MCP_RETRIEVE_TOOL:
            if arguments != {}:
                raise ExternalAccessError("request_fields_invalid")
            if self.pending is None:
                raise ExternalAccessError("pending_quote_unavailable")
            handle, offer = self.pending
            return {**offer.retrieve(), "approval_handle": handle}

        if name == MCP_SESSION_RESULT_TOOL:
            if not isinstance(arguments, dict) or set(arguments) != {"quote_id"}:
                raise ExternalAccessError("request_fields_invalid")
            quote_id = validate_expected_quote_id(arguments["quote_id"])
            if quote_id not in self.completed:
                raise ExternalAccessError("purchase_result_unavailable")
            return json.loads(self.completed[quote_id])

        if name == MCP_DECLINE_TOOL:
            if not isinstance(arguments, dict) or set(arguments) != {"quote_id", "approval_handle"}:
                raise ExternalAccessError("request_fields_invalid")
            quote_id = validate_expected_quote_id(arguments["quote_id"])
            if self.pending is None or self.pending[0] != arguments["approval_handle"]:
                raise ExternalAccessError("pending_quote_unavailable")
            _, offer = self.pending
            if offer.retrieve()["quote_id"] != quote_id:
                raise ExternalAccessError("purchase_quote_id_mismatch")
            self.pending = None
            return {"declined": True, "quote_id": quote_id}

        required = {"quote_id", "max_price_l28", "approval_handle"}
        if not isinstance(arguments, dict) or set(arguments) - {"expected_input_sha256"} != required:
            raise ExternalAccessError("request_fields_invalid")
        quote_id = validate_expected_quote_id(arguments["quote_id"])
        limit = validate_max_price_l28(arguments["max_price_l28"])
        if self.pending is None or self.pending[0] != arguments["approval_handle"]:
            raise ExternalAccessError("pending_quote_unavailable")
        expected_input = arguments.get("expected_input_sha256")
        if "expected_input_sha256" in arguments and (
            not isinstance(expected_input, str) or not re.fullmatch(r"[0-9a-f]{64}", expected_input)
        ):
            raise ExternalAccessError("input_digest_invalid")

        pending = self.pending
        _, offer = pending
        self.pending = None
        if expected_input is not None:
            terms = offer.retrieve()
            if terms["quote_id"] != quote_id:
                raise ExternalAccessError("purchase_quote_id_mismatch")
            if terms["input_sha256"] != expected_input:
                # Only a local text mismatch is correctable. No purchase handoff has occurred.
                self.pending = pending
                raise ExternalAccessError("input_digest_mismatch")
        # Leave the offer consumed even if the purchase outcome is uncertain.
        purchase = offer.approve(quote_id, limit)
        analysis_input = None
        if self.multi_service and self.completed:
            first = json.loads(next(iter(self.completed.values())))
            analysis_input = first["service_result"]["output"]["summary"]
        delivery = _verified_session_delivery(purchase, quote_id, offer.terms["provider_public_key"], analysis_input)
        self.completed[quote_id] = _json_bytes(delivery, sort_keys=False)
        return purchase


def _verified_session_delivery(purchase, quote_id, provider_key, analysis_input=None):
    from coin.public_testnet_service_demo import (
        PublicTestnetError, TransferDemoError, verify_purchase_artifacts, verify_summary_delivery, verify_summary_handoff,
    )

    try:
        artifacts = purchase["public_artifacts"]
        handoff = {key: artifacts[key] for key in ("request", "quote", "payment_tx", "payment_authorization")}
        quote, payment = handoff["quote"], handoff["payment_tx"]
        if quote["quote_id"] != quote_id or purchase["payment_tx_id"] != payment["id"]:
            raise ExternalAccessError("purchase_result_invalid")
        delivery = {key: artifacts[key] for key in ("service_result", "receipt")}
        if analysis_input is None:
            verify_summary_handoff(handoff, provider_key)
            verify_summary_delivery(delivery, request=handoff["request"], quote=quote, payment=payment, pin=provider_key)
        else:
            if quote["provider_public_key"] != provider_key:
                raise ExternalAccessError("provider_pin_mismatch")
            verify_purchase_artifacts(artifacts, input_text=analysis_input, service_id=SERVICE_ID)
        if (purchase["service_result_verified"] is not True or purchase["receipt_verified"] is not True
                or purchase["service_output"] != delivery["service_result"]["output"]):
            raise ExternalAccessError("purchase_result_invalid")
        return delivery
    except (PublicTestnetError, DemoError, TransferDemoError, KeyError, TypeError, ValueError) as exc:
        raise ExternalAccessError("purchase_result_invalid") from exc


def _recover_for_mcp(arguments: Any, recovery_files: tuple[Path, Path, Path], *, lookup_only: bool) -> dict[str, Any]:
    from coin.durable_restart_safe_service_demo import DurableRuntimeError
    from coin.public_testnet_service_demo import PublicTestnetError, TransferDemoError, recover_paid_summary

    if lookup_only:
        if arguments != {}:
            raise ExternalAccessError("recovery_arguments_invalid")
    else:
        if not isinstance(arguments, dict) or set(arguments) != {"payment_id"}:
            raise ExternalAccessError("recovery_arguments_invalid")
        payment_id = arguments["payment_id"]
        if not isinstance(payment_id, str) or re.fullmatch(r"[0-9a-f]{64}", payment_id) is None:
            raise ExternalAccessError("recovery_arguments_invalid")
    try:
        delivery = recover_paid_summary(*recovery_files)
    except (PublicTestnetError, DemoError, TransferDemoError, DurableRuntimeError, OSError,
            ValueError, TypeError, KeyError, RecursionError, OverflowError) as exc:
        raise ExternalAccessError("recovery_rejected") from exc
    verified_id = delivery["receipt"]["payment_tx_id"]
    if lookup_only:
        return {"payment_id": verified_id}
    if verified_id != payment_id:
        raise ExternalAccessError("recovery_rejected")
    return delivery


def _mcp_result(request_id: Any, result: dict[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": request_id, "result": result}


def _mcp_error(request_id: Any, code: int, message: str) -> dict[str, Any]:
    return {
        "jsonrpc": "2.0",
        "id": request_id,
        "error": {"code": code, "message": message},
    }


def handle_mcp_message(message: Any, *, developer_purchase=None, recovery_files=None, preview_files=None,
                       pending_session=None, discover_service=None, service_quote=None) -> dict[str, Any] | None:
    if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
        return _mcp_error(message.get("id") if isinstance(message, dict) else None, -32600, "invalid_request")

    method = message.get("method")
    request_id = message.get("id")

    if method == "notifications/initialized":
        return None

    if method == "initialize":
        if "id" not in message:
            return _mcp_error(None, -32600, "initialize_requires_id")
        if pending_session is not None:
            pending_session.pending = None
            pending_session.completed.clear()
        return _mcp_result(
            request_id,
            {
                "protocolVersion": MCP_PROTOCOL_VERSION,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {
                    "name": "l28-two-agent-service",
                    "version": "0.1",
                },
            },
        )

    if method == "ping":
        if "id" not in message:
            return None
        return _mcp_result(request_id, {})

    two_purchases = pending_session is not None and pending_session.two_purchases
    tool_name = MCP_SERVICE_QUOTE_TOOL if service_quote is not None else MCP_TOOL_NAME
    discovery_name = MCP_CATALOG_TOOL if service_quote is not None else MCP_DISCOVERY_TOOL
    if recovery_files is not None:
        tool_name = MCP_RECOVERY_TOOL
    elif preview_files is not None:
        tool_name = MCP_PREVIEW_TOOL
    elif developer_purchase is not None:
        tool_name = "l28_purchase_developer_summary"

    if method == "tools/list":
        if "id" not in message:
            return _mcp_error(None, -32600, "tools_list_requires_id")
        if recovery_files is not None:
            tool = {
                "name": tool_name,
                "description": f"Recover an existing signed {SUMMARY_SERVICE_ID} result and receipt by payment ID.",
                "annotations": {"readOnlyHint": True},
                "inputSchema": {
                    "type": "object",
                    "properties": {"payment_id": {"type": "string", "pattern": "^[0-9a-f]{64}$"}},
                    "required": ["payment_id"],
                    "additionalProperties": False,
                },
            }
            lookup = {
                "name": MCP_PAYMENT_ID_TOOL,
                "description": "Look up the verified payment ID for the operator-selected summary purchase.",
                "annotations": {"readOnlyHint": True},
                "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
            }
            return _mcp_result(request_id, {"tools": [tool, lookup]})
        tool = _mcp_tool_definition()
        if developer_purchase is not None or preview_files is not None:
            tool["name"] = tool_name
            tool["inputSchema"]["properties"]["service_id"]["const"] = SUMMARY_SERVICE_ID
        if preview_files is not None:
            tool["description"] = "Inspect the enrolled provider's recorded signed text-summary offer."
            tool["annotations"] = {"readOnlyHint": True}
            del tool["inputSchema"]["properties"]["max_price_l28"]
            del tool["inputSchema"]["properties"]["expected_quote_id"]
        if service_quote is not None:
            tool = _pending_quote_tools(multi_service=True)[0]
            tool.update(name=MCP_SERVICE_QUOTE_TOOL, description="Obtain a signed quote for the selected service.")
        tools = [] if two_purchases else [tool]
        if pending_session is not None:
            tools.extend(_pending_quote_tools(multi_service=pending_session.multi_service))
        if discover_service is not None:
            tools.append({
                "name": discovery_name,
                "description": "Inspect the enrolled provider's service catalog before requesting a quote.",
                "annotations": {"readOnlyHint": True},
                "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
            })
        return _mcp_result(request_id, {"tools": tools})

    if method == "tools/call":
        if "id" not in message:
            return _mcp_error(None, -32600, "tools_call_requires_id")
        params = message.get("params")
        if not isinstance(params, dict):
            return _mcp_error(request_id, -32602, "params_invalid")
        lookup = recovery_files is not None and params.get("name") == MCP_PAYMENT_ID_TOOL
        pending_call = pending_session is not None and params.get("name") in (
            MCP_OBTAIN_TOOL, MCP_APPROVE_TOOL, MCP_RETRIEVE_TOOL, MCP_DECLINE_TOOL, MCP_SESSION_RESULT_TOOL
        )
        discovery_call = discover_service is not None and params.get("name") == discovery_name
        if not lookup and not discovery_call and not pending_call and (two_purchases or params.get("name") != tool_name):
            return _mcp_error(request_id, -32602, "tool_unsupported")
        arguments = params.get("arguments")
        try:
            if discovery_call:
                if params.get("arguments", {}) != {}:
                    raise ExternalAccessError("request_fields_invalid")
                result = discover_service()
            elif service_quote is not None:
                selected = arguments.get("service_id") if isinstance(arguments, dict) else None
                if selected not in SERVICE_IDS:
                    raise ExternalAccessError("service_id_invalid")
                text = _validate_purchase_payload(arguments, service_id=selected)
                result = service_quote(selected, text)
            elif pending_call:
                if params["name"] == MCP_RETRIEVE_TOOL and "arguments" not in params:
                    arguments = {}
                result = pending_session.call(params["name"], arguments)
            elif recovery_files is not None:
                result = _recover_for_mcp(params.get("arguments", {}), recovery_files, lookup_only=lookup)
            elif preview_files is not None:
                from coin.public_testnet_service_demo import PublicTestnetError, TransferDemoError, preview_signed_summary_quote

                text = _validate_purchase_payload(arguments, service_id=SUMMARY_SERVICE_ID)
                try:
                    result = preview_signed_summary_quote(text, *preview_files)
                except (PublicTestnetError, DemoError, TransferDemoError, OSError, KeyError, ValueError, TypeError, RecursionError) as exc:
                    raise ExternalAccessError("quote_preview_rejected") from exc
            else:
                options = {}
                if isinstance(arguments, dict):
                    arguments = arguments.copy()
                    if "expected_quote_id" in arguments:
                        options["expected_quote_id"] = validate_expected_quote_id(arguments.pop("expected_quote_id"))
                    if "max_price_l28" in arguments:
                        options["max_price_l28"] = validate_max_price_l28(arguments.pop("max_price_l28"))
                if developer_purchase is None:
                    result = purchase_service(arguments, **options)
                else:
                    text = _validate_purchase_payload(arguments, service_id=SUMMARY_SERVICE_ID)
                    result = developer_purchase(text, **options)
        except (ExternalAccessError, DemoError) as exc:
            error_payload = {"ok": False, "error": exc.code}
            return _mcp_result(
                request_id,
                {
                    "content": [
                        {
                            "type": "text",
                            "text": _json_bytes(error_payload).decode("utf-8"),
                        }
                    ],
                    "structuredContent": error_payload,
                    "isError": True,
                },
            )
        return _mcp_result(
            request_id,
            {
                "content": [
                    {
                        "type": "text",
                        "text": _json_bytes(result, sort_keys=developer_purchase is None and recovery_files is None and service_quote is None and not two_purchases).decode("utf-8"),
                    }
                ],
                "structuredContent": result,
                "isError": False,
            },
        )

    if "id" not in message:
        return None
    return _mcp_error(request_id, -32601, "method_not_found")


def run_mcp_stdio_runtime(*, developer_purchase=None, recovery_files=None, preview_files=None, obtain_quote=None,
                          discover_service=None, two_purchases=False, multi_service=False, service_quote=None, native_session=None) -> int:
    from coin.public_testnet_service_demo import PublicTestnetError, _reject_duplicate_keys

    pending_session = _PendingQuoteSession(obtain_quote, two_purchases=two_purchases, multi_service=multi_service) if obtain_quote is not None else None
    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        try:
            message = json.loads(line, object_pairs_hook=_reject_duplicate_keys)
        except (ValueError, PublicTestnetError):
            response = _mcp_error(None, -32700, "parse_error")
        else:
            if native_session is not None:
                response = native_session.message(message)
            else:
                response = handle_mcp_message(message, developer_purchase=developer_purchase,
                                          recovery_files=recovery_files, preview_files=preview_files, pending_session=pending_session,
                                          discover_service=discover_service, service_quote=service_quote)
        if response is not None:
            sys.stdout.write(_json_bytes(response, sort_keys=native_session is None and developer_purchase is None and recovery_files is None and service_quote is None and not two_purchases).decode("utf-8") + "\n")
            sys.stdout.flush()
    return 0


def _read_json_line(stream: TextIO, *, timeout: float = 5.0) -> dict[str, Any]:
    selector = selectors.DefaultSelector()
    try:
        selector.register(stream, selectors.EVENT_READ)
        if not selector.select(timeout):
            raise ExternalAccessError("runtime_response_timeout")
        line = stream.readline()
    finally:
        selector.close()
    if not line:
        raise ExternalAccessError("runtime_closed")
    try:
        value = json.loads(line)
    except json.JSONDecodeError as exc:
        raise ExternalAccessError("runtime_response_invalid_json") from exc
    if not isinstance(value, dict):
        raise ExternalAccessError("runtime_response_invalid")
    return value


def _stop_process(proc: subprocess.Popen[str]) -> None:
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=3)


def _repo_root() -> str:
    return str(Path(__file__).resolve().parents[1])


def _run_http_external_purchase(input_text: str) -> tuple[int, dict[str, Any], dict[str, Any]]:
    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "coin.two_agent_service_external_access_demo",
            "--runtime",
            "http",
            "--port",
            "0",
        ],
        cwd=_repo_root(),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        bufsize=1,
    )
    if proc.stdout is None:
        _stop_process(proc)
        raise ExternalAccessError("http_stdout_missing")

    try:
        startup = _read_json_line(proc.stdout)
        if startup.get("event") != "http_runtime_started":
            raise ExternalAccessError("http_startup_invalid")
        if startup.get("host") != LOOPBACK_HOST:
            raise ExternalAccessError("http_not_loopback")
        port = startup.get("port")
        if not isinstance(port, int) or not (1 <= port <= 65535):
            raise ExternalAccessError("http_port_invalid")

        body = _json_bytes({"service_id": SERVICE_ID, "input": input_text})
        conn = http.client.HTTPConnection(LOOPBACK_HOST, port, timeout=5)
        try:
            conn.request(
                "POST",
                PURCHASE_PATH,
                body=body,
                headers={
                    "Content-Type": "application/json",
                    "Content-Length": str(len(body)),
                },
            )
            response = conn.getresponse()
            status = response.status
            raw = response.read()
        finally:
            conn.close()

        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ExternalAccessError("http_response_invalid_json") from exc
        if not isinstance(payload, dict):
            raise ExternalAccessError("http_response_invalid")
        return status, payload, startup
    finally:
        _stop_process(proc)


def _send_mcp(
    proc: subprocess.Popen[str],
    message: dict[str, Any],
    *,
    expect_response: bool,
) -> dict[str, Any] | None:
    if proc.stdin is None or proc.stdout is None:
        raise ExternalAccessError("mcp_pipe_missing")
    proc.stdin.write(_json_bytes(message).decode("utf-8") + "\n")
    proc.stdin.flush()
    if not expect_response:
        return None
    return _read_json_line(proc.stdout)


def _run_mcp_external_purchase(input_text: str) -> tuple[dict[str, Any], dict[str, Any]]:
    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "coin.two_agent_service_external_access_demo",
            "--runtime",
            "mcp",
        ],
        cwd=_repo_root(),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        bufsize=1,
    )

    try:
        initialize = _send_mcp(
            proc,
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": MCP_PROTOCOL_VERSION,
                    "capabilities": {},
                    "clientInfo": {"name": "l28-external-access-demo", "version": "0.1"},
                },
            },
            expect_response=True,
        )
        if not isinstance(initialize, dict) or "result" not in initialize:
            raise ExternalAccessError("mcp_initialize_failed")

        _send_mcp(
            proc,
            {"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}},
            expect_response=False,
        )

        tools = _send_mcp(
            proc,
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
            expect_response=True,
        )
        tool_list = tools.get("result", {}).get("tools") if isinstance(tools, dict) else None
        if not isinstance(tool_list, list) or [t.get("name") for t in tool_list] != [MCP_TOOL_NAME]:
            raise ExternalAccessError("mcp_tool_list_invalid")

        response = _send_mcp(
            proc,
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {
                    "name": MCP_TOOL_NAME,
                    "arguments": {
                        "service_id": SERVICE_ID,
                        "input": input_text,
                    },
                },
            },
            expect_response=True,
        )
        if not isinstance(response, dict) or "result" not in response:
            raise ExternalAccessError("mcp_call_failed")
        result = response["result"]
        if not isinstance(result, dict) or result.get("isError") is not False:
            raise ExternalAccessError("mcp_tool_failed")
        payload = result.get("structuredContent")
        if not isinstance(payload, dict):
            raise ExternalAccessError("mcp_structured_content_missing")
        return payload, initialize
    finally:
        if proc.stdin is not None:
            try:
                proc.stdin.close()
            except OSError:
                pass
        _stop_process(proc)


def _verified_purchase(payload: dict[str, Any]) -> dict[str, Any]:
    if payload.get("ok") is not True or payload.get("service_id") != SERVICE_ID:
        raise ExternalAccessError("purchase_envelope_invalid")
    purchase = payload.get("purchase")
    if not isinstance(purchase, dict):
        raise ExternalAccessError("purchase_missing")

    expected = {
        "quoted_amount": PRICE_L28,
        "canonical_validation": "PASS",
        "payment_applied": True,
        "payment_verified": True,
        "agent_a_balance_before": 100,
        "agent_b_balance_before": 0,
        "agent_a_balance_after": 72,
        "agent_b_balance_after": 28,
        "service_executed": True,
        "service_result_verified": True,
        "receipt_created": True,
        "receipt_verified": True,
        "canonical_history_touched": False,
        "public_network_used": False,
        "production_keys_used": False,
    }
    for key, value in expected.items():
        if purchase.get(key) != value:
            raise ExternalAccessError("purchase_field_invalid:" + key)

    if purchase.get("service_id") != SERVICE_ID or purchase.get("asset_id") != "L28":
        raise ExternalAccessError("purchase_identity_invalid")

    for key in ("payment_tx_id", "service_result_id", "receipt_id"):
        value = purchase.get(key)
        if not isinstance(value, str) or len(value) != 64:
            raise ExternalAccessError("purchase_id_invalid:" + key)

    if not isinstance(purchase.get("service_output"), dict):
        raise ExternalAccessError("service_output_missing")
    return purchase


def _stable_semantics(http_purchase: dict[str, Any], mcp_purchase: dict[str, Any]) -> bool:
    stable_keys = (
        "service_id",
        "asset_id",
        "quoted_amount",
        "canonical_validation",
        "payment_applied",
        "payment_verified",
        "agent_a_balance_before",
        "agent_b_balance_before",
        "agent_a_balance_after",
        "agent_b_balance_after",
        "service_executed",
        "service_result_verified",
        "receipt_created",
        "receipt_verified",
        "canonical_history_touched",
        "public_network_used",
        "production_keys_used",
        "service_output",
    )
    return all(http_purchase.get(key) == mcp_purchase.get(key) for key in stable_keys)


def execute_external_access_demo(input_text: str) -> dict[str, Any]:
    if not isinstance(input_text, str) or not input_text or len(input_text) > MAX_INPUT_CHARS:
        raise ExternalAccessError("input_invalid")

    http_status, http_payload, http_startup = _run_http_external_purchase(input_text)
    if http_status != 200:
        raise ExternalAccessError("http_purchase_failed")
    http_purchase = _verified_purchase(http_payload)

    mcp_payload, mcp_initialize = _run_mcp_external_purchase(input_text)
    mcp_purchase = _verified_purchase(mcp_payload)

    equivalent = _stable_semantics(http_purchase, mcp_purchase)
    if not equivalent:
        raise ExternalAccessError("transport_semantics_mismatch")

    return {
        "demo_profile": RUNTIME_PROFILE,
        "http_runtime_started": True,
        "http_bound_host": http_startup["host"],
        "http_external_call": True,
        "http_status": http_status,
        "http_purchase_verified": True,
        "http_quoted_amount": http_purchase["quoted_amount"],
        "http_payment_tx_id": http_purchase["payment_tx_id"],
        "http_payment_verified": http_purchase["payment_verified"],
        "http_service_executed": http_purchase["service_executed"],
        "http_service_result_id": http_purchase["service_result_id"],
        "http_receipt_id": http_purchase["receipt_id"],
        "http_receipt_verified": http_purchase["receipt_verified"],
        "mcp_runtime_started": True,
        "mcp_transport": "stdio",
        "mcp_protocol_version": mcp_initialize["result"]["protocolVersion"],
        "mcp_external_call": True,
        "mcp_tool": MCP_TOOL_NAME,
        "mcp_purchase_verified": True,
        "mcp_quoted_amount": mcp_purchase["quoted_amount"],
        "mcp_payment_tx_id": mcp_purchase["payment_tx_id"],
        "mcp_payment_verified": mcp_purchase["payment_verified"],
        "mcp_service_executed": mcp_purchase["service_executed"],
        "mcp_service_result_id": mcp_purchase["service_result_id"],
        "mcp_receipt_id": mcp_purchase["receipt_id"],
        "mcp_receipt_verified": mcp_purchase["receipt_verified"],
        "service_id": SERVICE_ID,
        "service_output": http_purchase["service_output"],
        "same_core_transaction": True,
        "stable_semantics_equivalent": equivalent,
        "canonical_history_touched": (
            http_purchase["canonical_history_touched"]
            or mcp_purchase["canonical_history_touched"]
        ),
        "public_network_used": (
            http_purchase["public_network_used"]
            or mcp_purchase["public_network_used"]
        ),
        "production_keys_used": (
            http_purchase["production_keys_used"]
            or mcp_purchase["production_keys_used"]
        ),
        "production_settlement": False,
    }


def _run_two_purchase_fixture(directory: Path, *, multi_service=False) -> int:
    """Serve MCP over stdio with a fresh disposable store and in-process provider."""
    import time
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from coin import public_testnet_service_demo as public

    directory.mkdir(mode=0o700, exist_ok=False)
    payer = Ed25519PrivateKey.generate()
    provider_key = Ed25519PrivateKey.generate()
    payer_public = public._public_key_hex(payer)
    provider_public = public._public_key_hex(provider_key)
    context = public._digest({"profile": "l28-offline-two-purchase/v0.1",
                              "payer": payer_public, "provider": provider_public})
    provider = public._BetaProvider(directory / "provider", provider_key, [payer_public], context, initialize=True)
    payer_identity = public.public_identity(payer_public)
    services = (SUMMARY_SERVICE_ID, SERVICE_ID) if multi_service else (SUMMARY_SERVICE_ID,)
    catalogs = {sid: public.build_service_discovery(provider.binding, service_id=sid, beta=True) for sid in services}

    def discover():
        entries = []
        for sid, catalog in catalogs.items():
            verified = public.validate_service_discovery(public._pilot_bytes(catalog), provider.binding,
                                                         service_id=sid, beta=True)
            entries.extend(verified["services"])
        return {"provider_identity": provider.identity, "provider_public_key": provider_public,
                "catalog": {**catalogs[SUMMARY_SERVICE_ID], "services": entries}}

    def obtain(text, *, service_id=SUMMARY_SERVICE_ID):
        nonlocal provider
        index = provider.backend.store.snapshot()["state_version"]
        if index not in (0, 1):
            raise ExternalAccessError("purchase_session_consumed")
        if service_id != (SERVICE_ID if multi_service and index == 1 else SUMMARY_SERVICE_ID):
            raise ExternalAccessError("service_id_invalid")
        if service_id != provider.service_id:
            # Reopen the same committed ledger with the same provider and payer.
            provider.close()
            provider = public._BetaProvider(directory / "provider", provider_key, [payer_public], context,
                                            initialize=False, service_id=service_id)
        catalog = catalogs[service_id]
        token = secrets.token_hex(32)

        def exchange(method, path, body):
            if (method, path) == ("GET", public.DISCOVERY_PATH):
                reply = catalog
            elif (method, path) == ("GET", public.HELLO_PATH):
                reply = provider.open_session(token, payer_identity)
            elif (method, path) == ("POST", public.SESSION_PATH) and provider.token == token:
                reply = provider.handle_frame(body)
            else:
                raise ExternalAccessError("fixture_exchange_invalid")
            return public._pilot_bytes(reply)

        return public.run_requester(exchange, text, provider.binding, service_id=service_id, pending_service_id=service_id,
            expected_provider_key=provider_public, payer_key=payer, beta=True,
            recovery_record=directory / f"handoff-{index + 1}.json",
            payment_nonce=public.PILOT_PURCHASE_NONCES[index], pending_deadline=time.monotonic() + 105)

    try:
        return run_mcp_stdio_runtime(obtain_quote=obtain, discover_service=discover, two_purchases=True, multi_service=multi_service)
    finally:
        provider.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m coin.two_agent_service_external_access_demo",
        description="Run bounded local HTTP/JSON + MCP stdio L28 service access.",
    )
    parser.add_argument(
        "--runtime",
        choices=("demo", "http", "mcp", "mcp-recovery", "mcp-quote-preview", "mcp-two-purchase", "mcp-multi-service", "mcp-service-quotes"),
        default="demo",
    )
    parser.add_argument(
        "--input",
        default="L28 enables machine payments between autonomous systems.",
    )
    parser.add_argument("--fixture-dir", type=Path, help="New offline store directory for two disposable purchases")
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--requester-record", type=Path, help="Saved requester handoff for MCP recovery")
    parser.add_argument("--closed-provider-store", type=Path, help="Closed disposable provider store copy")
    parser.add_argument("--beta-config", type=Path, help="Independently trusted public enrollment for recovery or quote preview")
    parser.add_argument("--quote-request-frame", type=Path, help="Public HTTP service_request frame for offline preview")
    parser.add_argument("--quote-response-frame", type=Path, help="Public HTTP service_quote frame for offline preview")
    parser.add_argument("--developer-endpoint")
    parser.add_argument("--expected-provider-key")
    parser.add_argument("--developer-client-cert")
    parser.add_argument("--developer-client-key")
    parser.add_argument("--developer-ca")
    parser.add_argument("--developer-beta-payer-key", type=Path)
    parser.add_argument("--beta-recovery-record", type=Path, help="Exclusive pre-payment record for offline summary recovery")
    parser.add_argument("--developer-loopback-test", action="store_true")
    parser.add_argument("--developer-private-origin", help="Explicitly approved private HTTPS origin")
    args = parser.parse_args(sys.argv[1:] if argv is None else argv)

    if args.beta_recovery_record is not None and args.developer_beta_payer_key is None:
        parser.error("--beta-recovery-record requires a disposable beta payer")

    developer_fields = (args.developer_endpoint, args.expected_provider_key,
                        args.developer_client_cert, args.developer_client_key)
    developer_mode = (any(developer_fields) or args.developer_loopback_test or args.developer_ca
                      or args.developer_private_origin is not None or args.developer_beta_payer_key is not None)
    recovery_files = (args.requester_record, args.closed_provider_store, args.beta_config)
    preview_frames = (args.quote_request_frame, args.quote_response_frame)
    if args.runtime in ("mcp-two-purchase", "mcp-multi-service"):
        if args.fixture_dir is None or developer_mode or any(recovery_files) or any(preview_frames):
            parser.error(f"{args.runtime} requires a fresh fixture directory and excludes external configuration")
        return _run_two_purchase_fixture(args.fixture_dir, multi_service=args.runtime == "mcp-multi-service")
    if args.fixture_dir is not None:
        parser.error("--fixture-dir requires mcp-two-purchase or mcp-multi-service")
    if args.runtime == "mcp-quote-preview":
        if (not all(preview_frames) or args.beta_config is None or developer_mode
                or args.requester_record is not None or args.closed_provider_store is not None):
            parser.error("mcp-quote-preview requires only the two quote frames and public beta enrollment")
        return run_mcp_stdio_runtime(preview_files=(*preview_frames, args.beta_config))
    if any(preview_frames):
        parser.error("quote frames require --runtime mcp-quote-preview")
    if args.runtime == "mcp-recovery":
        if developer_mode or not all(recovery_files):
            parser.error("mcp-recovery requires all three recovery paths and excludes purchase configuration")
        return run_mcp_stdio_runtime(recovery_files=recovery_files)
    if any(recovery_files):
        parser.error("recovery paths require --runtime mcp-recovery")
    quote_only = args.runtime == "mcp-service-quotes"
    if quote_only and (not args.developer_loopback_test or not args.developer_ca or args.developer_private_origin
                       or args.developer_beta_payer_key or args.beta_recovery_record):
        parser.error("mcp-service-quotes requires loopback mTLS and excludes payer and remote settings")
    if developer_mode or quote_only:
        if args.runtime not in ("mcp", "mcp-service-quotes") or not all(developer_fields):
            parser.error("developer mode requires MCP, endpoint, provider pin and client certificate/key")
        if args.developer_loopback_test and args.developer_private_origin is not None:
            parser.error("private origin and loopback test are mutually exclusive")
        from coin.public_testnet_service_demo import PublicTestnetError, purchase_developer_summary, discover_developer_summary, load_beta_disposable_key
        from coin.limited_testnet_service_demo import LimitedTestnetError

        beta_payer = None
        if args.developer_beta_payer_key is not None:
            if args.developer_private_origin is not None:
                parser.error("beta and private-origin modes are mutually exclusive")
            try:
                beta_payer = load_beta_disposable_key(args.developer_beta_payer_key)
            except (PublicTestnetError, OSError, ValueError):
                parser.error("invalid disposable beta payer credential")

        ctx = ssl.create_default_context(cafile=args.developer_ca)
        ctx.load_cert_chain(args.developer_client_cert, args.developer_client_key)
        consumed = False

        def checked_call(operation, *positional, **options):
            try:
                return operation(*positional, **options)
            except (PublicTestnetError, LimitedTestnetError, DemoError, ValueError, OSError) as exc:
                code = "developer_purchase_failed_stop"
                if getattr(exc, "code", None) in ("purchase_budget_exceeded", "purchase_quote_id_mismatch",
                                                  "quote_expired", "quote_expiry_invalid"):
                    code = exc.code
                elif beta_payer is not None and getattr(exc, "code", None) == "beta_balance_exhausted":
                    code = "beta_balance_exhausted"
                raise ExternalAccessError(code) from exc

        if quote_only:
            from coin.public_testnet_service_demo import quote_developer_service

            def quote_service(selected, text):
                nonlocal consumed
                if consumed:
                    raise ExternalAccessError("developer_attempt_consumed")
                consumed = True
                return checked_call(quote_developer_service, args.developer_endpoint, selected, text,
                                    expected_provider_key=args.expected_provider_key, tls_context=ctx)

            def discover_catalog():
                return checked_call(discover_developer_summary, args.developer_endpoint,
                                    expected_provider_key=args.expected_provider_key, tls_context=ctx,
                                    loopback_test=True, both_services=True)

            return run_mcp_stdio_runtime(service_quote=quote_service, discover_service=discover_catalog)

        def purchase(text: str, *, max_price_l28: int | None = None,
                     expected_quote_id: str | None = None, prepare_quote: bool = False):
            nonlocal consumed
            if consumed:
                raise ExternalAccessError("developer_attempt_consumed")
            consumed = True
            return checked_call(purchase_developer_summary, args.developer_endpoint, text,
                expected_provider_key=args.expected_provider_key, tls_context=ctx,
                loopback_test=args.developer_loopback_test, approved_private_origin=args.developer_private_origin,
                max_price_l28=max_price_l28, expected_quote_id=expected_quote_id, prepare_quote=prepare_quote,
                **({"beta_payer": beta_payer} if beta_payer is not None else {}),
                **({"recovery_record": args.beta_recovery_record} if args.beta_recovery_record else {}))

        def obtain_quote(text):
            from coin.public_testnet_service_demo import PendingSummaryQuote

            offer = purchase(text, prepare_quote=True)
            return PendingSummaryQuote(
                offer.terms,
                lambda quote_id, limit: checked_call(offer.approve, quote_id, limit),
                lambda: checked_call(offer.retrieve),
            )

        def discover_service():
            try:
                return discover_developer_summary(args.developer_endpoint, expected_provider_key=args.expected_provider_key,
                    tls_context=ctx, loopback_test=args.developer_loopback_test,
                    approved_private_origin=args.developer_private_origin, beta=beta_payer is not None)
            except (PublicTestnetError, OSError) as exc:
                raise ExternalAccessError("service_discovery_rejected") from exc

        return run_mcp_stdio_runtime(developer_purchase=purchase, obtain_quote=obtain_quote, discover_service=discover_service)

    if args.runtime == "http":
        return run_http_runtime(args.port)
    if args.runtime == "mcp":
        return run_mcp_stdio_runtime()

    try:
        result = execute_external_access_demo(args.input)
    except ExternalAccessError as exc:
        sys.stderr.write(exc.code + "\n")
        return 1

    sys.stdout.write(_json_bytes(result).decode("utf-8") + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
