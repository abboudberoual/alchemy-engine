# Alchemy

[![41 engine tests](https://github.com/abboudberoual/alchemy-engine/actions/workflows/ci.yml/badge.svg)](https://github.com/abboudberoual/alchemy-engine/actions/workflows/ci.yml)

**Alchemy picks the best of a user's own credit cards at checkout.** It never issues a card and never sits in the payment: the user's own card pays, and Alchemy only decides which one.

![Alchemy choosing a card on a checkout page](docs/demo.gif)

*The browser extension on a checkout page: it names the card that earns the most on this order, and one click fills the store's form. The user types the security code. Store and card names in the demo are fictional; the card numbers are public network test numbers.*

## How it works
1. **Add your cards once.** The user picks their card products. Card numbers stay on the device, encrypted with a key that cannot leave the browser; the security code is never stored.
2. **Shop as usual.** At checkout, Alchemy reads the store and the order total and works out what each card would earn, including category bonuses, monthly caps, shared spending pools, foreign-transaction fees and interest on cards carrying a balance.
3. **One click.** It shows the best card in one line (for example `4% back · Groceries`) and fills the store's card form with it.

## Architecture

```mermaid
flowchart LR
  subgraph device["On the user's device (no network calls)"]
    ext["Chrome extension<br/>TypeScript"]
    android["Android app<br/>Kotlin (tap-to-pay demo)"]
  end
  rust["Shared engine<br/>Rust, compiled to WebAssembly"]
  py["Routing engine<br/>Python reference<br/>(this repo)"]
  subgraph server["Server"]
    api["FastAPI service<br/>Docker"]
    mcp["MCP tool<br/>for AI assistants"]
  end
  aws["AWS ca-central-1<br/>(deployment in progress)"]
  data["Card and merchant data<br/>maintained by nightly agents"]

  rust --> ext
  rust -. "planned" .-> android
  py -- "same answers, checked in CI" --- rust
  py --> api
  api --- mcp
  api -. "planned" .-> aws
  data --> py
  data --> ext
  data --> android
```

| Part | What it does | Status today |
|---|---|---|
| **Python routing engine** | The reference implementation: scores every card in the wallet for a purchase. Pure Python, no dependencies. | In this repo, 41 tests |
| **Rust engine** | The same logic compiled to WebAssembly; the Chrome extension makes its decision with it. | Shipped in the extension; CI checks it agrees with the Python engine on every test case plus 2,000 random purchases |
| **Chrome extension** | Detects the checkout, shows the one-line choice, fills the form, including inside payment providers' secure card frames. | Built; unlisted beta on the Chrome Web Store |
| **Android app** | Tap-to-pay demo with test cards, plus an advice mode for the user's real cards. Decides with a Kotlin engine today; moving it onto the Rust engine is planned. | Demo |
| **FastAPI service + MCP tool** | The engine as an API, and as a tool AI assistants (Claude, ChatGPT) can call: "which of my cards should I use for this purchase?" | Built and tested in Docker; AWS deployment in progress, not live yet |
| **Data pipeline** | Nightly agents keep a database of Canadian card rules and a merchant dictionary current, with every value tied to its sources. | 68 cards modelled (67 confirmed by two sources); 1,803 merchant rules |

This repository holds the **Python routing engine, its tests and a small fictional sample dataset**. The extension, the Android app, the services and the production card and merchant data are in a private repository.

## Run the tests

Python 3.10+ and nothing else:

```bash
python packages/engine/tests/test_optimizer.py    # 30 tests
python packages/engine/tests/test_schema_v02.py   # 11 tests
# or, with pytest installed:
python -m pytest -q packages/engine/tests         # 41 passed
```

Try the engine on the sample cards:

```bash
python examples/pick_card.py
```

## What the engine models
- Category bonuses with monthly or yearly caps, including caps shared by several categories
- Spend thresholds and rates that change once a cap is reached
- Points versus cash back, with a value per point
- Rotating and date-limited categories
- Bonuses limited to specific store families
- Foreign-transaction fees on non-CAD purchases
- Interest cost when a card carries a balance, so a low-rate card can win
- A retroactive statement analyzer: what a past statement would have earned with the best card each time

## Data in this repo
`packages/data/cards.json` and `packages/data/merchants.json` are **fictional samples** (three made-up cards and a dozen illustrative store descriptors) so the tests and the example run. They are not Alchemy's production data and the rates are illustrative.
