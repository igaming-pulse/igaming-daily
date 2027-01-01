#!/usr/bin/env python3
"""
同題配對（v6.7.5，2027-01-02）：把「不同網站報導同一件事」的候選配成一組，給 Claude 當現成的佐證來源。

起因：12/1～1/2 的 413 則日報有 63% 只附 1 個來源。harvest 原本只刪「網址完全相同」的重複，
同一則新聞被 iGB、SBC、Yogonet 各報一次，在 Claude 看來是三則不相干的候選，寫稿時又常來不及另外搜佐證。

判斷方式（保守，寧可漏配也不要亂配）：
- 只比標題。去掉常見動詞、產業通用字、年份後，剩下的「關鍵字」至少 3 個相同，
  而且相同的字佔較短那則標題關鍵字的 60% 以上
- 同一個來源（或同一個網域）的兩則不配對；兩邊標題都有數字但完全不同（不同期別、金額）也不配對
- 上線日曆（SlotsLaunch）不參加：它是資料庫，不是報導
不連網、不花 Firecrawl 點數。配錯的風險由 scheduled-prompt 規則把關：引用前要確認講的是同一件事。
"""
import re
from urllib.parse import urlparse

MIN_SHARED = 3
MIN_OVERLAP = 0.6

STOP = set("""
a an the and or of to in on at for with by from into over after amid as is are was be its it this that new
launch launches launched launching unveil unveils unveiled release releases released debut debuts debuted
announce announces announced partner partners partnership partnerships deal deals sign signs signed agreement
expand expands expansion enter enters entry secure secures secured extend extends extended join joins joined
reveal reveals revealed introduce introduces introduced roll rolls out rollout goes live go
slot slots game games gaming igaming casino casinos online operator operators provider providers studio studios
market markets latest first more most than says said how why what will can could now set sets top best
news report reports update updates week weekly month monthly year year's annual via between
gambling gamble betting bets industry stories story biggest big review recap
del della dello dei degli delle nel nella nei per con una uno che sul sulla dal dalla alla alle agli anche tra fra
come più non sono ecco gioco giochi ancora dopo
los las una por con para que sus tras entre juego juegos apuestas sobre como más
der die das und mit für von den dem des ein eine einen im zum zur auf bei nach
dos das com para uma pelo pela
january february march april may june july august september october november december
gennaio febbraio marzo aprile maggio giugno luglio agosto settembre ottobre novembre dicembre
enero febrero abril mayo junio julio septiembre octubre noviembre diciembre
""".split())
MAX_GROUP = 6   # 串太多家通常是被通用字串起來的（年終回顧、法規雜燴），整組不用
YEAR = re.compile(r"^(19|20)\d\d$")
NUM = re.compile(r"\d+(?:[.,]\d+)*")
WORD = re.compile(r"[a-z0-9]+(?:'[a-z]+)?")


def keywords(title):
    ws = WORD.findall((title or "").lower().replace("’", "'"))
    out = set()
    for w in ws:
        w = re.sub(r"'s$", "", w)
        if len(w) < 3 or w in STOP or YEAR.match(w):
            continue
        out.add(w)
    return out


def domain(url):
    try:
        h = urlparse(url or "").netloc.lower()
    except ValueError:
        return ""
    return h[4:] if h.startswith("www.") else h


def numbers(title):
    return {n for n in NUM.findall(title or "") if not YEAR.match(n)}


def same_story(a, b):
    if a["source"] == b["source"]:
        return False
    na, nb = numbers(a.get("title")), numbers(b.get("title"))
    if na and nb and not (na & nb):
        return False   # 兩邊都有數字卻完全不同（2-4 日 vs 5-7 日的賽程公告、不同金額）→ 不同件事
    da, db = domain(a.get("url")), domain(b.get("url"))
    if da and da == db and "news.google.com" not in da:
        return False
    ka, kb = a["_kw"], b["_kw"]
    if not ka or not kb:
        return False
    shared = len(ka & kb)
    return shared >= MIN_SHARED and shared / min(len(ka), len(kb)) >= MIN_OVERLAP


def assign(items):
    """就地在 items 加上 story（組號，從 1 起）；回傳 [(組號, [成員…])]，只回傳至少有一則在窗內的組。"""
    pool = [i for i in items if not str(i.get("source", "")).startswith("SlotsLaunch")]
    for i in pool:
        i["_kw"] = keywords(i.get("title"))
    parent = list(range(len(pool)))

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for x in range(len(pool)):
        for y in range(x + 1, len(pool)):
            if same_story(pool[x], pool[y]):
                parent[find(x)] = find(y)
    groups = {}
    for x, it in enumerate(pool):
        groups.setdefault(find(x), []).append(it)
    for it in pool:
        it.pop("_kw", None)
    out, n = [], 0
    for members in groups.values():
        if len(members) < 2 or len(members) > MAX_GROUP or len({m["source"] for m in members}) < 2:
            continue
        if not any(m.get("in_window") for m in members):
            continue
        n += 1
        members.sort(key=lambda m: (not m.get("in_window"), m.get("published") or ""))
        for m in members:
            m["story"] = n
        out.append((n, members))
    return out
