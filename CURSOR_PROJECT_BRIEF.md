# Fantacalcio 2026/27 Auction Project — Cursor Brief

## Goal

Build a decision-support tool for my Serie A Fantacalcio auction.

League setup:

- 8 total managers (me + 7 friends)
- 500 credits each
- Classic Fantacalcio roles
- Squad: 3 goalkeepers, 8 defenders, 8 midfielders, 6 attackers
- Auction is done **role by role in this exact order**:
  1. Goalkeepers
  2. Defenders
  3. Midfielders
  4. Attackers
- Minimum purchase price: assume 1 credit unless I change it
- Main strategic priority: **do not arrive at the attacker auction without enough money**

The initial recommended budget plan is:

| Role | Budget | % | What it buys |
|---|---:|---:|---|
| Goalkeepers | 22 | 4.4% | One starter ~18 + two punts |
| Defenders | 65 | 13% | Dimarco ~50 + seven cheap CBs |
| Midfielders | 90 | 18% | One star ~55 + cheap rest |
| Attackers | 323 | 64.6% | One star ~150 + a real A2 |
| **Total** | **500** | **100%** |

Defenders do **not** get porta inviolata. Generic D is a commodity; Dimarco is not. A 45 D envelope cannot hold a 50 Dimarco and seven more slots (minimum 57). The 65 D budget is that math. Attack is still ~65% — you trade ~7 attack credits vs the old 330 plan, not Lautaro himself.

If Dimarco is bought by someone else, spend ~35 on D and push the leftover ~30 into A or C.

---

## What the official Excel columns mean

Use the **Classic** columns for this league.

- `Id`: player identifier
- `R`: Classic role (`P`, `D`, `C`, `A`)
- `RM`: Mantra role(s); useful as information but NOT for our Classic roster constraints
- `Nome`: player name
- `Squadra`: Serie A club
- `Qt.A`: current Classic quotation
- `Qt.I`: initial Classic quotation
- `Diff.`: change in Classic quotation
- `Qt.A M`: current Mantra quotation
- `Qt.I M`: initial Mantra quotation
- `Diff.M`: change in Mantra quotation
- `FVM`: Fantavalore di Mercato for Classic, expressed on a 1000-credit budget
- `FVM M`: Fantavalore di Mercato for Mantra

For our 500-credit league:

`FVMp = FVM × 500 / 1000 = FVM / 2`

Example:
- FVM 370 => FVMp 185

Important: FVMp is a **market-value reference**, not automatically my bid limit.

---

## Ranking model (updated)

Do **not** rank players by FVM alone. FVM is what the room will bid. Our board answers: who is actually worth buying at that price.

For every player:

1. `FVMp_500` = official market anchor (`FVM / 2`)
2. `Quality_Score` = last completed FotMob league season, scored as **classic Fantacalcio**:
   - rating (base vote proxy)
   - **bonus/malus from this league**: goal **+3**, assist **+1** (soft/standard/gold all the same), yellow **−0.5**, red **−1**, **porta inviolata +2**, **gol subito −1**, **rigore parato +3**. Rigore segnato is the goal (+3), not stacked. Gol del pareggio / vittoria add 0. Autogol, missed pens and POTM have no season feed so they are not estimated.
   - games / minutes (starter certainty; small samples are shrunk)
   - league-strength adjustment (Premier League ~ Serie A; Saudi / MLS discounted)
   - **role scarcity**: a defender with Dimarco-level **season bonus** (goal +3) is almost unique; a second-tier striker with 10 goals is replaceable, so attackers do **not** get a uniqueness premium. Peers need 900+ minutes so 4-game spikes do not count.
3. Unique D (≤2 players in the role at 70% of season bonus, 900+ minutes) is the D budget, not an exception on top of it. Dimarco-type: target ~50, cap 55, inside D 65. Generic D cap 16 — they do not get CS +2.
4. `Rank_Score` = blend of quality percentile and FVM percentile
   - Serie A returners: 60% FotMob / 40% FVM
   - **Top-league arrivals (PL, Liga, Bundesliga, Ligue 1): 78% FotMob / 22% FVM**
   - Mid-league arrivals: 68% / 32%
   - Serie B / smaller leagues: 30% FotMob / 70% FVM — do not invent star prices
