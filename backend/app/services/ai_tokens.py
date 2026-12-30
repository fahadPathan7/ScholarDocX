"""Central AI token economy billing service.

Two-currency model:
- Real cost ($) computed from per-model pricing in `ai_models`.
- User tokens deducted at the configurable `ai_token_rate_tokens_per_dollar`
  rate (default 10000 → 1 token per $0.0001).

Two-bucket balance, consumed subscription-first then purchased:
- Subscription: monthly tier allowance, resets monthly, NO rollover.
- Purchased: bought via packs (request→approve), never expires.

Charging is wired through `AiService.chat()` (instance billing). Pack catalog
+ purchase request/approve flow is exposed via the `/ai-tokens` router.
"""
from app.core.compat import safe_parse_datetime, safe_parse_date, safe_json_loads
import json
import logging
import math
from datetime import datetime
from typing import Optional

from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

PURCHASE_PACKS_FEATURE = "can_purchase_token_packs"
USE_PACKS_FEATURE = "can_use_purchased_tokens"
RATE_SETTING = "ai_token_rate_tokens_per_dollar"
DEFAULT_TOKEN_RATE = 10000
TAVILY_COST_SETTING = "tavily_call_cost_usd"
DEFAULT_TAVILY_COST = 0.01
# SCHOLARDOCX-0174: flat fee per Jina embedding operation in Research Expert
# (paper upload, retry, or analysis). Configurable in admin Settings.
JINA_COST_SETTING = "jina_call_cost_usd"
DEFAULT_JINA_COST = 0.002
# SCHOLARDOCX-0175: per-hit fee for Brave Search results in Scholarship
# Hunt. Users are charged per raw Brave result scanned (before filtering),
# so the charge scales with how many sources a deep search touches.
# Configurable in admin Settings → External APIs & Agents Pricing.
BRAVE_COST_SETTING = "brave_call_cost_per_hit_usd"
DEFAULT_BRAVE_COST = 0.015
# SCHOLARDOCX-0183: flat fee per OpenAlex author resolution in Advisor Atlas.
# Only the metered `search` call is charged — OpenAlex bills searches at
# $1/1,000 ($0.001 each) and single-entity lookups at nothing, so the default
# mirrors OpenAlex's own list price. Configurable in admin Settings → External
# APIs & Agents Pricing.
OPENALEX_COST_SETTING = "openalex_call_cost_usd"
DEFAULT_OPENALEX_COST = 0.001

# SCHOLARDOCX-0140: monthly AI credit allowance now lives in app_settings,
# keyed per user tier (managed in Settings → Plan Pricing, not Role Limits).
_ROLE_CREDIT_SETTING = {
    "free_user": "plan_ai_credits_free",
    "general_user": "plan_ai_credits_general",
    "pro_user": "plan_ai_credits_pro",
    "max_user": "plan_ai_credits_max",
}


class OutOfTokens(HTTPException):
    """Raised when a user has no tokens left to spend. HTTP 402 Payment Required."""

    def __init__(self, detail: str):
        super().__init__(status_code=402, detail=detail)


# Shared by the pre-flight (ensure_can_spend) and the hard-stop inside the
# atomic deduction so both report identical copy.
OUT_OF_CREDITS_MESSAGE = (
    "You're out of AI credits for this period. Purchase an AI Extra "
    "Credit pack or wait for your monthly allowance to reset."
)


def _has_role(user: dict, role: str) -> bool:
    return role in (user.get("roles") or [])


def allowance_role(user: dict) -> Optional[str]:
    """Resolve the role used to look up the monthly AI-token allowance.

    Priority: max_user → pro_user → general_user → free_user → general_admin.
    
    Admin roles (super_admin, general_admin) do NOT bypass or elevate token
    limits. Admins must have explicit user roles to access AI features.
    Returns None if the user has no qualifying role.
    """
    for role in ("max_user", "pro_user", "general_user", "free_user"):
        if _has_role(user, role):
            return role
    if _has_role(user, "general_admin"):
        return "general_admin"
    return None


def load_user_dict(user_id: str, session: Session) -> dict:
    """Build a minimal user dict ({id, roles, plan_started_at}) for billing from the users table.

    Used by background tasks (e.g. Advisor Atlas runs) that only carry a
    user_id and need the role list to resolve the monthly allowance / unlimited
    status.

    SCHOLARDOCX-0204 (L6): this must resolve the same *effective* role a live
    request would. It previously returned ``users.roles`` verbatim, while the
    plan-expiry downgrade lived only in ``get_current_user`` and was never
    persisted — so a background run billed an expired user at their old tier and
    ``refresh_balance`` re-granted that tier's allowance on rollover. Suspended
    accounts are also refused here: a queued run must not outlive the
    suspension that was supposed to stop it.
    """
    from app.auth.plan_state import apply_plan_expiry

    row = session.execute(
        text(
            "SELECT roles, plan_started_at, plan_ends_at, is_active "
            "FROM users WHERE id = :id"
        ),
        {"id": user_id},
    ).mappings().fetchone()
    if not row:
        return {"id": user_id, "roles": []}
    if not row["is_active"]:
        # No roles → get_primary_user_role returns None → every gated feature
        # refuses, and the allowance resolves to 0.
        return {"id": user_id, "roles": []}
    try:
        roles = safe_json_loads(row["roles"], default=[])
    except (TypeError, ValueError):
        roles = []
    return {
        "id": user_id,
        "roles": apply_plan_expiry(roles, row.get("plan_ends_at")),
        "plan_started_at": row.get("plan_started_at"),
    }


