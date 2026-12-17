"""Value-for-Delta model. Every assumption is an input the judges can change; rates come from live Delta data
and the measured benchmark."""
from __future__ import annotations

DEFAULTS = {
    "bot_users": 5000,              # active Trading Bot / API traders (assumption)
    "alerts_per_user_day": 6,
    "avg_order_usd": 0,             # 0 => filled from live Delta price x typical size
    "fault_rate_pct": 0.5,          # share of alerts that are lost/doubled/late/oversized (assumption)
    "caught_pct": 95,               # from the replay benchmark
    "loss_per_fault_pct": 1.0,      # avg cost of an unwanted order, % of notional (assumption)
    "churn_after_bad_trade_pct": 10,  # traders who stop automating after a bad automated trade (assumption)
    "manual_traders": 50000,        # active manual F&O traders who could start automating (assumption)
    "new_automators_pct": 1.0,      # of them who switch on bots because Safe Mode exists (assumption)
    "taker_rate_pct": 0.05,         # replaced by live Delta product taker_commission_rate when available
    "pro_price_usd": 3,             # optional Safe Mode Pro fee per trader per month (assumption)
    "pro_adoption_pct": 5,          # bot traders who pay for Pro (assumption)
}


def compute(inp: dict) -> dict:
    v = {**DEFAULTS, **{k: float(x) for k, x in inp.items() if k in DEFAULTS and x not in (None, "")}}
    month = 30
    orders = v["bot_users"] * v["alerts_per_user_day"] * month
    faulty = orders * v["fault_rate_pct"] / 100
    caught = faulty * v["caught_pct"] / 100
    loss_avoided = caught * v["avg_order_usd"] * v["loss_per_fault_pct"] / 100
    affected_users = min(v["bot_users"], caught)
    retained_users = affected_users * v["churn_after_bad_trade_pct"] / 100
    per_user_vol = v["alerts_per_user_day"] * month * v["avg_order_usd"]
    retained_vol = retained_users * per_user_vol
    new_users = v["manual_traders"] * v["new_automators_pct"] / 100
    new_vol = new_users * per_user_vol
    fee = v["taker_rate_pct"] / 100
    baseline_vol = orders * v["avg_order_usd"]
    retained_fees = retained_vol * fee
    new_fees = new_vol * fee
    pro_revenue = v["bot_users"] * v["pro_adoption_pct"] / 100 * v["pro_price_usd"]
    return {
        "inputs": v,
        "baseline_bot_volume_usd": baseline_vol,
        "baseline_fee_revenue_usd": baseline_vol * fee,
        "orders_per_month": orders,
        "faulty_orders_per_month": faulty,
        "caught_per_month": caught,
        "trader_losses_avoided_usd": loss_avoided,
        "traders_retained_per_month": retained_users,
        "retained_volume_usd": retained_vol,
        "new_automators": new_users,
        "new_volume_usd": new_vol,
        "extra_orders_per_month": (retained_users + new_users) * v["alerts_per_user_day"] * month,
        "extra_fee_revenue_usd": (retained_vol + new_vol) * fee,
        "retained_fee_revenue_usd": retained_fees,
        "new_fee_revenue_usd": new_fees,
        "pro_revenue_usd": pro_revenue,
        "total_extra_revenue_usd": retained_fees + new_fees + pro_revenue,
        "formulae": {
            "faulty": "bot_users x alerts/day x 30 x fault_rate",
            "losses_avoided": "faulty x caught% x avg_order x loss_per_fault",
            "retained": "min(users, caught) x churn_after_bad_trade",
            "new_volume": "manual_traders x new_automators% x alerts/day x 30 x avg_order",
            "fees": "(retained_volume + new_volume) x taker_rate",
            "pro": "bot_users x pro_adoption% x pro_price (optional)",
            "total": "fees from kept traders + fees from new automators + Pro subscriptions",
        },
    }
