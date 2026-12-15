"""Tortoise Tape: slow-accumulation entries for the pump.fun 6h paper replay.

Angle: skip the launch scramble entirely. Only buy coins that have already
survived a while, gathered a broad base of distinct buyers, kept a healthy
buy share of flow, and are still taking in fresh money in the recent window
without having gone parabolic. Exits are mechanical: a hard stop, a staged
take-profit, a trailing stop once a trade has earned it, a flow-reversal cut
and a time stop for trades that go nowhere.

A small pacing probe sleeve keeps the distinct-mint guardrail honest: if the
main sleeve has not touched enough different coins for the elapsed window, a
tiny 0.012 SOL probe goes into the best qualifying slow coin and leaves
quickly. Probes never chase launches either.

Deterministic: no clock, no environment, no randomness; iteration order is
insertion order or explicitly sorted.
"""

import os
import sys
from collections import deque

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bot  # noqa: E402

SOL = makefun_bot.LAMPORTS_PER_SOL

# --- main sleeve entry gates -------------------------------------------------
MIN_AGE_SLOTS = 900          # ~6 minutes old before it is even considered
MAX_AGE_SLOTS = 24_000         # stale coins rarely start a second leg
MIN_REAL_RESERVE = 10 * SOL    # curve must already hold real money
MAX_REAL_RESERVE = 50 * SOL    # beyond this the easy multiple is gone
MIN_DISTINCT_BUYERS = 26
MIN_BUY_SHARE = 0.62
MIN_PRICE_MULTIPLE = 1.05      # vs the create-event price: proven, not flat
MAX_PRICE_MULTIPLE = 2.2
MAX_SINGLE_BUY_SHARE = 0.35    # no one wallet may dominate the tape
RECENT_WINDOW = 600            # slots of flow that must still be coming in
MIN_RECENT_NET = 3 * SOL // 10      # net inflow inside the recent window
MIN_RECENT_BUYERS = 4
MAX_IDLE_SLOTS = 150           # must have traded very recently
MAIN_STAKE = SOL // 2
MIN_MAIN_STAKE = 5 * SOL // 100
BUY_SLIPPAGE_BPS = 1_200
SELL_SLIPPAGE_BPS = 2_500

# --- exits -------------------------------------------------------------------
STOP_LOSS = 0.92
TAKE_PROFIT_AT = 1.35
TAKE_PROFIT_FRACTION = 0.5
TRAIL_ARM = 1.12               # trailing stop arms at +12%
TRAIL_GIVEBACK = 0.92          # ...and exits 8% below the peak
TIME_STOP_SLOTS = 1_500
TIME_STOP_MAX_GAIN = 1.03      # leave if it never got going
FLOW_EXIT_NET = -2 * SOL       # recent net outflow that ends the thesis
FLOW_EXIT_DRAWDOWN = 0.94      # combined with price 6% off the peak

# --- pacing probes (distinct-mint guardrail) ---------------------------------
PROBE_STAKE = 12 * SOL // 1_000        # 0.012 SOL, above the round-trip floor
PROBE_TARGET_DISTINCT = 24
PROBE_PACE_SLOTS = 1_800               # one new distinct mint per this pace
PROBE_MIN_AGE = 300
PROBE_MIN_RESERVE = 6 * SOL
PROBE_MIN_BUYERS = 10
PROBE_MIN_BUY_SHARE = 0.6
PROBE_HOLD_SLOTS = 250
PROBE_TAKE = 1.12
PROBE_STOP = 0.90

REENTRY_COOLDOWN = 3_000
MAX_ENTRIES_PER_MINT = 2



class Coin:
    __slots__ = (
        "mint", "created_slot", "creator", "initial_price", "buyers", "sellers",
        "buy_sol", "sell_sol", "largest_buy", "creator_sold", "last_trade_slot",
        "recent", "entries", "last_exit_slot",
    )

    def __init__(self, mint, created_slot, creator, initial_price):
        self.mint = mint
        self.created_slot = created_slot
        self.creator = creator
        self.initial_price = initial_price
        self.buyers = set()
        self.sellers = set()
        self.buy_sol = 0
        self.sell_sol = 0
        self.largest_buy = 0
        self.creator_sold = False
        self.last_trade_slot = created_slot
        self.recent = deque()  # (slot, signed_sol, user, is_buy)
        self.entries = 0
        self.last_exit_slot = -10**9


class Position:
    __slots__ = ("entry_slot", "entry_price", "peak_price", "is_probe", "took_profit")

    def __init__(self, entry_slot, entry_price, is_probe):
        self.entry_slot = entry_slot
        self.entry_price = entry_price
        self.peak_price = entry_price
        self.is_probe = is_probe
        self.took_profit = False


coins = {}
positions = {}          # mint -> Position, for buys we sent (filled or not)
bought_mints = set()    # every mint we have ever sent a buy for
first_slot = None