def get_token_rate(session: Session) -> int:
    """Fetch the tokens-per-dollar conversion rate from settings."""
    row = session.execute(
        text("SELECT value FROM app_settings WHERE key = :k"),
        {"k": RATE_SETTING},
    ).scalar()
    if row is not None:
        try:
            return int(row)
        except ValueError:
            pass
    return DEFAULT_TOKEN_RATE


def get_tavily_call_cost_usd(session: Session) -> float:
    """Fetch the Tavily flat fee in USD from settings."""
    row = session.execute(
        text("SELECT value FROM app_settings WHERE key = :k"),
        {"k": TAVILY_COST_SETTING},
    ).scalar()
    if row is not None:
        try:
            return float(row)
        except ValueError:
            pass
    return DEFAULT_TAVILY_COST


def get_jina_call_cost_usd(session: Session) -> float:
    """Fetch the Jina embedding flat fee (USD) from settings.

    One fee per Research Expert operation (upload / retry / analyze),
    configurable in admin Settings → External APIs & Agents Pricing.
    """
    row = session.execute(
        text("SELECT value FROM app_settings WHERE key = :k"),
        {"k": JINA_COST_SETTING},
    ).scalar()
    if row is not None:
        try:
            return float(row)
        except ValueError:
            pass
    return DEFAULT_JINA_COST


def get_brave_call_cost_per_hit_usd(session: Session) -> float:
    """Fetch the per-result Brave Search fee (USD) from settings.

    Scholarship Hunt charges one fee per raw Brave result scanned (before
    filtering), configurable in admin Settings → External APIs & Agents
    Pricing. See SCHOLARDOCX-0175.
    """
    row = session.execute(
        text("SELECT value FROM app_settings WHERE key = :k"),
        {"k": BRAVE_COST_SETTING},
    ).scalar()
    if row is not None:
        try:
            return float(row)
        except ValueError:
            pass
    return DEFAULT_BRAVE_COST


def get_openalex_call_cost_usd(session: Session) -> float:
    """Fetch the OpenAlex author-resolution flat fee (USD) from settings.

    One fee per metered author `search`; the follow-on single-entity lookups are
    free at OpenAlex and are not charged here. Configurable in admin Settings →
    External APIs & Agents Pricing. See SCHOLARDOCX-0183.
    """
    row = session.execute(
        text("SELECT value FROM app_settings WHERE key = :k"),
        {"k": OPENALEX_COST_SETTING},
    ).scalar()
    if row is not None:
        try:
            return float(row)
        except ValueError:
            pass
    return DEFAULT_OPENALEX_COST


def get_role_monthly_allowance(user: dict, session: Session) -> int:
    """Monthly AI-token allowance for the user's tier. -1 means unlimited.

    SCHOLARDOCX-0140: the monthly AI credit allowance moved from ``role_limits``
    (feature ``ai_tokens_per_month``) to ``app_settings`` keys
    ``plan_ai_credits_<tier>`` so it is managed alongside plan pricing in the
    admin Settings → Plan Pricing table rather than in Role Limits.
    """
    role = allowance_role(user)
    if role is None:
        return 0
    setting_key = _ROLE_CREDIT_SETTING.get(role)
    if not setting_key:
        return 0
    row = session.execute(
        text("SELECT value FROM app_settings WHERE key = :k"),
        {"k": setting_key},
    ).mappings().fetchone()
    return int(row["value"]) if row and str(row["value"]).strip() != "" else 0


def can_purchase_packs(user: dict, session: Session) -> bool:
    """Whether the user's plan allows purchasing extra AI token packs.

    Read-only mirror of the ``can_purchase_token_packs`` guard used by
    ``POST /ai-tokens/purchase-requests`` (which calls
    ``check_and_increment_limit(..., 0, session)``). Resolved via the user's
    primary role so it matches what the endpoint will allow/block.

    Intentionally read-only — the enforcement helper writes a
    ``user_usage_stats`` row, which we must not do on every balance read.
    """
    from app.auth.limits import get_primary_user_role

    role = get_primary_user_role(user)
    if not role:
        return False
    row = session.execute(
        text("SELECT limit_count FROM role_limits WHERE role = :r AND feature = :f"),
        {"r": role, "f": PURCHASE_PACKS_FEATURE},
    ).mappings().fetchone()
    # Mirror enforcement: blocked when the row is explicitly 0, and also when
    # the row is missing — enforcement now denies unseeded features
    # (SCHOLARDOCX-0204 L7). -1/unlimited → allow.
    if not row:
        return False
    return int(row["limit_count"]) != 0


def can_use_purchased_tokens_feature(user: dict, session: Session) -> bool:
    """Whether the user's plan allows consuming purchased extra AI tokens.
    
    If False, the user's purchased balance is treated as locked (0) during
    billing deduction and pre-flight checks.
    """
    from app.auth.limits import get_primary_user_role

    role = get_primary_user_role(user)
    if not role:
        return False
    row = session.execute(
        text("SELECT limit_count FROM role_limits WHERE role = :r AND feature = :f"),
        {"r": role, "f": USE_PACKS_FEATURE},
    ).mappings().fetchone()
    # Mirror enforcement: blocked when explicitly 0, and when unseeded
    # (SCHOLARDOCX-0204 L7).
    if not row:
        return False
    return int(row["limit_count"]) != 0


def is_unlimited(user: dict) -> bool:
    """Check if user has unlimited AI tokens.
    
    Admin roles (super_admin, general_admin) do NOT grant unlimited tokens.
    Admins must have explicit user roles (max_user, pro_user, general_user, free_user)
    to receive token allowances. Super-admin does not automatically grant max tokens. limits follow their user role tier.
    
    Currently, no role grants unlimited tokens. This function is kept for
    future extensibility (e.g., a theoretical "unlimited_ai" role).
    """
    return False


