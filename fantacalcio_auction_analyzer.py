#!/usr/bin/env python3
"""
Fantacalcio 2026/27 Auction Analyzer
====================================

Designed for an 8-manager Classic Fantacalcio auction with:
- 500 credits per manager
- 3 Goalkeepers (P)
- 8 Defenders (D)
- 8 Midfielders (C)
- 6 Attackers (A)
- Auction order: P -> D -> C -> A
- Minimum bid assumed: 1 credit

The official spreadsheet contains:
Id, R, RM, Nome, Squadra, Qt.A, Qt.I, Diff.,
Qt.A M, Qt.I M, Diff.M, FVM, FVM M

This script uses CLASSIC values:
- R = Classic role
- FVM = Classic Fantavalore di Mercato, on a 1000-credit basis
- FVMp = FVM rescaled to this league's budget (500/1000)

IMPORTANT:
FVMp is a MARKET ANCHOR, not automatically the amount you should pay.
This model deliberately caps early positions to protect the attacker reserve.

Ranking is no longer FVM-only:
- FVMp = what the auction room is likely to bid (market)
- Quality_Score = FotMob last-season production (rating, G/A, minutes, cards)
- New Serie A arrivals overweight FotMob, because official FVM is often a name tax

Usage:
    pip install -r requirements.txt
    python fotmob_scraper.py
    python fantacalcio_auction_analyzer.py

Outputs:
    output/player_analysis.csv
    output/player_analysis.xlsx
    output/top_targets.txt
"""

from __future__ import annotations

import argparse
from collections import Counter
from pathlib import Path
import math
import re
import pandas as pd

# -------------------------------------------------------------------
# LEAGUE SETTINGS
# -------------------------------------------------------------------

SETTINGS = {
    "managers": 8,
    "starting_budget": 500,
    "min_bid": 1,
    "roster": {"P": 3, "D": 8, "C": 8, "A": 6},

    # Recommended attack-protection strategy.
    # Sum must equal 500.
    #
    # Default build: unique D (~50) + one C star (~55) + one A star (~150).
    # A = 323 is the protected reserve. D = 65 exists so Dimarco and 7
    # cheap CBs can coexist. Generic D has no porta inviolata.
    # Default build: one unique D (Dimarco-type) + one C star + one A star.
    # 8 D slots at min 1 means Dimarco 50 needs a D envelope of ~65, not 45.
    # Generic defenders get no porta inviolata, so D2–D8 stay cheap.
    "position_budgets": {
        "P": 22,
        "D": 65,
        "C": 90,
        "A": 323,
    },

    # Absolute personal caps. Unique D uses unique_defender_cap instead.
    "single_player_absolute_cap": {
        "P": 24,
        "D": 16,
        "C": 64,
        "A": 170,
    },

    # Optional willingness to exceed the target price for scarce elite players.
    # Hard max is still bounded by the absolute cap and live reserve rules.
    "tier_premium": {
        "ELITE": 1.10,
        "TOP": 1.06,
        "STRONG": 1.03,
        "VALUE": 1.00,
        "DEPTH": 0.95,
        "PUNT": 0.90,
    },

    # Translate official FVMp into a market-based bid, then blend with FotMob.
    # Early roles stay discounted so attack liquidity survives.
    "strategic_market_multiplier": {
        "P": 0.70,
        "D": 0.28,
        "C": 0.48,
        "A": 0.88,
    },

    # Price a typical #1 in the role. Unique bonus-machines (Dimarco-type)
    # get a higher personal ceiling in target_price().
    "elite_personal_price": {
        "P": 20,
        "D": 14,
        "C": 52,
        "A": 155,
    },

    # Your league bonus/malus (screenshots). Events with no FotMob feed
    # stay in the table at 0 contribution.
    "fanta_bonus": {
        "goal": 3.0,              # gol segnato; rigore segnato is the same +3, not stacked
        "assist": 1.0,            # soft / standard / gold all +1
        "yellow": -0.5,           # ammonizione
        "red": -1.0,              # espulsione
        "clean_sheet": 2.0,       # porta inviolata (GK — FotMob CS)
        "goal_conceded": -1.0,    # gol subito (GK)
        "penalty_saved": 3.0,     # rigore parato
        "own_goal": -2.0,         # autogol — no season feed
        "penalty_missed": -3.0,   # rigore sbagliato — no season feed
        "player_of_match": 1.0,   # no season feed
        "equalizer": 0.0,         # gol del pareggio: no extra
        "winner": 0.0,            # gol della vittoria: no extra
    },
    # Bonus per 90 that saturates the production scale in each role.
    "bonus_per_90_scale": {
        "P": 0.40,   # elite CS keepers land around here (19 CS * 2 minus GA)
        "D": 1.15,
        "C": 1.35,
        "A": 2.10,
    },
    # If this few (or fewer) players in the same role produce 70% of
    # this player's bonus/90, treat him as irreplaceable.
    "unique_similar_cutoff": 2,
    "unique_defender_elite_price": 50,
    "unique_defender_cap": 55,
    "unique_defender_market_mult": 0.38,
    "unique_midfielder_elite_price": 58,

    # Classic 3-4-3: 1 GK + 3 D + 4 C + 3 A.
    "starting_xi": {"P": 1, "D": 3, "C": 4, "A": 3},
    "season_games": 30,
    "club_corr_boost": 1.15,
    "c_star_hard_max": 50,
    "a_star_hard_max": 120,

    # If the unique D is gone and you do not own him, stop starring defence.
    "cheap_d_budget": 35,
    # If the last C-star (Hard Max >= 50) is gone and you do not own one,
    # stop starring midfield. Do not claw back credits already spent on C.
    "cheap_c_budget": 45,
    # Flexible A reserve: never drop below this, never release more than cap.
    "attack_reserve_floor": 300,
    "att_floor_green": 300,
    "att_floor_yellow": 285,
    "checkpoint_yellow_slack": {"P": 10, "D": 15, "C": 15},
    "flexible_release_cap": 70,
    "rich_attack_wallet": 150,
    "whale_attack_wallet": 220,

    # Share of Rank_Score that still comes from FVM (the rest is FotMob quality).
    "fvm_weight_serie_a": 0.40,
    "fvm_weight_top_import": 0.22,
    "fvm_weight_mid_import": 0.32,
    "fvm_weight_lower_league": 0.70,
}

AUCTION_ORDER = ["P", "D", "C", "A"]
TIER_ORDER = ["ELITE", "TOP", "STRONG", "VALUE", "DEPTH", "PUNT"]

ROLE_NAMES = {
    "P": "Goalkeeper",
    "D": "Defender",
    "C": "Midfielder",
    "A": "Attacker",
}

# -------------------------------------------------------------------
# DATA LOADING
# -------------------------------------------------------------------

