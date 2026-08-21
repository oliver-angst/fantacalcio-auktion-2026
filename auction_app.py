#!/usr/bin/env python3
"""
Live Fantacalcio auction board.

    streamlit run auction_app.py

Reads output/player_analysis.csv (frozen prices). Purchases are saved to
data/auction_state.json so a refresh does not wipe the night.
"""

from __future__ import annotations

import base64
import json
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd
import streamlit as st
import streamlit.components.v1 as components

from fantacalcio_auction_analyzer import (
    SETTINGS,
    ROLE_NAMES,
    attack_wallet,
    c_star_still_available,
    effective_position_budgets,
    empty_slots,
    enough_data_for_flex,
    flexible_attack_reserve,
    is_c_star,
    is_plan_b_player,
    live_max_bid,
    max_theoretical_bid,
    minimum_cost_to_finish,
    player_outlook,
    role_leftover_max,
    squad_outlook,
)

ROOT = Path(__file__).resolve().parent
STATE_PATH = ROOT / "data" / "auction_state.json"
SNAPSHOT_DIR = ROOT / "data" / "auction_snapshots"
CHECKPOINT_EVERY = 5
ROSTER = SETTINGS["roster"]
STARTING = SETTINGS["starting_budget"]
MIN_BID = SETTINGS["min_bid"]
ROLES = ["P", "D", "C", "A"]


def default_state() -> dict:
    managers = [
        "Oliver",
        "Gaetano",
        "Samuele",
        "Manuel",
        "Gianluca",
        "Danilo",
        "Lorenzo",
        "Amato",
    ]
    return {
        "me": "Oliver",
        "managers": managers,
        "current_role": "P",
        "flexible_reserve": True,
        "purchases": [],
    }


