"""Provider-neutral ModelGateway supporting LiteLLM, direct Anthropic/OpenAI/Gemini REST, local servers, and deterministic mocks."""

from __future__ import annotations

import json
import os
import re
import time
from dataclasses import dataclass, field
from typing import Any, Protocol, TypeVar

import httpx
from pydantic import BaseModel, ValidationError

T = TypeVar("T", bound=BaseModel)

_FENCED_JSON_RE = re.compile(r"```(?:json)?\s*(\{.*\}|\[.*\])\s*```", re.DOTALL)


@dataclass
class CompletionResult:
    text: str
    model: str
    input_tokens: int = 0
    output_tokens: int = 0
    latency_s: float = 0.0
    stop_reason: str = "stop"
    raw_usage: dict[str, int] = field(default_factory=dict)


class ModelGateway(Protocol):
    async def complete_text(
        self,
        system: str,
        user: str,
        model: str,
        effort: str | None = None,
        max_tokens: int = 16384,
        api_base: str | None = None,
    ) -> CompletionResult: ...

    async def complete_structured(
        self,
        system: str,
        user: str,
        schema: type[T],
        model: str,
        effort: str | None = None,
        max_tokens: int = 16384,
        api_base: str | None = None,
    ) -> T: ...


def _extract_json_str(raw_text: str) -> str:
    txt = raw_text.strip()
    m = _FENCED_JSON_RE.search(txt)
    if m:
        return m.group(1).strip()
    start = txt.find("{")
    end = txt.rfind("}")
    if start != -1 and end != -1 and end > start:
        return txt[start : end + 1]
    return txt