def load_players(xlsx_path: Path) -> pd.DataFrame:
    """
    Load the official Fantacalcio list.
    We use the 'Tutti' sheet, skip the title row, and ignore 'Ceduti'.
    """
    df = pd.read_excel(xlsx_path, sheet_name="Tutti", header=1)

    expected = {
        "Id", "R", "RM", "Nome", "Squadra",
        "Qt.A", "Qt.I", "Diff.",
        "Qt.A M", "Qt.I M", "Diff.M",
        "FVM", "FVM M"
    }
    missing = expected - set(df.columns)
    if missing:
        raise ValueError(f"Missing expected columns: {sorted(missing)}")

    df = df[df["R"].isin(["P", "D", "C", "A"])].copy()
    df["FVM"] = pd.to_numeric(df["FVM"], errors="coerce").fillna(0)
    df["Qt.A"] = pd.to_numeric(df["Qt.A"], errors="coerce").fillna(0)
    df["Qt.I"] = pd.to_numeric(df["Qt.I"], errors="coerce").fillna(0)
    df["Diff."] = pd.to_numeric(df["Diff."], errors="coerce").fillna(0)

    return df


# -------------------------------------------------------------------
# SCORING
# -------------------------------------------------------------------

def percentile_rank_within_role(series: pd.Series) -> pd.Series:
    # Highest value -> percentile close to 1
    return series.rank(method="average", pct=True)


def assign_tier(pct: float) -> str:
    """
    Relative tier within a role based on Rank_Score (FotMob + FVM).
    """
    if pct >= 0.97:
        return "ELITE"
    if pct >= 0.90:
        return "TOP"
    if pct >= 0.75:
        return "STRONG"
    if pct >= 0.50:
        return "VALUE"
    if pct >= 0.25:
        return "DEPTH"
    return "PUNT"


def strategic_market_multiplier(role: str) -> float:
    """
    Translate official FVMp into *our* preferred price.

    Why different multipliers?
    - P/D/C are auctioned before attackers, so we intentionally discount
      their market FVM to preserve attack liquidity.
    - Attackers are the final and most heavily funded department, so their
      personal price can stay close to FVMp.
    """
    return SETTINGS["strategic_market_multiplier"][role]


TOP_LEAGUE_IDS = {47, 54, 87, 53, 55}  # PL, Bundesliga, LaLiga, Ligue 1, Serie A
MID_LEAGUE_IDS = {57, 61, 48, 146, 40, 71}  # Eredivisie, Portugal, Championship, 2.BL, Belgium, Super Lig


def league_band(name, league_id=None) -> str:
    """
    serie_a: already priced by FVM
    top: PL / Liga / Bundesliga / Ligue 1 — trust FotMob over FVM
    mid: Eredivisie, Portugal, Championship, etc.
    lower: Serie B, Austria, Scandinavia, Saudi, MLS — do not invent star prices
    """
    try:
        lid = int(float(league_id))
    except (TypeError, ValueError):
        lid = None
    if lid == 55:
        return "serie_a"
    if lid in TOP_LEAGUE_IDS:
        return "top"
    if lid in MID_LEAGUE_IDS:
        return "mid"
    if lid is not None:
        return "lower"
    if not isinstance(name, str) or not name.strip():
        return "unknown"
    n = name.lower()
    if "serie a" in n and "serie b" not in n:
        return "serie_a"
    if n in {"premier league", "laliga", "la liga", "bundesliga", "ligue 1"}:
        return "top"
    if any(x in n for x in ("eredivisie", "liga portugal", "championship", "2. bundesliga")):
        return "mid"
    return "lower"


def league_strength(name, league_id=None) -> float:
    """Scale production from other leagues onto a Serie A baseline."""
    band = league_band(name, league_id)
    if band == "serie_a":
        return 1.00
    if band == "top":
        n = str(name).lower()
        if "premier league" in n:
            return 1.03
        if "ligue 1" in n:
            return 0.98
        return 1.00
    if band == "mid":
        return 0.90
    n = str(name or "").lower()
    if "serie b" in n:
        return 0.70
    if "saudi" in n:
        return 0.78
    if "mls" in n or "liga mx" in n:
        return 0.80
    return 0.62


def _clip01(value: float) -> float:
    return max(0.0, min(1.0, value))


def _num(value, default: float = 0.0) -> float:
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return default
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def fanta_bonus_points(
    goals,
    assists,
    yellow,
    red,
    clean_sheets=0,
    goals_conceded=0,
    penalties_saved=0,
) -> float:
    b = SETTINGS["fanta_bonus"]
    return (
        b["goal"] * _num(goals)
        + b["assist"] * _num(assists)
        + b["yellow"] * _num(yellow)
        + b["red"] * _num(red)
        + b["clean_sheet"] * _num(clean_sheets)
        + b["goal_conceded"] * _num(goals_conceded)
        + b["penalty_saved"] * _num(penalties_saved)
    )


def quality_score(row: pd.Series) -> float | None:
    """
    0-100 production score from last completed FotMob league season.

    Contribution is your league's Fantacalcio bonus/malus
    (goal +3, assist +1, CS +2, GA -1, cards), not raw G+A.
    """
    if pd.isna(row.get("rating")):
        return None

    role = row["R"]
    rating = _num(row.get("rating"))
    matches = _num(row.get("matches"))
    is_import = league_band(row.get("league"), row.get("league_id")) in ("top", "mid")

    reliability = _clip01(matches / 18.0)
    rating_n = _clip01((rating - 6.15) / (7.85 - 6.15))

    bonus90 = _num(row.get("Bonus_Per_90"))
    scale = SETTINGS["bonus_per_90_scale"][role]
    yellow = _num(row.get("yellow_cards"))
    red = _num(row.get("red_cards"))
    minutes = _num(row.get("minutes"))
    if minutes > 0:
        y90 = yellow * 90.0 / minutes
        r90 = red * 90.0 / minutes
    else:
        y90 = r90 = 0.0
    discipline = _clip01(1.0 - (y90 * 1.6 + r90 * 8.0))

    if role == "A":
        weights = (0.32, 0.58, 0.10)
        contrib = _clip01(bonus90 / scale) if scale else 0.0
    elif role == "C":
        weights = (0.40, 0.48, 0.12)
        contrib = _clip01(bonus90 / scale) if scale else 0.0
    elif role == "D":
        weights = (0.38, 0.50, 0.12)
        contrib = _clip01(bonus90 / scale) if scale else 0.0
    else:
        weights = (0.48, 0.42, 0.10)
        contrib = max(-0.25, min(1.0, bonus90 / scale)) if scale else 0.0

    observed = weights[0] * rating_n + weights[1] * contrib + weights[2] * discipline
    prior = 0.42
    if is_import:
        shrunk = (0.30 + 0.70 * reliability) * observed + (0.70 * (1.0 - reliability)) * prior
    else:
        shrunk = reliability * observed + (1.0 - reliability) * prior

    return round(100.0 * league_strength(row.get("league"), row.get("league_id")) * shrunk, 2)


def implied_price(role: str, quality_score: float, elite: float | None = None) -> float:
    if elite is None:
        elite = SETTINGS["elite_personal_price"][role]
    quality = max(0.0, min(1.0, float(quality_score) / 100.0))
    return 1.0 + (elite - 1.0) * (quality ** 1.15)


def load_fotmob(path: Path) -> pd.DataFrame | None:
    if not path.exists():
        return None
    df = pd.read_csv(path)
    keep = [
        "Id", "fotmob_id", "fotmob_name", "fotmob_team", "match_method",
        "season", "league", "league_id", "new_to_serie_a",
        "goals", "assists", "started", "matches", "minutes",
        "rating", "yellow_cards", "red_cards",
        "clean_sheets", "goals_conceded", "penalties_saved", "injury",
    ]
    cols = [c for c in keep if c in df.columns]
    return df[cols]


