#!/usr/bin/env python3
"""
Pull last-season FotMob stats for every player on the official Fantacalcio list.

FotMob does not publish a documented API. This script reads the same JSON
the public website already sends to a browser (search + Next.js `_next/data`
player/team pages). Be polite: one request at a time, short delay, local cache.

Usage:
    python fotmob_scraper.py
    python fotmob_scraper.py --xlsx "Quotazioni_Fantacalcio_Stagione_2026_27.xlsx"
    python fotmob_scraper.py --resume          # skip cached player pages
    python fotmob_scraper.py --match-only      # resolve IDs, do not fetch stats

Outputs:
    data/fotmob_stats.csv
    data/fotmob_unmatched.csv
    data/fotmob_cache/<id>.json
"""

from __future__ import annotations

import argparse
import functools
import gzip
import json
import re
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import pandas as pd

print = functools.partial(print, flush=True)

SERIE_A_LEAGUE_ID = 55
SLEEP_S = 0.32
UA = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36"
    ),
    "Accept-Encoding": "gzip",
    "Accept-Language": "en-US,en;q=0.9",
    "Referer": "https://www.fotmob.com/",
}

# Fantacalcio club names -> extra FotMob search aliases if the table name differs.
TEAM_ALIASES = {
    "Inter": ["Inter", "Internazionale", "Inter Milan"],
    "Milan": ["Milan", "AC Milan"],
    "Roma": ["Roma", "AS Roma"],
}


SPECIAL_LETTERS = str.maketrans(
    {
        "ø": "o",
        "Ø": "o",
        "æ": "ae",
        "Æ": "ae",
        "å": "a",
        "Å": "a",
        "ł": "l",
        "Ł": "l",
        "đ": "d",
        "Đ": "d",
        "ß": "ss",
        "œ": "oe",
        "Œ": "oe",
    }
)


def strip_accents(text: str) -> str:
    text = str(text or "").translate(SPECIAL_LETTERS)
    return "".join(
        ch for ch in unicodedata.normalize("NFKD", text) if not unicodedata.combining(ch)
    )