class LiveModelGateway:
    """Calls LiteLLM if installed, or falls back to direct provider HTTP APIs (OpenAI/vLLM, Anthropic, Gemini)."""

    async def complete_text(
        self,
        system: str,
        user: str,
        model: str,
        effort: str | None = None,
        max_tokens: int = 16384,
        api_base: str | None = None,
    ) -> CompletionResult:
        if model.startswith(("mock/", "mock-alt/")):
            return await DeterministicMockGateway().complete_text(
                system=system,
                user=user,
                model=model,
                effort=effort,
                max_tokens=max_tokens,
                api_base=api_base,
            )

        t0 = time.monotonic()
        # 1. Try LiteLLM if available (unified multi-provider layer)
        try:
            import litellm  # type: ignore[import-not-found]

            kwargs: dict[str, Any] = {
                "model": model,
                "messages": [
                    {"role": "system", "content": system},
                    {"role": "user", "content": user},
                ],
                "max_tokens": max_tokens,
            }
            if api_base:
                kwargs["api_base"] = api_base
            if effort and effort != "none":
                prov_low, bare = (model.split("/", 1) if "/" in model else ("", model))
                if prov_low.lower() != "openai" or bare.lower().startswith(("o1", "o3", "o4", "gpt-5", "gpt-6")):
                    kwargs["reasoning_effort"] = effort

            resp = await litellm.acompletion(**kwargs)
            choice = resp.choices[0]
            usage = getattr(resp, "usage", None)
            in_tok = int(getattr(usage, "prompt_tokens", 0) or 0)
            out_tok = int(getattr(usage, "completion_tokens", 0) or 0)
            return CompletionResult(
                text=choice.message.content or "",
                model=str(getattr(resp, "model", model)),
                input_tokens=in_tok,
                output_tokens=out_tok,
                latency_s=round(time.monotonic() - t0, 3),
                stop_reason=str(getattr(choice, "finish_reason", "stop")),
            )
        except ImportError:
            pass

        # 2. Direct HTTP fallback (zero extra SDKs needed; no stop sequences so Internal_critic never truncates)
        return await self._direct_http_complete(
            system=system,
            user=user,
            model=model,
            effort=effort,
            max_tokens=max_tokens,
            api_base=api_base,
            t0=t0,
        )

    async def _direct_http_complete(
        self,
        system: str,
        user: str,
        model: str,
        effort: str | None,
        max_tokens: int,
        api_base: str | None,
        t0: float,
    ) -> CompletionResult:
        provider, bare_model = model.split("/", 1) if "/" in model else ("openai", model)
        provider_low = provider.lower()

        async with httpx.AsyncClient(timeout=120.0) as client:
            if provider_low == "anthropic" or bare_model.startswith("claude"):
                api_key = os.environ.get("ANTHROPIC_API_KEY")
                if not api_key:
                    raise RuntimeError("ANTHROPIC_API_KEY is not set in environment.")
                anth_body: dict[str, Any] = {
                    "model": bare_model,
                    "max_tokens": max_tokens,
                    "system": system,
                    "messages": [{"role": "user", "content": user}],
                }
                if bare_model.lower().startswith(("claude-opus-5", "claude-opus-4-6", "claude-opus-4-7", "claude-opus-4-8", "claude-sonnet-5", "claude-sonnet-4-6")):
                    anth_body["thinking"] = {"type": "adaptive"}
                    if effort and effort != "none":
                        anth_body["output_config"] = {"effort": effort}
                resp = await client.post(
                    "https://api.anthropic.com/v1/messages",
                    headers={
                        "x-api-key": api_key,
                        "anthropic-version": "2023-06-01",
                        "content-type": "application/json",
                    },
                    json=anth_body,
                )
                resp.raise_for_status()
                data = resp.json()
                text = "".join(
                    blk.get("text", "") for blk in data.get("content", []) if blk.get("type") == "text"
                )
                usage = data.get("usage", {})
                return CompletionResult(
                    text=text,
                    model=str(data.get("model", model)),
                    input_tokens=int(usage.get("input_tokens", 0)),
                    output_tokens=int(usage.get("output_tokens", 0)),
                    latency_s=round(time.monotonic() - t0, 3),
                    stop_reason=str(data.get("stop_reason", "stop")),
                )

            if provider_low in ("gemini", "google") or bare_model.startswith("gemini"):
                api_key = os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
                if not api_key:
                    raise RuntimeError("GEMINI_API_KEY / GOOGLE_API_KEY is not set in environment.")
                url = f"https://generativelanguage.googleapis.com/v1beta/models/{bare_model}:generateContent"
                resp = await client.post(
                    url,
                    params={"key": api_key},
                    json={
                        "systemInstruction": {"parts": [{"text": system}]},
                        "contents": [{"role": "user", "parts": [{"text": user}]}],
                        "generationConfig": {"maxOutputTokens": max_tokens},
                    },
                )
                resp.raise_for_status()
                data = resp.json()
                cands = data.get("candidates", [{}])
                parts = (cands[0].get("content") or {}).get("parts", [])
                text = "".join(p.get("text", "") for p in parts)
                usage = data.get("usageMetadata", {})
                return CompletionResult(
                    text=text,
                    model=model,
                    input_tokens=int(usage.get("promptTokenCount", 0)),
                    output_tokens=int(usage.get("candidatesTokenCount", 0)),
                    latency_s=round(time.monotonic() - t0, 3),
                    stop_reason=str(cands[0].get("finishReason", "stop")),
                )

            # OpenAI or OpenAI-compatible local server (vLLM, Ollama, DGX)
            base_url = (api_base or os.environ.get("OPENAI_BASE_URL") or "https://api.openai.com/v1").rstrip("/")
            api_key = os.environ.get("OPENAI_API_KEY", "local-no-key")
            body: dict[str, Any] = {
                "model": bare_model,
                "messages": [
                    {"role": "system", "content": system},
                    {"role": "user", "content": user},
                ],
                "max_completion_tokens": max_tokens,
            }
            if effort and effort != "none" and bare_model.startswith(("o1", "o3", "o4", "gpt-5", "gpt-6")):
                body["reasoning_effort"] = effort
            resp = await client.post(
                f"{base_url}/chat/completions",
                headers={"Authorization": f"Bearer {api_key}"},
                json=body,
            )
            resp.raise_for_status()
            data = resp.json()
            choice = data["choices"][0]
            usage = data.get("usage", {})
            return CompletionResult(
                text=choice["message"].get("content") or "",
                model=str(data.get("model", model)),
                input_tokens=int(usage.get("prompt_tokens", 0)),
                output_tokens=int(usage.get("completion_tokens", 0)),
                latency_s=round(time.monotonic() - t0, 3),
                stop_reason=str(choice.get("finish_reason", "stop")),
            )

    async def complete_structured(
        self,
        system: str,
        user: str,
        schema: type[T],
        model: str,
        effort: str | None = None,
        max_tokens: int = 16384,
        api_base: str | None = None,
    ) -> T:
        if model.startswith(("mock/", "mock-alt/")):
            return await DeterministicMockGateway().complete_structured(
                system=system,
                user=user,
                schema=schema,
                model=model,
                effort=effort,
                max_tokens=max_tokens,
                api_base=api_base,
            )

        schema_json = json.dumps(schema.model_json_schema(), indent=2)
        augmented_system = (
            f"{system}\n\n"
            "IMPORTANT: Return ONLY a valid JSON object matching this exact JSON Schema:\n"
            f"```json\n{schema_json}\n```"
        )
        res = await self.complete_text(
            system=augmented_system,
            user=user,
            model=model,
            effort=effort,
            max_tokens=max_tokens,
            api_base=api_base,
        )
        try:
            if not res.text.strip():
                raise ValueError(
                    f"Model '{res.model}' returned empty content (stop_reason='{res.stop_reason}', "
                    f"max_tokens={max_tokens})."
                )
            return schema.model_validate_json(_extract_json_str(res.text))
        except (ValidationError, ValueError) as first_err:
            # Bounded 1-shot retry: expand token budget when reasoning/output truncated
            truncated = not res.text.strip() or res.stop_reason in ("length", "MAX_TOKENS")
            retry_max_tokens = min(max(max_tokens * 2, 32768), 65536) if truncated else max_tokens
            if truncated:
                repair_user = (
                    f"{user}\n\nYour previous response was truncated (stop_reason={res.stop_reason}) "
                    "before emitting valid JSON. Keep internal reasoning concise and output ONLY the "
                    "complete valid JSON object matching the schema."
                )
            else:
                repair_user = (
                    f"{user}\n\nYour previous response failed JSON schema validation:\n{first_err}\n"
                    f"Previous output:\n{res.text}\n\nReturn ONLY corrected JSON."
                )
            res2 = await self.complete_text(
                system=augmented_system,
                user=repair_user,
                model=model,
                effort=effort,
                max_tokens=retry_max_tokens,
                api_base=api_base,
            )
            return schema.model_validate_json(_extract_json_str(res2.text))