def player_last_name(nome: str) -> str:
    raw = str(nome or "")
    m = re.match(r"^(.*\S)\s+((?:[A-Za-z]\.){1,3})$", raw)
    if m:
        raw = m.group(1)
    tokens = re.sub(r"[^A-Za-z]+", " ", raw).lower().split()
    return tokens[-1] if tokens else ""


def load_player_news(path: Path) -> pd.DataFrame:
    if not path.exists():
        return pd.DataFrame(columns=["squadra", "last_name", "kind", "extra_info"])
    return pd.read_csv(path)


def attach_extra_info(row: pd.Series, news_df: pd.DataFrame) -> str:
    last = player_last_name(row["Nome"])
    club = str(row.get("Squadra") or "").lower()
    bits: list[str] = []
    inj = row.get("injury")
    if isinstance(inj, str) and inj.strip() and inj.lower() not in {"nan", "none"}:
        bits.append("FotMob: " + inj.strip())
    if news_df is not None and len(news_df):
        for _, n in news_df.iterrows():
            if str(n.get("squadra") or "").lower() != club:
                continue
            needle = str(n.get("last_name") or "").lower()
            if not needle or (needle not in last and last not in needle):
                continue
            info = str(n.get("extra_info") or "").strip()
            if not info:
                continue
            kind = str(n.get("kind") or "note").upper()
            bits.append(f"{kind}: {info}")
    seen: list[str] = []
    for bit in bits:
        if bit not in seen:
            seen.append(bit)
    return " | ".join(seen)


def injury_price_multiplier(extra: str) -> float:
    blob = (extra or "").lower()
    if any(x in blob for x in (
        "cruciate", "broken ankle", "md17", "december", "november", "4 month",
    )):
        return 0.30
    if any(x in blob for x in ("md10", "md11", "md12", "october", "md7")):
        return 0.45
    if any(x in blob for x in ("doubt", "md2", "md3", "md4", "md5", "a few days", "early september")):
        return 0.88
    return 1.0


EMPTY_SLOT_OUTLOOK = {
    "exp": 5.70,
    "std": 0.95,
    "season_std": 0.40,
    "floor": 4.55,
    "ceiling": 6.80,
    "label": "empty",
}


def _truthy(value) -> bool:
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return False
    try:
        if pd.isna(value):
            return False
    except (TypeError, ValueError):
        pass
    if isinstance(value, str):
        return value.strip().lower() in {"true", "1", "yes"}
    return bool(value)


def is_c_star(row: pd.Series | dict) -> bool:
    get = row.get if hasattr(row, "get") else lambda k, d=None: row[k] if k in row else d
    if str(get("R") or "") != "C":
        return False
    if _truthy(get("Unique_Bonus")):
        return True
    try:
        return int(get("Hard_Max") or 0) >= SETTINGS["c_star_hard_max"]
    except (TypeError, ValueError):
        return False


def is_plan_b_player(row: pd.Series) -> bool:
    role = str(row.get("R") or "")
    if role == "D" and _truthy(row.get("Unique_Bonus")):
        return True
    if is_c_star(row):
        return True
    if role == "A":
        try:
            return int(row.get("Hard_Max") or 0) >= SETTINGS["a_star_hard_max"]
        except (TypeError, ValueError):
            return False
    return False


def c_star_still_available(catalog: pd.DataFrame, gone: set) -> bool:
    if catalog is None or catalog.empty:
        return False
    pool = catalog[catalog["R"].eq("C") & ~catalog["Id"].isin(gone)]
    return any(is_c_star(r) for _, r in pool.iterrows())


def player_outlook(row: pd.Series | None) -> dict:
    """
    Expected Fantacalcio media (vote proxy + bonus/malus per game).

    std / floor / ceiling = match-to-match (hot vs off game).
    season_std = uncertainty on the season media.
    """
    if row is None:
        return dict(EMPTY_SLOT_OUTLOOK)

    matches = _num(row.get("matches"))
    extra = str(row.get("Extra_Info") or "")
    blob = extra.lower()
    inj = injury_price_multiplier(extra)
    role = str(row.get("R") or "")

    bonus_pg = (_num(row.get("Fanta_Bonus")) / matches) if matches > 0 else 0.0
    rating = row.get("rating")
    vote = float(rating) if pd.notna(rating) else 6.05
    exp = vote + bonus_pg
    if inj <= 0.45:
        exp *= 0.92

    if matches <= 0:
        vote_std = 0.70
    else:
        vote_std = min(0.85, max(0.28, 0.38 * math.sqrt(18.0 / max(matches, 6.0))))

    g = _num(row.get("goals"))
    a = _num(row.get("assists"))
    y = _num(row.get("yellow_cards"))
    red = _num(row.get("red_cards"))
    if matches > 0:
        g_r, a_r, y_r, red_r = g / matches, a / matches, y / matches, red / matches
    else:
        g_r = a_r = y_r = red_r = 0.0
    bonus_var = 9.0 * g_r + a_r + 0.25 * y_r + red_r
    if role == "P" and matches > 0:
        cs = _num(row.get("clean_sheets"))
        ga = _num(row.get("goals_conceded"))
        ps = _num(row.get("penalties_saved"))
        bonus_var = 4.0 * (cs / matches) + (ga / matches) + 9.0 * (ps / matches) + 0.25 * y_r
    unique = _truthy(row.get("Unique_Bonus"))
    bonus_std = math.sqrt(max(bonus_var, 0.05))
    if unique:
        bonus_std *= 1.25

    std = math.sqrt(vote_std ** 2 + bonus_std ** 2)
    if inj <= 0.45:
        std += 0.55
    elif inj < 1.0:
        std += 0.22
    band = league_band(row.get("league"), row.get("league_id"))
    new_sa = _truthy(row.get("new_to_serie_a"))
    if band in ("top", "mid", "lower") and new_sa:
        std += 0.12
    if "exit:" in blob:
        std += 0.20

    games = max(1.0, float(SETTINGS["season_games"]))
    season_std = std / math.sqrt(games)
    if inj <= 0.45:
        season_std += 0.35
    elif inj < 1.0:
        season_std += 0.12
    if new_sa:
        season_std += 0.10
    if "exit:" in blob:
        season_std += 0.15
    if matches < 12:
        season_std += 0.12

    std_up = std * (1.15 if role in ("A", "C") or unique else 1.0)
    std_down = std * (1.12 if ("exit:" in blob or inj < 1.0) else 1.0)
    floor = max(3.5, exp - 1.65 * std_down)
    ceiling = min(16.0, exp + 1.65 * std_up)
    if std >= 1.40:
        label = "boom/bust"
    elif std >= 0.75:
        label = "swingy"
    else:
        label = "steady"
    return {
        "exp": round(exp, 2),
        "std": round(std, 2),
        "season_std": round(season_std, 2),
        "floor": round(floor, 2),
        "ceiling": round(ceiling, 2),
        "label": label,
    }


