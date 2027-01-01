#!/usr/bin/env python3
"""
v6.5 額度與健康警報（2026-09-28 定案）。

檢查四件事，有狀況才出聲：
  1. Firecrawl 額度：剩餘點數、依近 7 天實際用量推估能不能撐到重置日
  2. 來源健康：同一個來源連續 ≥3 天抓取失敗（harvest 第一層＋第二層列表頁）
  3. 候選量異常：今天窗內候選數 < 近 7 天平均的一半（多半是抓取壞了，不是新聞少）
  4. 定稿檢查：finalize_report.py 還留著沒修掉的錯誤
  5. 憑證到期（v6.7.4，2027-01-02）：GitHub token、Claude token 剩幾天
       ≤30 天 🟠、≤7 天 🔴（都附在日報 Telegram 的「⚙️ 系統警報」）
       ≤3 天或已過期：另外從本機直接發 Telegram，不經過 GitHub（GitHub token 過期時 GitHub 那條路本身就斷了）
     GitHub：問 API，讀回應標頭 github-authentication-token-expiration（準確）
     Claude：沒有 API 可查 → 在 repo 外的 credential-dates.json 記「第一次看到這把 token 的日期」＋365 天（推估）
             只存 token 的雜湊前 16 碼當指紋，用來發現「換了新 token」；不存 token 本身，也不進 git

用法：
  python3 scripts/health_alert.py --date <DATE>
      印出檢查結果；寫 state/health/<DATE>.json，更新 state/health/credits.json、source_streaks.json
  python3 scripts/health_alert.py --date <DATE> --append state/pending_telegram.txt
      另外把「⚙️ 系統警報」附在 Telegram 訊息最後（重跑會先移除舊的那段，不會重複）；沒有警報就不附

金鑰讀環境變數 FIRECRAWL_API_KEY（launchd plist 已設定）；讀不到就略過額度檢查並在結果註明。
"""
import argparse
import hashlib
import json
import os
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HDIR = os.path.join(ROOT, "state", "health")
CREDITS = os.path.join(HDIR, "credits.json")
STREAKS = os.path.join(HDIR, "source_streaks.json")
BLOCK = "⚙️ 系統警報"

CREDIT_FLOOR = 100          # 低於這個數字直接紅燈
DEFAULT_DAILY_USE = 30      # 還沒有用量紀錄時，用「充裕」級門檻估
FAIL_STREAK_DAYS = 3
LOW_CANDIDATE_RATIO = 0.5

# 憑證到期（v6.7.4）
# 記錄檔放 repo 外：NAS 是 /data/credential-dates.json、Mac 是 ~/credential-dates.json（可用 IGAMING_CRED_STATE 指定）
CRED_STATE = os.environ.get("IGAMING_CRED_STATE") or os.path.join(os.path.dirname(ROOT), "credential-dates.json")
CRED_WARN_DAYS, CRED_RED_DAYS, CRED_DIRECT_DAYS = 30, 7, 3
CLAUDE_TOKEN_DAYS = 365                 # claude setup-token 產生的長效 token 效期一年
CLAUDE_TOKEN_SEED = "2026-12-03"        # 記錄檔還不存在時，目前這把的更換日（12/03 失效、12/04 恢復，取早的一天）
GITHUB_REPO_API = "https://api.github.com/repos/igaming-pulse/igaming-daily"
CRED_EFFECT = {"GitHub token": "日報推不上網站，Telegram 也發不出去",
               "Claude token": "日報寫不出稿"}
CRED_RENEW = {
    "GitHub token": "到 https://github.com/settings/personal-access-tokens 按 Regenerate 並複製 → "
                    "Mac 掛 NAS docker 後跑 bash ~/igaming-daily/nas/set_github_token.sh → "
                    "Container Manager 專案 igaming-daily：停止 → 清除 → 建立",
    "Claude token": "Mac 終端機跑 bash ~/igaming-daily/nas/renew_claude_token.sh → "
                    "Container Manager 專案 igaming-daily：停止 → 清除 → 建立",
}


def jload(p, default):
    try:
        with open(p, encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def jsave(p, obj):
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)


