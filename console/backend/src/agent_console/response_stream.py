"""Bounded Responses SSE decoding; previews never authorize or execute work."""

import contextvars
import json
import re
import time
from contextlib import suppress

SINK = contextvars.ContextVar("response_stream_sink", default=None)


def emit(value):
    sink = SINK.get()
    if sink is not None:
        sink(value)


def preview(text):
    """Lex JSON strings, exposing only business field values, never reasoning."""
    values, key, previous, i = [], None, "", 0
    while i < len(text) and len(values) < 12:
        if text[i] in " \r\n\t":
            i += 1
            continue
        if text[i] != '"':
            previous = text[i]
            i += 1
            continue
        start = i
        i += 1
        while i < len(text):
            if text[i] == "\\":
                i += 2
            elif text[i] == '"':
                i += 1
                break
            else:
                i += 1
        token = text[start:i]
        complete = token.endswith('"') and len(token) > 1
        try:
            value = json.loads(token if complete else token + '"')
        except ValueError:
            # A chunk may end halfway through a unicode escape or escaped quote.
            value = ""
        if (
            previous == ":"
            and key
            in {"title", "description", "clarificationQuestion", "responsibility"}
            and value
        ):
            values.append(value[:2000])
        key = value if previous in {"{", ","} else None
        previous = "string"
    return "\n".join(values)[:6000]


def business_preview_contract(request, profile):
    """Only the exact server-prepared v6 request may project provisional text."""
    from .catalogue_multisource_protocol import PROTOCOL, REVISION, WIRE
    from .catalogue_multisource_wire import prepared_parts
    from .openai_responses_draft_adapter import ADAPTER_ID

    if (
        profile.adapter_id != ADAPTER_ID
        or profile.adapter_revision != REVISION
        or profile.output_schema_version != WIRE
    ):
        return None
    try:
        sent, _, _ = prepared_parts(request.payload)
        fmt = sent["text"]["format"]
        if (
            fmt["type"] != "json_schema"
            or fmt["name"] != "catalogue_multisource_v6"
            or fmt["strict"] is not True
        ):
            return None
        schema = fmt["schema"]
        branches = schema["properties"]["result"]["anyOf"]
        choices = []
        for branch in branches:
            properties = branch["properties"]
            selectors = {}
            for name in ("kind", "intent", "relation"):
                values = properties[name]["enum"]
                if not values or not all(isinstance(v, str) for v in values):
                    return None
                selectors[name] = frozenset(values)
            choices.append(
                {
                    "selectors": selectors,
                    "previewFields": frozenset(
                        name
                        for name in ("answer", "clarificationQuestion")
                        if properties[name].get("type") == "string"
                    ),
                }
            )
        if not choices:
            return None
        return {
            "protocol": PROTOCOL,
            "rootKeys": frozenset(schema["properties"]),
            "resultKeys": frozenset().union(*(b["properties"] for b in branches)),
            "branches": tuple(choices),
        }
    except (ValueError, KeyError, TypeError):
        return None


