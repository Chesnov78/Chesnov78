"""Strategy templates and the rules that turn them into contracts.

Each leg spec has type, qty, and a strike rule:
  delta - strike whose absolute delta is closest to `value` (0.30 = 30 delta)
  atm   - strike closest to spot
  atr   - strike `value` average true ranges away from spot, on the out-of-the-money side
  leg   - same strike as leg number `value` (0-based)
`dte` optionally overrides the strategy's target days to expiry, as a multiple of it.
"""
from .market import MarketError
from .ranges import require_atr


def _d(type_, qty, value, **kw):
    return {"type": type_, "qty": qty, "by": "delta", "value": value, **kw}


def _atm(type_, qty):
    return {"type": type_, "qty": qty, "by": "atm", "value": 0}


TEMPLATES = {
    "long_call": ("Long call", [_d("C", 1, 0.50)]),
    "long_put": ("Long put", [_d("P", 1, 0.50)]),
    "short_put": ("Cash-secured put", [_d("P", -1, 0.30)]),
    "covered_call": ("Covered call", [{"type": "S", "qty": 1}, _d("C", -1, 0.30)]),
    "bull_put_spread": ("Bull put spread", [_d("P", -1, 0.30), _d("P", 1, 0.15)]),
    "bear_call_spread": ("Bear call spread", [_d("C", -1, 0.30), _d("C", 1, 0.15)]),
    "bull_call_spread": ("Bull call spread", [_d("C", 1, 0.50), _d("C", -1, 0.25)]),
    "bear_put_spread": ("Bear put spread", [_d("P", 1, 0.50), _d("P", -1, 0.25)]),
    "iron_condor": ("Iron condor", [_d("P", 1, 0.08), _d("P", -1, 0.20), _d("C", -1, 0.20), _d("C", 1, 0.08)]),
    "iron_butterfly": ("Iron butterfly", [_d("P", 1, 0.15), _atm("P", -1), _atm("C", -1), _d("C", 1, 0.15)]),
    "long_straddle": ("Long straddle", [_atm("C", 1), _atm("P", 1)]),
    "short_straddle": ("Short straddle", [_atm("C", -1), _atm("P", -1)]),
    "long_strangle": ("Long strangle", [_d("P", 1, 0.25), _d("C", 1, 0.25)]),
    "short_strangle": ("Short strangle", [_d("P", -1, 0.16), _d("C", -1, 0.16)]),
    "call_calendar": ("Call calendar", [_atm("C", -1), {"type": "C", "qty": 1, "by": "leg", "value": 0, "dte": 2}]),
}


def _pick_expiry(chain, target):
    dtes = chain["dte"].unique()
    best = min(dtes, key=lambda d: (abs(d - target), d))
    if abs(best - target) > max(7, 0.4 * target):
        raise MarketError(f"No expiry near {target:.0f} days")
    return chain[chain["dte"] == best]


def resolve(market, date, specs, dte, contracts=1):
    """Turn leg specs into concrete legs quoted on `date`."""
    market.require_date(date)
    chain = market.chain(date)
    chain = chain[(chain["t"] > 0) & chain["mid"].notna()]
    if chain.empty:
        raise MarketError("No unexpired options")
    spot, legs = market.spots[date], []
    for spec in specs:
        qty = int(spec["qty"]) * contracts
        if spec["type"] == "S":
            legs.append({"type": "S", "qty": qty, "expiry": None, "strike": None})
            continue
        side = _pick_expiry(chain, dte * float(spec.get("dte") or 1))
        side = side[side["type"] == spec["type"]]
        if spec["by"] == "delta":
            side = side[side["delta"].notna()]
            distance = (side["delta"].abs() - float(spec["value"])).abs()
        elif spec["by"] == "atm":
            distance = (side["strike"] - spot).abs()
        elif spec["by"] == "atr":
            away = float(spec["value"]) * require_atr(market.con, market.symbol, date)
            distance = (side["strike"] - (spot + away if spec["type"] == "C" else spot - away)).abs()
        else:
            i = int(spec["value"])
            if not 0 <= i < len(legs) or legs[i]["type"] == "S":
                raise MarketError("A leg refers to another leg that has no strike")
            distance = (side["strike"] - legs[i]["strike"]).abs()
        if side.empty:
            raise MarketError("No matching contracts")
        row = side.loc[distance.idxmin()]
        if spec["by"] == "delta" and distance.min() > max(0.05, 0.4 * float(spec["value"])):
            raise MarketError("No strike near the target delta")
        if spec["by"] == "atr" and distance.min() > 0.5 * away / max(float(spec["value"]), 1e-9):
            raise MarketError("No strike near the target ATR distance")
        legs.append({"type": spec["type"], "qty": qty, "expiry": row["expiry"], "strike": float(row["strike"])})
    keys = [(l["type"], l["expiry"], l["strike"]) for l in legs]
    if len(set(keys)) < len(keys):
        raise MarketError("Two legs landed on the same contract")
    return legs
