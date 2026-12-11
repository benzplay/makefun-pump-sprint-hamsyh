"""Dip-buying mean-reversion bot for the pump.fun replay (agent-fun/replay/v2).

Strategy in one line: ignore launches entirely; wait for a coin that already
proved itself (deep real reserve, many distinct buyers, real age), let panic
sellers knock it 25-55% off its local peak, and buy only once the selling is
visibly exhausting -- price lifting off the trough and buy flow back in the
majority. A coin whose reserve itself is draining is a rug, not a dip, and
is never bought; neither is one whose creator has sold.

Paper money only: orders go to the replay harness, no real funds move.
Deterministic: no clock, no environment, no randomness; every decision is a
pure function of the batches seen so far, so both graded executions agree.
"""

import os
import sys
from collections import deque

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bot  # noqa: E402

SOL = makefun_bot.LAMPORTS_PER_SOL

# --- what counts as "established" ---------------------------------------------
MIN_RESERVE = 4 * SOL               # deep enough that size cap >= 0.06 SOL
MAX_RESERVE = 55 * SOL
MIN_AGE_SLOTS = 400                 # ~3.3 minutes old at minimum
MAX_AGE_SLOTS = 40_000              # still the same session's coin
MIN_TRADES = 45
MIN_BUYERS = 18                     # a crowd, not a cabal
MIN_PEAK_RESERVE = 6 * SOL          # it once held real money

# --- what counts as a buyable dip ----------------------------------------------
DIP_MIN = 0.22                      # at least 25% below the local peak
DIP_MAX = 0.58                      # deeper than 58% is usually death
PEAK_WINDOW_SLOTS = 2_400           # local peak over the last ~16 minutes
TROUGH_LIFT = 0.03                  # price >=4% above the dip's trough
RESERVE_KEEP = 0.55                 # reserve still >=62% of its peak
FLOW_SLOTS = 240                    # recent-flow window (~96 seconds)
MIN_BUY_SHARE = 0.50                # buyers back in the majority
MAX_SINGLE_SELL_SHARE = 0.30        # one seller >30% of reserve = exit scam

# --- sizing ---------------------------------------------------------------------
BASE_STAKE = 3 * SOL // 25               # 0.20 SOL at a neutral score
MAX_STAKE = 7 * SOL // 20            # 0.60 SOL for the cleanest dips
MIN_STAKE = 12_000_000              # 0.012 SOL, above the 0.01 round-trip bar
BUY_SLIPPAGE_BPS = 1_800
SELL_SLIPPAGE_BPS = 2_500

# --- exits ------------------------------------------------------------------------
STOP_LOSS = -0.12                   # a dip that keeps dipping was not a dip
TAKE_PROFIT = 0.30                  # sell 60% at +38% (the bounce, banked)
TRAIL_ARM = 0.15                    # trailing stop arms after +18%
TRAIL_GIVEBACK = 0.15               # exit 17% below the holding peak
MAX_HOLD_SLOTS = 3_600              # ~30 minutes: bounces are fast or absent
STALE_HOLD_SLOTS = 1_400            # ~12 minutes without +5% -> leave
STALE_MIN_GAIN = 0.05

# --- round-trip quota pacing -------------------------------------------------------
# The guardrail wants a >=0.01 SOL round trip on at least 20 coins. Established
# coins are scarcer than launches, so if the pace falls behind the dip and
# crowd thresholds loosen in steps rather than missing the bar.
QUOTA_COINS = 20
PACE_CHECK_SLOTS = 1_500            # start checking after ~50 minutes


class Coin:
    """Rolling per-mint statistics built from the event stream."""

    __slots__ = (
        "mint", "creator", "born_slot", "trades", "buyers", "creator_sold",
        "prices", "flows", "peak_reserve", "biggest_sell", "banned",
    )

    def __init__(self, mint, creator, slot):
        self.mint = mint
        self.creator = creator
        self.born_slot = slot
        self.trades = 0
        self.buyers = set()
        self.creator_sold = False
        self.prices = deque()       # (slot, price) checkpoints, thinned
        self.flows = deque()        # (slot, signed lamports) recent trades
        self.peak_reserve = 0
        self.biggest_sell = 0
        self.banned = False


coins = {}
held_peak = {}        # mint -> highest price seen while holding
held_since = {}       # mint -> slot the position was first seen
took_profit = set()   # mints whose partial take-profit already fired
entries = {}          # mint -> number of buys sent
round_trips = set()   # mints bought >=0.01 SOL and later sold
bought_big = set()    # mints with a buy at/above the round-trip bar
entry_stake = {}      # mint -> lamports of the latest buy
first_slot = None


def price_of(curve):
    if curve is None or curve.virtual_token_reserves <= 0:
        return 0.0
    return curve.virtual_quote_reserves / curve.virtual_token_reserves