def _current_period(user: dict) -> str:
    plan_started_at_str = user.get("plan_started_at")
    if plan_started_at_str:
        try:
            start_dt = safe_parse_datetime(plan_started_at_str)
            if start_dt is not None:
                from datetime import timezone
                now_dt = datetime.now(timezone.utc)
                if now_dt >= start_dt:
                    delta = now_dt - start_dt
                    cycle_index = delta.days // 30
                    start_date_str = start_dt.strftime("%Y-%m-%d")
                    return f"{start_date_str}-cycle-{cycle_index}"
        except (ValueError, AttributeError):
            pass
            
    from datetime import timezone
    return datetime.now(timezone.utc).strftime("%Y-%m")


def refresh_balance(user: dict, session: Session) -> dict:
    """Ensure the user has a balance row and reset the subscription bucket
    at month boundaries (no rollover). Returns the current balance as a dict.
    """
    uid = user["id"]
    row = session.execute(
        text("SELECT * FROM ai_token_balances WHERE user_id = :uid"),
        {"uid": uid},
    ).mappings().fetchone()

    current_period = _current_period(user)

    if row is None:
        allowance = get_role_monthly_allowance(user, session)
        sub = 0 if allowance == -1 else allowance
        session.execute(
            text(
                "INSERT INTO ai_token_balances "
                "(user_id, subscription_remaining, subscription_granted, "
                "subscription_period, purchased_remaining, last_reset_at, "
                "total_spent_tokens, total_spent_usd) VALUES (:uid, :sub, "
                ":sub, :period, 0, CURRENT_TIMESTAMP, 0, 0)"
            ),
            {"uid": uid, "sub": sub, "period": current_period},
        )
        session.commit()
        row = session.execute(
            text("SELECT * FROM ai_token_balances WHERE user_id = :uid"),
            {"uid": uid},
        ).mappings().fetchone()
        return dict(row) if row else {}

    if row["subscription_period"] != current_period:
        allowance = get_role_monthly_allowance(user, session)
        sub = 0 if allowance == -1 else allowance
        session.execute(
            text(
                "UPDATE ai_token_balances SET subscription_remaining = :sub, "
                "subscription_granted = :sub, "
                "subscription_period = :period, "
                "last_reset_at = CURRENT_TIMESTAMP "
                "WHERE user_id = :uid"
            ),
            {"sub": sub, "period": current_period, "uid": uid},
        )
        session.commit()
        row = session.execute(
            text("SELECT * FROM ai_token_balances WHERE user_id = :uid"),
            {"uid": uid},
        ).mappings().fetchone()

    return dict(row) if row else {}


def ensure_can_spend(user: dict, session: Session, min_tokens: int = 1) -> bool:
    """Hard-stop guard. Raises OutOfTokens (402) if the user cannot cover
    min_tokens. Unlimited users always pass.
    """
    if is_unlimited(user):
        return True
    balance = refresh_balance(user, session)
    available = int(balance["subscription_remaining"])
    
    if can_use_purchased_tokens_feature(user, session):
        available += int(balance["purchased_remaining"])

    if available < min_tokens:
        raise OutOfTokens(OUT_OF_CREDITS_MESSAGE)
    return True


def _lookup_price(
    model_id: Optional[str], provider: Optional[str], session: Session
) -> Optional[tuple]:
    """Resolve (input_price_per_1m, output_price_per_1m) for a model call.

    Two-step so an env-driven model id cannot silently price a call at zero
    (SCHOLARDOCX-0204 L4). ``settings.openrouter_free_model`` defaults to
    ``openrouter/free`` while the seeded catalog row is ``openrouter``; the exact
    match missed, no row came back, and every OpenRouter call billed $0 while
    still writing a ledger row that looked like a successful charge.

    1. Exact ``model_id`` — the normal path, and the only one that gives
       model-accurate pricing.
    2. Provider-level fallback — the row a provider seeds under its own name
       (``model_id = provider``), used as the house rate for any model of that
       provider that is not individually catalogued.

    Returns None when neither resolves, so the caller can treat an unpriced call
    as the configuration defect it is rather than as a free call.
    """
    # Pricing applies regardless of is_active: deactivation blocks new
    # selection at the route level, but internal/background calls that
    # still hit the model must not become free.
    for candidate, column in ((model_id, "model_id"), (provider, "provider")):
        if not candidate:
            continue
        row = session.execute(
            text(
                "SELECT input_price_per_1m, output_price_per_1m FROM ai_models "
                f"WHERE {column} = :m ORDER BY sort_order LIMIT 1"
            ),
            {"m": candidate},
        ).mappings().fetchone()
        if row:
            return float(row["input_price_per_1m"] or 0), float(
                row["output_price_per_1m"] or 0
            )
    return None


def compute_cost(
    model_id: Optional[str],
    input_tokens: int,
    output_tokens: int,
    session: Session,
    provider: Optional[str] = None,
) -> tuple:
    """Return (cost_usd, tokens) for a model call.

    Pass ``provider`` wherever it is known: it is what lets an env-configured
    model id fall back to its provider's house rate instead of pricing at zero.

    A model that resolves to no row at all is logged at ERROR and priced at $0 —
    the call already happened, so failing here would only lose the usage record
    on top of the revenue. `validate_model_pricing()` exists to catch that case
    at startup, before any user is affected.
    """
    price = _lookup_price(model_id, provider, session)
    if price is None:
        if model_id or provider:
            logger.error(
                "UNPRICED PROVIDER CALL: no ai_models row for model_id=%r "
                "provider=%r — this call is being billed at $0. Seed a pricing "
                "row (see SCHOLARDOCX-0204 L4).",
                model_id,
                provider,
            )
        price = (0.0, 0.0)
    input_price, output_price = price

    cost_usd = (input_tokens * input_price / 1_000_000) + (
        output_tokens * output_price / 1_000_000
    )
    tokens = math.ceil(cost_usd * get_token_rate(session))
    return cost_usd, tokens