def _business_fields(text, contract):
    """Bounded prefix walk of one JSON object, not a repaired JSON document.

    Only the two exact result strings can leave this function. Every object has
    duplicate-key tracking, including ignored nested values. Incomplete escapes
    contribute no guessed character; malformed prefixes invalidate the preview.
    Full schema/provenance validation remains the original decoder's job.
    """
    if len(text) > 65536:
        raise ValueError
    stack, fields, i, root_done, tokens = [], {}, 0, False, 0

    def string(start):
        j, value = start + 1, []
        escapes = {
            '"': '"',
            "\\": "\\",
            "/": "/",
            "b": "\b",
            "f": "\f",
            "n": "\n",
            "r": "\r",
            "t": "\t",
        }
        while j < len(text):
            c = text[j]
            if c == '"':
                return "".join(value), j + 1, True
            if c == "\\":
                if j + 1 >= len(text):
                    break
                c = text[j + 1]
                if c in escapes:
                    value.append(escapes[c])
                    j += 2
                    continue
                if c != "u":
                    raise ValueError
                digits = text[j + 2 : j + 6]
                if any(ch not in "0123456789abcdefABCDEF" for ch in digits):
                    raise ValueError
                if len(digits) < 4:
                    break
                scalar = int(digits, 16)
                width = 6
                if 0xD800 <= scalar <= 0xDBFF:
                    rest = text[j + 6 : j + 12]
                    if not "\\u".startswith(rest[:2]) and not rest.startswith("\\u"):
                        raise ValueError
                    if len(rest) < 6:
                        if len(rest) > 2 and any(
                            ch not in "0123456789abcdefABCDEF" for ch in rest[2:]
                        ):
                            raise ValueError
                        break
                    if not rest.startswith("\\u"):
                        raise ValueError
                    low = int(rest[2:], 16)
                    if not 0xDC00 <= low <= 0xDFFF:
                        raise ValueError
                    scalar = 0x10000 + ((scalar - 0xD800) << 10) + low - 0xDC00
                    width = 12
                elif 0xDC00 <= scalar <= 0xDFFF:
                    raise ValueError
                value.append(chr(scalar))
                j += width
                continue
            if ord(c) < 32 or 0xD800 <= ord(c) <= 0xDFFF:
                raise ValueError
            value.append(c)
            j += 1
        return "".join(value), len(text), False

    def finish_value():
        nonlocal root_done
        if stack:
            stack[-1]["state"] = "comma"
        else:
            root_done = True

    while i < len(text):
        if text[i] in " \r\n\t":
            i += 1
            continue
        tokens += 1
        if tokens > 20000 or len(stack) > 32:
            raise ValueError
        if not stack:
            if root_done or text[i] != "{":
                raise ValueError
            stack.append({"object": True, "path": (), "state": "first", "keys": set()})
            i += 1
            continue
        frame = stack[-1]
        state, c = frame["state"], text[i]
        if frame["object"] and state in {"first", "key"}:
            if c == "}" and state == "first":
                stack.pop()
                finish_value()
                i += 1
                continue
            if c != '"':
                raise ValueError
            key, i, complete = string(i)
            if not complete:
                break
            if key in frame["keys"]:
                raise ValueError
            allowed = (
                contract["rootKeys"]
                if frame["path"] == ()
                else contract["resultKeys"]
                if frame["path"] == ("result",)
                else None
            )
            if allowed is not None and key not in allowed:
                raise ValueError
            frame["keys"].add(key)
            frame["key"], frame["state"] = key, "colon"
            continue
        if state == "colon":
            if c != ":":
                raise ValueError
            frame["state"] = "value"
            i += 1
            continue
        if state == "comma":
            closing = "}" if frame["object"] else "]"
            if c == closing:
                stack.pop()
                finish_value()
            elif c == ",":
                frame["state"] = "key" if frame["object"] else "value"
            else:
                raise ValueError
            i += 1
            continue
        if not frame["object"] and state == "first" and c == "]":
            stack.pop()
            finish_value()
            i += 1
            continue
        if state not in {"value", "first"}:
            raise ValueError
        value_path = frame["path"] + ((frame["key"],) if frame["object"] else ("[]",))
        if value_path == ("result",) and c != "{":
            raise ValueError
        if (
            value_path in {("result", name) for name in ("kind", "intent", "relation")}
            and c != '"'
        ):
            raise ValueError
        if c in "{[":
            if value_path in {
                ("result", k)
                for k in (
                    "kind",
                    "intent",
                    "relation",
                    "answer",
                    "clarificationQuestion",
                )
            }:
                raise ValueError
            stack.append(
                {
                    "object": c == "{",
                    "path": value_path,
                    "state": "first",
                    "keys": set(),
                }
            )
            i += 1
            continue
        if c == '"':
            value, i, complete = string(i)
            if value_path in {
                ("result", k)
                for k in (
                    "kind",
                    "intent",
                    "relation",
                    "answer",
                    "clarificationQuestion",
                )
            }:
                name = value_path[-1]
                if name in {"answer", "clarificationQuestion"} and len(value) > 6000:
                    raise ValueError
                if complete or name in {"answer", "clarificationQuestion"}:
                    fields[name] = value
            if not complete:
                break
            finish_value()
            continue
        end = i
        while end < len(text) and text[end] not in ",]} \r\n\t":
            end += 1
        token = text[i:end]
        if end == len(text):
            if any(word.startswith(token) for word in ("null", "true", "false")):
                break
            # Numeric partials are irrelevant to the allowlisted strings.
            if token and re.fullmatch(
                r"-?(?:(?:0|[1-9][0-9]*)(?:\.[0-9]*)?(?:[eE][+-]?[0-9]*)?)?", token
            ):
                break
        value = json.loads(
            token, parse_constant=lambda _: (_ for _ in ()).throw(ValueError())
        )
        if value_path == ("result",) or value_path in {
            ("result", k) for k in ("kind", "intent", "relation")
        }:
            raise ValueError
        if (
            value_path in {("result", "answer"), ("result", "clarificationQuestion")}
            and value is not None
        ):
            raise ValueError
        i = end
        finish_value()
    # A string at either exact result path is itself schema type evidence,
    # not a routing decision. Keep only actual branches declaring that field a
    # string, intersected with every complete discriminator observed so far.
    # Null values do not enter fields and therefore do not narrow the branches.
    strings = {name for name in ("answer", "clarificationQuestion") if name in fields}
    seen = {k: fields[k] for k in ("kind", "intent", "relation") if k in fields}
    choices = [
        branch
        for branch in contract["branches"]
        if strings <= branch["previewFields"]
        and all(value in branch["selectors"][name] for name, value in seen.items())
    ]
    if not choices:
        raise ValueError
    if len(strings) == 1:
        field = next(iter(strings))
        return field, fields[field]
    return None, ""


