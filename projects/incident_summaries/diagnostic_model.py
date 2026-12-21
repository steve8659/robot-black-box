"""Request one compact, structured assessment of observed telemetry evidence."""

from collections.abc import Callable
from dataclasses import dataclass
from http.client import HTTPConnection, HTTPException, HTTPSConnection
from ipaddress import ip_address
import json
from math import isfinite
from time import perf_counter
from urllib.parse import urlsplit

from .inference import MAX_RESPONSE_BYTES, token_count


SYSTEM_PROMPT = (
    "Classify one observed rover telemetry window. Supplied facts share a time window. "
    "Use a for the assessment code and c for the IDs of the minimal supporting facts joined with no separators. "
    "Fact columns are ID, signal, state, value, unit. "
    "Compare independent signals, and do not assert an unobserved physical cause. "
    "Use only provided fact IDs. If the observations cannot distinguish outcomes, abstain. "
    "A single missing reading, a delay, or a repeat is incidental to the primary motion assessment. "
    "A material transport gap has at least two missing readings and independently normal motion. "
    "Return only one JSON object with a and c; no explanations or measurements."
)

ASSESSMENT_CODES = {
    "low_drive_response": ("low", "Drive requested, with weak response across both sides and correspondingly weak motion."),
    "traction_or_pose_disagreement": ("pose", "The wheels respond but their motion does not agree with the observed pose."),
    "asymmetric_drive_response": ("asym", "Unequal left/right response to a comparable drive command."),
    "transport_gap": ("gap", "Missing readings despite corroborated normal motion."),
    "expected_stop": ("stop", "Little motion is expected given the drive command."),
    "normal_motion": ("normal", "Observed drive and motion signals agree without a material anomaly."),
    "insufficient_evidence": ("thin", "Important observations are missing or unusable; cite that limitation."),
    "ambiguous_response": ("ambiguous", "Available observations conflict and do not distinguish the response patterns."),
}

MAX_REQUEST_BYTES = 12_288


@dataclass(frozen=True, slots=True)
class Selection:
    assessment: str
    citations: tuple[str, ...]

    def payload(self) -> dict:
        return {"assessment": self.assessment, "citations": list(self.citations)}


@dataclass(frozen=True, slots=True)
class DiagnosticCompletion:
    candidate: object
    error: str | None
    input_tokens: int | None
    output_tokens: int | None
    latency_ms: float


def decode_selection(candidate: object, assessments: tuple[str, ...]) -> Selection:
    if type(candidate) is not dict or set(candidate) != {"a", "c"}:
        raise ValueError("invalid_schema")
    code, citations = candidate["a"], candidate["c"]
    assessment_keys = {ASSESSMENT_CODES[label][0]: label for label in assessments}
    if type(code) is not str or code not in assessment_keys or type(citations) is not str:
        raise ValueError("invalid_schema")
    if len(citations) > 6 or any(not "A" <= citation <= "Z" for citation in citations):
        raise ValueError("invalid_schema")
    if len(set(citations)) != len(citations):
        raise ValueError("duplicate_citations")
    return Selection(assessment_keys[code], tuple(citations))


def compact_evidence(observed: dict) -> dict:
    """Exclude source rows and evaluator metadata while retaining the numeric facts."""
    return {
        "window_ms": observed["window_ms"],
        "facts": [list(fact[:5]) for fact in observed["facts"]],
    }


def summary_schema(assessments: tuple[str, ...]) -> dict:
    return {
        "type": "object",
        "properties": {
            "a": {"type": "string", "enum": [ASSESSMENT_CODES[label][0] for label in assessments]},
            "c": {"type": "string", "pattern": "^[A-Z]{0,6}$"},
        },
        "required": ["a", "c"],
        "additionalProperties": False,
    }


def assessment_prompt(assessments: tuple[str, ...]) -> str:
    definitions = "\n".join(f"{code}: {description}" for code, description in
                            (ASSESSMENT_CODES[label] for label in assessments))
    return f"{SYSTEM_PROMPT}\nAssessments:\n{definitions}"


