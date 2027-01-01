#!/usr/bin/env python3
"""
每週迭代清單（2026-12-28 起）：把一週的「抓取失敗、品質備註、候選量、額度」整理成一份待修清單，
並驗證上週清單裡的項目有沒有修好，讓同樣的問題不會每天在 Telegram 重複出現卻沒人處理。

  python3 scripts/weekly_review.py --date <DATE>
      寫 docs/iteration/<YYYY-Www>.md（DATE 所在的 ISO 週），印出摘要
  python3 scripts/weekly_review.py --date <DATE> --append state/pending_telegram.txt
      另外在 Telegram 訊息最後附一行「🛠️ 每週迭代清單」＋連結（重跑會先移除舊的那段）

由 run_daily.sh 在每週一日報成功後呼叫。資料來源（全部是 repo 裡已有的檔案，不連網、不花額度）：
  state/health/<date>.json        每天的警報、失敗來源、候選量、Firecrawl 額度
  state/health/source_streaks.json 各來源連續失敗天數
  state/harvest/<date>.md          失敗來源的錯誤訊息
  git log 的「daily: <date> report」commit 裡的 state/pending_telegram.txt 「📝 品質備註」段
"""
import argparse
import json
import os
import re
import subprocess
from datetime import date, timedelta

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUTDIR = os.path.join(ROOT, "docs", "iteration")
BLOCK = "🛠️ 每週迭代清單"
REPO_URL = "https://github.com/igaming-pulse/igaming-daily/blob/test-publish/docs/iteration/"
STREAK_MIN = 3


def jload(p, default=None):
    try:
        with open(p, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, json.JSONDecodeError):
        return default


def week_id(d):
    y, w, _ = d.isocalendar()
    return f"{y}-W{w:02d}"


def harvest_errors(d):
    """state/harvest/<d>.md 的失敗行 → {來源名: 錯誤訊息}。"""
    out = {}
    try:
        text = open(os.path.join(ROOT, "state", "harvest", f"{d}.md"), encoding="utf-8").read()
    except OSError:
        return out
    for m in re.finditer(r"^- (?:⚠️ )?(.+?)（[^（）]*(?:（[^（）]*）)?[^（）]*）：失敗\s*(.*)$", text, re.M):
        out.setdefault(m.group(1).strip(), m.group(2).strip()[:160])
    return out


def quality_notes(d):
    """那天 daily commit 裡的 Telegram 預存訊息 → 「📝 品質備註」段的條目。"""
    try:
        c = subprocess.run(["git", "-C", ROOT, "log", "-1", "--format=%h", f"--grep=^daily: {d} report$"],
                           capture_output=True, text=True, timeout=30).stdout.strip()
        if not c:
            return []
        body = subprocess.run(["git", "-C", ROOT, "show", f"{c}:state/pending_telegram.txt"],
                              capture_output=True, text=True, timeout=30).stdout
    except Exception:  # noqa: BLE001
        return []
    m = re.search(r"📝[^\n]*\n(.*?)(?:\n\s*\n(?:⚙️|📚|🛠️)|\Z)", body, re.S)
    if not m:
        return []
    items = re.split(r"\n(?=\d+\.\s)", m.group(1).strip())
    return [re.sub(r"\s+", " ", re.sub(r"^\d+\.\s*", "", x)).strip() for x in items if x.strip()]


def prev_open_items(this_week):
    """上週清單「🔴 待修來源」裡的來源名。"""
    files = sorted(f for f in os.listdir(OUTDIR) if f.endswith(".md") and f[:-3] < this_week) if os.path.isdir(OUTDIR) else []
    if not files:
        return None, []
    text = open(os.path.join(OUTDIR, files[-1]), encoding="utf-8").read()
    sec = text.split("## 🔴 待修來源", 1)[-1].split("\n## ", 1)[0] if "## 🔴 待修來源" in text else ""
    return files[-1][:-3], re.findall(r"^- \[ \] \*\*(.+?)\*\*", sec, re.M)