def validate_model_pricing(session: Session, settings) -> list:
    """Report every env-configured model id that no ``ai_models`` row prices.

    Called at startup. Returns a list of human-readable problems (empty when
    healthy) rather than raising, so a pricing gap is loud in the logs without
    taking the whole app down — but it must not be ignored: each entry is a
    provider call that will bill the user $0 and leave the operator paying.
    """
    from app.services.agent_llm import (
        resolve_advisor_atlas_model,
        resolve_advisor_atlas_vision_model,
    )

    atlas_provider, atlas_model = resolve_advisor_atlas_model(settings)
    vision_provider, vision_model = resolve_advisor_atlas_vision_model(settings)
    problems: list = []
    configured = [
        (getattr(settings, "openrouter_free_model", None), "openrouter",
         "OPENROUTER_FREE_MODEL"),
        (atlas_model, atlas_provider, "ADVISOR_ATLAS_MODEL"),
        (vision_model, vision_provider, "ADVISOR_ATLAS_VISION_MODEL"),
    ]
    for model_id, provider, env_var in configured:
        if not model_id:
            continue
        if _lookup_price(model_id, provider, session) is None:
            problems.append(
                f"{env_var}={model_id!r} has no ai_models pricing row "
                f"(provider fallback {provider!r} also missing) — calls to it "
                f"will bill $0."
            )
    return problems


def _ledger(
    session: Session,
    *,
    user_id: str,
    model_id: Optional[str],
    provider: Optional[str],
    input_tokens: int,
    output_tokens: int,
    cost_usd: float,
    tokens_delta: int,
    source: str,
    balance_bucket: Optional[str],
    ref_id: Optional[int] = None,
    note: Optional[str] = None,
) -> None:
    session.execute(
        text(
            "INSERT INTO ai_token_ledger "
            "(user_id, model_id, provider, input_tokens, output_tokens, "
            "cost_usd, tokens_delta, source, balance_bucket, ref_id, note) "
            "VALUES (:uid, :model, :provider, :in, :out, :cost, :delta, "
            ":source, :bucket, :ref, :note)"
        ),
        {
            "uid": user_id,
            "model": model_id,
            "provider": provider,
            "in": input_tokens,
            "out": output_tokens,
            "cost": cost_usd,
            "delta": tokens_delta,
            "source": source,
            "bucket": balance_bucket,
            "ref": ref_id,
            "note": note,
        },
    )


def _atomic_deduct(
    session: Session,
    *,
    user_id: str,
    tokens: int,
    cost_usd: float,
    purch_allowed: bool,
) -> Optional[tuple]:
    """Deduct ``tokens`` from the two-bucket balance in ONE atomic UPDATE.

    The subscription-first / purchased-second split is computed inside the
    statement from the OLD row values (Postgres evaluates SET expressions
    against the pre-update row), and the WHERE guard makes the whole charge
    conditional on the balance covering ``tokens``. Two concurrent charges can
    therefore never both spend the same credits: each UPDATE re-checks the
    guard against the row's current (locked) values, and the loser matches 0
    rows.

    ``purch_allowed`` mirrors ``can_use_purchased_tokens_feature``: when False,
    the purchased bucket is invisible to both the split and the guard, so a
    plan without ``can_use_purchased_tokens`` cannot spend locked credits.

    Returns ``(sub_old, purch_old, sub_new, purch_new)`` via RETURNING, or
    None when the guard rejected the charge (0 rows updated — the balance row
    is left untouched). The old values come from the FROM-side snapshot
    subquery (RETURNING only sees the target table's NEW values) and are used
    solely to label the ledger row's balance bucket.
    """
    row = session.execute(
        text(
            """
            UPDATE ai_token_balances AS b
            SET subscription_remaining =
                  b.subscription_remaining - LEAST(b.subscription_remaining, :tokens),
                purchased_remaining =
                  b.purchased_remaining - CASE WHEN :purch_allowed
                        THEN LEAST(b.purchased_remaining,
                                   GREATEST(:tokens - b.subscription_remaining, 0))
                        ELSE 0 END,
                total_spent_tokens = b.total_spent_tokens + :tokens,
                total_spent_usd = b.total_spent_usd + :cost
            FROM (SELECT subscription_remaining AS sub_old,
                         purchased_remaining AS purch_old
                  FROM ai_token_balances WHERE user_id = :uid) AS o
            WHERE b.user_id = :uid
              AND b.subscription_remaining
                  + CASE WHEN :purch_allowed THEN b.purchased_remaining ELSE 0 END
                  >= :tokens
            RETURNING o.sub_old, o.purch_old,
                      b.subscription_remaining, b.purchased_remaining
            """
        ),
        {
            "tokens": tokens,
            "purch_allowed": bool(purch_allowed),
            "cost": cost_usd,
            "uid": user_id,
        },
    ).mappings().fetchone()
    if row is None:
        return None
    return (
        int(row["sub_old"]),
        int(row["purch_old"]),
        int(row["subscription_remaining"]),
        int(row["purchased_remaining"]),
    )