5. Target price = blend of discounted FVM and a quality-implied personal price, then capped so P/D/C cannot eat the attacker reserve (unique D is the exception)

FotMob is for players whose FVM is a guess: Premier League / Liga / Bundesliga arrivals. Promoted Serie B names stay cheap unless the room forces otherwise.

Refresh stats with:

```
python fotmob_scraper.py --resume
python fantacalcio_auction_analyzer.py
```

Live auction board:

```
streamlit run auction_app.py
```

Sales are saved to `data/auction_state.json`. Undo last sale from the sidebar. Flexible A reserve (sidebar toggle) can release up to 70 credits from the 323 lock if rivals cannot contest attack, never below 260.

Unmatched names land in `data/fotmob_unmatched.csv`. Optional overrides: `fotmob_id_overrides.csv` with `fantacalcio_id,fotmob_id`.

---

## Strategic philosophy

### 1. Protect attack before it begins

The most important feature is a live reserve system.

Before the attacker auction begins, the application should always show:

- current credits
- credits spent by role
- players bought by role
- minimum credits required to finish all remaining roster slots
- protected attacker reserve
- **safe maximum bid right now**

If I overspend on defenders or midfielders, warn me immediately.

Desired alerts:

- GREEN: on/under target
- YELLOW: using contingency room
- RED: this bid would reduce protected attacker funds
- DARK RED: this bid can make the intended roster construction impossible

### 2. Market value vs my value

Every player needs at least these fields:

- `FVMp_500`: official FVM rescaled to 500
- `Tier`: ELITE / TOP / STRONG / VALUE / DEPTH / PUNT
- `Role_Rank`
- `Great_Buy_At`
- `Target_Price`
- `Hard_Max`
- `Live_Max_Bid`
- `Recommendation`
- `Bought_By`
- `Actual_Price`
- `Available` boolean

Do not confuse:

- **FVMp** = what the broader market/editorial model thinks
- **Target Price** = price I would be happy to pay
- **Hard Max** = my strategic ceiling if I still have my planned budget
- **Live Max Bid** = hard max adjusted downward dynamically for my actual remaining budget

### 3. Do not blindly buy stars in early roles

Examples of the issue:

- Dimarco’s FVMp is 132. Pay ~50, not 100+. 50 is the D budget, not a leak from attack.
- Nico Paz / McTominay can have a market FVMp above my entire planned midfield budget. I must therefore use personal caps rather than simply copying FVMp.

The tool should explicitly flag players who are:
- great real-life/fantasy assets
- but bad fits at the current auction price for **my** build

---

## Suggested interface to build in Cursor

Start with Streamlit because it is fast to build and easy to use during a live auction.

### Page 1 — Auction Dashboard

Top cards:

- My credits remaining
- My roster: `P x/3 | D x/8 | C x/8 | A x/6`
- Current role being auctioned
- Protected attacker reserve
- Safe spend remaining in current role
- Minimum money required to finish roster

Below:

- searchable/filterable available player table
- sort by Role Rank, FVMp, Target Price, Hard Max
- buttons/actions to mark a player bought by any of the 8 managers
- enter actual winning price

When I select a player, show:

- FVMp
- target
- hard max
- live max
- tier
- same-position alternatives
- next 5 players in the tier below
- how many credits I will have left if I win at current bid

### Page 2 — My Squad

Show all players I bought grouped by role.

For each role:
- budget target
- actual spent
- variance
- players bought
- slots remaining

Show projected attacker budget after every earlier-role purchase.

### Page 3 — Opponents

Track all 7 other managers:

- credits remaining
- roster spots filled per role
- spend by role
- maximum theoretical bid
- whether they still need a top player in the current role

This is important because auction prices depend on competitors' remaining money.

Example:
If only 2 managers still need a first-choice goalkeeper, goalkeeper prices should be expected to soften.

### Page 4 — Player Board

For all available players:

- player
- team
- role
- RM
- quotation
- FVM
- FVMp 500
- tier
- target
- hard max
- status
- actual purchase price / owner