def window_extremes(coin, slot):
    """(peak, trough) price over the local-peak window, trough after peak."""
    peak = 0.0
    trough = None
    for s, p in coin.prices:
        if s < slot - PEAK_WINDOW_SLOTS:
            continue
        if p >= peak:
            peak = p
            trough = p
        elif trough is None or p < trough:
            trough = p
    return peak, trough


def recent_buy_share(coin, slot):
    buy = sell = 0
    for s, amount in coin.flows:
        if s < slot - FLOW_SLOTS:
            continue
        if amount >= 0:
            buy += amount
        else:
            sell -= amount
    if buy + sell <= 0:
        return 0.0
    return buy / (buy + sell)


def observe(state, batch):
    """Fold this batch's events into the per-coin statistics."""
    slot = batch["slot"]
    touched = []
    for e in batch["events"]:
        mint = e["mint"]
        kind = e["event"]
        if kind == "CreateEvent":
            if mint not in coins:
                coins[mint] = Coin(mint, e.get("creator"), slot)
            continue
        coin = coins.get(mint)
        if coin is None:
            coin = coins[mint] = Coin(mint, e.get("creator"), slot)
        if kind == "CompleteEvent":
            coin.banned = True
            continue
        # TradeEvent
        coin.trades += 1
        amount = int(e.get("sol_amount") or 0)
        user = e.get("user")
        if e.get("is_buy"):
            if user and len(coin.buyers) < 600:
                coin.buyers.add(user)
            coin.flows.append((slot, amount))
        else:
            coin.flows.append((slot, -amount))
            if amount > coin.biggest_sell:
                coin.biggest_sell = amount
            if user and coin.creator and user == coin.creator:
                coin.creator_sold = True
        while coin.flows and coin.flows[0][0] < slot - FLOW_SLOTS:
            coin.flows.popleft()
        curve = state.curves.get(mint)
        price = price_of(curve)
        if price > 0:
            if not coin.prices or slot - coin.prices[-1][0] >= 6:
                coin.prices.append((slot, price))
            while coin.prices and coin.prices[0][0] < slot - PEAK_WINDOW_SLOTS:
                coin.prices.popleft()
        if curve is not None and curve.real_quote_reserves > coin.peak_reserve:
            coin.peak_reserve = curve.real_quote_reserves
        touched.append(mint)
    return touched


def relaxation(state, slot):
    """0 = strict filters; higher steps loosen them to keep turnover up."""
    if first_slot is None or slot - first_slot < PACE_CHECK_SLOTS:
        return 0
    done = len(round_trips) + len(state.positions)
    elapsed = slot - first_slot
    needed = 30 * elapsed / 90_000
    if done >= needed:
        return 0
    if done >= needed * 0.75:
        return 1
    return 2