def charge(
    user: dict,
    *,
    model_id: Optional[str],
    provider: Optional[str],
    input_tokens: int,
    output_tokens: int,
    source: str,
    session: Session,
    ref_id: Optional[int] = None,
) -> dict:
    """Charge a model call to the user's balance. Atomic per call.

    Subscription bucket is consumed first, then purchased. The deduction is a
    single conditional UPDATE (see ``_atomic_deduct``): when the two buckets
    together cannot cover the call's token cost, no rows update, the balance
    is left untouched, and OutOfTokens (HTTP 402) is raised — so concurrent
    calls cannot under-deduct by reading the same balance. Unlimited users
    log usage but deduct 0.
    """
    uid = user["id"]
    cost_usd, tokens = compute_cost(
        model_id, input_tokens, output_tokens, session, provider=provider
    )
    refresh_balance(user, session)

    if is_unlimited(user):
        _ledger(
            session,
            user_id=uid,
            model_id=model_id,
            provider=provider,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cost_usd=cost_usd,
            tokens_delta=0,
            source=source,
            balance_bucket="unlimited",
            ref_id=ref_id,
        )
        session.execute(
            text(
                "UPDATE ai_token_balances SET total_spent_tokens = "
                "total_spent_tokens + :t, total_spent_usd = total_spent_usd + "
                ":c WHERE user_id = :uid"
            ),
            {"t": tokens, "c": cost_usd, "uid": uid},
        )
        session.commit()
        return {
            "cost_usd": cost_usd,
            "tokens": tokens,
            "charged": 0,
            "remaining_subscription": -1,
            "remaining_purchased": -1,
            "unlimited": True,
        }

    purch_allowed = can_use_purchased_tokens_feature(user, session)

    deducted = _atomic_deduct(
        session,
        user_id=uid,
        tokens=tokens,
        cost_usd=cost_usd,
        purch_allowed=purch_allowed,
    )
    if deducted is None:
        # Guard rejected the charge: nothing was written by this call, so the
        # balance is exactly as it was. The pre-flight (ensure_can_spend)
        # normally stops callers before the provider call; this is the
        # race-window backstop.
        raise OutOfTokens(OUT_OF_CREDITS_MESSAGE)

    sub_old, purch_old, sub_new, purch_new = deducted
    # The guard guarantees sub+purch covers tokens, so the charge is always
    # settled in full: charged == tokens.
    charged = tokens
    sub_used = min(tokens, sub_old)
    purch_used = (tokens - sub_used) if purch_allowed else 0

    if sub_used and purch_used:
        bucket = "mixed"
    elif sub_used:
        bucket = "subscription"
    elif purch_used:
        bucket = "purchased"
    else:
        bucket = "free"

    _ledger(
        session,
        user_id=uid,
        model_id=model_id,
        provider=provider,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cost_usd=cost_usd,
        tokens_delta=-charged,
        source=source,
        balance_bucket=bucket,
        ref_id=ref_id,
    )
    session.commit()

    return {
        "cost_usd": cost_usd,
        "tokens": tokens,
        "charged": charged,
        "remaining_subscription": sub_new,
        # Mirror the pre-atomic behaviour: a plan that cannot use purchased
        # tokens reports 0, not the locked balance.
        "remaining_purchased": purch_new if purch_allowed else 0,
        "unlimited": False,
    }


def charge_flat_fee(
    user: dict,
    session: Session,
    cost_usd: float,
    source: str,
    ref_id: Optional[int] = None,
) -> dict:
    """Charge a flat USD fee (e.g., Tavily searches) to the user's token balance.
    Converts USD to tokens based on the current conversion rate.
    """
    uid = user["id"]
    token_rate = get_token_rate(session)
    tokens = math.ceil(cost_usd * token_rate)
    
    balance = refresh_balance(user, session)

    if is_unlimited(user):
        _ledger(
            session,
            user_id=uid,
            model_id=None,
            provider=None,
            input_tokens=0,
            output_tokens=0,
            cost_usd=cost_usd,
            tokens_delta=0,
            source=source,
            balance_bucket="unlimited",
            ref_id=ref_id,
        )
        session.execute(
            text(
                "UPDATE ai_token_balances SET total_spent_tokens = "
                "total_spent_tokens + :t, total_spent_usd = total_spent_usd + "
                ":c WHERE user_id = :uid"
            ),
            {"t": tokens, "c": cost_usd, "uid": uid},
        )
        session.commit()
        return {
            "cost_usd": cost_usd,
            "tokens": tokens,
            "charged": 0,
            "remaining_subscription": -1,
            "remaining_purchased": -1,
            "unlimited": True,
        }

    sub_remaining = int(balance["subscription_remaining"])
    # Same gate as charge(): plans without can_use_purchased_tokens must not
    # spend the purchased bucket on flat fees either.
    purch_remaining = (
        int(balance["purchased_remaining"])
        if can_use_purchased_tokens_feature(user, session)
        else 0
    )

    sub_used = min(tokens, sub_remaining)
    purch_used = min(tokens - sub_used, purch_remaining)
    charged = sub_used + purch_used

    if sub_used and purch_used:
        bucket = "mixed"
    elif sub_used:
        bucket = "subscription"
    elif purch_used:
        bucket = "purchased"
    else:
        bucket = "free"

    _ledger(
        session,
        user_id=uid,
        model_id=None,
        provider=None,
        input_tokens=0,
        output_tokens=0,
        cost_usd=cost_usd,
        tokens_delta=-charged,
        source=source,
        balance_bucket=bucket,
        ref_id=ref_id,
    )
    session.execute(
        text(
            "UPDATE ai_token_balances SET "
            "subscription_remaining = GREATEST(0, subscription_remaining - :sub), "
            "purchased_remaining = GREATEST(0, purchased_remaining - :purch), "
            "total_spent_tokens = total_spent_tokens + :t, "
            "total_spent_usd = total_spent_usd + :c "
            "WHERE user_id = :uid"
        ),
        {
            "sub": sub_used,
            "purch": purch_used,
            "t": charged,
            "c": cost_usd,
            "uid": uid,
        },
    )
    session.commit()

    return {
        "cost_usd": cost_usd,
        "tokens": tokens,
        "charged": charged,
        "remaining_subscription": max(0, sub_remaining - sub_used),
        "remaining_purchased": max(0, purch_remaining - purch_used),
        "unlimited": False,
    }