def _pick_xi(squad: list[dict]) -> list[dict]:
    """Best 3-4-3 by Exp; empty XI slots filled at 5.70."""
    picked: list[dict] = []
    for role, n in SETTINGS["starting_xi"].items():
        pool = [p for p in squad if str(p.get("role") or "") == role]
        pool.sort(key=lambda p: float(p.get("exp") or 0), reverse=True)
        chosen = [dict(p) for p in pool[:n]]
        while len(chosen) < n:
            fill = dict(EMPTY_SLOT_OUTLOOK)
            fill["role"] = role
            fill["squadra"] = ""
            fill["price"] = 0
            chosen.append(fill)
        picked.extend(chosen)
    return picked


def _mean(items: list[dict], key: str) -> float:
    if not items:
        return 0.0
    return sum(float(p.get(key) or 0) for p in items) / len(items)


def squad_outlook(squad: list[dict], roster_counts: dict[str, int] | None = None) -> dict:
    """
    Primary rating is a 3-4-3 XI (1-3-4-3). Season ± is RMS of season_std
    on that XI, boosted if two XI players share a club.
    """
    owned = [dict(p) for p in squad]
    xi = _pick_xi(owned)
    xi_exp = _mean(xi, "exp")
    xi_boom = _mean(xi, "ceiling")
    xi_bust = _mean(xi, "floor")
    season_vars = [float(p.get("season_std") or 0.40) ** 2 for p in xi]
    xi_std = math.sqrt(sum(season_vars) / max(1, len(xi)))
    clubs = [
        str(p.get("squadra") or "").strip().lower()
        for p in xi
        if str(p.get("squadra") or "").strip()
    ]
    if any(n >= 2 for n in Counter(clubs).values()):
        xi_std *= SETTINGS["club_corr_boost"]
    game_std = math.sqrt(sum(float(p.get("std") or 0.95) ** 2 for p in xi) / max(1, len(xi)))

    if owned:
        bought_exp = _mean(owned, "exp")
        weights = [max(int(p.get("price") or 0), 1) for p in owned]
        paid_exp = sum(w * float(p.get("exp") or 0) for w, p in zip(weights, owned)) / sum(weights)
    else:
        bought_exp = 5.70
        paid_exp = 5.70

    empty_n = 0
    if roster_counts is not None:
        empty_n = sum(
            max(0, SETTINGS["roster"][role] - roster_counts.get(role, 0))
            for role in SETTINGS["roster"]
        )

    return {
        "exp": round(xi_exp, 2),
        "std": round(xi_std, 2),
        "floor": round(xi_bust, 2),
        "ceiling": round(xi_boom, 2),
        "game_std": round(game_std, 2),
        "paid_exp": round(paid_exp, 2),
        "bought_exp": round(bought_exp, 2),
        "n_owned": len(owned),
        "n_empty": empty_n,
        "xi_n": len(xi),
    }


def scout_note(row: pd.Series) -> str:
    extra = str(row.get("Extra_Info") or "")
    blob = extra.lower()
    sentences: list[str] = []
    if extra:
        if any(x in blob for x in (
            "cruciate", "broken ankle", "md17", "december", "november",
            "4 month", "md10", "md11", "md12",
        )):
            sentences.append("Long-term injury — do not pay starter money; cheap delayed stash only.")
        elif "exit:" in blob:
            sentences.append("Exit risk before 1 Sep. Keep a replacement; do not stretch.")
        elif "injury-hit" in blob or "do not assume 38" in blob:
            sentences.append("Injury-prone last season. Do not assume 38 starts.")
        elif "doubt" in blob or "early september" in blob or "md2" in blob:
            sentences.append("Fitness doubt for the opener. Shave a few credits.")

    if bool(row.get("Unique_Bonus")) and row["R"] == "D":
        sentences.append(
            f"Irreplaceable defender bonus (~{int(_num(row.get('Fanta_Bonus')))} fanta pts, "
            "goal +3). This is the D budget: ~50 here, ~15 for the other seven."
        )
    elif bool(row.get("Unique_Bonus")) and row["R"] == "C":
        sentences.append("Rare midfield bonus output (goal +3). Worth stretching inside the C cap.")

    fvm_p = row.get("Role_FVM_Percentile")
    q_p = row.get("Quality_Percentile")
    if pd.notna(row.get("Quality_Score")) and pd.notna(fvm_p) and pd.notna(q_p):
        if q_p - fvm_p >= 0.18:
            sentences.append("Underdog vs the list — worth stretching toward Hard Max.")
        elif fvm_p - q_p >= 0.18:
            sentences.append("Name tax. Stop at Target; the room will overpay.")

    if _num(row.get("matches")) and _num(row.get("matches")) < 12 and pd.notna(row.get("Quality_Score")):
        sentences.append("Small sample last season — do not pay as a locked starter.")

    if row["R"] == "D" and (_num(row.get("goals")) + _num(row.get("assists"))) >= 12 and not bool(row.get("Unique_Bonus")):
        sentences.append("Rare attacking defender: this G+A is not replaceable by a cheap CB.")

    if row["R"] == "P" and _num(row.get("clean_sheets")) >= 15:
        sentences.append(
            f"High porta inviolata last season ({int(_num(row.get('clean_sheets')))} CS at +2). "
            "Starter keepers are worth stretching inside the 22 P envelope."
        )

    if _num(row.get("yellow_cards")) >= 10:
        sentences.append("Card-heavy — extra malus risk.")

    band = league_band(row.get("league"), row.get("league_id"))
    if band == "top" and not any("Underdog" in s or "Name tax" in s for s in sentences):
        sentences.append("Top-league arrival. Trust last-season FotMob more than FVM.")

    if pd.isna(row.get("fotmob_id")):
        sentences.append("No FotMob match. Lean on FVM only.")
    elif pd.isna(row.get("rating")):
        sentences.append("No last-season FotMob sample (likely backup). Pay 1-4 unless you know he starts.")

    if not sentences:
        sentences.append("Fair vs production. Buy at Target, stop at Hard Max.")
    return " ".join(sentences[:2])