def openai_request(model: str, assessments: tuple[str, ...], evidence: dict, max_tokens: int) -> dict:
    observations = compact_evidence(evidence)
    return {
        "model": model,
        "temperature": 0,
        "max_tokens": max_tokens,
        "messages": [
            {"role": "system", "content": assessment_prompt(assessments)},
            {"role": "user", "content": json.dumps(observations, separators=(",", ":"), allow_nan=False)},
        ],
        "response_format": {"type": "json_schema", "json_schema": {
            "name": "rover_diagnostic_selection", "strict": True, "schema": summary_schema(assessments),
        }},
    }


def _is_loopback(hostname: str) -> bool:
    if hostname == "localhost":
        return True
    try:
        return ip_address(hostname).is_loopback
    except ValueError:
        return False


class DiagnosticClient:
    """OpenAI-compatible client with explicit API, timeout, and format outcomes."""

    def __init__(self, endpoint: str, model: str, *, timeout: float = 30, max_tokens: int = 40,
                 require_loopback: bool = True) -> None:
        origin = urlsplit(endpoint)
        if (
            origin.scheme not in {"http", "https"} or not origin.hostname
            or origin.username is not None or origin.query or origin.fragment
            or origin.path.rstrip("/") not in {"", "/v1"}
            or (require_loopback and not _is_loopback(origin.hostname))
        ):
            raise ValueError("diagnostic endpoint must be a loopback HTTP(S) origin with optional /v1")
        if not model.strip() or not isfinite(timeout) or not 0 < timeout <= 120 or not 1 <= max_tokens <= 256:
            raise ValueError("invalid model, timeout, or token budget")
        self.origin = origin
        self.port = origin.port
        self.model = model
        self.timeout = timeout
        self.max_tokens = max_tokens

    def complete(self, assessments: tuple[str, ...], observed: dict, *,
                 capture_response: Callable[[int, bytes], None] | None = None) -> DiagnosticCompletion:
        started = perf_counter()
        request = openai_request(self.model, assessments, observed, self.max_tokens)
        payload = json.dumps(request, separators=(",", ":"), allow_nan=False).encode()
        if len(payload) > MAX_REQUEST_BYTES:
            return DiagnosticCompletion(None, "prompt_limit", None, None, (perf_counter() - started) * 1000)

        connection_type = HTTPSConnection if self.origin.scheme == "https" else HTTPConnection
        connection = connection_type(self.origin.hostname, self.port, timeout=self.timeout)
        candidate = error = input_tokens = output_tokens = None
        try:
            connection.request("POST", "/v1/chat/completions", payload, {"Content-Type": "application/json"})
            response = connection.getresponse()
            if response.status != 200:
                error = "http_error"
                if capture_response is not None:
                    capture_response(response.status, response.read(MAX_RESPONSE_BYTES + 1))
            else:
                body = response.read(MAX_RESPONSE_BYTES + 1)
                if capture_response is not None:
                    capture_response(response.status, body)
                if len(body) > MAX_RESPONSE_BYTES:
                    raise ValueError("response exceeded size limit")
                envelope = json.loads(body)
                usage = envelope.get("usage", {})
                input_tokens = token_count(usage, "prompt_tokens") if isinstance(usage, dict) else None
                output_tokens = token_count(usage, "completion_tokens") if isinstance(usage, dict) else None
                choice = envelope["choices"][0]
                finish = choice.get("finish_reason")
                if finish == "length":
                    error = "truncated_output"
                elif finish not in {"stop", None}:
                    error = "incomplete_output"
                else:
                    try:
                        candidate = json.loads(choice["message"]["content"])
                    except (ValueError, TypeError):
                        error = "invalid_json"
        except TimeoutError:
            error = "timeout"
        except (HTTPException, OSError):
            error = "connection_error"
        except (ValueError, KeyError, AttributeError, TypeError, IndexError):
            error = "invalid_service_response"
        finally:
            connection.close()
        return DiagnosticCompletion(candidate, error, input_tokens, output_tokens,
                                    (perf_counter() - started) * 1000)