def notify_credits_granted(
    user_id: str,
    tokens: int,
    *,
    session: Session,
    source: str,
    pack_label: Optional[str] = None,
) -> None:
    """Insert a billing notification telling the user credits were added.

    Best-effort: a failure here must never fail the grant/webhook/approval —
    callers wrap nothing, this function swallows its own errors. Respects the
    user's ``billing`` notification preference (mirrors the admin announcement
    INSERT shape and its is_notification_enabled gate). SCHOLARDOCX-0220.
    """
    try:
        from app.core.notifications import is_notification_enabled

        settings_row = session.execute(
            text("SELECT notification_settings FROM local_profiles WHERE user_id = :uid"),
            {"uid": user_id},
        ).mappings().fetchone()
        if not is_notification_enabled(
            settings_row["notification_settings"] if settings_row else None, "billing"
        ):
            return

        label = f" ({pack_label})" if pack_label else ""
        session.execute(
            text(
                "INSERT INTO notifications (user_id, title, body, notification_type, preference_key) "
                "VALUES (:uid, :title, :body, 'general', 'billing')"
            ),
            {
                "uid": user_id,
                "title": "AI credits added",
                "body": f"{tokens:,} AI credits were added to your account{label}.",
            },
        )
        session.commit()
        logger.info("credit-grant notification created for user %s (source=%s)", user_id, source)
    except Exception:
        session.rollback()
        logger.warning(
            "failed to create credit-grant notification for user %s (source=%s)",
            user_id,
            source,
            exc_info=True,
        )


def grant_purchased(
    user_id: str,
    tokens: int,
    *,
    session: Session,
    source: str,
    note: Optional[str] = None,
    ref_id: Optional[int] = None,
) -> int:
    """Grant purchased tokens to a user (pack approval / admin grant).

    Creates the balance row if needed. Returns the new purchased balance.
    """
    row = session.execute(
        text("SELECT user_id FROM ai_token_balances WHERE user_id = :uid"),
        {"uid": user_id},
    ).mappings().fetchone()
    if row is None:
        # Minimal row; subscription bucket is filled by refresh_balance on use.
        session.execute(
            text(
                "INSERT INTO ai_token_balances (user_id, purchased_remaining, "
                "total_spent_tokens, total_spent_usd) VALUES (:uid, 0, 0, 0)"
            ),
            {"uid": user_id},
        )

    _ledger(
        session,
        user_id=user_id,
        model_id=None,
        provider=None,
        input_tokens=0,
        output_tokens=0,
        cost_usd=0.0,
        tokens_delta=tokens,
        source=source,
        balance_bucket="purchased",
        ref_id=ref_id,
        note=note,
    )
    session.execute(
        text(
            "UPDATE ai_token_balances SET purchased_remaining = "
            "purchased_remaining + :t, purchased_total = "
            "purchased_total + :t WHERE user_id = :uid"
        ),
        {"t": tokens, "uid": user_id},
    )
    session.commit()

    row = session.execute(
        text("SELECT purchased_remaining FROM ai_token_balances WHERE user_id = :uid"),
        {"uid": user_id},
    ).mappings().fetchone()
    return int(row["purchased_remaining"]) if row else 0


# ── Pack catalog + purchase requests ─────────────────────────────────────────
#
# Packs are configured by a super_admin (price + token grant amount). Users buy
# via a request→approve flow: they submit a request, an admin approves it, and
# approval grants the pack's tokens to the user's purchased bucket.

_PACK_SELECT = (
    "SELECT id, code, display_name, token_amount, price_usd, is_active, sort_order, polar_product_id "
    "FROM ai_token_packs"
)


def _pack_row(row) -> dict:
    return {
        "id": str(row["id"]),
        "code": row["code"],
        "display_name": row["display_name"],
        "token_amount": int(row["token_amount"]),
        "polar_product_id": row["polar_product_id"],
        "price_usd": float(row["price_usd"]),
        "is_active": bool(int(row["is_active"])),
        "sort_order": int(row["sort_order"]),
    }


def list_packs(session: Session, *, include_inactive: bool = False) -> list[dict]:
    """Active packs for the buy UI, or all packs for admin management."""
    sql = _PACK_SELECT + (" ORDER BY sort_order, token_amount")
    rows = session.execute(text(sql)).mappings().all()
    out = [_pack_row(r) for r in rows]
    return out if include_inactive else [p for p in out if p["is_active"]]


def get_pack(
    code: str, session: Session, *, include_inactive: bool = False
) -> Optional[dict]:
    """Fetch a pack by its stable code. Returns None if missing or (by default)
    inactive."""
    row = session.execute(
        text(_PACK_SELECT + " WHERE code = :code"), {"code": code}
    ).mappings().fetchone()
    if row is None:
        return None
    pack = _pack_row(row)
    if not include_inactive and not pack["is_active"]:
        return None
    return pack


