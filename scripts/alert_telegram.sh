#!/usr/bin/env bash
# 即時警報（2026-10-11）：日報一失敗、或開跑前檢查不過，就馬上發 Telegram，不等早上的推播排程。
#
#   bash scripts/alert_telegram.sh "<標題>" "<原因／建議動作（可多行）>"
#
# 做法：把警報文字寫成 state/pending_alert_<DATE>.txt → 只 commit 這個檔並推上 test-publish
#       → dispatch telegram-test-0640.yml（alert=true，不經守門員、不算「今天的日報推播」）。
# 憑證用 macOS 鑰匙圈裡的 git 憑證，不寫進任何檔案。失敗不影響呼叫端（一律 exit 0）。
set -uo pipefail

REPO="${IGAMING_REPO:-$HOME/igaming-daily}"
cd "$REPO" || exit 0
DATE=$(TZ=Asia/Taipei date +%F)
NOW=$(TZ=Asia/Taipei date '+%H:%M')
TITLE="${1:-日報異常}"
BODY="${2:-}"
F="state/pending_alert_${DATE}.txt"

MAC_LABEL="13' v"; MACHINE="${IGAMING_MACHINE:-$MAC_LABEL}"
printf '🚨 iGaming 日報即時警報 %s %s（%s）\n%s\n\n%s\n\n詳細紀錄：%s/state/run.log\n' "$DATE" "$NOW" "$MACHINE" "$TITLE" "$BODY" "$REPO" > "$F"

# v6.7.4（2027-01-02）：GitHub 那條路走不通時，改用本機 bot 的 token 直接發 Telegram。
# 12/21～12/27 GitHub token 過期，警報本身也推不上 GitHub，6 天都沒人知道 —— 這條備援就是補這個洞。
# token 用 curl -K -（從 stdin 讀網址），不放在命令列參數，ps 看不到、也不會進 log。
direct_send() {
  [ -n "${TELEGRAM_BOT_TOKEN:-}" ] || { echo "  [alert] ✗ 也沒有 TELEGRAM_BOT_TOKEN，無法直接發 Telegram"; return 0; }
  # 另存暫存檔再加註記：不改動 $F，免得 repo 留下沒提交的改動、卡住下一次 git pull
  local tmp ok
  tmp=$(mktemp) || return 0
  { cat "$F"; printf '\n（GitHub 這條路走不通：%s。這則由 %s 直接發出）\n' "$1" "$MACHINE"; } > "$tmp"
  ok=$(printf 'url = "https://api.telegram.org/bot%s/sendMessage"\n' "$TELEGRAM_BOT_TOKEN" \
    | curl -s -m 20 -K - --data-urlencode "chat_id=${TELEGRAM_ALLOWED_CHAT_ID:-606981537}" \
        --data-urlencode "text@${tmp}" -d "disable_web_page_preview=true" 2>/dev/null | grep -o '"ok":true')
  rm -f "$tmp"
  [ -n "$ok" ] && echo "  [alert] ✓ 已從 ${MACHINE} 直接發 Telegram：${TITLE}" || echo "  [alert] ✗ 直接發 Telegram 也失敗"
}

git add "$F" >/dev/null 2>&1
git commit -q -m "alert: ${DATE} ${TITLE}" -- "$F" >/dev/null 2>&1
git push -q >/dev/null 2>&1 || { git pull -q --rebase >/dev/null 2>&1 && git push -q >/dev/null 2>&1; } \
  || { echo "  [alert] ✗ 警報內容推不上 GitHub，改從本機直接發"; direct_send "推不上 GitHub"; exit 0; }

TOKEN=$(printf "protocol=https\nhost=github.com\n\n" | git credential fill 2>/dev/null | sed -n 's/^password=//p')
[ -n "$TOKEN" ] || { echo "  [alert] ✗ 取不到 GitHub 憑證，改從本機直接發"; direct_send "取不到 GitHub 憑證"; exit 0; }
code=$(curl -s -o /dev/null -w "%{http_code}" -X POST \
  -H "Authorization: Bearer ${TOKEN}" -H "Accept: application/vnd.github+json" \
  "https://api.github.com/repos/igaming-pulse/igaming-daily/actions/workflows/telegram-test-0640.yml/dispatches" \
  -d "{\"ref\":\"main\",\"inputs\":{\"dry_run\":\"false\",\"alert\":\"true\",\"report_date\":\"${DATE}\",\"pending_path\":\"${F}\",\"msg_prefix\":\" \"}}")
if [ "$code" = "204" ]; then
  echo "  [alert] ✓ 已發即時警報：${TITLE}"
else
  echo "  [alert] ✗ 即時警報觸發失敗（HTTP ${code}），改從本機直接發"
  direct_send "GitHub Actions 觸發失敗（HTTP ${code}）"
fi
exit 0