def norm_text(text: str) -> str:
    text = strip_accents(str(text or "")).lower()
    text = text.replace("'", "").replace("`", "")
    text = re.sub(r"[^a-z0-9]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def parse_fantacalcio_name(nome: str) -> tuple[str, str | None]:
    """
    'Martinez L.' -> ('martinez', 'l')
    'Milinkovic-Savic V.' -> ('milinkovic savic', 'v')
    'Dimarco' -> ('dimarco', None)
    """
    raw = str(nome or "").strip()
    initial = None
    m = re.match(r"^(.*\S)\s+((?:[A-Za-z]\.){1,3})$", raw)
    if m:
        raw, initial = m.group(1), m.group(2).replace(".", "").lower()[:1]
    return norm_text(raw), initial


class FotMobClient:
    def __init__(self, cache_dir: Path, sleep_s: float = SLEEP_S):
        self.cache_dir = cache_dir
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.sleep_s = sleep_s
        self.build_id: str | None = None
        self._last_request = 0.0

    def _throttle(self) -> None:
        elapsed = time.time() - self._last_request
        if elapsed < self.sleep_s:
            time.sleep(self.sleep_s - elapsed)

    def get_json(self, url: str, retries: int = 3) -> dict | list | None:
        self._throttle()
        req = urllib.request.Request(url, headers=UA)
        last_err: Exception | None = None
        for attempt in range(retries):
            try:
                with urllib.request.urlopen(req, timeout=30) as resp:
                    raw = resp.read()
                    if resp.headers.get("Content-Encoding") == "gzip":
                        raw = gzip.decompress(raw)
                    self._last_request = time.time()
                    return json.loads(raw.decode("utf-8", "replace"))
            except urllib.error.HTTPError as e:
                self._last_request = time.time()
                if e.code == 404:
                    return None
                last_err = e
                time.sleep(1.2 * (attempt + 1))
            except Exception as e:
                last_err = e
                time.sleep(1.2 * (attempt + 1))
        print(f"  request failed: {url} ({last_err})", flush=True)
        return None

    def get_bytes(self, url: str) -> bytes | None:
        self._throttle()
        req = urllib.request.Request(url, headers=UA)
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                raw = resp.read()
                if resp.headers.get("Content-Encoding") == "gzip":
                    raw = gzip.decompress(raw)
                self._last_request = time.time()
                return raw
        except Exception as e:
            self._last_request = time.time()
            print(f"  request failed: {url} ({e})", flush=True)
            return None

    def refresh_build_id(self) -> str:
        raw = self.get_bytes("https://www.fotmob.com/")
        if not raw:
            raise RuntimeError("Could not load fotmob.com homepage")
        match = re.search(r'"buildId":"([^"]+)"', raw.decode("utf-8", "replace"))
        if not match:
            raise RuntimeError("FotMob buildId not found on homepage")
        self.build_id = match.group(1)
        return self.build_id

    def search(self, term: str) -> dict:
        q = urllib.parse.quote(term)
        url = f"https://apigw.fotmob.com/searchapi/suggest?term={q}&hits=8"
        return self.get_json(url) or {}

    def team_page(self, team_id: int, slug: str) -> dict | None:
        assert self.build_id
        url = (
            f"https://www.fotmob.com/_next/data/{self.build_id}"
            f"/en/teams/{team_id}/squad/{slug}.json"
        )
        payload = self.get_json(url)
        if payload is None and self.build_id:
            self.refresh_build_id()
            payload = self.get_json(url)
        return payload

    def player_page(self, fotmob_id: int, use_cache: bool = True) -> dict | None:
        cache_path = self.cache_dir / f"{fotmob_id}.json"
        if use_cache and cache_path.exists():
            return json.loads(cache_path.read_text(encoding="utf-8"))
        assert self.build_id
        url = (
            f"https://www.fotmob.com/_next/data/{self.build_id}"
            f"/en/players/{fotmob_id}/x.json"
        )
        payload = self.get_json(url)
        if payload is None:
            self.refresh_build_id()
            url = (
                f"https://www.fotmob.com/_next/data/{self.build_id}"
                f"/en/players/{fotmob_id}/x.json"
            )
            payload = self.get_json(url)
        if payload:
            cache_path.write_text(
                json.dumps(payload, ensure_ascii=False), encoding="utf-8"
            )
        return payload

    def serie_a_teams(self) -> list[dict]:
        assert self.build_id
        url = (
            f"https://www.fotmob.com/_next/data/{self.build_id}"
            f"/en/leagues/{SERIE_A_LEAGUE_ID}/overview/serie-a.json"
        )
        payload = self.get_json(url)
        if not payload:
            return []
        tables = payload.get("pageProps", {}).get("table") or []
        if not tables:
            return []
        all_rows = (
            tables[0]
            .get("data", {})
            .get("table", {})
            .get("all", [])
        )
        teams = []
        for row in all_rows:
            page_url = row.get("pageUrl") or ""
            slug = page_url.rstrip("/").split("/")[-1] or norm_text(row.get("name", "")).replace(" ", "-")
            teams.append(
                {
                    "id": int(row["id"]),
                    "name": row.get("name") or row.get("shortName"),
                    "slug": slug,
                }
            )
        return teams


def load_overrides(path: Path) -> dict[int, int]:
    if not path.exists():
        print(f"No override file at {path}")
        return {}
    df = pd.read_csv(path)
    out: dict[int, int] = {}
    for _, row in df.iterrows():
        try:
            out[int(row["fantacalcio_id"])] = int(row["fotmob_id"])
        except (KeyError, TypeError, ValueError):
            continue
    print(f"Loaded {len(out)} FotMob id overrides")
    return out


def load_players(xlsx_path: Path) -> pd.DataFrame:
    df = pd.read_excel(xlsx_path, sheet_name="Tutti", header=1)
    df = df[df["R"].isin(["P", "D", "C", "A"])].copy()
    return df


def fotmob_classic_role(member: dict) -> str | None:
    role = member.get("role") or {}
    blob = f"{role.get('key') or ''} {role.get('fallback') or ''}".lower()
    if "coach" in blob:
        return None
    if "keep" in blob:
        return "P"
    if "defend" in blob or "back" in blob:
        return "D"
    if "midfield" in blob:
        return "C"
    if any(w in blob for w in ("attack", "forward", "strik", "wing")):
        return "A"
    pos = member.get("positionId")
    if pos in (0, 1, 2, 3):
        return {0: "P", 1: "D", 2: "C", 3: "A"}[pos]
    # Keep unknown outfield players in the pool so name matching still works.
    return "D"


def extract_squad_members(team_payload: dict, team_id: int) -> list[dict]:
    fallback = (team_payload or {}).get("pageProps", {}).get("fallback", {})
    team = fallback.get(f"team-{team_id}") or {}
    groups = ((team.get("squad") or {}).get("squad")) or []
    members: list[dict] = []
    for group in groups:
        for m in group.get("members") or []:
            role = fotmob_classic_role(m)
            if role is None:
                continue
            members.append(
                {
                    "fotmob_id": int(m["id"]),
                    "fotmob_name": m.get("name") or "",
                    "fotmob_team_id": team_id,
                    "fotmob_role": role,
                }
            )
    return members


def surname_tokens(name: str) -> list[str]:
    tokens = norm_text(name).split()
    if not tokens:
        return []
    out = [tokens[-1]]
    if len(tokens) >= 2 and tokens[-2] in {"di", "de", "del", "della", "van", "von", "da", "dos", "el", "al"}:
        out.append(" ".join(tokens[-2:]))
    if len(tokens) >= 3:
        out.append(" ".join(tokens[-2:]))
    return out


def name_score(fc_surname: str, fc_initial: str | None, fotmob_name: str) -> float:
    fm = norm_text(fotmob_name)
    if not fc_surname or not fm:
        return 0.0
    tokens = fm.split()
    score = 0.0
    if fc_surname == fm:
        score = 100.0
    elif fc_surname in surname_tokens(fotmob_name) or fc_surname == tokens[-1]:
        score = 92.0
    elif fc_surname in fm:
        score = 78.0
    else:
        # hyphen / compound last names: milinkovic savic vs milinkovicsavic
        compact_fc = fc_surname.replace(" ", "")
        compact_last = tokens[-1]
        if compact_fc == compact_last or compact_fc in fm.replace(" ", ""):
            score = 88.0
        else:
            fc_parts = set(fc_surname.split())
            overlap = len(fc_parts & set(tokens)) / max(1, len(fc_parts))
            score = 55.0 * overlap
    fc_last = fc_surname.split()[-1]
    if score < 86 and fc_last == tokens[-1] and len(fc_last) >= 6:
        score = 86.0

    if fc_initial:
        first = tokens[0] if tokens else ""
        if len(tokens) == 1 and tokens[0] == fc_surname:
            score += 6.0
        elif first.startswith(fc_initial):
            score += 12.0
        elif any(t.startswith(fc_initial) and t != tokens[-1] for t in tokens[:-1]):
            score += 8.0
        else:
            score -= 18.0
    return score


def best_squad_match(player: pd.Series, squad: list[dict]) -> dict | None:
    fc_surname, fc_initial = parse_fantacalcio_name(player["Nome"])
    role = player["R"]
    ranked = []
    for member in squad:
        score = name_score(fc_surname, fc_initial, member["fotmob_name"])
        if member["fotmob_role"] == role:
            score += 8.0
        elif member["fotmob_role"] != role:
            score -= 6.0
        ranked.append((score, member))
    ranked.sort(key=lambda x: x[0], reverse=True)
    if not ranked:
        return None
    score, member = ranked[0]
    # Avoid stealing a clearly better unique match later: require a real name hit.
    if score < 80:
        return None
    if (
        len(ranked) > 1
        and ranked[1][0] >= score - 4
        and ranked[1][0] >= 80
        and ranked[0][1]["fotmob_role"] == ranked[1][1]["fotmob_role"]
    ):
        return None
    out = dict(member)
    out["match_score"] = round(score, 1)
    out["match_method"] = "squad"
    return out


def search_match(client: FotMobClient, player: pd.Series) -> dict | None:
    fc_surname, fc_initial = parse_fantacalcio_name(player["Nome"])
    team = str(player["Squadra"])
    queries = [player["Nome"], fc_surname]
    if fc_initial:
        queries.append(f"{fc_surname} {team}")
    seen_ids: set[int] = set()
    candidates: list[tuple[float, dict]] = []
    for q in queries:
        data = client.search(str(q))
        options = []
        for block in data.get("squadMemberSuggest") or []:
            options.extend(block.get("options") or [])
        for opt in options:
            payload = opt.get("payload") or {}
            try:
                pid = int(payload.get("id"))
            except (TypeError, ValueError):
                continue
            if pid in seen_ids:
                continue
            seen_ids.add(pid)
            text = (opt.get("text") or "").split("|")[0]
            score = name_score(fc_surname, fc_initial, text)
            team_name = payload.get("teamName") or ""
            if norm_text(team_name) == norm_text(team):
                score += 15.0
            elif norm_text(team) and norm_text(team) in norm_text(team_name):
                score += 8.0
            candidates.append(
                (
                    score,
                    {
                        "fotmob_id": pid,
                        "fotmob_name": text,
                        "fotmob_team_id": payload.get("teamId"),
                        "fotmob_role": player["R"],
                    },
                )
            )
    candidates.sort(key=lambda x: x[0], reverse=True)
    if not candidates or candidates[0][0] < 85:
        return None
    score, member = candidates[0]
    member["match_score"] = round(score, 1)
    member["match_method"] = "search"
    return member


def parse_stat_number(raw) -> float | None:
    if raw in (None, "", "-"):
        return None
    text = str(raw).replace(",", "").strip()
    if "/" in text:
        text = text.split("/", 1)[0].strip()
    try:
        return float(text)
    except ValueError:
        return None


def stats_from_list(stats: list) -> dict:
    by_title = {}
    for item in stats or []:
        if not isinstance(item, dict):
            continue
        title = (item.get("localizedTitleId") or item.get("title") or "").lower()
        by_title[title] = item.get("value")
    def num(*keys):
        for k in keys:
            if k in by_title:
                parsed = parse_stat_number(by_title[k])
                if parsed is not None:
                    return parsed
        return None
    return {
        "goals": num("goals"),
        "assists": num("assists"),
        "started": num("started"),
        "matches": num("matches_uppercase", "matches"),
        "minutes": num("minutes_played"),
        "rating": num("rating"),
        "yellow_cards": num("yellow_cards"),
        "red_cards": num("red_cards"),
        "clean_sheets": num("clean_sheet_title", "clean_sheets", "clean_sheet"),
        "goals_conceded": num("goals_conceded"),
        "penalties_saved": num("saved_penalties", "penalties_saved"),
    }


def format_injury(injury) -> str | None:
    if not isinstance(injury, dict) or not injury:
        return None
    name = injury.get("name") or injury.get("title") or "Injury"
    ret = injury.get("expectedReturn") or {}
    when = None
    if isinstance(ret, dict):
        when = ret.get("expectedReturnFallback") or ret.get("expectedReturnDateParam")
    if when:
        return f"{name} (return: {when})"
    return str(name)


def extract_player_stats(payload: dict, fotmob_id: int) -> dict:
    fallback = (payload or {}).get("pageProps", {}).get("fallback", {})
    p = fallback.get(f"player:{fotmob_id}") or {}
    ml = p.get("mainLeague") or {}
    stats = stats_from_list(ml.get("stats") or [])
    injury_txt = format_injury(p.get("injuryInformation"))
    primary = p.get("primaryTeam") or {}
    league_name = ml.get("leagueName") or ""
    new_to_serie_a = "serie a" not in league_name.lower()
    return {
        "fotmob_name": p.get("name") or "",
        "fotmob_team": primary.get("teamName") or "",
        "season": ml.get("season") or "",
        "league": league_name,
        "league_id": ml.get("leagueId"),
        "new_to_serie_a": bool(league_name) and new_to_serie_a,
        "goals": stats["goals"],
        "assists": stats["assists"],
        "started": stats["started"],
        "matches": stats["matches"],
        "minutes": stats["minutes"],
        "rating": stats["rating"],
        "yellow_cards": stats["yellow_cards"],
        "red_cards": stats["red_cards"],
        "clean_sheets": stats["clean_sheets"],
        "goals_conceded": stats["goals_conceded"],
        "penalties_saved": stats["penalties_saved"],
        "injury": injury_txt,
    }


def resolve_team_id(client: FotMobClient, club: str, table_teams: list[dict]) -> dict | None:
    want = norm_text(club)
    for t in table_teams:
        if norm_text(t["name"]) == want:
            return t
    for alias in TEAM_ALIASES.get(club, [club]):
        data = client.search(alias)
        for block in data.get("teamSuggest") or []:
            for opt in block.get("options") or []:
                payload = opt.get("payload") or {}
                name = (opt.get("text") or "").split("|")[0]
                if payload.get("leagueId") == SERIE_A_LEAGUE_ID or norm_text(name) == want:
                    page_url = f"/teams/{payload['id']}/overview/{norm_text(name).replace(' ', '-')}"
                    slug = page_url.rstrip("/").split("/")[-1]
                    return {"id": int(payload["id"]), "name": name, "slug": slug}
    return None


def scrape(xlsx_path: Path, out_dir: Path, overrides_path: Path, resume: bool, match_only: bool) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    cache_dir = out_dir / "fotmob_cache"
    client = FotMobClient(cache_dir)
    print("Fetching FotMob build id...")
    print("  buildId =", client.refresh_build_id())

    players = load_players(xlsx_path)
    overrides = load_overrides(overrides_path)
    print(f"Official list: {len(players)} players")

    print("Loading Serie A clubs...")
    table_teams = client.serie_a_teams()
    print(f"  league table clubs: {len(table_teams)}")

    squad_by_club: dict[str, list[dict]] = {}
    team_meta: dict[str, dict] = {}
    for club in sorted(players["Squadra"].dropna().unique()):
        meta = resolve_team_id(client, str(club), table_teams)
        if not meta:
            print(f"  ! club not found on FotMob: {club}")
            squad_by_club[str(club)] = []
            continue
        team_meta[str(club)] = meta
        payload = client.team_page(meta["id"], meta["slug"])
        members = extract_squad_members(payload or {}, meta["id"]) if payload else []
        squad_by_club[str(club)] = members
        print(f"  {club}: {len(members)} squad players (id {meta['id']})")

    used_ids: set[int] = set()
    matches: dict[int, dict] = {}
    unmatched: list[dict] = []

    for _, row in players.iterrows():
        fc_id = int(row["Id"])
        if fc_id in overrides:
            matches[fc_id] = {
                "fotmob_id": overrides[fc_id],
                "fotmob_name": "",
                "fotmob_team_id": None,
                "fotmob_role": row["R"],
                "match_score": 999,
                "match_method": "override",
            }
            used_ids.add(overrides[fc_id])
            continue
        squad = squad_by_club.get(str(row["Squadra"]), [])
        available = [m for m in squad if m["fotmob_id"] not in used_ids]
        hit = best_squad_match(row, available)
        if hit:
            used_ids.add(hit["fotmob_id"])
            matches[fc_id] = hit
            continue
        print(f"  search fallback: {row['Nome']} ({row['Squadra']})")
        hit = search_match(client, row)
        if hit and hit["fotmob_id"] not in used_ids:
            used_ids.add(hit["fotmob_id"])
            matches[fc_id] = hit
            continue
        unmatched.append(
            {
                "Id": fc_id,
                "R": row["R"],
                "Nome": row["Nome"],
                "Squadra": row["Squadra"],
            }
        )

    print(f"Matched {len(matches)} / {len(players)}  unmatched {len(unmatched)}")
    unmatched_path = out_dir / "fotmob_unmatched.csv"
    pd.DataFrame(unmatched).to_csv(unmatched_path, index=False)
    print(f"Wrote {unmatched_path}")

    if match_only:
        rows = []
        for _, row in players.iterrows():
            rec = {
                "Id": int(row["Id"]),
                "R": row["R"],
                "Nome": row["Nome"],
                "Squadra": row["Squadra"],
            }
            rec.update(matches.get(int(row["Id"]), {}))
            rows.append(rec)
        path = out_dir / "fotmob_matches.csv"
        pd.DataFrame(rows).to_csv(path, index=False)
        print(f"Wrote {path}")
        return

    print("Fetching player pages...")
    rows = []
    n = len(players)
    for i, (_, row) in enumerate(players.iterrows(), 1):
        fc_id = int(row["Id"])
        rec = {
            "Id": fc_id,
            "R": row["R"],
            "Nome": row["Nome"],
            "Squadra": row["Squadra"],
            "fotmob_id": None,
            "match_method": None,
            "match_score": None,
            "fotmob_name": None,
            "fotmob_team": None,
            "season": None,
            "league": None,
            "league_id": None,
            "new_to_serie_a": None,
            "goals": None,
            "assists": None,
            "started": None,
            "matches": None,
            "minutes": None,
            "rating": None,
            "yellow_cards": None,
            "red_cards": None,
            "clean_sheets": None,
            "goals_conceded": None,
            "penalties_saved": None,
            "injury": None,
        }
        hit = matches.get(fc_id)
        if not hit:
            rows.append(rec)
            continue
        rec["fotmob_id"] = hit["fotmob_id"]
        rec["match_method"] = hit.get("match_method")
        rec["match_score"] = hit.get("match_score")
        payload = client.player_page(int(hit["fotmob_id"]), use_cache=resume)
        if payload:
            rec.update(extract_player_stats(payload, int(hit["fotmob_id"])))
        if i % 25 == 0 or i == n:
            print(f"  {i}/{n}  last={row['Nome']}")
        rows.append(rec)

    out_path = out_dir / "fotmob_stats.csv"
    pd.DataFrame(rows).to_csv(out_path, index=False)
    matched_stats = sum(1 for r in rows if r.get("rating") is not None)
    newcomers = sum(1 for r in rows if r.get("new_to_serie_a") is True)
    print(f"Wrote {out_path}")
    print(f"Players with a FotMob rating: {matched_stats}")
    print(f"Flagged new to Serie A (last league was not Serie A): {newcomers}")


def reparse_cached_stats(out_dir: Path) -> None:
    """Re-read cached FotMob JSON and rewrite fotmob_stats.csv. No network."""
    stats_path = out_dir / "fotmob_stats.csv"
    cache_dir = out_dir / "fotmob_cache"
    if not stats_path.exists():
        raise SystemExit(f"No {stats_path} — run the scraper once first.")
    df = pd.read_csv(stats_path)
    rows = []
    used = 0
    for _, row in df.iterrows():
        rec = row.to_dict()
        fid = rec.get("fotmob_id")
        if pd.isna(fid) or fid in ("", None):
            rows.append(rec)
            continue
        cache_path = cache_dir / f"{int(fid)}.json"
        if not cache_path.exists():
            rows.append(rec)
            continue
        payload = json.loads(cache_path.read_text(encoding="utf-8"))
        extracted = extract_player_stats(payload, int(fid))
        rec.update(extracted)
        rec["fotmob_id"] = int(fid)
        used += 1
        rows.append(rec)
    pd.DataFrame(rows).to_csv(stats_path, index=False)
    print(f"Reparsed {used} cached players -> {stats_path}")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--xlsx",
        type=Path,
        default=Path("Quotazioni_Fantacalcio_Stagione_2026_27.xlsx"),
    )
    parser.add_argument("--out-dir", type=Path, default=Path("data"))
    parser.add_argument(
        "--overrides",
        type=Path,
        default=Path("fotmob_id_overrides.csv"),
        help="Optional CSV with columns fantacalcio_id,fotmob_id",
    )
    parser.add_argument("--resume", action="store_true", help="Use cached player JSON")
    parser.add_argument("--match-only", action="store_true")
    parser.add_argument(
        "--reparse",
        action="store_true",
        help="Re-extract stats from cached player JSON without downloading",
    )
    args = parser.parse_args()
    if args.reparse:
        reparse_cached_stats(args.out_dir)
        return
    if not args.xlsx.exists():
        raise SystemExit(f"Excel not found: {args.xlsx}")
    scrape(args.xlsx, args.out_dir, args.overrides, args.resume, args.match_only)


if __name__ == "__main__":
    main()