def update_pack(
    code: str,
    *,
    session: Session,
    display_name: Optional[str] = None,
    token_amount: Optional[int] = None,
    price_usd: Optional[float] = None,
    is_active: Optional[bool] = None,
    polar_product_id: Optional[str] = None,
) -> Optional[dict]:
    """Super-admin pack config. Only provided fields are updated. Validates
    token_amount > 0 and price_usd >= 0. Returns the updated pack or None if the
    code does not exist.
    """
    if get_pack(code, session, include_inactive=True) is None:
        return None

    fields: list[str] = []
    params: dict = {"code": code}
    if display_name is not None and str(display_name).strip():
        fields.append("display_name = :display_name")
        params["display_name"] = str(display_name).strip()
    if token_amount is not None:
        if int(token_amount) <= 0:
            raise ValueError("token_amount must be a positive integer")
        fields.append("token_amount = :token_amount")
        params["token_amount"] = int(token_amount)
    if price_usd is not None:
        if float(price_usd) < 0:
            raise ValueError("price_usd cannot be negative")
        fields.append("price_usd = :price_usd")
        params["price_usd"] = float(price_usd)
    if is_active is not None:
        fields.append("is_active = :is_active")
        params["is_active"] = 1 if is_active else 0
    if polar_product_id is not None:
        fields.append("polar_product_id = :polar_product_id")
        params["polar_product_id"] = str(polar_product_id).strip()

    if fields:
        session.execute(
            text(f"UPDATE ai_token_packs SET {', '.join(fields)} WHERE code = :code"),
            params,
        )
        session.commit()
    return get_pack(code, session, include_inactive=True)


def _request_select(alias_user: bool = False) -> str:
    user_cols = (
        "u.email AS user_email, u.display_name AS user_display_name, " if alias_user else ""
    )
    return (
        "SELECT r.id, r.user_id, r.pack_id, r.status, r.requested_at, "
        "r.reviewed_at, r.reviewed_by, r.admin_notes, "
        + user_cols
        + "p.code AS pack_code, p.display_name AS pack_name, "
        # Snapshotted at submission time (SCHOLARDOCX-0184) — NOT p.token_amount/
        # p.price_usd. A pack purchase is a one-time deal at a specific price;
        # unlike the monthly plan allowance, it must not float with later
        # catalog edits while a request is still pending review.
        "r.token_amount, r.price_usd "
        "FROM ai_token_purchase_requests r "
        + ("LEFT JOIN users u ON u.id = r.user_id " if alias_user else "")
        + "LEFT JOIN ai_token_packs p ON p.id = r.pack_id"
    )


def submit_purchase_request(
    user_id: str, pack_code: str, session: Session
) -> dict:
    """Create a Pending purchase request for an active pack.

    Raises LookupError if the pack is missing or inactive (users cannot buy
    inactive packs). pack_id stores the pack's integer id (FK to ai_token_packs).
    """
    pack = get_pack(pack_code, session)
    if pack is None:
        raise LookupError("Selected AI credit pack is not available.")
    duplicate = session.execute(
        text(
            "SELECT id FROM ai_token_purchase_requests "
            "WHERE user_id = :uid AND pack_id = :pack_id "
            "AND LOWER(status) = 'pending'"
        ),
        {"uid": user_id, "pack_id": pack["id"]},
    ).fetchone()
    if duplicate:
        raise ValueError(
            "You already have a pending request for this pack. "
            "Wait for review or cancel it first."
        )
    cur = session.execute(
        text(
            "INSERT INTO ai_token_purchase_requests "
            "(user_id, pack_id, status, requested_at, token_amount, price_usd) "
            "VALUES (:uid, :pack_id, 'Pending', CURRENT_TIMESTAMP, "
            ":token_amount, :price_usd) "
            "RETURNING id"
        ),
        {
            "uid": user_id,
            "pack_id": pack["id"],
            "token_amount": pack["token_amount"],
            "price_usd": pack["price_usd"],
        },
    )
    first_row = cur.first()
    if not first_row:
        raise RuntimeError("Failed to insert purchase request")
    new_id = first_row[0]
    session.commit()
    row = session.execute(
        text(_request_select() + " WHERE r.id = :id"), {"id": new_id}
    ).mappings().fetchone()
    return dict(row) if row else {}


def list_my_purchase_requests(user_id: str, session: Session) -> list[dict]:
    rows = session.execute(
        text(_request_select() + " WHERE r.user_id = :uid ORDER BY r.requested_at DESC"),
        {"uid": user_id},
    ).mappings().all()
    return [dict(r) for r in rows]


def list_purchase_requests(
    session: Session, *, status: Optional[str] = None
) -> list[dict]:
    """All purchase requests for the admin queue, newest first. Optional status
    filter ('pending'/'approved'/'rejected', case-insensitive; 'all' = no
    filter)."""
    sql = _request_select(alias_user=True)
    params: dict = {}
    norm = str(status).lower().strip() if status else ""
    if norm and norm != "all":
        sql += " WHERE LOWER(r.status) = :status"
        params["status"] = norm
    sql += " ORDER BY r.requested_at DESC"
    rows = session.execute(text(sql), params).mappings().all()
    return [dict(r) for r in rows]


