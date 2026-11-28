"""Plan limits (product configuration; no prices are defined here). Operators edit PLANS or store overrides in Subscription.limits."""
PLANS: dict[str, dict] = {
    "free": {"executions_per_month": 500, "tokens_per_month": 1_000_000, "users": 5, "workflows": 20},
    "team": {"executions_per_month": 10_000, "tokens_per_month": 50_000_000, "users": 50, "workflows": 200},
    "enterprise": {"executions_per_month": None, "tokens_per_month": None, "users": None, "workflows": None},  # None = unlimited
}