class DeterministicMockGateway:
    """Offline deterministic gateway for testing and `--profile mock` dry runs without API keys."""

    async def complete_text(
        self,
        system: str,
        user: str,
        model: str,
        effort: str | None = None,
        max_tokens: int = 16384,
        api_base: str | None = None,
    ) -> CompletionResult:
        if any(tok in system for tok in ("Internal_critic", "charter_internal_critic", "Diogenes", "charter_diogenes")):
            if "[UNVERIFIED_OVERCLAIM_MARKER]" in user or "Tier 3" in user and "definitively proves" in user:
                txt = (
                    "VERDICT: OBJECTIONS_RAISED\n\n"
                    "1. **Location:** Summary claim asserting definitive proof from preliminary evidence.\n"
                    "   **Classification:** **[UNSUPPORTED]**\n"
                    "   **Diagnosis:** A preliminary or single-group observation is carrying the epistemic load of a settled, independently verified mechanism.\n"
                    "   **Candidate `errors.md` pattern:** Preliminary or single-group claims promoted to universal conclusions without independent replication.\n"
                )
            else:
                txt = (
                    "VERDICT: SOUND\n\n"
                    "Claims in the reviewed artifact remain bounded by their cited source quotes and explicitly preserve evidence tier distinctions without smuggling unsupported functional defaults.\n"
                )
            return CompletionResult(text=txt, model=model, input_tokens=250, output_tokens=80, latency_s=0.01)

        return CompletionResult(
            text="# Synthesized Page\n\nCompiled synthesis preserving verified citations and human notes.\n",
            model=model,
            input_tokens=150,
            output_tokens=40,
            latency_s=0.01,
        )

    async def complete_structured(
        self,
        system: str,
        user: str,
        schema: type[T],
        model: str,
        effort: str | None = None,
        max_tokens: int = 16384,
        api_base: str | None = None,
    ) -> T:
        sname = schema.__name__
        if sname == "QueryPlanOutput":
            title_match = re.search(r"AIM_TITLE:\s*(.+)", user)
            topic = title_match.group(1).strip() if title_match else "serpin reactive center loop"
            return schema.model_validate(
                {
                    "rationale": f"Targeted literature and sequence/structure queries for {topic}",
                    "queries": [
                        {"connector": "pubmed", "query": topic},
                        {"connector": "uniprot", "query": topic},
                    ],
                }
            )
        if sname == "ExtractionOutput":
            # Extract verbatim sentences from SOURCES_JSON in user prompt so mechanical quote checks succeed
            m = re.search(r"SOURCES_JSON:\n(\[.*\])", user, re.DOTALL)
            items: list[dict[str, Any]] = []
            if m:
                srcs = json.loads(m.group(1))
                for s in srcs[:8]:
                    full_txt = (s.get("full_text") or "").strip()
                    abs_txt = (s.get("abstract") or "").strip()
                    locator = "abstract"
                    if full_txt:
                        # Prefer a substantive verbatim line/sentence from full text with page/section locator
                        loc_m = re.search(r"\[(Page\s+\d+[^\]]*|Section:[^\]]*)\]", full_txt)
                        locator = loc_m.group(1).strip() if loc_m else "full_text"
                        body_lines = [
                            ln.strip()
                            for ln in full_txt.splitlines()
                            if ln.strip() and not ln.strip().startswith("[")
                        ]
                        body = " ".join(body_lines)
                        candidate_text = body or full_txt
                    else:
                        candidate_text = abs_txt or (s.get("title") or "").strip()

                    # Split into candidate sentences and pick the first substantive one (>= 20 chars)
                    sentences = [seg.strip() for seg in re.split(r"(?<=[.!?])\s+", candidate_text) if len(seg.strip()) >= 20]
                    chosen = sentences[0] if sentences else candidate_text[:220].strip()
                    if len(chosen) >= 15:
                        quote = chosen[:280].strip()
                        items.append(
                            {
                                "source_id": s["source_id"],
                                "statement": f"Source {s['source_id']} reports: {quote}",
                                "quote": quote,
                                "locator": locator,
                            }
                        )
            return schema.model_validate(
                {
                    "claims": items,
                    "open_questions": ["Which independent groups have tested orthologous variants in vivo?"],
                }
            )
        if sname == "RollUpInspectionRequest":
            return schema.model_validate({"evidence_files_to_inspect": [], "reason": "Child summaries are consistent."})
        if sname == "RollUpOutput":
            ev_matches = re.findall(r"\[\^(ev_[A-Za-z0-9_-]+)\]", user)
            fn_suffix = f" [^{ev_matches[0]}]" if ev_matches else ""
            return schema.model_validate(
                {
                    "executive_synthesis": (
                        f"Bottom-up synthesis integrating verified child Sub-Aim findings while preserving evidence tiers.{fn_suffix}"
                    ),
                    "cross_aim_contradictions": [],
                    "open_questions": ["Resolve remaining single-group findings via orthogonal structural or biochemical assays."],
                }
            )
        raise ValueError(f"Unsupported mock schema: {sname}")


def create_gateway(profile_model_hint: str = "") -> ModelGateway:
    if profile_model_hint.startswith(("mock/", "mock-alt/")):
        return DeterministicMockGateway()
    return LiveModelGateway()