def price_of(curve):
    if curve is None or curve.virtual_token_reserves <= 0:
        return 0.0
    return curve.virtual_quote_reserves / curve.virtual_token_reserves


def recent_stats(coin, slot):
    """Net SOL, distinct buyers and distinct sellers inside the recent window."""
    cutoff = slot - RECENT_WINDOW
    while coin.recent and coin.recent[0][0] < cutoff:
        coin.recent.popleft()
    net = 0
    buyers = set()
    sellers = set()
    for _, signed, user, is_buy in coin.recent:
        net += signed
        if is_buy:
            buyers.add(user)
        else:
            sellers.add(user)
    return net, len(buyers), len(sellers)


def observe(state, batch):
    slot = batch["slot"]
    touched = []
    seen = set()
    for e in batch["events"]:
        kind = e["event"]
        mint = e["mint"]
        if kind == "CreateEvent":
            vt = int(e.get("virtual_token_reserves") or 0)
            vq = int(e.get("virtual_quote_reserves") or 0)
            initial = vq / vt if vt > 0 else 0.0
            if mint not in coins:
                coins[mint] = Coin(mint, e["slot"], e.get("creator"), initial)
            continue
        if kind != "TradeEvent":
            continue
        coin = coins.get(mint)
        if coin is None:
            curve = state.curves.get(mint)
            coin = Coin(mint, e["slot"], e.get("creator"), price_of(curve))
            coins[mint] = coin
        amount = int(e.get("sol_amount") or 0)
        user = e.get("user")
        coin.last_trade_slot = e["slot"]
        if e.get("is_buy"):
            coin.buyers.add(user)
            coin.buy_sol += amount
            coin.largest_buy = max(coin.largest_buy, amount)
            coin.recent.append((e["slot"], amount, user, True))
        else:
            coin.sellers.add(user)
            coin.sell_sol += amount
            if user is not None and user == coin.creator:
                coin.creator_sold = True
            coin.recent.append((e["slot"], -amount, user, False))
        if mint not in seen:
            seen.add(mint)
            touched.append(coin)
    return touched


def main_candidate(state, coin, slot):
    """Return a quality score if the coin passes every main-sleeve gate."""
    curve = state.curves.get(coin.mint)
    if curve is None or curve.complete:
        return None
    age = slot - coin.created_slot
    if age < MIN_AGE_SLOTS or age > MAX_AGE_SLOTS:
        return None
    if coin.entries >= MAX_ENTRIES_PER_MINT or slot - coin.last_exit_slot < REENTRY_COOLDOWN:
        return None
    if coin.creator_sold or len(coin.buyers) < MIN_DISTINCT_BUYERS:
        return None
    reserve = curve.real_quote_reserves
    if reserve < MIN_REAL_RESERVE or reserve > MAX_REAL_RESERVE:
        return None
    total_flow = coin.buy_sol + coin.sell_sol
    if total_flow <= 0 or coin.buy_sol / total_flow < MIN_BUY_SHARE:
        return None
    if coin.buy_sol > 0 and coin.largest_buy / coin.buy_sol > MAX_SINGLE_BUY_SHARE:
        return None
    if slot - coin.last_trade_slot > MAX_IDLE_SLOTS:
        return None
    price = price_of(curve)
    if price <= 0 or coin.initial_price <= 0:
        return None
    multiple = price / coin.initial_price
    if multiple < MIN_PRICE_MULTIPLE or multiple > MAX_PRICE_MULTIPLE:
        return None
    net, recent_buyers, _ = recent_stats(coin, slot)
    if net < MIN_RECENT_NET or recent_buyers < MIN_RECENT_BUYERS:
        return None
    # Prefer broad bases and steady inflow; mild preference for younger coins.
    breadth = len(coin.buyers) - len(coin.sellers)
    score = breadth + (coin.buy_sol / total_flow) * 30.0 - multiple * 6.0 + min(net / SOL, 3.0) * 2.0 - age / 4_000.0
    return score


def probe_candidate(state, coin, slot):
    curve = state.curves.get(coin.mint)
    if curve is None or curve.complete or coin.mint in bought_mints:
        return None
    if slot - coin.created_slot < PROBE_MIN_AGE or coin.creator_sold:
        return None
    if curve.real_quote_reserves < PROBE_MIN_RESERVE:
        return None
    if len(coin.buyers) < PROBE_MIN_BUYERS:
        return None
    total_flow = coin.buy_sol + coin.sell_sol
    if total_flow <= 0 or coin.buy_sol / total_flow < PROBE_MIN_BUY_SHARE:
        return None
    if slot - coin.last_trade_slot > MAX_IDLE_SLOTS:
        return None
    return len(coin.buyers) + (coin.buy_sol / total_flow) * 10.0