def calculate_analysis(df: pd.DataFrame, fotmob: pd.DataFrame | None = None) -> pd.DataFrame:
    out = df.copy()
    budget = SETTINGS["starting_budget"]
    out["FVMp_500"] = (out["FVM"] * budget / 1000).round(1)
    out["Role_FVM_Percentile"] = out.groupby("R")["FVM"].transform(percentile_rank_within_role)
    out["FVM_to_Quotation"] = (out["FVM"] / out["Qt.A"].replace(0, math.nan)).round(2)
    out["Position_Budget"] = out["R"].map(SETTINGS["position_budgets"])
    out["Absolute_Player_Cap"] = out["R"].map(SETTINGS["single_player_absolute_cap"])

    if fotmob is not None and len(fotmob):
        out = out.merge(fotmob, on="Id", how="left")
    else:
        for col in [
            "fotmob_id", "fotmob_name", "fotmob_team", "match_method",
            "season", "league", "league_id", "new_to_serie_a",
            "goals", "assists", "started", "matches", "minutes",
            "rating", "yellow_cards", "red_cards",
            "clean_sheets", "goals_conceded", "penalties_saved", "injury",
        ]:
            out[col] = pd.NA

    for col in ("clean_sheets", "goals_conceded", "penalties_saved"):
        if col not in out.columns:
            out[col] = pd.NA

    out["Fanta_Bonus"] = [
        round(
            fanta_bonus_points(g, a, y, r, cs, ga, ps),
            1,
        )
        for g, a, y, r, cs, ga, ps in zip(
            out["goals"],
            out["assists"],
            out["yellow_cards"],
            out["red_cards"],
            out.get("clean_sheets", 0),
            out.get("goals_conceded", 0),
            out.get("penalties_saved", 0),
        )
    ]
    minutes = pd.to_numeric(out["minutes"], errors="coerce")
    matches = pd.to_numeric(out["matches"], errors="coerce")
    out["Bonus_Per_90"] = 0.0
    has_mins = minutes.fillna(0) > 0
    out.loc[has_mins, "Bonus_Per_90"] = (
        out.loc[has_mins, "Fanta_Bonus"] * 90.0 / minutes[has_mins]
    ).round(2)
    out["Bonus_Per_Game"] = 0.0
    has_m = matches.fillna(0) > 0
    out.loc[has_m, "Bonus_Per_Game"] = (
        out.loc[has_m, "Fanta_Bonus"] / matches[has_m]
    ).round(2)

    bonus_by_role = {}
    minutes_n = pd.to_numeric(out["minutes"], errors="coerce").fillna(0)
    bonus_n = pd.to_numeric(out["Fanta_Bonus"], errors="coerce").fillna(0)
    reliable = minutes_n >= 900
    for role in SETTINGS["roster"]:
        mask = (out["R"] == role) & reliable
        bonus_by_role[role] = bonus_n[mask]

    def similar_in_role(r):
        val = _num(r.get("Fanta_Bonus"))
        mins = _num(r.get("minutes"))
        if val < 8 or mins < 900:
            return pd.NA
        return int((bonus_by_role[r["R"]] >= 0.70 * val).sum())

    out["Similar_In_Role"] = pd.to_numeric(out.apply(similar_in_role, axis=1), errors="coerce")
    out["Uniqueness"] = (1.0 / out["Similar_In_Role"]).round(2)
    out["Unique_Bonus"] = (
        out["R"].isin(["D", "C"])
        & out["Similar_In_Role"].fillna(99).le(SETTINGS["unique_similar_cutoff"])
    )
    out.loc[
        out["Unique_Bonus"] & (out["R"] == "D"),
        "Absolute_Player_Cap",
    ] = SETTINGS["unique_defender_cap"]

    out["Quality_Score"] = out.apply(quality_score, axis=1)
    out["Quality_Percentile"] = (
        out.groupby("R")["Quality_Score"].transform(percentile_rank_within_role)
    )
    out["Quality_Percentile"] = out["Quality_Percentile"].fillna(out["Role_FVM_Percentile"])

    def rank_score(r):
        band = league_band(r.get("league"), r.get("league_id"))
        w_fvm = {
            "top": SETTINGS["fvm_weight_top_import"],
            "mid": SETTINGS["fvm_weight_mid_import"],
            "lower": SETTINGS["fvm_weight_lower_league"],
        }.get(band, SETTINGS["fvm_weight_serie_a"])
        if pd.isna(r.get("Quality_Score")):
            w_fvm = 1.0
        return (1.0 - w_fvm) * r["Quality_Percentile"] + w_fvm * r["Role_FVM_Percentile"]

    out["Rank_Score"] = out.apply(rank_score, axis=1)
    out["Role_Rank"] = (
        out.groupby("R")["Rank_Score"].rank(method="first", ascending=False).astype(int)
    )
    out["Rank_Percentile"] = out.groupby("R")["Rank_Score"].transform(percentile_rank_within_role)
    out["Tier"] = out["Rank_Percentile"].apply(assign_tier)

    def target_price(r):
        unique = bool(r.get("Unique_Bonus"))
        if unique and r["R"] == "D":
            mult = SETTINGS["unique_defender_market_mult"]
            elite = SETTINGS["unique_defender_elite_price"]
        elif unique and r["R"] == "C":
            mult = strategic_market_multiplier("C")
            elite = SETTINGS["unique_midfielder_elite_price"]
        else:
            mult = strategic_market_multiplier(r["R"])
            elite = SETTINGS["elite_personal_price"][r["R"]]
        market = r["FVMp_500"] * mult
        if pd.isna(r.get("Quality_Score")):
            blended = market
        else:
            implied = implied_price(r["R"], r["Quality_Score"], elite=elite)
            band = league_band(r.get("league"), r.get("league_id"))
            if band == "top":
                blended = 0.30 * market + 0.70 * implied
            elif band == "mid":
                blended = 0.45 * market + 0.55 * implied
            elif band == "lower":
                blended = 0.85 * market + 0.15 * implied
            else:
                blended = 0.58 * market + 0.42 * implied
        return min(r["Absolute_Player_Cap"], max(1, blended))

    out["Target_Price"] = out.apply(target_price, axis=1)
    out["Hard_Max"] = out.apply(
        lambda r: min(
            r["Target_Price"] * SETTINGS["tier_premium"][r["Tier"]],
            r["Absolute_Player_Cap"],
        ),
        axis=1,
    )
    out["Target_Price"] = out["Target_Price"].round().clip(lower=1).astype(int)
    out["Hard_Max"] = out["Hard_Max"].round().clip(lower=1).astype(int)
    out["Great_Buy_At"] = (out["Target_Price"] * 0.82).round().clip(lower=1).astype(int)

    def recommendation(r):
        prefix = ""
        band = league_band(r.get("league"), r.get("league_id"))
        if band == "top":
            prefix = "IMPORT — "
        elif band == "mid":
            prefix = "IMPORT* — "
        elif band == "lower":
            prefix = "LOWER LG — "
        if pd.notna(r.get("Quality_Score")) and pd.notna(r.get("Role_FVM_Percentile")):
            if r["Quality_Percentile"] - r["Role_FVM_Percentile"] >= 0.18:
                return prefix + "UNDERPRICED vs production"
            if r["Role_FVM_Percentile"] - r["Quality_Percentile"] >= 0.18:
                return prefix + "NAME TAX — fade vs FotMob"
        if r["Tier"] in ("ELITE", "TOP") and r["Hard_Max"] >= 20:
            return prefix + "TARGET if below hard max"
        if r["Tier"] in ("STRONG", "VALUE"):
            return prefix + "VALUE / alternative"
        if r["Tier"] == "DEPTH":
            return prefix + "DEPTH only"
        return prefix + "1-credit punt"

    out["Recommendation"] = out.apply(recommendation, axis=1)

    news = load_player_news(Path("data/player_news.csv"))
    out["Extra_Info"] = out.apply(lambda r: attach_extra_info(r, news), axis=1)
    mult = out["Extra_Info"].map(injury_price_multiplier)
    out["Target_Price"] = (out["Target_Price"] * mult).round().clip(lower=1).astype(int)
    out["Hard_Max"] = (out["Hard_Max"] * mult).round().clip(lower=1).astype(int)
    out["Hard_Max"] = out[["Hard_Max", "Target_Price"]].max(axis=1).astype(int)
    out["Hard_Max"] = out[["Hard_Max", "Absolute_Player_Cap"]].min(axis=1).astype(int)
    out["Great_Buy_At"] = (out["Target_Price"] * 0.82).round().clip(lower=1).astype(int)
    out["Scout_Note"] = out.apply(scout_note, axis=1)

    columns = [
        "Id", "R", "RM", "Nome", "Squadra",
        "Qt.A", "Qt.I", "Diff.",
        "FVM", "FVMp_500",
        "Role_Rank", "Tier", "Rank_Score", "Quality_Score",
        "fotmob_id", "fotmob_name", "season", "league", "league_id", "new_to_serie_a",
        "matches", "started", "minutes", "goals", "assists",
        "Fanta_Bonus", "Bonus_Per_90", "Similar_In_Role", "Unique_Bonus",
        "rating", "yellow_cards", "red_cards",
        "clean_sheets", "goals_conceded", "penalties_saved", "injury",
        "Extra_Info", "Scout_Note",
        "FVM_to_Quotation",
        "Great_Buy_At", "Target_Price", "Hard_Max",
        "Recommendation",
    ]
    existing = [c for c in columns if c in out.columns]
    return out[existing].sort_values(["R", "Role_Rank"])