def firecrawl_credits():
    key = os.environ.get("FIRECRAWL_API_KEY", "").strip().strip('"').strip("'")
    if not key:
        return None, "沒有 FIRECRAWL_API_KEY，略過額度檢查"
    req = urllib.request.Request("https://api.firecrawl.dev/v2/team/credit-usage",
                                 headers={"Authorization": f"Bearer {key}"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            d = json.load(r).get("data", {})
        return {"remaining": d.get("remainingCredits"), "plan": d.get("planCredits"),
                "period_end": (d.get("billingPeriodEnd") or "")[:10]}, ""
    except Exception as e:  # noqa: BLE001
        return None, f"額度查詢失敗（{type(e).__name__}）"


def check_credits(day, alerts, info):
    cr, note = firecrawl_credits()
    if not cr or cr["remaining"] is None:
        info["credits"] = note
        return
    hist = jload(CREDITS, {})
    # 格式 {日期: {"start": 開跑前, "end": 收尾}}（harvest.py 寫 start、這裡寫 end）；舊格式是單一數字
    rec = hist.get(day.isoformat())
    rec = rec if isinstance(rec, dict) else ({"start": rec} if isinstance(rec, int) else {})
    rec["end"] = cr["remaining"]
    if isinstance(rec.get("start"), int) and rec["start"] >= rec["end"]:
        rec["used"] = rec["start"] - rec["end"]
    hist[day.isoformat()] = rec
    hist = dict(sorted(hist.items())[-40:])
    jsave(CREDITS, hist)
    uses = [v["start"] - v["end"] for k, v in hist.items()
            if isinstance(v, dict) and "start" in v and "end" in v and v["start"] >= v["end"]][-7:]
    today_use = rec["start"] - rec["end"] if "start" in rec else None
    daily = round(sum(uses) / len(uses)) if uses else DEFAULT_DAILY_USE
    end = date.fromisoformat(cr["period_end"]) if cr["period_end"] else None
    left_days = max((end - day).days, 0) if end else None
    need = daily * left_days if left_days is not None else None
    info["credits"] = {**cr, "today_use": today_use, "daily_use": daily,
                       "daily_basis": f"近 {len(uses)} 天實際" if uses else "預設上限",
                       "days_to_reset": left_days, "need_until_reset": need}
    rem = cr["remaining"]
    if rem < CREDIT_FLOOR and (left_days is None or left_days > 2):   # v6.6.12 週期末衝刺本來就會用到低點
        alerts.append(f"🔴 Firecrawl 額度只剩 {rem} 點（{cr['period_end']} 重置），低於警戒線 {CREDIT_FLOOR}；"
                      f"建議暫停加碼抓取、只留第二層列表頁")
    elif need is not None and rem < need:
        run_out = day + timedelta(days=rem // max(daily, 1))
        alerts.append(f"🟠 Firecrawl 剩 {rem} 點，照每天約 {daily} 點會在 {run_out.month}/{run_out.day} 用完，"
                      f"撐不到 {end.month}/{end.day} 重置（還差約 {need - rem} 點）")


def check_sources(day, alerts, info):
    hp = os.path.join(ROOT, "state", "harvest", f"{day}.json")
    h = jload(hp, None)
    if not h:
        alerts.append(f"🟠 找不到 harvest 結果（state/harvest/{day}.json），今天的候選可能是 Claude 自己補抓的")
        info["harvest"] = "missing"
        return
    fc = h.get("meta", {}).get("firecrawl") or {}
    info["tier"] = fc
    if fc.get("tier", "").startswith(("🟠", "🔴")):
        alerts.append(f"{fc['tier'][:1]} Firecrawl 今天是「{fc['tier'][2:]}」級（預算 {fc.get('budget')} 點）：{fc.get('note', '')}")
    cr = info.get("credits") if isinstance(info.get("credits"), dict) else {}
    if cr.get("today_use") is not None and fc.get("budget") is not None and cr["today_use"] > fc["budget"] + 3:
        alerts.append(f"🟠 今天實際用了 {cr['today_use']} 點，超過今日預算 {fc['budget']} 點")
    rows = [(x["source"], x["status"] == "OK") for x in h.get("health", [])]
    rows += [(x["source"], x["status"] == "OK") for x in h.get("lists", []) if not x["status"].startswith("略過")]
    streaks = jload(STREAKS, {})
    for src, ok in rows:
        s = streaks.setdefault(src, {"fail": 0, "last": ""})
        if s["last"] == day.isoformat():
            continue            # 同一天重跑不重複累加
        s["fail"] = 0 if ok else s["fail"] + 1
        s["last"] = day.isoformat()
    jsave(STREAKS, streaks)
    bad = sorted((k for k, v in streaks.items() if v["fail"] >= FAIL_STREAK_DAYS and v["last"] == day.isoformat()),
                 key=lambda k: -streaks[k]["fail"])
    failed_today = [s for s, ok in rows if not ok]
    info["sources"] = {"total": len(rows), "failed_today": failed_today, "streak_3d": bad}
    if bad:
        names = "、".join(f"{k}（{streaks[k]['fail']} 天）" for k in bad[:5])
        alerts.append(f"🟠 來源連續失敗 ≥{FAIL_STREAK_DAYS} 天：{names}" + (f" 等 {len(bad)} 個" if len(bad) > 5 else "")
                      + "；請檢查網址或改抓取方式")
    if rows and len(failed_today) / len(rows) >= 0.2:
        alerts.append(f"🟠 今天有 {len(failed_today)}/{len(rows)} 個來源抓取失敗（≥20%），可能是網路或被擋")
    # 候選量異常：只跟「同類型」的日子比 —— 週日、週一日報的窗落在週末，新聞本來就少
    weekend = lambda d: d.weekday() in (6, 0)
    n_today = sum(1 for x in h.get("items", []) if x.get("in_window"))
    past = []
    for i in range(1, 22):
        d = day - timedelta(days=i)
        if weekend(d) != weekend(day):
            continue
        p = jload(os.path.join(ROOT, "state", "harvest", f"{d}.json"), None)
        if p:
            past.append(sum(1 for x in p.get("items", []) if x.get("in_window")))
        if len(past) >= 5:
            break
    past.sort()
    med = past[len(past) // 2] if len(past) >= 3 else None
    info["candidates"] = {"today": n_today, "median_same_type": med, "basis_days": len(past),
                          "type": "週末窗" if weekend(day) else "平日窗"}
    if n_today < 5:
        alerts.append(f"🟠 今天窗內候選只有 {n_today} 則，幾乎沒抓到東西，先懷疑抓取壞了")
    elif med and n_today < med * LOW_CANDIDATE_RATIO:
        alerts.append(f"🟠 今天窗內候選 {n_today} 則，不到同類型日子中位數 {med} 則的一半，先懷疑抓取、再判斷新聞少")


def check_qa(day, alerts, info):
    qa = jload(os.path.join(ROOT, "state", f"{day}-qa.json"), None)
    if not qa:
        info["qa"] = "missing"
        return
    info["qa"] = {"errors": len(qa["errors"]), "warnings": len(qa["warnings"]), "fixes": len(qa["fixes"])}
    if qa["errors"]:
        alerts.append(f"🟠 定稿檢查還有 {len(qa['errors'])} 個錯誤沒修：{qa['errors'][0][:60]}"
                      + ("…" if len(qa["errors"]) > 1 else ""))
    broken = qa.get("links", {}).get("broken", 0)
    if broken:
        alerts.append(f"🟠 {broken} 個來源連結失效（404／網域不存在），詳見 state/{day}-qa.json")


def parse_gh_expiry(value):
    """'2027-12-28 03:06:00 UTC' → 台北時間的 datetime（不帶時區）；看不懂就回 None"""
    try:
        v = value.strip().replace(" UTC", "").replace("UTC", "").strip()
        return datetime.strptime(v[:19], "%Y-%m-%d %H:%M:%S") + timedelta(hours=8)
    except (ValueError, AttributeError):
        return None


def github_token():
    tok = os.environ.get("GITHUB_TOKEN", "").strip()
    if tok:
        return tok
    try:   # Mac 手動跑：從 git 憑證拿（不會跳出輸入框）
        out = subprocess.run(["git", "credential", "fill"], input="protocol=https\nhost=github.com\n\n",
                             capture_output=True, text=True, timeout=10,
                             env={**os.environ, "GIT_TERMINAL_PROMPT": "0"}).stdout
        return next((l[9:] for l in out.splitlines() if l.startswith("password=")), "")
    except Exception:  # noqa: BLE001
        return ""


def github_token_expiry():
    """回傳 (結果, 備註)：結果是台北時間 datetime、"never"（沒設到期日）、"invalid"（401）或 None（查不到）"""
    tok = github_token()
    if not tok:
        return None, "沒有 GitHub 憑證，略過"
    req = urllib.request.Request(GITHUB_REPO_API, headers={
        "Authorization": f"Bearer {tok}", "Accept": "application/vnd.github+json",
        "User-Agent": "igaming-daily-health"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            exp = r.headers.get("github-authentication-token-expiration")
    except urllib.error.HTTPError as e:
        return ("invalid", "GitHub 回 401") if e.code == 401 else (None, f"查詢失敗（HTTP {e.code}）")
    except Exception as e:  # noqa: BLE001
        return None, f"查詢失敗（{type(e).__name__}）"
    if not exp:
        return "never", "這把 token 沒有設到期日"
    parsed = parse_gh_expiry(exp)
    return (parsed, "") if parsed else (None, "到期日格式看不懂")


def claude_token_issued(day, state):
    """依 token 指紋判斷是不是換了新 token；回傳推估的發行日（date）或 None（本機沒有長效 token）"""
    tok = os.environ.get("CLAUDE_CODE_OAUTH_TOKEN", "").strip()
    if not tok:
        # v6.7.5：在 Claude 寫稿過程中執行時看不到 token → 讀 run_daily.sh 開跑前記下的紀錄
        rec = state.get("claude") or {}
        return date.fromisoformat(rec["first_seen"]) if rec.get("first_seen") else None
    fp = hashlib.sha256(tok.encode()).hexdigest()[:16]
    rec = state.get("claude") or {}
    if rec.get("fp") != fp:
        # 第一次建檔 → 用已知的更換日；之後指紋變了 → 今天就是新 token 第一次出現的日子
        rec = {"fp": fp, "first_seen": CLAUDE_TOKEN_SEED if not rec else day.isoformat()}
        state["claude"] = rec
    return date.fromisoformat(rec["first_seen"])


def cred_level(days_left):
    if days_left is None:
        return None
    if days_left <= CRED_DIRECT_DAYS:
        return "direct"
    if days_left <= CRED_RED_DAYS:
        return "red"
    if days_left <= CRED_WARN_DAYS:
        return "orange"
    return None


def cred_message(name, exp, days_left, estimated=False):
    if exp is None:
        when, tail = "已經失效", ""
    else:
        when = "已經過期" if days_left < 0 else ("今天到期" if days_left == 0 else f"剩 {days_left} 天")
        tail = f"（{'約 ' if estimated else ''}{exp:%Y-%m-%d} 到期{'，依更換日加一年推估' if estimated else ''}）"
    icon = "🔴" if days_left is None or days_left <= CRED_RED_DAYS else "🟠"
    return f"{icon} {name} {when}{tail}，到期後{CRED_EFFECT[name]}。換法：{CRED_RENEW[name]}"


def send_telegram_direct(text):
    """不經過 GitHub，直接用 NAS 上 bot 的 token 發；任何失敗都回 False（不印出網址，避免 token 進 log）"""
    tok = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat = os.environ.get("TELEGRAM_ALLOWED_CHAT_ID", "606981537").strip()
    if not tok or not chat:
        return False
    data = urllib.parse.urlencode({"chat_id": chat, "text": text, "disable_web_page_preview": "true"}).encode()
    try:
        with urllib.request.urlopen(urllib.request.Request(
                f"https://api.telegram.org/bot{tok}/sendMessage", data=data), timeout=20) as r:
            return bool(json.load(r).get("ok"))
    except Exception:  # noqa: BLE001
        return False


def sourcing_stats(day):
    """v6.7.5：當天日報每則附幾個來源 → {"items", "single", "ratio"}；還沒有日報回傳 None"""
    rep = jload(os.path.join(ROOT, "state", f"{day}-report.json"), None)
    if not isinstance(rep, dict):
        return None
    ns = [len(i.get("sources") or []) for s in rep.get("sections", []) for i in s.get("items", [])]
    if not ns:
        return None
    single = sum(1 for n in ns if n <= 1)
    return {"items": len(ns), "single": single, "ratio": round(single / len(ns), 2)}


def check_sourcing(day, alerts, info):
    """只記數字、不發警報：單一來源比例放進每週迭代清單追蹤"""
    st = sourcing_stats(day)
    if st:
        info["sourcing"] = st


def check_credentials(day, alerts, info):
    state = jload(CRED_STATE, {})
    items, notes = [], {}
    gh, note = github_token_expiry()
    if gh == "invalid":
        items.append(("GitHub token", None, None, False))
    elif isinstance(gh, datetime):
        items.append(("GitHub token", gh.date(), (gh.date() - day).days, False))
    elif note:
        notes["GitHub token"] = note
    issued = claude_token_issued(day, state)
    if issued:
        exp = issued + timedelta(days=CLAUDE_TOKEN_DAYS)
        items.append(("Claude token", exp, (exp - day).days, True))
    else:
        notes["Claude token"] = "沒有 token 紀錄（run_daily.sh 開跑前沒記到），略過"

    info["credentials"] = {n: {"expires": e.isoformat() if e else None, "days_left": d,
                               **({"estimated": True} if est else {})} for n, e, d, est in items}
    info["credentials"].update({n: v for n, v in notes.items()})
    direct, mine = [], []
    for name, exp, d, est in items:
        lv = "direct" if exp is None else cred_level(d)
        if lv:
            msg = cred_message(name, exp, d, est)
            mine.append(msg)
            if lv == "direct":
                direct.append(msg)
    alerts[0:0] = mine
    if direct and state.get("last_direct") != day.isoformat():
        text = f"🚨 iGaming 日報憑證警報 {day}\n\n" + "\n\n".join(direct)
        if send_telegram_direct(text):
            state["last_direct"] = day.isoformat()
            info["credentials"]["direct_sent"] = True
    try:
        jsave(CRED_STATE, state)
    except OSError:
        pass


def append_block(path, alerts):
    try:
        text = open(path, encoding="utf-8").read()
    except FileNotFoundError:
        return False
    i = text.find(BLOCK)
    if i != -1:
        text = text[:i]
    text = text.rstrip() + "\n"
    if alerts:
        text += f"\n{BLOCK}\n" + "\n".join(f"{n}. {a}" for n, a in enumerate(alerts, 1)) + "\n"
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    return True


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", default=datetime.now().strftime("%Y-%m-%d"))
    ap.add_argument("--append")
    ap.add_argument("--record-claude-token", action="store_true",
                    help="只記下 Claude token 指紋與首見日（run_daily.sh 開跑前呼叫），不做其他檢查")
    a = ap.parse_args()
    day = date.fromisoformat(a.date)
    if a.record_claude_token:
        state = jload(CRED_STATE, {})
        issued = claude_token_issued(day, state)
        if issued and os.environ.get("CLAUDE_CODE_OAUTH_TOKEN", "").strip():
            try:
                jsave(CRED_STATE, state)
            except OSError as e:
                print(f"⚠️ Claude token 紀錄寫不進 {CRED_STATE}：{e}")
                return
            exp = issued + timedelta(days=CLAUDE_TOKEN_DAYS)
            print(f"Claude token：首見 {issued}，推估 {exp} 到期（剩 {(exp - day).days} 天）")
        else:
            print("Claude token：本機沒有 CLAUDE_CODE_OAUTH_TOKEN，不記錄")
        return
    alerts, info = [], {}
    check_credits(day, alerts, info)
    check_sources(day, alerts, info)
    check_qa(day, alerts, info)
    check_sourcing(day, alerts, info)
    check_credentials(day, alerts, info)   # 最後跑、但警報插在最前面：到期比其他警報都急
    jsave(os.path.join(HDIR, f"{day}.json"), {"date": day.isoformat(), "alerts": alerts, "info": info})

    c = info.get("credits")
    print(f"# 健康檢查 {day}")
    if isinstance(c, dict):
        print(f"- Firecrawl：今天用了 {c['today_use'] if c['today_use'] is not None else '？'} 點；"
              f"剩 {c['remaining']}/{c['plan']} 點，{c['period_end']} 重置（{c['days_to_reset']} 天），"
              f"每天約 {c['daily_use']} 點（{c['daily_basis']}），撐到重置需約 {c['need_until_reset']} 點")
    else:
        print(f"- Firecrawl：{c}")
    s = info.get("sources")
    if isinstance(s, dict):
        print(f"- 來源：{s['total']} 個，今天失敗 {len(s['failed_today'])}，連續失敗 ≥{FAIL_STREAK_DAYS} 天 {len(s['streak_3d'])}")
    cd = info.get("candidates")
    if cd:
        med = cd["median_same_type"]
        basis = med if med is not None else "資料不足（%d 天）" % cd["basis_days"]
        print(f"- 窗內候選：今天 {cd['today']}（{cd['type']}），同類型中位數 {basis}")
    q = info.get("qa")
    if isinstance(q, dict):
        print(f"- 定稿檢查：錯誤 {q['errors']}、警告 {q['warnings']}、自動修正 {q['fixes']}")
    so = info.get("sourcing")
    if so:
        print(f"- 來源佐證：{so['items']} 則裡 {so['single']} 則只有 1 個來源（{so['ratio']:.0%}）")
    for name, v in (info.get("credentials") or {}).items():
        if isinstance(v, dict):
            left = "已失效" if v["expires"] is None else f"剩 {v['days_left']} 天（{v['expires']}）"
            print(f"- {name}：{left}{'，推估' if v.get('estimated') else ''}")
        elif name != "direct_sent":
            print(f"- {name}：{v}")
    print(f"\n## {BLOCK} {len(alerts)}" if alerts else "\n✓ 沒有警報")
    for n, x in enumerate(alerts, 1):
        print(f"{n}. {x}")
    if a.append:
        ok = append_block(a.append, alerts)
        print(f"\n{'✓ 已附到' if ok else '✗ 找不到'} {a.append}" + ("" if alerts or not ok else "（沒有警報，未附加）"))


if __name__ == "__main__":
    sys.exit(main())