class _BusinessPreview:
    """Request-local provisional snapshot; invalidation is permanent."""

    def __init__(self, contract):
        self.contract, self.invalid, self.coordinate = contract, False, None
        self.part, self.text = False, ""
        self.snapshot = {
            "protocol": contract["protocol"],
            "state": "CLEARED",
            "provisional": True,
        }

    def clear(self):
        self.invalid = True
        self.snapshot = {
            "protocol": self.contract["protocol"],
            "state": "CLEARED",
            "provisional": True,
        }

    def event(self, event, text):
        if self.invalid:
            return
        kind = event.get("type")
        if kind == "response.output_item.added":
            item = event.get("item", {})
            if not isinstance(item, dict):
                self.clear()
                return
            if item.get("type") == "message":
                coordinate = (event.get("output_index"), item.get("id"))
                if (
                    self.coordinate is not None
                    or item.get("role") != "assistant"
                    or type(coordinate[0]) is not int
                    or not isinstance(coordinate[1], str)
                    or not coordinate[1]
                ):
                    self.clear()
                    return
                self.coordinate = coordinate
        elif kind == "response.content_part.added":
            if not isinstance(event.get("part"), dict):
                self.clear()
                return
            if (
                self.coordinate != (event.get("output_index"), event.get("item_id"))
                or (
                    type(event.get("content_index")) is not int
                    or event["content_index"] != 0
                )
                or event.get("part", {}).get("type") != "output_text"
                or self.part
            ):
                self.clear()
                return
            self.part = True
        elif kind == "response.output_text.delta":
            if (
                not self.part
                or self.coordinate != (event.get("output_index"), event.get("item_id"))
                or (
                    type(event.get("content_index")) is not int
                    or event["content_index"] != 0
                )
            ):
                self.clear()
                return
            if not isinstance(text, str) or not text.startswith(self.text):
                self.clear()
                return
            self.text = text
            try:
                field, value = _business_fields(text, self.contract)
                self.snapshot = (
                    {
                        "protocol": self.contract["protocol"],
                        "state": "DRAFT",
                        "field": field,
                        "text": value,
                        "provisional": True,
                    }
                    if field and value
                    else {
                        "protocol": self.contract["protocol"],
                        "state": "CLEARED",
                        "provisional": True,
                    }
                )
            except (ValueError, TypeError, OverflowError):
                self.clear()
        elif kind in {
            "error",
            "response.failed",
            "response.incomplete",
            "response.completed",
        }:
            self.clear()