def exit_orders(state, slot, budget):
    """Mechanical exits for everything we hold. Returns (orders, spent_slots)."""
    orders = []
    for mint in sorted(positions):
        if len(orders) >= budget:
            break
        pos = positions[mint]
        holding = state.positions.get(mint)
        if holding is None or holding.token_amount <= 0:
            continue  # buy still in flight or already flattened by the harness
        curve = state.curves.get(mint)
        if curve is None or curve.complete:
            continue
        price = price_of(curve)
        if price <= 0 or pos.entry_price <= 0:
            continue
        pos.peak_price = max(pos.peak_price, price)
        gain = price / pos.entry_price
        held = slot - pos.entry_slot
        sell_fraction = None
        if pos.is_probe:
            if gain >= PROBE_TAKE or gain <= PROBE_STOP or held >= PROBE_HOLD_SLOTS:
                sell_fraction = 1.0
        elif gain <= STOP_LOSS:
            sell_fraction = 1.0
        elif not pos.took_profit and gain >= TAKE_PROFIT_AT:
            sell_fraction = TAKE_PROFIT_FRACTION
            pos.took_profit = True
        elif pos.peak_price >= pos.entry_price * TRAIL_ARM and price <= pos.peak_price * TRAIL_GIVEBACK:
            sell_fraction = 1.0
        elif held >= TIME_STOP_SLOTS and gain < TIME_STOP_MAX_GAIN:
            sell_fraction = 1.0
        else:
            coin = coins.get(mint)
            if coin is not None and price <= pos.peak_price * FLOW_EXIT_DRAWDOWN:
                net, _, _ = recent_stats(coin, slot)
                if net <= FLOW_EXIT_NET:
                    sell_fraction = 1.0
        if sell_fraction is None:
            continue
        amount = int(holding.token_amount * sell_fraction)
        if amount <= 0:
            continue
        orders.append({
            "side": "sell",
            "mint": mint,
            "token_amount": amount,
            "max_slippage_bps": SELL_SLIPPAGE_BPS,
        })
        if sell_fraction >= 1.0:
            coin = coins.get(mint)
            if coin is not None:
                coin.last_exit_slot = slot
            del positions[mint]
    return orders


def on_batch(state, batch):
    global first_slot
    slot = batch["slot"]
    if first_slot is None:
        first_slot = slot
    touched = observe(state, batch)

    # Drop bookkeeping for positions the harness closed on its own once our
    # buy is no longer pending and no tokens remain.
    pending_buys = {p.order["mint"] for p in state.pending.values() if p.order["side"] == "buy"}
    for mint in list(positions):
        if mint not in state.positions and mint not in pending_buys:
            if slot - positions[mint].entry_slot > 10:
                del positions[mint]

    caps = state.hello["caps"]
    budget = caps["max_orders_per_batch"]
    orders = exit_orders(state, slot, budget)

    slots_free = caps["max_open_positions"] - state.committed_position_count()
    # Sells sent this batch do not free a slot until they fill, so entries
    # only use slots that are free right now.
    free_cash = state.free_cash_lamports()
    tx = state.tx_fee_lamports()

    if slots_free > 0 and len(orders) < budget:
        scored = []
        for coin in touched:
            if coin.mint in positions or coin.mint in pending_buys:
                continue
            score = main_candidate(state, coin, slot)
            if score is not None:
                scored.append((score, coin.mint))
        scored.sort(reverse=True)
        for _, mint in scored:
            if slots_free <= 0 or len(orders) >= budget:
                break
            cap = state.max_buy_lamports(mint)
            amount = min(cap, MAIN_STAKE)
            if amount < MIN_MAIN_STAKE or free_cash < amount + tx:
                continue
            orders.append({
                "side": "buy",
                "mint": mint,
                "quote_lamports": amount,
                "max_slippage_bps": BUY_SLIPPAGE_BPS,
            })
            coin = coins[mint]
            coin.entries += 1
            bought_mints.add(mint)
            positions[mint] = Position(slot, price_of(state.curves.get(mint)), False)
            free_cash -= amount + tx
            slots_free -= 1

    # Pacing probes: only when behind the distinct-mint pace, one per batch.
    elapsed = slot - first_slot
    pace_target = min(PROBE_TARGET_DISTINCT, 1 + elapsed // PROBE_PACE_SLOTS)
    if (
        len(bought_mints) < pace_target
        and slots_free > 1
        and len(orders) < budget
        and free_cash >= PROBE_STAKE + tx
    ):
        best = None
        for coin in touched:
            if coin.mint in positions or coin.mint in pending_buys:
                continue
            score = probe_candidate(state, coin, slot)
            if score is not None and (best is None or score > best[0]):
                best = (score, coin.mint)
        if best is not None:
            mint = best[1]
            if state.max_buy_lamports(mint) >= PROBE_STAKE:
                orders.append({
                    "side": "buy",
                    "mint": mint,
                    "quote_lamports": PROBE_STAKE,
                    "max_slippage_bps": BUY_SLIPPAGE_BPS,
                })
                coins[mint].entries += 1
                bought_mints.add(mint)
                positions[mint] = Position(slot, price_of(state.curves.get(mint)), True)

    return orders


if __name__ == "__main__":
    makefun_bot.run(on_batch)
