"""Black-Scholes-Merton pricing, Greeks and implied volatility (vectorised).

`t` is in years, `r` and `q` are continuously compounded, `is_call` is boolean.
Theta is per calendar day; vega is per one volatility point (0.01).
"""
import numpy as np
from scipy.special import ndtr

IV_MIN, IV_MAX = 0.005, 6.0


def _pdf(x):
    return np.exp(-0.5 * x * x) / np.sqrt(2 * np.pi)


def _d1_d2(s, k, t, r, q, vol):
    sd = vol * np.sqrt(t)
    d1 = (np.log(s / k) + (r - q + 0.5 * vol * vol) * t) / sd
    return d1, d1 - sd


def intrinsic(s, k, is_call):
    return np.maximum(np.where(is_call, np.subtract(s, k), np.subtract(k, s)), 0.0)


def price(s, k, t, r, q, vol, is_call):
    s, k, t, r, q, vol, is_call = np.broadcast_arrays(s, k, t, r, q, vol, is_call)
    with np.errstate(divide="ignore", invalid="ignore", over="ignore"):
        d1, d2 = _d1_d2(s, k, t, r, q, vol)
        sign = np.where(is_call, 1.0, -1.0)
        val = sign * (s * np.exp(-q * t) * ndtr(sign * d1) - k * np.exp(-r * t) * ndtr(sign * d2))
    return np.where((t > 0) & (vol > 0), val, intrinsic(s, k, is_call))


def gamma(s, k, t, r, q, vol):
    with np.errstate(divide="ignore", invalid="ignore"):
        d1, _ = _d1_d2(s, k, t, r, q, vol)
        return np.exp(-q * t) * _pdf(d1) / (s * vol * np.sqrt(t))


def greeks(s, k, t, r, q, vol, is_call):
    """Return dict of delta, gamma, theta, vega. NaN where t or vol is not positive."""
    s, k, t, r, q, vol, is_call = np.broadcast_arrays(s, k, t, r, q, vol, is_call)
    with np.errstate(divide="ignore", invalid="ignore"):
        d1, d2 = _d1_d2(s, k, t, r, q, vol)
        sign = np.where(is_call, 1.0, -1.0)
        dq, dr = np.exp(-q * t), np.exp(-r * t)
        out = {
            "delta": sign * dq * ndtr(sign * d1),
            "gamma": dq * _pdf(d1) / (s * vol * np.sqrt(t)),
            "theta": (-s * dq * _pdf(d1) * vol / (2 * np.sqrt(t))
                      - sign * r * k * dr * ndtr(sign * d2)
                      + sign * q * s * dq * ndtr(sign * d1)) / 365.0,
            "vega": s * dq * _pdf(d1) * np.sqrt(t) / 100.0,
        }
    ok = (t > 0) & (vol > 0)
    return {name: np.where(ok, v, np.nan) for name, v in out.items()}


def implied_vol(px, s, k, t, r, q, is_call, iterations=48):
    """Implied volatility by bisection; NaN where the price admits no solution."""
    px, s, k, t, r, q, is_call = np.broadcast_arrays(
        *(np.asarray(a, dtype=float) for a in (px, s, k, t, r, q)), np.asarray(is_call, dtype=bool))
    lo, hi = np.full(px.shape, IV_MIN), np.full(px.shape, IV_MAX)
    with np.errstate(invalid="ignore"):
        ok = (px > 0) & (t > 0) & (s > 0) & (k > 0)
        ok &= (px > price(s, k, t, r, q, lo, is_call) + 1e-6) & (px < price(s, k, t, r, q, hi, is_call))
        for _ in range(iterations):
            mid = 0.5 * (lo + hi)
            below = price(s, k, t, r, q, mid, is_call) < px
            lo, hi = np.where(below, mid, lo), np.where(below, hi, mid)
    return np.where(ok, 0.5 * (lo + hi), np.nan)