def disabled_sources():
    """sources.md「已停用」分類裡的來源名（停用的不會再有成功紀錄，驗證時另外標示）。"""
    try:
        text = open(os.path.join(ROOT, "sources", "sources.md"), encoding="utf-8").read()
    except OSError:
        return set()
    sec = text.split("## 已停用", 1)[-1] if "## 已停用" in text else ""
    return {m.group(1).strip() for m in re.finditer(r"^\| ([^|]+?) \|", sec, re.M)} - {"名稱", "------"}


def build(d):
    days = [d - timedelta(days=i) for i in range(6, -1, -1)]
    healths = {x: jload(os.path.join(ROOT, "state", "health", f"{x}.json")) for x in days}
    streaks = jload(os.path.join(ROOT, "state", "health", "source_streaks.json"), {})
    errs = {}
    for x in days:                       # 用最近一次的錯誤訊息
        errs.update(harvest_errors(x))
    wk = week_id(d)

    # 🔴 待修來源：目前仍連續失敗 ≥3 天（最後一次紀錄在這週內）
    off_now = disabled_sources()
    open_src = sorted(((n, v["fail"]) for n, v in streaks.items()
                       if v.get("fail", 0) >= STREAK_MIN and v.get("last", "") >= str(days[0]) and n not in off_now),
                      key=lambda kv: -kv[1])
    # ✅ 上週清單驗證
    prev_wk, prev_items = prev_open_items(wk)
    off = disabled_sources()
    stopped = [n for n in prev_items if n in off]
    fixed = [n for n in prev_items if n not in off and streaks.get(n, {}).get("fail", 0) == 0]
    still = [n for n in prev_items if n not in off and streaks.get(n, {}).get("fail", 0) > 0]

    L = [f"# 每週迭代清單 {wk}", "",
         f"> 產生日：{d}（涵蓋 {days[0]} ～ {d}）。由 `scripts/weekly_review.py` 在週一日報後自動產生。",
         "> 用法：在 Claude Code 說「處理本週迭代清單」，逐項修完後，下週一的清單會自動驗證有沒有修好。", ""]

    L += ["## ✅ 上週清單驗證", ""]
    if prev_wk is None:
        L += ["（第一份清單，沒有上週可以比對）", ""]
    elif not prev_items:
        L += [f"上週（{prev_wk}）沒有待修來源。", ""]
    else:
        L += [f"上週（{prev_wk}）列了 {len(prev_items)} 個待修來源：已恢復 {len(fixed)}、仍失敗 {len(still)}、已停用 {len(stopped)}。", ""]
        L += ([f"- ✅ {n}" for n in fixed] + [f"- ❌ {n}（已連續失敗 {streaks[n]['fail']} 天）" for n in still]
              + [f"- ⏸ {n}（已停用）" for n in stopped] + [""])

    L += ["## 🔴 待修來源", ""]
    if open_src:
        L += [f"- [ ] **{n}**：連續失敗 {k} 天｜{errs.get(n, '（這週的抓取紀錄沒有錯誤訊息）')}" for n, k in open_src] + [""]
    else:
        L += ["沒有連續失敗 ≥3 天的來源。", ""]

    L += ["## 📝 品質備註彙整（每天 Telegram 的「📝 品質備註」）", ""]
    any_note = False
    for x in days:
        notes = quality_notes(x)
        if notes:
            any_note = True
            L += [f"**{x}（週{'一二三四五六日'[x.weekday()]}）**"] + [f"- {n}" for n in notes] + [""]
    if not any_note:
        L += ["這週沒有品質備註。", ""]

    L += ["## 📊 候選量與額度", "", "| 日期 | 窗內候選 | 同類型中位數 | 失敗來源數 | Firecrawl 剩餘 | 定稿錯誤 | 單一來源 |",
          "|---|---|---|---|---|---|---|"]
    so_items = so_single = 0
    low = []
    for x in days:
        h = healths.get(x) or {}
        info = h.get("info", {})
        c = info.get("candidates", {})
        cr = info.get("credits", {}) or {}
        today, med = c.get("today"), c.get("median_same_type")
        if today is not None and med and today < med * 0.5:
            low.append(str(x))
        L.append(f"| {x} | {today if today is not None else '—'} | {med or '—'} | "
                 f"{len(info.get('sources', {}).get('failed_today', [])) if h else '—'} | "
                 f"{cr.get('remaining', '—')} | {info.get('qa', {}).get('errors', '—')} | {_so_cell(x, info)} |")
        so = info.get("sourcing") or sourcing_from_report(x)
        if so:
            so_items += so["items"]
            so_single += so["single"]
    L += [""]
    # v6.7.5：單一來源比例（2026-12 基準 63%）；同題配對上線後追蹤有沒有下降
    if so_items:
        L += [f"🔗 本週單一來源：{so_items} 則裡 {so_single} 則（{so_single / so_items:.0%}）；"
              f"2026-12 基準 {SOURCING_BASELINE:.0%}（同題配對 v6.7.5 上線前）", ""]
    if low:
        L += [f"⚠️ 候選量低於中位數一半：{'、'.join(low)}（多半是抓取壞了，不一定是淡季）", ""]

    todo = len(open_src)
    summary = {"week": wk, "todo": todo, "fixed": len(fixed), "still": len(still), "prev": prev_wk,
               "low_days": low, "file": f"docs/iteration/{wk}.md"}
    return "\n".join(L), summary