# -------------------------------------------------------------------
# LIVE AUCTION BUDGET LOGIC
# -------------------------------------------------------------------

def minimum_cost_to_finish(roster_counts: dict[str, int]) -> int:
    """
    Minimum credits needed to fill all empty roster slots at 1 credit each.
    """
    min_bid = SETTINGS["min_bid"]
    remaining_slots = sum(
        max(0, SETTINGS["roster"][role] - roster_counts.get(role, 0))
        for role in SETTINGS["roster"]
    )
    return remaining_slots * min_bid


def empty_slots(roster_counts: dict[str, int], role: str | None = None) -> int:
    if role is not None:
        return max(0, SETTINGS["roster"][role] - roster_counts.get(role, 0))
    return sum(empty_slots(roster_counts, r) for r in SETTINGS["roster"])


def role_leftover_max(
    role: str,
    roster_counts: dict[str, int],
    spent_by_role: dict[str, int],
    role_budget: int,
) -> int:
    """Max for this next player in-role so the rest of the role can still finish at 1."""
    min_bid = SETTINGS["min_bid"]
    slots_left = empty_slots(roster_counts, role)
    if slots_left <= 0:
        return 0
    others = slots_left - 1
    return max(0, int(role_budget) - int(spent_by_role.get(role, 0)) - others * min_bid)


def attack_wallet(credits_remaining: int, roster_counts: dict[str, int]) -> int:
    """Upper bound of credits this manager can take into the attacker round."""
    min_bid = SETTINGS["min_bid"]
    non_attack = sum(empty_slots(roster_counts, r) for r in ("P", "D", "C"))
    return max(0, int(credits_remaining) - non_attack * min_bid)


def buy_what_if(
    credits: int,
    roster_counts: dict[str, int],
    spent_by_role: dict[str, int],
    role: str,
    price: int,
    role_budget: int,
) -> dict:
    """Snapshot if you win this player at `price` — cash, slots, projected ATT."""
    min_bid = SETTINGS["min_bid"]
    after_counts = dict(roster_counts)
    after_counts[role] = after_counts.get(role, 0) + 1
    after_spent = dict(spent_by_role)
    after_spent[role] = int(after_spent.get(role, 0)) + int(price)
    cash_after = int(credits) - int(price)
    slots_after = empty_slots(after_counts, role)
    role_left = int(role_budget) - after_spent[role]
    role_ok = role_left >= slots_after * min_bid
    proj_att = attack_wallet(cash_after, after_counts)
    still_pre_attack = empty_slots(after_counts, "A") == SETTINGS["roster"]["A"]
    att_floor = int(SETTINGS["att_floor_green"])
    att_ok = proj_att >= att_floor if still_pre_attack else cash_after >= minimum_cost_to_finish(after_counts)
    return {
        "cash_before": int(credits),
        "cash_after": cash_after,
        "slots_before": empty_slots(roster_counts, role),
        "slots_after": slots_after,
        "role_left": role_left,
        "role_ok": role_ok,
        "proj_att": proj_att,
        "att_ok": att_ok,
        "att_floor": att_floor,
        "pre_attack": still_pre_attack,
    }


def remaining_by_tier(available: pd.DataFrame, role: str) -> str:
    pool = available[available["R"] == role] if "R" in available.columns else available
    if pool is None or pool.empty:
        return f"{role} left: none"
    counts = pool["Tier"].value_counts() if "Tier" in pool.columns else pd.Series(dtype=int)
    bits = [f"{tier} {int(counts.get(tier, 0))}" for tier in TIER_ORDER if int(counts.get(tier, 0))]
    extra = " · ".join(bits) if bits else "no tiers"
    return f"{role} left: {extra} · n={len(pool)}"


def max_theoretical_bid(credits_remaining: int, roster_counts: dict[str, int]) -> int:
    """Biggest single bid they can make right now without failing to fill the roster."""
    min_bid = SETTINGS["min_bid"]
    others = max(0, empty_slots(roster_counts) - 1)
    return max(min_bid, int(credits_remaining) - others * min_bid)


def role_is_finished(current_role: str, roster_counts: dict[str, int], role: str) -> bool:
    if role not in AUCTION_ORDER or current_role not in AUCTION_ORDER:
        return False
    if AUCTION_ORDER.index(current_role) > AUCTION_ORDER.index(role):
        return True
    return empty_slots(roster_counts, role) <= 0


def effective_position_budgets(
    you_own_unique_d: bool,
    unique_d_available: bool,
    you_own_c_star: bool = True,
    c_star_available: bool = True,
    spent_d: int = 0,
    spent_c: int = 0,
    spent: dict[str, int] | None = None,
    current_role: str = "P",
    roster_counts: dict[str, int] | None = None,
) -> dict[str, int]:
    """
    Dimarco path uses D 65 / A 323. C-star path uses C 90.

    If the unique D is gone and you do not own him, D drops toward 35 and
    leftover moves to attack. Same for the last C-star (C toward 45).
    Finished-role underspend rolls to A (GK 18/22 raises A, it does not raise D).
    Credits already spent in a role are not clawed back.
    """
    budgets = dict(SETTINGS["position_budgets"])
    spent_map = {"P": 0, "D": int(spent_d), "C": int(spent_c), "A": 0}
    if spent:
        for role, value in spent.items():
            spent_map[role] = int(value or 0)
    counts = roster_counts or {}
    if not (unique_d_available or you_own_unique_d):
        new_d = max(SETTINGS["cheap_d_budget"], spent_map["D"])
        extra = max(0, budgets["D"] - new_d)
        budgets["D"] = new_d
        budgets["A"] = budgets["A"] + extra
    if not (c_star_available or you_own_c_star):
        new_c = max(SETTINGS["cheap_c_budget"], spent_map["C"])
        extra_c = max(0, budgets["C"] - new_c)
        budgets["C"] = new_c
        budgets["A"] = budgets["A"] + extra_c
    for role in ("P", "D", "C"):
        if not role_is_finished(current_role, counts, role):
            continue
        unused = max(0, budgets[role] - spent_map.get(role, 0))
        if unused:
            budgets[role] = spent_map.get(role, 0)
            budgets["A"] = budgets["A"] + unused
    return budgets


