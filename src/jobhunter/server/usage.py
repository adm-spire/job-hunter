from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from .models import RunRecord, UsageEventRecord


def compute_cost(
    *,
    model: str,
    input_tokens: int,
    output_tokens: int,
    cache_hit_tokens: int,
    cache_miss_tokens: int,
    pricing: dict[str, dict[str, float]],
) -> float:
    rates = pricing.get(model) or pricing.get("deepseek-chat") or {}
    input_rate = float(rates.get("input_per_million", 0.0)) / 1_000_000
    hit_rate = float(rates.get("cache_hit_per_million", rates.get("input_per_million", 0.0))) / 1_000_000
    output_rate = float(rates.get("output_per_million", 0.0)) / 1_000_000
    billable_input = cache_miss_tokens if cache_hit_tokens or cache_miss_tokens else input_tokens
    return (
        cache_hit_tokens * hit_rate
        + billable_input * input_rate
        + output_tokens * output_rate
    )


def extract_usage(data: dict[str, Any]) -> dict[str, int]:
    usage = data.get("usage") or {}
    input_tokens = int(usage.get("prompt_tokens") or usage.get("input_tokens") or 0)
    output_tokens = int(usage.get("completion_tokens") or usage.get("output_tokens") or 0)
    total_tokens = int(usage.get("total_tokens") or (input_tokens + output_tokens))
    cache_hit = int(
        usage.get("prompt_cache_hit_tokens")
        or usage.get("cache_read_input_tokens")
        or 0
    )
    cache_miss = int(
        usage.get("prompt_cache_miss_tokens")
        or (input_tokens - cache_hit if cache_hit else 0)
        or 0
    )
    return {
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "total_tokens": total_tokens,
        "cache_hit_tokens": cache_hit,
        "cache_miss_tokens": cache_miss,
    }


def record_usage(
    session: Session,
    *,
    run_id: str,
    user_id: str,
    model: str,
    data: dict[str, Any],
    latency_ms: int,
    pricing: dict[str, dict[str, float]],
) -> dict[str, Any]:
    tokens = extract_usage(data)
    cost = compute_cost(
        model=model,
        input_tokens=tokens["input_tokens"],
        output_tokens=tokens["output_tokens"],
        cache_hit_tokens=tokens["cache_hit_tokens"],
        cache_miss_tokens=tokens["cache_miss_tokens"],
        pricing=pricing,
    )
    event = UsageEventRecord(
        run_id=run_id,
        user_id=user_id,
        model=model,
        input_tokens=tokens["input_tokens"],
        output_tokens=tokens["output_tokens"],
        total_tokens=tokens["total_tokens"],
        cache_hit_tokens=tokens["cache_hit_tokens"],
        cache_miss_tokens=tokens["cache_miss_tokens"],
        latency_ms=latency_ms,
        cost_usd=cost,
    )
    session.add(event)
    run = session.get(RunRecord, run_id)
    if run is not None:
        run.total_input_tokens = (run.total_input_tokens or 0) + tokens["input_tokens"]
        run.total_output_tokens = (run.total_output_tokens or 0) + tokens["output_tokens"]
        run.total_tokens = (run.total_tokens or 0) + tokens["total_tokens"]
        run.cost_usd = (run.cost_usd or 0.0) + cost
    return {
        "run_id": run_id,
        "model": model,
        **tokens,
        "latency_ms": latency_ms,
        "cost_usd": cost,
    }