def read_response(response, configuration, progress, business_contract=None):
    """Accept exactly one completed response. EOF/deltas alone are UNKNOWN."""
    business = _BusinessPreview(business_contract) if business_contract else None
    limit = configuration.maximum_response_bytes
    if not 200 <= response.status < 300 or "text/event-stream" not in (
        response.getheader("content-type") or ""
    ):
        return response.read(limit + 1)
    # SSE contains repeated IDs and envelope fields for every token; final-body
    # capacity is not a wire budget. Both remain independently bounded.
    event_limit = max(1024, getattr(configuration, "maximum_output_tokens", 8192) * 8)
    wire_limit = min(32 * 1024 * 1024, limit * 8 + event_limit * 1024)
    data, wire, text, count, previous = [], 0, "", 0, None
    started = time.monotonic()
    last_emit = 0.0

    def cleared_progress():
        progress(
            {
                "kind": "stream",
                "eventCount": count,
                "characters": len(text),
                "businessPreview": business.snapshot,
                "elapsedMs": int((time.monotonic() - started) * 1000),
            }
        )

    try:
        while True:
            line = response.readline(limit + 1)
            wire += len(line)
            if not line:
                raise OSError("RESPONSE_STREAM_INCOMPLETE")
            if wire > wire_limit or len(line) > limit:
                raise OSError("RESPONSE_STREAM_OVERSIZED")
            if line.strip():
                if line.startswith(b"data:"):
                    data.append(line[5:].strip())
                continue
            if not data:
                continue
            raw = b"\n".join(data)
            data = []
            if raw == b"[DONE]":
                raise OSError("RESPONSE_STREAM_COMPLETION_MISSING")
            event = json.loads(raw)
            if not isinstance(event, dict):
                raise OSError("RESPONSE_STREAM_INVALID")
            count += 1
            if count > event_limit:
                raise OSError("RESPONSE_STREAM_EVENT_LIMIT")
            kind = event.get("type")
            if business and kind != "response.output_text.delta":
                was_invalid = business.invalid
                business.event(event, text)
                if business.invalid and not was_invalid:
                    cleared_progress()
            if count == 1:
                progress(
                    {
                        "kind": "stream",
                        "eventCount": count,
                        "characters": 0,
                        "preview": "",
                        "elapsedMs": int((time.monotonic() - started) * 1000),
                        **({"businessPreview": business.snapshot} if business else {}),
                    }
                )
            if kind == "response.output_text.delta":
                delta = event.get("delta")
                if not isinstance(delta, str):
                    raise OSError("RESPONSE_STREAM_INVALID")
                text += delta
                if business:
                    was_invalid = business.invalid
                    business.event(event, text)
                    if business.invalid and not was_invalid:
                        cleared_progress()
                if len(text.encode()) > limit:
                    raise OSError("RESPONSE_STREAM_OVERSIZED")
                now = time.monotonic()
                if now - last_emit < 0.1:
                    continue
                visible = preview(text)
                if business or visible != previous or now - last_emit >= 0.5:
                    progress(
                        {
                            "kind": "stream",
                            "eventCount": count,
                            "characters": len(text),
                            "preview": visible,
                            "elapsedMs": int((time.monotonic() - started) * 1000),
                            **(
                                {"businessPreview": business.snapshot}
                                if business
                                else {}
                            ),
                        }
                    )
                    previous = visible
                    last_emit = now
            elif kind == "response.completed":
                body = event.get("response")
                if not isinstance(body, dict) or body.get("status") != "completed":
                    raise OSError("RESPONSE_STREAM_INVALID_COMPLETION")
                encoded = json.dumps(body, ensure_ascii=False).encode()
                if len(encoded) > limit:
                    raise OSError("RESPONSE_STREAM_OVERSIZED")
                progress(
                    {
                        "kind": "stream",
                        "eventCount": count,
                        "characters": len(text),
                        "preview": preview(text),
                        "completed": True,
                        "elapsedMs": int((time.monotonic() - started) * 1000),
                        **({"businessPreview": business.snapshot} if business else {}),
                    }
                )
                return encoded
            elif kind in {"error", "response.failed", "response.incomplete"}:
                if business:
                    progress({"kind": "stream", "businessPreview": business.snapshot})
                raise OSError("RESPONSE_STREAM_INCOMPLETE")
    finally:
        if business and not business.invalid:
            business.clear()
            # Clear must not mask the original failure if the sink disconnected.
            with suppress(Exception):
                cleared_progress()