def flexible_attack_reserve(
    planned_a: int,
    opponent_wallets: list,
    enabled: bool,
    enough_data: bool,
) -> tuple[int, int, str]:
    """
    If the room cannot contest a 150 A1, release some of the 323 lock.

    opponent_wallets is the 7 rivals only (not you). Each item is a wallet
    int, or (name, wallet). The richest of those 7 is the price-setter;
    the other 6 cannot outbid him by themselves. You are never counted.
    """
    planned = int(planned_a)
    if not enabled:
        return planned, 0, "Flexible reserve off. Full attack lock."

    pairs: list[tuple[str, int]] = []
    for item in opponent_wallets or []:
        if isinstance(item, (tuple, list)) and len(item) == 2:
            pairs.append((str(item[0]), int(item[1])))
        else:
            pairs.append(("", int(item)))
    if not enough_data or len(pairs) < 2:
        return planned, 0, "Not enough logged sales yet to trust opponent money. Full attack lock."

    pairs.sort(key=lambda x: x[1], reverse=True)
    richest_name, richest = pairs[0]
    second_name, second = pairs[1]
    others = len(pairs) - 1
    rich_n = sum(1 for _, w in pairs if w >= SETTINGS["rich_attack_wallet"])
    whale = SETTINGS["whale_attack_wallet"]
    floor = SETTINGS["attack_reserve_floor"]
    cap = SETTINGS["flexible_release_cap"]
    who = f"{richest_name} " if richest_name else ""
    second_who = f"{second_name} " if second_name else ""

    if richest >= whale or rich_n >= 2:
        return planned, 0, (
            f"Richest rival {who}can bring {richest} into attack. "
            f"{others} other opponents besides them (you are not counted). "
            f"{rich_n} rival(s) at {SETTINGS['rich_attack_wallet']}+. Keep {planned}."
        )
    if rich_n == 1 and second >= 100:
        return planned, 0, (
            f"Richest rival {who}at {richest}, then {second_who}at {second}. "
            f"{others} other opponents besides the leader. Keep {planned}."
        )

    target = max(floor, min(planned, second + 180))
    reserve = min(planned, max(target, planned - cap))
    released = max(0, planned - reserve)
    if released <= 0:
        return planned, 0, f"Room looks poor but floor holds at {planned}."
    return reserve, released, (
        f"A reserve {planned} -> {reserve} (+{released} live now). "
        f"Richest rival {who}at {richest}, then {second_who}at {second}. "
        f"{others} other opponents besides them (you are not counted)."
    )


def enough_data_for_flex(purchases: list[dict], current_role: str, n_managers: int = 8) -> bool:
    if current_role in ("C", "A"):
        return True
    p_sold = sum(1 for p in purchases if p.get("role") == "P")
    d_sold = sum(1 for p in purchases if p.get("role") == "D")
    return p_sold >= max(16, n_managers * 2) and d_sold >= n_managers * 4


def required_attack_reserve(
    roster_counts: dict[str, int],
    spent_by_role: dict[str, int] | None = None,
    planned_a: int | None = None,
) -> int:
    """
    Before the attacker phase, protect the planned attacker budget.
    Once you own an attacker, only keep 1 credit per remaining A slot.
    """
    planned = SETTINGS["position_budgets"]["A"] if planned_a is None else int(planned_a)
    bought_attackers = roster_counts.get("A", 0)
    if bought_attackers == 0:
        return planned
    remaining_attack_slots = max(0, SETTINGS["roster"]["A"] - bought_attackers)
    return remaining_attack_slots * SETTINGS["min_bid"]


def live_max_components(
    current_budget: int,
    roster_counts: dict[str, int],
    spent_by_role: dict[str, int],
    player_role: str,
    player_hard_max: int,
    attack_reserve: int | None = None,
    role_budget: int | None = None,
) -> dict[str, int]:
    """Player / legal / phase / reserve caps and the Live Max (their min)."""
    min_bid = SETTINGS["min_bid"]
    zeros = {"player": 0, "legal": 0, "phase": 0, "reserve": 0, "live": 0}
    if empty_slots(roster_counts, player_role) <= 0:
        return zeros

    counts_after = dict(roster_counts)
    counts_after[player_role] = counts_after.get(player_role, 0) + 1
    min_finish_after = minimum_cost_to_finish(counts_after)
    legal = max(0, int(current_budget) - min_finish_after)

    if player_role != "A":
        reserve_lock = (
            SETTINGS["position_budgets"]["A"]
            if attack_reserve is None
            else int(attack_reserve)
        )
        extra_attack = max(0, reserve_lock - empty_slots(counts_after, "A") * min_bid)
    else:
        extra_attack = 0
    reserve = max(0, int(current_budget) - min_finish_after - extra_attack)
    phase = (
        role_leftover_max(player_role, roster_counts, spent_by_role, int(role_budget))
        if role_budget is not None
        else legal
    )
    player = max(0, int(player_hard_max))
    live = max(0, min(player, legal, phase, reserve))
    return {
        "player": player,
        "legal": legal,
        "phase": phase,
        "reserve": reserve,
        "live": live,
    }


def live_max_bid(
    current_budget: int,
    roster_counts: dict[str, int],
    spent_by_role: dict[str, int],
    player_role: str,
    player_hard_max: int,
    attack_reserve: int | None = None,
    role_budget: int | None = None,
) -> int:
    """
    Maximum bid RIGHT NOW without making the future roster impossible.

    For P/D/C: protect attack reserve + min-finish + role leftover.
    For A: min-finish only (attack money is meant to be spent).
    """
    return live_max_components(
        current_budget,
        roster_counts,
        spent_by_role,
        player_role,
        player_hard_max,
        attack_reserve=attack_reserve,
        role_budget=role_budget,
    )["live"]


def next_bid_status(hammer: int, live: int) -> tuple[str, str]:
    bid = int(hammer)
    cap = int(live)
    if bid <= 0:
        return "neutral", "Enter a price."
    if bid > cap:
        return "red", f"WALK AWAY · {bid} is above Live Max {cap}."
    if bid == cap:
        return "yellow", f"LAST SAFE BID · {bid} = Live Max."
    return "green", f"SAFE · headroom {cap - bid} to Live Max {cap}."


def cash_checkpoints(
    credits: int,
    current_role: str,
    budgets: dict[str, int],
) -> list[dict]:
    """Traffic lights vs our plan, not Sky's 25/45/115/315."""
    start = SETTINGS["starting_budget"]
    slack = SETTINGS["checkpoint_yellow_slack"]
    after_p = start - int(budgets["P"])
    after_d = after_p - int(budgets["D"])
    into_a = int(SETTINGS["att_floor_green"])
    idx = AUCTION_ORDER.index(current_role) if current_role in AUCTION_ORDER else 0
    specs = [
        ("After P", after_p, after_p - slack["P"], idx >= 0),
        ("After D", after_d, after_d - slack["D"], idx >= 1),
        ("Into A", into_a, int(SETTINGS["att_floor_yellow"]), idx >= 2),
    ]
    out = []
    for label, green_at, yellow_at, active in specs:
        if not active:
            tone = "neutral"
        elif credits >= green_at:
            tone = "green"
        elif credits >= yellow_at:
            tone = "yellow"
        else:
            tone = "red"
        out.append({"label": label, "target": green_at, "tone": tone, "active": active})
    return out


