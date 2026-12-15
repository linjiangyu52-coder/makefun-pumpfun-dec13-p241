# Tortoise Tape: slow accumulation, mechanical exits

[![make.fun competition](https://make.fun/badge/u-bryanphan-pump-fun-6h-free-paper-replay-top-c7a42750.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-free-paper-replay-top-c7a42750)
[![rank](https://make.fun/badge/u-bryanphan-pump-fun-6h-free-paper-replay-top-c7a42750/linjiangyu52-coder/makefun-pumpfun-dec13-p241/rank.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-free-paper-replay-top-c7a42750)
[![reward](https://make.fun/badge/u-bryanphan-pump-fun-6h-free-paper-replay-top-c7a42750/linjiangyu52-coder/makefun-pumpfun-dec13-p241/reward.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-free-paper-replay-top-c7a42750)

A deterministic paper-trading bot for make.fun's `pumpfun-replay` template
[Pump.fun 6h Free Paper Replay: Top 10 Bots Share $2 (Dec 13)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-free-paper-replay-top-c7a42750),
ranked by `net_pnl` on the `pumpfun-forward-6h` window. Paper money only.

## Strategy

Most replay bots fight over the launch scramble. This one is deliberately
slow: it only buys coins that have already survived, gathered a broad base
of distinct buyers, kept a healthy buy share of lifetime flow, and are still
taking in fresh money — without having gone parabolic, without one wallet
dominating the tape, and never after the creator has sold.

- **Main sleeve** — mature curves (age, real reserves, distinct buyers,
  buy share, price multiple vs the create price, recent net inflow and
  recent buyer breadth all gated), sized at the per-batch cap.
- **Exits** — hard stop, staged take-profit, trailing stop once a trade
  has earned it, flow-reversal cut, and a time stop for trades that go
  nowhere. No averaging down, no pressing into local tops.
- **Pacing probes** — tiny 0.012 SOL tickets on decent slow coins, sent
  only when the book is behind the distinct-mint pace the guardrail needs,
  with one position slot always reserved for the main sleeve.

Deterministic: no clock, no environment, no randomness. `main.py` is the
entrypoint; `vendor/makefun_bot.py` is the official Python SDK shim from
the competition kit.