SOURCING_BASELINE = 0.63   # 2026-12-01～2027-01-02：413 則裡 260 則只有 1 個來源


def sourcing_from_report(x):
    """health json 沒記（v6.7.5 以前）→ 直接數那天日報每則的來源數"""
    rep = jload(os.path.join(ROOT, "state", f"{x}-report.json"))
    if not isinstance(rep, dict):
        return None
    ns = [len(i.get("sources") or []) for s in rep.get("sections", []) for i in s.get("items", [])]
    if not ns:
        return None
    single = sum(1 for n in ns if n <= 1)
    return {"items": len(ns), "single": single}


def _so_cell(x, info):
    so = info.get("sourcing") or sourcing_from_report(x)
    return f"{so['single']}/{so['items']}" if so else "—"


def append_block(path, s):
    try:
        text = open(path, encoding="utf-8").read()
    except OSError:
        return False
    text = re.sub(r"\n*" + re.escape(BLOCK) + r".*?(?=\n\n\S|\Z)", "", text, flags=re.S).rstrip("\n")
    verify = f"；上週 {s['prev']} 已修好 {s['fixed']}、仍失敗 {s['still']}" if s["prev"] and (s["fixed"] or s["still"]) else ""
    line = f"{BLOCK}（{s['week']}）：待修 {s['todo']} 項{verify}\n{REPO_URL}{s['week']}.md"
    with open(path, "w", encoding="utf-8") as f:
        f.write(f"{text}\n\n{line}\n")
    return True


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", required=True)
    ap.add_argument("--append")
    a = ap.parse_args()
    d = date.fromisoformat(a.date)
    md, s = build(d)
    os.makedirs(OUTDIR, exist_ok=True)
    with open(os.path.join(ROOT, s["file"]), "w", encoding="utf-8") as f:
        f.write(md + "\n")
    print(f"✓ {s['file']}：待修 {s['todo']} 項；上週 {s['prev'] or '—'} 已修 {s['fixed']}、仍失敗 {s['still']}")
    if a.append:
        print("✓ 已附在 Telegram 訊息最後" if append_block(a.append, s) else f"⚠️ 找不到 {a.append}，沒有附上")


if __name__ == "__main__":
    main()