Filters:
- role
- team
- tier
- available only
- target price range
- FVMp range

### Page 5 — What-if Simulator

Inputs:
- player
- bid price

Outputs:
- credits after purchase
- role budget after purchase
- attacker reserve after purchase
- remaining roster slots
- safe/unsafe indicator
- suggested alternative if unsafe

---

## Opponent-aware auction logic to add next

The first script is mostly player/value based.

Next, improve it with auction dynamics.

For each manager calculate:

`max_theoretical_bid = credits_remaining - minimum_cost_to_fill_all_other_slots`

For the current role also calculate:

`role_demand = total_unfilled_slots_for_all_managers_in_current_role`

and compare it with:

`quality_supply = number_of_available_players_above_a_tier_or_FVM_threshold`

Use this to create an `Auction_Pressure` measure.

Ideas:

- If many managers still need a top player and few tops remain: increase expected market price.
- If most competitors already filled their starter slot: reduce expected price.
- If a rival has very little money left: they cannot meaningfully bid against me.
- Near the end of a role, identify managers who are forced to buy remaining players.

Create:
- `Expected_Winning_Price`
- `Auction_Pressure`
- `Market_Inflation`
- `Live_Max_Bid`

But **never let auction pressure override my protected attacker reserve**.

---

## Nomination strategy

If I am allowed to nominate players:

### Early in a role
Nominate expensive players I do **not** want if:
- several opponents still have large budgets
- I want them to burn credits

### When I want a player
Prefer nominating a target:
- after similar players have sold for high prices and rivals have spent money
- when fewer opponents still need that roster archetype
- when the room seems focused on a different tier

### Before attackers
The tool should show:
- each opponent's credits entering attack
- how many attackers each still needs
- approximate maximum single-player bid

This may be more important than any pre-auction ranking.

---

## Initial personal spending rules

Use these as defaults, but keep them configurable.

### Goalkeepers — target total: 22

- GK1: ~16–20
- GK2: ~1–3
- GK3: ~1–2

### Defenders — target total: 65

This is a **Dimarco-shaped** department, not eight medium CBs.

- D1 unique (Dimarco): 48–52, hard max 55
- D2: 4–8 if a playing CB with some goals, else 1–3
- D3–D8: 1–3

Do not pay 10+ for Bastoni/Molina-type names. No CS bonus, replaceable.

If Dimarco is gone: D total ~35, leftover to A.

### Midfielders — target total: 90

- C1: ~50–58 (pick **one** of Paz / Calhanoglu / McTominay)
- C2: ~12–18
- C3–C8: value / punts

Two C stars blow this envelope. Do not chase FVMp 120.

### Attackers — target total: 323

#### Default: one star + a real A2
- A1: 140–155
- A2: 60–80
- A3: 30–50
- A4–A6: 10–25

Lautaro **and** Malen together do not fit. If A1 goes 165+, A2 becomes a punt.

---

## Live decision rule

For every bid, calculate:

1. Current credits
2. Assume I win the player at `bid`
3. Calculate remaining roster slots
4. Reserve at least 1 credit for every remaining slot
5. Before attack, additionally protect my planned attacker reserve
6. Compare against player's personal `Hard_Max`

Then:

`Live_Max_Bid = min(Hard_Max, Liquidity_Max)`

If current bid > Live_Max_Bid:
**STOP BIDDING**

The UI should make that impossible to miss.

---

## Future data enhancements

Later I want Cursor to optionally enrich the official list with current public data such as:

- projected starting status
- injury status
- penalty taker
- set-piece taker
- expected goals / assists
- previous season fantasy average
- games / starts / minutes
- transfer risk
- competition for position
- Champions League / European workload
- manager/tactical role

Keep these external metrics separate from official FVM so I can see why our model disagrees with Fantacalcio.

---

## Key requirement for all future changes

The tool is not trying to predict the objectively best footballers.

It is trying to answer:

> “Given my 500 credits, roster, the auction order, what is the highest price I should pay for this player **right now** without damaging my ability to build a winning attack later?”

That must remain the core objective.