def role_inflation(purchases: list[dict], catalog: pd.DataFrame, role: str) -> float | None:
    if catalog is None or catalog.empty or "Id" not in catalog.columns:
        return None
    by_id = catalog.set_index("Id")
    actual = 0.0
    expected = 0.0
    n = 0
    for rec in purchases:
        if rec.get("role") != role:
            continue
        try:
            pid = int(rec["id"])
            price = float(rec.get("price") or 0)
        except (KeyError, TypeError, ValueError):
            continue
        if pid not in by_id.index:
            continue
        hit = by_id.loc[pid]
        if isinstance(hit, pd.DataFrame):
            hit = hit.iloc[0]
        anchor = hit.get("FVMp_500")
        if pd.isna(anchor):
            continue
        actual += price
        expected += float(anchor)
        n += 1
    if n == 0 or expected <= 0:
        return None
    return actual / expected


def competitors_who_can_outbid(
    books: dict,
    managers: list[str],
    me_name: str,
    role: str,
    current_bid: int,
) -> list[str]:
    names = []
    for name in managers:
        if name == me_name:
            continue
        book = books.get(name)
        if not book or empty_slots(book["counts"], role) <= 0:
            continue
        if max_theoretical_bid(book["credits"], book["counts"]) > int(current_bid):
            names.append(name)
    return names


def att_war_stats(books: dict, managers: list[str], me_name: str) -> dict:
    free: dict[str, int] = {}
    for name in managers:
        book = books[name]
        slots = empty_slots(book["counts"], "A")
        free[name] = max(0, int(book["credits"]) - slots * SETTINGS["min_bid"])
    total = sum(free.values())
    mine = free.get(me_name, 0)
    share = (mine / total) if total else 0.0
    ranked = sorted(free.values(), reverse=True)
    rank = ranked.index(mine) + 1 if mine in ranked else len(managers)
    return {
        "free": mine,
        "league_free": total,
        "share": share,
        "neutral": 1.0 / max(1, len(managers)),
        "rank": rank,
        "n": len(managers),
        "loaded": sum(1 for v in free.values() if v >= SETTINGS["att_floor_green"]),
    }


# -------------------------------------------------------------------
# REPORTING
# -------------------------------------------------------------------

def make_top_targets_text(analysis: pd.DataFrame) -> str:
    lines = []
    lines.append("FANTACALCIO 2026/27 — 8 managers, 500 credits")
    lines.append("Strategy: unique D + one C star + one A star. Budgets P22 / D65 / C90 / A323.")
    lines.append("Rank = FotMob production scored with THIS league's bonus/malus.")
    lines.append("Gol +3, assist +1, CS +2, GA -1, Y -0.5, R -1, pen saved +3.")
    lines.append("")
    lines.append(
        "FVMp = market anchor; Q = FotMob quality 0-100; "
        "Target = price I want; MAX = personal ceiling."
    )
    lines.append("")

    for role in ["P", "D", "C", "A"]:
        lines.append(f"=== {ROLE_NAMES[role].upper()} ===")
        role_df = analysis[analysis["R"] == role].head(20)
        for _, r in role_df.iterrows():
            flag = ""
            band = league_band(r.get("league"), r.get("league_id"))
            if band == "top":
                flag = " NEW"
            elif band == "mid":
                flag = " NEW*"
            elif band == "lower":
                flag = " LWR"
            extra = str(r.get("Extra_Info") or "").lower()
            if any(x in extra for x in (
                "cruciate", "broken ankle", "october", "november", "december",
                "md10", "md11", "md7",
            )):
                flag += " OUT"
            elif "doubt" in extra:
                flag += " FIT?"
            if "exit:" in extra:
                flag += " EXIT"
            rating = r.get("rating")
            rating_s = f"{float(rating):4.2f}" if pd.notna(rating) else "  n/a"
            q = r.get("Quality_Score")
            q_s = f"{float(q):5.1f}" if pd.notna(q) else "  n/a"
            goals = int(_num(r.get("goals")))
            assists = int(_num(r.get("assists")))
            bonus = _num(r.get("Fanta_Bonus"))
            unique = " UNIQUE" if bool(r.get("Unique_Bonus")) else ""
            if r["R"] == "P":
                prod = (
                    f"{int(_num(r.get('clean_sheets'))):>2}cs "
                    f"{int(_num(r.get('goals_conceded'))):>2}ga"
                )
            else:
                prod = f"{goals:>2}g {assists:>2}a"
            lines.append(
                f"{int(r['Role_Rank']):>2}. {r['Nome']:<22} "
                f"{r['Squadra']:<11} "
                f"Q {q_s} FM {rating_s} {prod} "
                f"b{bonus:>5.1f} | "
                f"FVMp {r['FVMp_500']:>5.1f} | "
                f"tgt {int(r['Target_Price']):>3} MAX {int(r['Hard_Max']):>3} | "
                f"{r['Tier']}{flag}{unique}"
            )
        lines.append("")
    return "\n".join(lines)


def print_budget_plan():
    b = SETTINGS["position_budgets"]
    print("\nRecommended budget envelope")
    print("---------------------------")
    for role in ["P", "D", "C", "A"]:
        pct = b[role] / SETTINGS["starting_budget"] * 100
        print(f"{role} {ROLE_NAMES[role]:<12}: {b[role]:>3} credits ({pct:>4.1f}%)")
    print(f"TOTAL: {sum(b.values())} credits")
    print("\nRule: every credit saved in P/D/C goes to attack; do not automatically spend it later.")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "xlsx",
        type=Path,
        nargs="?",
        default=Path("Quotazioni_Fantacalcio_Stagione_2026_27.xlsx"),
        help="Path to official Fantacalcio Excel list",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=Path("output"),
        help="Directory for generated reports",
    )
    parser.add_argument(
        "--fotmob",
        type=Path,
        default=Path("data/fotmob_stats.csv"),
        help="CSV produced by fotmob_scraper.py",
    )
    args = parser.parse_args()

    args.output_dir.mkdir(parents=True, exist_ok=True)

    players = load_players(args.xlsx)
    fotmob = load_fotmob(args.fotmob)
    if fotmob is None:
        print(f"No FotMob file at {args.fotmob} — ranking will fall back to FVM only.")
        print("Run: python fotmob_scraper.py")
    else:
        print(f"Loaded FotMob stats for {fotmob['fotmob_id'].notna().sum()} players.")
    analysis = calculate_analysis(players, fotmob)

    csv_path = args.output_dir / "player_analysis.csv"
    xlsx_path = args.output_dir / "player_analysis.xlsx"
    txt_path = args.output_dir / "top_targets.txt"

    analysis.to_csv(csv_path, index=False)
    analysis.to_excel(xlsx_path, index=False)
    txt_path.write_text(make_top_targets_text(analysis), encoding="utf-8")

    print_budget_plan()
    print(f"\nCreated:\n- {csv_path}\n- {xlsx_path}\n- {txt_path}")

    print("\nExample live-budget test")
    print("------------------------")
    example_counts = {"P": 0, "D": 0, "C": 0, "A": 0}
    example_spent = {"P": 0, "D": 0, "C": 0, "A": 0}
    print(
        "With 500 credits at the very start, a pre-attack purchase is "
        "also restricted by the 323-credit attack reserve."
    )


if __name__ == "__main__":
    main()