def load_state() -> dict:
    state = default_state()
    if STATE_PATH.exists():
        try:
            raw = json.loads(STATE_PATH.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                state.update(raw)
        except (json.JSONDecodeError, OSError):
            pass
    if not state.get("managers"):
        state["managers"] = default_state()["managers"]
    if state.get("me") not in state["managers"]:
        state["me"] = state["managers"][0]
    if state.get("current_role") not in ROLES:
        state["current_role"] = "P"
    state["purchases"] = list(state.get("purchases") or [])
    return state


def save_state(state: dict) -> None:
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(STATE_PATH)


def state_json(state: dict) -> str:
    return json.dumps(state, indent=2, ensure_ascii=False)


def write_checkpoint(state: dict) -> Path | None:
    n = len(state.get("purchases") or [])
    if n <= 0 or n % CHECKPOINT_EVERY != 0:
        return None
    SNAPSHOT_DIR.mkdir(parents=True, exist_ok=True)
    payload = state_json(state)
    path = SNAPSHOT_DIR / f"after_{n}.json"
    path.write_text(payload, encoding="utf-8")
    (SNAPSHOT_DIR / "latest.json").write_text(payload, encoding="utf-8")
    return path


def trigger_json_download(payload: str, filename: str) -> None:
    b64 = base64.b64encode(payload.encode("utf-8")).decode("ascii")
    components.html(
        f"""
        <script>
        const a = document.createElement('a');
        a.href = 'data:application/json;base64,{b64}';
        a.download = {filename!r};
        document.body.appendChild(a);
        a.click();
        a.remove();
        </script>
        """,
        height=0,
    )


def render_checkpoint_banner(state: dict) -> None:
    n = int(st.session_state.get("_checkpoint_n") or 0)
    if n <= 0 or st.session_state.get("_checkpoint_acked") == n:
        return
    payload = state_json(state)
    fname = f"auction_state_{n}.json"
    st.warning(
        f"Checkpoint after **{n}** sales. A copy was written locally and a download "
        "should start. If the browser blocked it, use the button."
    )
    st.download_button(
        f"Download checkpoint ({n} sales)",
        data=payload,
        file_name=fname,
        mime="application/json",
        use_container_width=True,
        key=f"checkpoint_dl_{n}",
    )
    if st.button("Got it — hide this", use_container_width=True, key=f"checkpoint_ack_{n}"):
        st.session_state._checkpoint_acked = n
        st.rerun()
    if st.session_state.get("_checkpoint_dl_fired") != n:
        trigger_json_download(payload, fname)
        st.session_state._checkpoint_dl_fired = n


def mark_checkpoint(state: dict) -> None:
    n = len(state.get("purchases") or [])
    if n <= 0 or n % CHECKPOINT_EVERY != 0:
        return
    write_checkpoint(state)
    st.session_state._checkpoint_n = n
    st.session_state._checkpoint_acked = None
    st.session_state._checkpoint_dl_fired = None


@st.cache_data(show_spinner=False)
def load_catalog() -> pd.DataFrame:
    for path in (ROOT / "output" / "player_analysis.csv", ROOT / "player_analysis.csv"):
        if path.exists():
            df = pd.read_csv(path)
            df["Unique_Bonus"] = (
                df.get("Unique_Bonus", False).astype(str).str.lower().isin(["true", "1", "yes"])
            )
            df["Id"] = pd.to_numeric(df["Id"], errors="coerce")
            df = df.dropna(subset=["Id"])
            df["Id"] = df["Id"].astype(int)
            return df
    return pd.DataFrame()


def sold_ids(purchases: list[dict]) -> set[int]:
    out = set()
    for rec in purchases:
        try:
            out.add(int(rec["id"]))
        except (KeyError, TypeError, ValueError):
            continue
    return out


def manager_books(purchases: list[dict], managers: list[str], catalog: pd.DataFrame) -> dict[str, dict]:
    books = {}
    by_id = catalog.set_index("Id") if len(catalog) and "Id" in catalog.columns else None
    for name in managers:
        counts = {r: 0 for r in ROLES}
        spent = {r: 0 for r in ROLES}
        squad = []
        outlooks = []
        total = 0
        owns_unique_d = False
        owns_c_star = False
        for rec in purchases:
            if rec.get("buyer") != name:
                continue
            role = rec.get("role")
            price = int(rec.get("price") or 0)
            if role not in counts:
                continue
            counts[role] += 1
            spent[role] += price
            total += price
            pid = rec.get("id")
            unique = False
            ol = player_outlook(None)
            hit = None
            try:
                pid = int(pid)
            except (TypeError, ValueError):
                pid = None
            if by_id is not None and pid is not None and pid in by_id.index:
                unique = bool(by_id.loc[pid, "Unique_Bonus"]) if "Unique_Bonus" in by_id.columns else False
                hit = by_id.loc[pid]
                if isinstance(hit, pd.DataFrame):
                    hit = hit.iloc[0]
                ol = player_outlook(hit)
            if role == "D" and unique:
                owns_unique_d = True
            if hit is not None and is_c_star(hit):
                owns_c_star = True
            rec = dict(rec)
            rec.update(ol)
            squad.append(rec)
            outlooks.append(ol)
        books[name] = {
            "counts": counts,
            "spent": spent,
            "credits": STARTING - total,
            "total": total,
            "squad": squad,
            "owns_unique_d": owns_unique_d,
            "owns_c_star": owns_c_star,
            "rating": squad_outlook(squad, counts),
        }
    return books


def demand_line(books: dict, managers: list[str], role: str) -> str:
    owned = [books[n]["counts"].get(role, 0) for n in managers]
    zero = sum(1 for c in owned if c == 0)
    one = sum(1 for c in owned if c == 1)
    contenders = []
    for n in managers:
        b = books[n]
        if empty_slots(b["counts"], role) <= 0:
            continue
        contenders.append((n, max_theoretical_bid(b["credits"], b["counts"])))
    contenders.sort(key=lambda x: x[1], reverse=True)
    bits = [
        f"{zero} manager{'s' if zero != 1 else ''} still have 0 {role}",
        f"{one} have 1",
    ]
    if contenders:
        who, spend = contenders[0]
        bits.append(f"richest leftover is {who} {spend}")
    return " · ".join(bits)


def log_sale(state: dict, row: pd.Series, buyer: str, price: int, books: dict) -> str | None:
    role = str(row["R"])
    buyer_book = books[buyer]
    if empty_slots(buyer_book["counts"], role) <= 0:
        return f"{buyer} has no {ROLE_NAMES[role]} slot left."
    if int(price) > buyer_book["credits"]:
        return f"{buyer} only has {buyer_book['credits']} credits."
    state["purchases"].append(
        {
            "id": int(row["Id"]),
            "nome": str(row["Nome"]),
            "squadra": str(row["Squadra"]),
            "role": role,
            "buyer": buyer,
            "price": int(price),
            "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }
    )
    save_state(state)
    mark_checkpoint(state)
    return None


def unique_d_still_available(catalog: pd.DataFrame, purchases: list[dict]) -> bool:
    gone = sold_ids(purchases)
    if catalog.empty:
        return False
    mask = catalog["R"].eq("D") & catalog["Unique_Bonus"] & ~catalog["Id"].isin(gone)
    return bool(mask.any())


def live_for_row(
    row: pd.Series,
    credits: int,
    counts: dict[str, int],
    spent: dict[str, int],
    attack_reserve: int,
    role_budgets: dict[str, int],
) -> int:
    role = str(row["R"])
    hard = int(row["Hard_Max"]) if pd.notna(row.get("Hard_Max")) else 1
    return live_max_bid(
        credits,
        counts,
        spent,
        role,
        hard,
        attack_reserve=attack_reserve,
        role_budget=role_budgets.get(role),
    )


def bid_tone(bid: int, target: int, hard: int, live: int, credits: int, counts: dict, role: str) -> tuple[str, str]:
    after = dict(counts)
    after[role] = after.get(role, 0) + 1
    bare = credits - minimum_cost_to_finish(after)
    if bid <= 0:
        return "neutral", "Enter a price."
    if empty_slots(counts, role) <= 0:
        return "darkred", "No roster slot left in this role."
    if bid > bare:
        return "darkred", "This bid makes finishing the roster impossible."
    if bid > live:
        return "red", "STOP. Above Live Max — eats attack money or the role leftover."
    if bid > hard:
        return "red", "Above your Hard Max. Only if you are changing the plan."
    if bid > target:
        return "yellow", "Above Target, still inside Live Max. Contingency."
    return "green", "At or under Target. Safe vs the plan."


def tone_color(tone: str) -> str:
    return {
        "green": "#1f9d55",
        "yellow": "#c98900",
        "red": "#d64545",
        "darkred": "#7a1212",
        "neutral": "#6b7280",
    }.get(tone, "#6b7280")


def roster_label(counts: dict[str, int]) -> str:
    return " | ".join(f"{r} {counts.get(r, 0)}/{ROSTER[r]}" for r in ROLES)


def render_squad(book: dict, budgets: dict[str, int] | None = None) -> None:
    rating = book.get("rating") or {}
    if rating:
        st.markdown(
            f"**3-4-3 XI exp {rating['exp']}** · boom {rating['ceiling']} · "
            f"bust {rating['floor']} · season ±{rating['std']}  \n"
            f"<span style='opacity:0.7'>Paid-weighted {rating.get('paid_exp', rating['exp'])} · "
            f"bought mean {rating.get('bought_exp', rating['exp'])} (n={rating['n_owned']}) · "
            f"game ±{rating.get('game_std', rating['std'])}. "
            f"XI is 1-3-4-3 by Exp; empty XI slots at 5.70. "
            f"Season ± is roster uncertainty (same-club XI ×1.15). "
            f"Boom/bust = hot vs off game.</span>",
            unsafe_allow_html=True,
        )
    for r in ROLES:
        spent = book["spent"][r]
        line = f"**{ROLE_NAMES[r]}** · {book['counts'][r]}/{ROSTER[r]} · spent {spent}"
        if budgets is not None:
            var = spent - budgets[r]
            line += f" / {budgets[r]} ({'+' if var > 0 else ''}{var})"
        st.markdown(line)
        rows = [p for p in book["squad"] if p.get("role") == r]
        if rows:
            view = pd.DataFrame(rows)
            keep = [
                c for c in (
                    "nome", "squadra", "price", "exp", "std", "season_std",
                    "ceiling", "floor", "label",
                ) if c in view.columns
            ]
            st.dataframe(
                view[keep].rename(
                    columns={
                        "nome": "Player",
                        "squadra": "Club",
                        "price": "Paid",
                        "exp": "Exp",
                        "std": "Game ±",
                        "season_std": "Season ±",
                        "ceiling": "Boom",
                        "floor": "Bust",
                        "label": "Var",
                    }
                ),
                hide_index=True,
                use_container_width=True,
            )
        else:
            st.caption("Empty")


def main() -> None:
    st.set_page_config(page_title="Fantacalcio live board", layout="wide")
    if "auction" not in st.session_state:
        st.session_state.auction = load_state()
    state = st.session_state.auction
    placeholders = {
        "Me", "Rival 1", "Rival 2", "Rival 3", "Rival 4", "Rival 5", "Rival 6", "Rival 7",
    }
    if not state.get("purchases") and placeholders.intersection(state.get("managers") or []):
        fresh = default_state()
        state["me"] = fresh["me"]
        state["managers"] = list(fresh["managers"])
        save_state(state)
        for i in range(8):
            st.session_state.pop(f"mgr_{i}", None)
    catalog = load_catalog()
    if catalog.empty:
        st.error("No player_analysis.csv. Run: python fantacalcio_auction_analyzer.py")
        return

    with st.sidebar:
        st.header("Auction")
        role = st.radio(
            "Current role",
            ROLES,
            index=ROLES.index(state["current_role"]),
            format_func=lambda r: ROLE_NAMES[r],
            horizontal=True,
        )
        if role != state["current_role"]:
            state["current_role"] = role
            save_state(state)

        flex = st.toggle(
            "Flexible A reserve",
            value=bool(state.get("flexible_reserve", True)),
            help="If rivals are too poor to contest attack, release some of the 323 lock. Never below 260.",
        )
        if flex != state.get("flexible_reserve"):
            state["flexible_reserve"] = flex
            save_state(state)

        st.subheader("Managers")
        me = st.selectbox("I am", state["managers"], index=max(0, state["managers"].index(state["me"]) if state["me"] in state["managers"] else 0))
        if me != state["me"]:
            state["me"] = me
            save_state(state)
        new_names = []
        for i, name in enumerate(state["managers"]):
            new_names.append(st.text_input(f"Manager {i + 1}", value=name, key=f"mgr_{i}"))
        if new_names != state["managers"] and all(n.strip() for n in new_names) and len(set(new_names)) == 8:
            remap = dict(zip(state["managers"], new_names))
            state["me"] = remap.get(state["me"], new_names[0])
            for rec in state["purchases"]:
                rec["buyer"] = remap.get(rec.get("buyer"), rec.get("buyer"))
            state["managers"] = new_names
            save_state(state)

        st.divider()
        st.caption(
            f"Every sale writes data/auction_state.json. Every {CHECKPOINT_EVERY} sales "
            "also writes data/auction_snapshots/ and tries to download a backup. "
            "Cloud still sleeps — keep those files."
        )
        st.download_button(
            "Download auction state",
            data=state_json(state),
            file_name="auction_state.json",
            mime="application/json",
            use_container_width=True,
        )
        uploaded = st.file_uploader("Restore auction state", type=["json"])
        if uploaded is not None:
            raw = uploaded.getvalue()
            if st.session_state.get("_restore_bytes") != raw:
                st.session_state._restore_bytes = raw
                try:
                    restored = json.loads(raw.decode("utf-8"))
                    if isinstance(restored, dict) and "managers" in restored:
                        st.session_state.auction = {**default_state(), **restored}
                        save_state(st.session_state.auction)
                        st.rerun()
                    else:
                        st.error("That file is not valid auction state.")
                except (json.JSONDecodeError, UnicodeDecodeError):
                    st.error("That file is not valid auction state.")
        if st.button("Undo last sale", use_container_width=True, disabled=not state["purchases"]):
            state["purchases"].pop()
            save_state(state)
            n = len(state["purchases"])
            if st.session_state.get("_checkpoint_n") and n < int(st.session_state["_checkpoint_n"]):
                st.session_state._checkpoint_n = n - (n % CHECKPOINT_EVERY)
                st.session_state._checkpoint_acked = st.session_state._checkpoint_n or None
            st.rerun()
        if not st.session_state.get("_confirm_reset"):
            if st.button("Reset auction", use_container_width=True):
                st.session_state._confirm_reset = True
                st.rerun()
        else:
            st.error("This wipes every logged sale.")
            c_yes, c_no = st.columns(2)
            if c_yes.button("Really reset", use_container_width=True):
                state["purchases"] = []
                save_state(state)
                st.session_state._confirm_reset = False
                st.session_state._checkpoint_n = 0
                st.session_state._checkpoint_acked = None
                st.session_state._checkpoint_dl_fired = None
                st.rerun()
            if c_no.button("Cancel", use_container_width=True):
                st.session_state._confirm_reset = False
                st.rerun()

    purchases = state["purchases"]
    render_checkpoint_banner(state)
    books = manager_books(purchases, state["managers"], catalog)
    me_name = state["me"]
    mine = books[me_name]
    unique_left = unique_d_still_available(catalog, purchases)
    gone = sold_ids(purchases)
    c_star_left = c_star_still_available(catalog, gone)
    budgets = effective_position_budgets(
        mine["owns_unique_d"],
        unique_left,
        mine["owns_c_star"],
        c_star_left,
        spent_d=mine["spent"]["D"],
        spent_c=mine["spent"]["C"],
    )
    opp_wallets = [
        (n, attack_wallet(books[n]["credits"], books[n]["counts"]))
        for n in state["managers"]
        if n != me_name
    ]
    enough = enough_data_for_flex(purchases, state["current_role"])
    attack_res, released, flex_note = flexible_attack_reserve(
        budgets["A"],
        opp_wallets,
        bool(state.get("flexible_reserve")),
        enough,
    )
    if mine["counts"]["A"] > 0:
        attack_res = empty_slots(mine["counts"], "A") * MIN_BID
        released = 0
        flex_note = "Attack round started — reserve is remaining A slots at 1 credit."

    role_left = role_leftover_max(
        state["current_role"], mine["counts"], mine["spent"], budgets[state["current_role"]]
    )
    min_finish = minimum_cost_to_finish(mine["counts"])

    sold = sold_ids(purchases)
    available = catalog[~catalog["Id"].isin(sold)].copy()

    st.markdown("## Live board")
    c1, c2, c3, c4, c5 = st.columns(5)
    c1.metric("Credits left", mine["credits"])
    c2.metric("Roster", roster_label(mine["counts"]))
    c3.metric("Attack reserve", attack_res, delta=f"-{released} released" if released else None)
    c4.metric(f"{ROLE_NAMES[state['current_role']]} leftover", role_left)
    c5.metric("Min to finish", min_finish)
    st.caption(flex_note)
    st.caption(demand_line(books, state["managers"], state["current_role"]))
    if not unique_left and not mine["owns_unique_d"]:
        st.info(
            f"Unique D is gone. Your D envelope is {budgets['D']}, attack plan {budgets['A']}. "
            "Do not invent a second Dimarco."
        )
    if not c_star_left and not mine["owns_c_star"]:
        st.info(
            f"C-star is gone (Hard Max {SETTINGS['c_star_hard_max']}+). "
            f"Your C envelope is {budgets['C']}, attack plan {budgets['A']}. "
            "Do not invent a second midfield star."
        )

    left, right = st.columns((0.42, 0.58))
    with right:
        query = st.text_input("Search", placeholder="Name or club — empty = current role")
        table = available
        if query.strip():
            q = query.strip().lower()
            table = available[
                available["Nome"].astype(str).str.lower().str.contains(q, na=False)
                | available["Squadra"].astype(str).str.lower().str.contains(q, na=False)
            ]
        else:
            table = available[available["R"] == state["current_role"]]
        table = table.sort_values(["R", "Role_Rank"])

        show = table.head(40).copy().reset_index(drop=True)
        if len(show):
            show["Live"] = [
                live_for_row(r, mine["credits"], mine["counts"], mine["spent"], attack_res, budgets)
                for _, r in show.iterrows()
            ]
            outlooks = [player_outlook(r) for _, r in show.iterrows()]
            show["Exp"] = [o["exp"] for o in outlooks]
            show["Game ±"] = [o["std"] for o in outlooks]
            show["Season ±"] = [o["season_std"] for o in outlooks]
            show["Boom"] = [o["ceiling"] for o in outlooks]
            show["Bust"] = [o["floor"] for o in outlooks]
        else:
            show["Live"] = []
            show["Exp"] = []
            show["Game ±"] = []
            show["Season ±"] = []
            show["Boom"] = []
            show["Bust"] = []

        display = show[
            [
                "Role_Rank", "Nome", "Squadra", "R", "Tier",
                "FVMp_500", "Target_Price", "Hard_Max", "Live",
                "Exp", "Game ±", "Season ±", "Boom", "Bust",
                "Fanta_Bonus", "Scout_Note",
            ]
        ].rename(
            columns={
                "Role_Rank": "Rk",
                "FVMp_500": "FVMp",
                "Target_Price": "Tgt",
                "Hard_Max": "Max",
                "Fanta_Bonus": "Bonus",
                "Scout_Note": "Note",
            }
        )
        st.caption("Click a row to put him on the clock. Search above if he is not in this list.")
        event = st.dataframe(
            display,
            hide_index=True,
            use_container_width=True,
            height=420,
            on_select="rerun",
            selection_mode="single-row",
            key=f"clock_table_{state['current_role']}_{query.strip().lower()}",
        )
        sel_rows = list(getattr(getattr(event, "selection", None), "rows", []) or [])
        if sel_rows and len(show):
            st.session_state.picked_id = int(show.iloc[int(sel_rows[0])]["Id"])

        picked_id = st.session_state.get("picked_id")
        if picked_id is not None and int(picked_id) not in set(available["Id"].astype(int)):
            picked_id = None
            st.session_state.picked_id = None

    with left:
        if picked_id is None:
            st.subheader("Pick a player")
            st.write("Click a player in the list, or search if he is not in the top 40.")
        else:
            row = catalog.loc[catalog["Id"] == picked_id].iloc[0]
            role = str(row["R"])
            target = int(row["Target_Price"])
            hard = int(row["Hard_Max"])
            live = live_for_row(row, mine["credits"], mine["counts"], mine["spent"], attack_res, budgets)
            live_tone = "green"
            if live < target:
                live_tone = "red"
            elif live < hard:
                live_tone = "yellow"
            st.markdown(f"### {row['Nome']}")
            st.caption(
                f"{row['Squadra']} · {ROLE_NAMES.get(role, role)} · {row.get('Tier', '')}"
                + (" · UNIQUE" if bool(row.get('Unique_Bonus')) else "")
            )
            st.markdown(
                f"<div style='font-size:72px;font-weight:700;line-height:1;color:{tone_color(live_tone)}'>{live}</div>"
                "<div style='opacity:0.7;margin-bottom:8px'>LIVE MAX</div>",
                unsafe_allow_html=True,
            )
            ol = player_outlook(row)
            st.markdown(
                f"**Exp {ol['exp']}** · boom {ol['ceiling']} · bust {ol['floor']} · "
                f"game ±{ol['std']} · season ±{ol['season_std']} ({ol['label']})"
            )
            m1, m2, m3 = st.columns(3)
            m1.metric("Target", target)
            m2.metric("Hard Max", hard)
            m3.metric("FVMp", int(row["FVMp_500"]) if pd.notna(row.get("FVMp_500")) else "—")
            note = str(row.get("Scout_Note") or "")
            if note:
                st.write(note)

            if is_plan_b_player(row):
                hyp_gone = gone | {int(row["Id"])}
                hyp_unique = bool(
                    (
                        catalog["R"].eq("D")
                        & catalog["Unique_Bonus"]
                        & ~catalog["Id"].isin(hyp_gone)
                    ).any()
                )
                hyp_budgets = effective_position_budgets(
                    mine["owns_unique_d"],
                    bool(hyp_unique),
                    mine["owns_c_star"],
                    c_star_still_available(catalog, hyp_gone),
                    spent_d=mine["spent"]["D"],
                    spent_c=mine["spent"]["C"],
                )
                hyp_attack, _, _ = flexible_attack_reserve(
                    hyp_budgets["A"],
                    opp_wallets,
                    bool(state.get("flexible_reserve")),
                    enough,
                )
                if mine["counts"]["A"] > 0:
                    hyp_attack = empty_slots(mine["counts"], "A") * MIN_BID
                alts = available[
                    (available["R"] == role) & (available["Id"] != int(row["Id"]))
                ].sort_values("Role_Rank").head(3)
                st.markdown("**Plan B if he goes elsewhere** (Live Max with dump rules applied)")
                if len(alts):
                    for _, alt in alts.iterrows():
                        alt_live = live_for_row(
                            alt, mine["credits"], mine["counts"], mine["spent"],
                            hyp_attack, hyp_budgets,
                        )
                        st.caption(
                            f"{alt['Nome']} · {alt['Squadra']} · Live {alt_live} · "
                            f"tgt {int(alt['Target_Price'])} max {int(alt['Hard_Max'])}"
                        )
                else:
                    st.caption("No replacement left in this role.")

            default_price = max(MIN_BID, min(target, live) if live > 0 else target)
            price = st.number_input(
                "Hammer price",
                min_value=1,
                max_value=STARTING,
                value=int(default_price),
                step=1,
                key=f"price_{picked_id}",
            )
            buyer = st.selectbox(
                "Winner",
                state["managers"],
                index=state["managers"].index(me_name),
                key=f"buyer_{picked_id}",
            )
            tone, reason = bid_tone(
                int(price), target, hard, live, mine["credits"], mine["counts"], role
            )
            if buyer == me_name:
                st.markdown(
                    f"<div style='padding:10px 12px;border-radius:8px;background:{tone_color(tone)};color:white;font-weight:600'>"
                    f"{reason}</div>",
                    unsafe_allow_html=True,
                )
                st.caption(f"If you win at {int(price)}: {mine['credits'] - int(price)} credits left.")
            else:
                st.caption("Logging an opponent win — Live Max above is still yours.")

            if st.button("Log sale", type="primary", use_container_width=True):
                err = log_sale(state, row, buyer, int(price), books)
                if err:
                    st.error(err)
                else:
                    st.rerun()
            if st.button("Log at 1", use_container_width=True):
                err = log_sale(state, row, buyer, MIN_BID, books)
                if err:
                    st.error(err)
                else:
                    st.rerun()

    with st.expander(
        f"My squad · XI {mine['rating']['exp']} · boom {mine['rating']['ceiling']} · "
        f"bust {mine['rating']['floor']} · season ±{mine['rating']['std']}",
        expanded=False,
    ):
        render_squad(mine, budgets)

    with st.expander("Room", expanded=True):
        st.caption(
            "You plus 7 opponents. Need / Can spend are for the role on the radio. "
            "Can spend = max bid without failing to fill the roster. "
            "Highest A-wallet among the 7 is the attack price-setter; you are not counted."
        )
        live_role = state["current_role"]
        rows = []
        richest = ("", -1)
        for name in state["managers"]:
            b = books[name]
            need = empty_slots(b["counts"], live_role)
            can = max_theoretical_bid(b["credits"], b["counts"]) if need else 0
            if need and can > richest[1]:
                richest = (name, can)
            rows.append(
                {
                    "Manager": name + (" (you)" if name == me_name else ""),
                    "Credits": b["credits"],
                    "P": f"{b['counts']['P']}/{ROSTER['P']}",
                    "D": f"{b['counts']['D']}/{ROSTER['D']}",
                    "C": f"{b['counts']['C']}/{ROSTER['C']}",
                    "A": f"{b['counts']['A']}/{ROSTER['A']}",
                    "Need": f"{need} {live_role}",
                    "Can spend": can,
                    "Max bid now": max_theoretical_bid(b["credits"], b["counts"]),
                    "A wallet": attack_wallet(b["credits"], b["counts"]),
                    "XI Exp": b["rating"]["exp"],
                    "Season ±": b["rating"]["std"],
                    "Boom": b["rating"]["ceiling"],
                    "Bust": b["rating"]["floor"],
                }
            )
        st.dataframe(pd.DataFrame(rows), hide_index=True, use_container_width=True)
        extra = f"Richest Can spend in {live_role}: {richest[0]} {richest[1]}. " if richest[1] >= 0 else ""
        st.caption(extra + "A wallet = credits left after filling remaining P/D/C at 1. XI Exp is 3-4-3.")
        for name in state["managers"]:
            if name == me_name:
                continue
            b = books[name]
            with st.expander(
                f"{name} · XI {b['rating']['exp']} · {b['credits']} left · {roster_label(b['counts'])}",
                expanded=False,
            ):
                render_squad(b)

    with st.expander("Sale log", expanded=False):
        if purchases:
            log = pd.DataFrame(reversed(purchases))
            st.dataframe(
                log[["nome", "squadra", "role", "buyer", "price"]],
                hide_index=True,
                use_container_width=True,
            )
        else:
            st.caption("No sales yet.")


if __name__ == "__main__":
    main()
