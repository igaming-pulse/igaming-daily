#!/usr/bin/env python3
"""亞洲廠商官網新作（v6.7.3，2026-11-13）

菲律賓 Top200 的主力廠商（JILI、PG Soft、FA CHAI、Yellow Bat、5G、OMNIPLAY（尊博））多半不發英文新聞稿，
歐美媒體很少報，所以直接從官網「新遊戲」資料抓。每家回傳 harvest.py 共用的條目格式：
  {"title": "遊戲名 — 廠商", "url", "dt"(台北 00:00), "date_only": True, "force_cat": "cat1", "excerpt"}

| 廠商 | 抓法 | 日期 |
|---|---|---|
| PG Soft | 官方 API GetGamesBannerList → 遊戲頁 __NUXT__ 的 ct | 建檔日（≈上線日） |
| Yellow Bat | Firecrawl 遊戲庫頁（官網擋 curl、WP-API 已 404），每天 1 點 | 首見日 |
| 5G Games | 官網 Game Launch 新聞頁 <time datetime> | 上線公告日 |
| JILI | 官網 JSON API /api/games，記下看過的 ID；新 ID 才查 /api/games/<gid> | 只到「月」→ 用首見日 |
| OMNIPLAY（尊博） | Firecrawl 遊戲列表（官網擋 curl；Release Date 被混淆），每天 1 點 | 首見日 |
| FA CHAI | 官網 news/category/game（擋台灣、美國 IP，只能 Firecrawl，每天 1 點） | 發佈日 |
| JDB | 官網擋地區、Firecrawl 也沒資料 → sources 表的 Google News：JDB Gaming（不在這支） | 新聞日 |

詳情頁的日期存在 state/asia-providers.json，同一款只抓一次。
"""
import html
import json
import os
import re
import subprocess
from datetime import datetime, timedelta, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CACHE = os.path.join(ROOT, "state", "asia-providers.json")
TPE = timezone(timedelta(hours=8))
UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120 Safari/537.36"
JILI_MAX_AGE_MONTHS = 3      # 新 ID 的官網 Publish Time 超過 3 個月 → 舊作重新上架，不當新作


def get(url, timeout=25):
    try:
        return subprocess.run(["curl", "-sL", "-A", UA, "--max-time", str(timeout), url],
                              capture_output=True, text=True, errors="ignore").stdout
    except Exception:  # noqa: BLE001
        return ""


def _txt(s):
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", s or ""))).strip()


def _day(s):
    """'2026-11-10T17:28:20'／'2026/10/15'／'2026-11-11' → 台北 00:00。"""
    m = re.search(r"(20\d\d)[-/.](\d{1,2})[-/.](\d{1,2})", s or "")
    return datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)), tzinfo=TPE) if m else None


def _item(name, gp, url, dt, how, extra=""):
    return {"title": f"{name} — {gp}", "url": url, "dt": dt, "date_only": True, "force_cat": "cat1",
            "excerpt": f"{gp} {how} {dt:%Y-%m-%d}{extra}"}