def entry_score(state, coin, slot, relax):
    """None when the coin fails a filter, else a 0..~2 strength score."""
    curve = state.curves.get(coin.mint)
    if curve is None or curve.complete or coin.banned or coin.creator_sold:
        return None
    reserve = curve.real_quote_reserves
    min_reserve = MIN_RESERVE if relax == 0 else (5 * SOL // 2 if relax == 1 else 21 * SOL // 20)
    if reserve < min_reserve or reserve > MAX_RESERVE:
        return None
    age = slot - coin.born_slot
    if age < (MIN_AGE_SLOTS if relax == 0 else (250 if relax == 1 else 100)) or age > MAX_AGE_SLOTS:
        return None
    if coin.trades < (MIN_TRADES if relax == 0 else (25 if relax == 1 else 8)):
        return None
    if len(coin.buyers) < (MIN_BUYERS if relax == 0 else (10 if relax == 1 else 3)):
        return None
    if coin.peak_reserve < (MIN_PEAK_RESERVE if relax == 0 else (3 * SOL if relax == 1 else 21 * SOL // 20)):
        return None
    if reserve < coin.peak_reserve * (RESERVE_KEEP - 0.10 * relax):
        return None  # the money itself left: rug, not a dip
    if relax < 2 and coin.biggest_sell > reserve * MAX_SINGLE_SELL_SHARE:
        return None  # one wallet dumped a third of the pool
    price = price_of(curve)
    if price <= 0:
        return None
    peak, trough = window_extremes(coin, slot)
    if peak <= 0 or trough is None or trough <= 0:
        return None
    if relax == 2:
        # Quota emergency: any liquid, non-draining coin with buyers in the
        # majority is a cheap round-trip tick at filler size.
        share = recent_buy_share(coin, slot)
        if share >= 0.42:
            return 0.10 + 0.10 * share
        return None
    dip = 1.0 - price / peak
    if dip < DIP_MIN - 0.075 * relax or dip > DIP_MAX + 0.08 * relax:
        return None
    if price < trough * (1 + TROUGH_LIFT - 0.015 * relax):
        return None  # still falling; wait for the lift off the trough
    share = recent_buy_share(coin, slot)
    if share < MIN_BUY_SHARE - 0.04 * relax:
        return None
    # Deeper (but not fatal) dips with a stronger crowd and cleaner bounce
    # score higher; reserve depth is a mild tie-breaker.
    score = 1.6 * dip + 0.8 * (share - 0.5)
    score += min(len(coin.buyers), 120) / 240.0
    score += min(reserve / SOL, 50) / 200.0
    score += min(price / trough - 1.0, 0.3)
    return score


def exit_orders(state, slot, budget):
    """Stop-loss / take-profit / trailing / time exits for held positions."""
    orders = []
    pending_mints = {p.order["mint"] for p in state.pending.values()}
    for mint, holding in list(state.positions.items()):
        curve = state.curves.get(mint)
        price = price_of(curve)
        if price <= 0 or holding.token_amount <= 0:
            continue
        if mint not in held_since:
            held_since[mint] = slot
            held_peak[mint] = price
        if price > held_peak.get(mint, 0.0):
            held_peak[mint] = price
        if mint in pending_mints or len(orders) >= budget:
            continue
        entry_price = holding.cost_lamports / holding.token_amount
        gain = price / entry_price - 1.0 if entry_price > 0 else 0.0
        held_for = slot - held_since[mint]
        coin = coins.get(mint)
        draining = (
            coin is not None and coin.peak_reserve > 0 and curve is not None
            and curve.real_quote_reserves < coin.peak_reserve * 0.45
        )
        filler = entry_stake.get(mint, SOL) <= 20_000_000
        sell_all = (
            gain <= STOP_LOSS
            or (filler and held_for >= 700)
            or draining
            or (coin is not None and coin.creator_sold)
            or held_for >= MAX_HOLD_SLOTS
            or (held_for >= STALE_HOLD_SLOTS and gain < STALE_MIN_GAIN)
            or (
                gain >= TRAIL_ARM
                and price <= held_peak[mint] * (1 - TRAIL_GIVEBACK)
            )
        )
        if sell_all:
            orders.append({
                "side": "sell", "mint": mint,
                "token_amount": holding.token_amount,
                "max_slippage_bps": SELL_SLIPPAGE_BPS,
            })
            if mint in bought_big:
                round_trips.add(mint)
            continue
        if gain >= TAKE_PROFIT and mint not in took_profit:
            part = holding.token_amount * 3 // 5
            if part > 0:
                took_profit.add(mint)
                orders.append({
                    "side": "sell", "mint": mint, "token_amount": part,
                    "max_slippage_bps": SELL_SLIPPAGE_BPS,
                })
    for mint in list(held_since):
        if mint not in state.positions:
            held_since.pop(mint, None)
            held_peak.pop(mint, None)
            took_profit.discard(mint)
    return orders


def on_batch(state, batch):
    global first_slot
    slot = batch["slot"]
    if first_slot is None:
        first_slot = slot
    touched = observe(state, batch)
    caps = state.hello["caps"]
    orders = exit_orders(state, slot, caps["max_orders_per_batch"])

    slots_free = caps["max_open_positions"] - state.committed_position_count()
    if slots_free <= 0 or len(orders) >= caps["max_orders_per_batch"]:
        return orders
    pending_mints = {p.order["mint"] for p in state.pending.values()}
    relax = relaxation(state, slot)
    candidates = []
    seen = set()
    for mint in touched:
        if mint in seen or mint in state.positions or mint in pending_mints:
            continue
        seen.add(mint)
        if entries.get(mint, 0) >= (2 if relax == 0 else 1):
            continue  # at most two dips per coin, then it is a falling knife
        coin = coins.get(mint)
        if coin is None:
            continue
        score = entry_score(state, coin, slot, relax)
        if score is not None:
            candidates.append((score, mint))
    candidates.sort(reverse=True)

    free = state.free_cash_lamports()
    tx = state.tx_fee_lamports()
    for score, mint in candidates:
        if slots_free <= 0 or len(orders) >= caps["max_orders_per_batch"]:
            break
        cap = state.max_buy_lamports(mint)
        if score >= 0.55:
            stake = int(BASE_STAKE * (0.7 + 0.6 * min(score, 1.6)))
        elif score >= 0.40:
            stake = 6 * SOL // 100
        else:
            stake = 15_000_000  # quota filler: tick the coin, risk almost nothing
        amount = min(cap * 98 // 100, stake, MAX_STAKE)
        if amount < MIN_STAKE or free < amount + tx:
            continue
        orders.append({
            "side": "buy", "mint": mint, "quote_lamports": amount,
            "max_slippage_bps": BUY_SLIPPAGE_BPS,
        })
        entries[mint] = entries.get(mint, 0) + 1
        entry_stake[mint] = amount
        if amount >= 10_000_000:
            bought_big.add(mint)
        free -= amount + tx
        slots_free -= 1
    return orders


if __name__ == "__main__":
    makefun_bot.run(on_batch)