def resolve_purchase_request(
    request_id: str,
    admin_id: str,
    action: str,
    *,
    session: Session,
    admin_notes: Optional[str] = None,
) -> dict:
    """Approve or reject a Pending purchase request.

    Approve → grant the pack's token_amount to the requester's purchased bucket
    (source `pack_purchase`, ref the request id) and mark Approved. Reject → mark
    Rejected, no grant. The Pending-status guard makes approval idempotent: a
    second review raises ValueError instead of granting tokens twice.

    Raises LookupError if the request does not exist; ValueError if it is not
    Pending or the action is unsupported.
    """
    action = (action or "").lower().strip()
    if action not in ("approve", "reject"):
        raise ValueError("action must be 'approve' or 'reject'")

    row = session.execute(
        text(
            _request_select()
            + " WHERE r.id = :id"
        ),
        {"id": request_id},
    ).mappings().fetchone()
    if row is None:
        raise LookupError("Purchase request not found")

    current = str(row["status"]).lower()
    if current != "pending":
        raise ValueError(f"Request is already {current.capitalize()}")

    new_status = "Approved" if action == "approve" else "Rejected"
    session.execute(
        text(
            "UPDATE ai_token_purchase_requests SET status = :status, "
            "reviewed_at = CURRENT_TIMESTAMP, reviewed_by = :admin, "
            "admin_notes = :notes WHERE id = :id"
        ),
        {
            "status": new_status,
            "admin": admin_id,
            "notes": admin_notes,
            "id": request_id,
        },
    )

    if action == "approve":
        grant_purchased(
            str(row["user_id"]),
            int(row["token_amount"] or 0),
            session=session,
            source="pack_purchase",
            ref_id=request_id,
            note=row["pack_code"],
        )

    session.commit()

    if action == "approve":
        # SCHOLARDOCX-0220: the requester previously had to revisit the Buy
        # page to learn their request was approved. Called AFTER the commit so
        # the helper's best-effort rollback can never wipe the grant itself.
        notify_credits_granted(
            str(row["user_id"]),
            int(row["token_amount"] or 0),
            session=session,
            source="pack_purchase",
        )
    updated = session.execute(
        text(_request_select(alias_user=True) + " WHERE r.id = :id"),
        {"id": request_id},
    ).mappings().fetchone()
    return dict(updated) if updated else {}


# ── Model pricing catalog (super_admin) ──────────────────────────────────────
#
# Per-model $/1M-token pricing drives compute_cost(). Models ship seeded at $0;
# a super_admin sets real input/output prices here so usage is metered at cost.

def _model_row(row) -> dict:
    return {
        "id": str(row["id"]),
        "provider": row["provider"],
        "model_id": row["model_id"],
        "display_name": row["display_name"],
        "input_price_per_1m": float(row["input_price_per_1m"] or 0),
        "output_price_per_1m": float(row["output_price_per_1m"] or 0),
        "is_active": bool(int(row["is_active"])),
        "sort_order": int(row["sort_order"]),
    }


def list_models(session: Session) -> list[dict]:
    rows = session.execute(
        text(
            "SELECT id, provider, model_id, display_name, input_price_per_1m, "
            "output_price_per_1m, is_active, sort_order FROM ai_models "
            "ORDER BY provider, sort_order, model_id"
        )
    ).mappings().all()
    return [_model_row(r) for r in rows]


def update_model(
    model_pk: str,
    *,
    session: Session,
    input_price_per_1m: Optional[float] = None,
    output_price_per_1m: Optional[float] = None,
    display_name: Optional[str] = None,
    is_active: Optional[bool] = None,
) -> Optional[dict]:
    """Super-admin model pricing config. Partial update; validates prices ≥ 0.
    Returns the updated model or None if the id does not exist."""
    existing = session.execute(
        text("SELECT id FROM ai_models WHERE id = :pk"), {"pk": model_pk}
    ).mappings().fetchone()
    if existing is None:
        return None

    fields: list[str] = []
    params: dict = {"pk": model_pk}
    if input_price_per_1m is not None:
        if float(input_price_per_1m) < 0:
            raise ValueError("input_price_per_1m cannot be negative")
        fields.append("input_price_per_1m = :ip")
        params["ip"] = float(input_price_per_1m)
    if output_price_per_1m is not None:
        if float(output_price_per_1m) < 0:
            raise ValueError("output_price_per_1m cannot be negative")
        fields.append("output_price_per_1m = :op")
        params["op"] = float(output_price_per_1m)
    if display_name is not None and str(display_name).strip():
        fields.append("display_name = :dn")
        params["dn"] = str(display_name).strip()
    if is_active is not None:
        fields.append("is_active = :ia")
        params["ia"] = 1 if is_active else 0

    if fields:
        session.execute(
            text(f"UPDATE ai_models SET {', '.join(fields)} WHERE id = :pk"),
            params,
        )
        session.commit()
    row = session.execute(
        text(
            "SELECT id, provider, model_id, display_name, input_price_per_1m, "
            "output_price_per_1m, is_active, sort_order FROM ai_models WHERE id = :pk"
        ),
        {"pk": model_pk},
    ).mappings().fetchone()
    return _model_row(row) if row else None

def cancel_purchase_request(request_id: str, user_id: str, session: Session) -> None:
    """Cancel a pending purchase request by the user who created it."""
    row = session.execute(
        text("SELECT status FROM ai_token_purchase_requests WHERE id = :id AND user_id = :uid"),
        {"id": request_id, "uid": user_id},
    ).mappings().fetchone()
    
    if row is None:
        raise LookupError("Request not found.")
    if str(row["status"]).lower() != "pending":
        raise ValueError("Only pending requests can be cancelled.")
        
    session.execute(
        text("UPDATE ai_token_purchase_requests SET status = 'Cancelled' WHERE id = :id"),
        {"id": request_id},
    )
    session.commit()