def load_cache():
    try:
        return json.load(open(CACHE, encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {}


def save_cache(c):
    os.makedirs(os.path.dirname(CACHE), exist_ok=True)
    with open(CACHE, "w", encoding="utf-8") as f:
        json.dump(c, f, ensure_ascii=False, indent=1, sort_keys=True)


# ---------- PG Soft ----------
def parse_pg_list(body):
    games = json.loads(body)["dt"]["gbl"]
    return [(str(g["gid"]), html.unescape(g["gn"]).replace("’", "'")) for g in games if g.get("gid") and g.get("gn")]


def parse_pg_ct(body, gid):
    m = re.search(r"gid:" + re.escape(str(gid)) + r",[^{}]*?ct:\"([^\"]+)\"", body)
    return m.group(1)[:10] if m else None


def fetch_pgsoft(cache, getter=get):
    body = getter("https://api.pgsoft.com/Game/GetGamesBannerList/Language/1/live/true")
    try:
        games = parse_pg_list(body)
    except Exception:  # noqa: BLE001
        return None, "PG Soft 遊戲 API 回應異常"
    c = cache.setdefault("pgsoft", {})
    out = []
    for gid, name in games:
        url = f"https://www.pgsoft.com/en/games/{gid}/"
        if gid not in c:
            c[gid] = parse_pg_ct(getter(url), gid)
        dt = _day(c[gid])
        if dt:
            out.append(_item(name, "PG Soft", url, dt, "官網上線日"))
    return out, None


# ---------- 首見日（官網沒有可用的上線日時共用） ----------
def _first_seen(cache, key, games, today, gp, note):
    """games＝{id: (名稱, 網址)}。第一次（或換抓法後第一次）只記基準不出條目；之後新 ID 以首見日當日期。
    首見日不是上線日 → excerpt 不寫「上線日」，不進上線日曆。"""
    c = cache.setdefault(key, {})
    seen = c.setdefault("seen", {})
    t = today.strftime("%Y-%m-%d")
    if not c.get("baseline"):
        c["baseline"] = t
        for gid, (name, _u) in games.items():
            seen.setdefault(gid, {"name": name, "first": None})
        return []
    out = []
    for gid, (name, url) in games.items():
        if gid not in seen:
            seen[gid] = {"name": name, "first": t}
        r = seen[gid]
        if r.get("first"):
            out.append({"title": f"{r['name']} — {gp}", "url": url,
                        "dt": datetime.fromisoformat(r["first"]).replace(tzinfo=TPE), "date_only": True,
                        "force_cat": "cat1", "excerpt": f"{gp} 官網首見 {r['first']}（{note}）"})
    return out


# ---------- Yellow Bat ----------
# 2026-12-28：官網改版，WP-API（/wp-json/wp/v2/games）已 404，且整站擋 curl（403，連續失敗 27 天）。
# 改用 Firecrawl 抓遊戲庫頁（每天 1 點），以首見日當日期（新版頁面沒有上線日）。
def parse_yb_games(md):
    out = {}
    # 兩種卡片：[![名稱](橫幅)](網址) 與 [![](圖示)名稱](網址)
    for alt, after, slug in re.findall(r"\[!\[([^\]]*)\]\([^)]*\)([^\]]*)\]\(https://www\.yellowbat\.com/games/([a-z0-9-]+)/\)", md or ""):
        name = _txt(alt or after).replace("’", "'")
        if name:
            out.setdefault(slug, (name, f"https://www.yellowbat.com/games/{slug}/"))
    return out


def fetch_yellowbat(cache, today, firecrawl):
    md, err = firecrawl("https://www.yellowbat.com/games/")
    if not md:
        return None, f"Yellow Bat 遊戲庫 Firecrawl 失敗：{err}"
    games = parse_yb_games(md)
    if len(games) < 20:
        return None, f"Yellow Bat 遊戲庫只解析到 {len(games)} 款（改版？）"
    return _first_seen(cache, "yellowbat", games, today, "Yellow Bat", "新版官網未標日期"), None


# ---------- 5G Games ----------
def parse_5g(body):
    out, seen = [], set()
    for blk in re.findall(r"<a\b[^>]*href=\"([^\"]+)\"[^>]*>(.*?)</a>", body, re.S):
        href, inner = blk
        t = re.search(r"<time datetime=\"([\d-]+)\"", inner)
        h = re.search(r"<h3[^>]*>(.*?)</h3>", inner, re.S)
        if not t or not h:
            continue
        head = _txt(h.group(1))
        alt = re.search(r"alt=\"5G GAMES (.+?) official", inner)
        name = _txt(alt.group(1)) if alt else head
        name = re.split(r" Online (?:Casino|Slot)| Slot Game| by 5G| -|:", name, flags=re.I)[0].strip()
        url = href if href.startswith("http") else "https://www.5ggames.com" + href
        if (name, t.group(1)) in seen:
            continue
        seen.add((name, t.group(1)))
        out.append(_item(name, "5G Games", url, _day(t.group(1)), "官網上線日", f"｜{head[:90]}"))
    return out


def fetch_5g(cache, getter=get):
    out = parse_5g(getter("https://www.5ggames.com/en/news/game-launch/"))
    return (out, None) if out else (None, "5G Game Launch 頁解析不到條目")


# ---------- JILI ----------
# 2026-12-28：官網 11/12 改版成前端程式（HTML 裡已沒有遊戲列表，連續失敗 40 天），改讀它背後的 JSON API：
#   列表 https://jiligames.com/api/games?lang=en → categories[].games[]{gid,name}
#   詳情 https://jiligames.com/api/games/<gid>?lang=en → updateTime "2026.6"（只到月）
def parse_jili_list(body):
    """API 回應 → {gid: name}（各分類去重）。"""
    try:
        d = json.loads(body)
        return {str(g["gid"]): g["name"] for cat in d.get("categories", []) for g in cat.get("games", [])
                if g.get("gid") and g.get("name")}
    except Exception:  # noqa: BLE001
        return {}


def parse_jili_month(body):
    try:
        m = re.search(r"(20\d\d)\.(\d{1,2})", json.loads(body).get("updateTime") or "")
    except Exception:  # noqa: BLE001
        m = None
    return f"{m.group(1)}-{int(m.group(2)):02d}" if m else None


def fetch_jili(cache, today, getter=get):
    games = parse_jili_list(getter("https://jiligames.com/api/games?lang=en"))
    if len(games) < 50:
        return None, f"JILI 遊戲列表只解析到 {len(games)} 款（改版或被擋）"
    c = cache.setdefault("jili", {})
    seen = c.setdefault("seen", {})
    t = today.strftime("%Y-%m-%d")
    if not seen:   # 第一次跑：現有遊戲全部記成基準，不當新作
        c["baseline"] = t
        for gid, name in games.items():
            seen[gid] = {"name": _txt(name), "first": None}
        return [], None
    out = []
    for gid, name in games.items():
        if gid not in seen:
            seen[gid] = {"name": _txt(name), "first": t,
                         "month": parse_jili_month(getter(f"https://jiligames.com/api/games/{gid}?lang=en"))}
        r = seen[gid]
        if not r.get("first"):
            continue
        mon = r.get("month")
        if mon:
            y, m = map(int, mon.split("-"))
            if (today.year - y) * 12 + today.month - m > JILI_MAX_AGE_MONTHS:
                continue
        out.append({"title": f"{r['name']} — JILI", "url": f"https://jiligames.com/PlusIntro/{gid}",
                    "dt": datetime.fromisoformat(r["first"]).replace(tzinfo=TPE), "date_only": True, "force_cat": "cat1",
                    "excerpt": f"JILI 官網首見 {r['first']}（官網 Publish Time 只到月：{mon or '未標'}）"})
    return out, None


# ---------- OMNIPLAY（尊博） ----------
# 2026-12-28：官網擋 curl（403，連續失敗 28 天）→ 改用 Firecrawl 抓遊戲列表（每天 1 點，只列最新 9 款）。
# 詳情頁的 Release Date 數字被混淆（防爬），讀不到上線日 → 改用首見日。舊的 {gid: 上線日} 快取保留不動。
def parse_op_list(md):
    out = {}
    for name, gid in re.findall(r"###\s*\[([^\]]+)\]\(https://www\.omniplaygaming\.com/games-detail/([\w-]+)\)", md or ""):
        name = _txt(name)
        out.setdefault(gid, (name.title() if name.isupper() else name, f"https://www.omniplaygaming.com/games-detail/{gid}"))
    return out


def fetch_omniplay(cache, today, firecrawl):
    md, err = firecrawl("https://www.omniplaygaming.com/games")
    if not md:
        return None, f"OMNIPLAY 遊戲列表 Firecrawl 失敗：{err}"
    games = parse_op_list(md)
    if not games:
        return None, "OMNIPLAY 遊戲列表解析不到條目"
    return _first_seen(cache, "omniplay_fs", games, today, "OMNIPLAY（尊博）", "官網日期被混淆，讀不到"), None


# ---------- FA CHAI（Firecrawl markdown） ----------
def parse_fachai(md):
    out = []
    lines = md.splitlines()
    for i, x in enumerate(lines):
        if not re.fullmatch(r"\s*20\d\d/\d\d/\d\d\s*", x):
            continue
        name = url = None
        for y in reversed(lines[max(0, i - 8):i]):
            m = re.search(r"!\[(.+?) slot cover image", y)
            if m:
                name = m.group(1).strip()
                u = re.search(r"\]\((https://fachaigaming\.com/en/news/game/[^)\s]+)\)", y)
                url = u.group(1) if u else None
                break
        if not name:
            continue
        head = next((y.lstrip("# ").strip() for y in lines[i + 1:i + 5] if y.strip()), "")
        if not url:
            slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
            url = f"https://fachaigaming.com/en/news/game/{slug}"
        nm = name.title() if name.isupper() else name
        out.append(_item(nm, "FA CHAI", url, _day(x), "官網新作公告", f"｜{head[:90]}"))
    return out


def fetch_fachai(firecrawl):
    """firecrawl：(url) -> (markdown, err)。官網擋台灣、美國 IP，只能走 Firecrawl（每天 1 點）。"""
    md, err = firecrawl("https://fachaigaming.com/en/news/category/game")
    if not md:
        return None, f"FA CHAI 新聞頁 Firecrawl 失敗：{err}"
    items = parse_fachai(md)
    return (items, None) if items else (None, "FA CHAI 新聞頁解析不到條目")


def fetch_all(today, getter=get):
    """免費的 3 家（PG Soft、5G、JILI）。FA CHAI、Yellow Bat、OMNIPLAY 要 Firecrawl → fetch_firecrawl_group。
    回傳 [(來源名, 條目或 None, 錯誤)]。"""
    import concurrent.futures as cf
    cache = load_cache()
    jobs = {"PG Soft 官網新作": lambda: fetch_pgsoft(cache, getter),
            "5G Games 官網新作": lambda: fetch_5g(cache, getter),
            "JILI 官網新作": lambda: fetch_jili(cache, today, getter)}

    def run(fn):
        try:
            return fn()
        except Exception as e:  # noqa: BLE001
            return None, f"{type(e).__name__}: {e}"[:120]

    with cf.ThreadPoolExecutor(max_workers=5) as ex:
        futs = {k: ex.submit(run, fn) for k, fn in jobs.items()}
        res = [(k, *futs[k].result()) for k in jobs]
    save_cache(cache)
    return res


def fetch_firecrawl_group(today, firecrawl):
    """官網擋程式抓取的 3 家，各 1 點 Firecrawl。回傳 [(來源名, 條目或 None, 錯誤)]。"""
    cache = load_cache()
    res = []
    for name, fn in (("FA CHAI 官網新作", lambda: fetch_fachai(firecrawl)),
                     ("Yellow Bat 官網新作", lambda: fetch_yellowbat(cache, today, firecrawl)),
                     ("OMNIPLAY（尊博）官網新作", lambda: fetch_omniplay(cache, today, firecrawl))):
        try:
            res.append((name, *fn()))
        except Exception as e:  # noqa: BLE001
            res.append((name, None, f"{type(e).__name__}: {e}"[:120]))
    save_cache(cache)
    return res


if __name__ == "__main__":
    import sys
    key = os.environ.get("FIRECRAWL_API_KEY", "").strip()
    fc = None
    if key and "--firecrawl" in sys.argv:
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        from harvest import firecrawl as _fc
        fc = lambda u: _fc(u, key)  # noqa: E731
    rs = fetch_all(datetime.now(TPE))
    if fc:
        rs += fetch_firecrawl_group(datetime.now(TPE), fc)
    for name, items, err in rs:
        print(f"## {name}：{'失敗 ' + err if items is None else f'{len(items)} 款'}")
        for it in sorted(items or [], key=lambda x: x["dt"], reverse=True)[:6]:
            print(f"  {it['dt']:%Y-%m-%d}  {it['title']}  {it['url']}")
    print(f"Firecrawl 用了 {3 if fc else 0} 點")
