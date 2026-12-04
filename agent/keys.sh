# API キーを、画面に表示せずに入力して環境変数に入れる (bash / zsh 用)。
#
# Termux で (実行ではなく、読み込む):
#   . ./keys.sh           入力して、このシェルに設定する
#   . ./keys.sh save      入力して、ホームのファイル (自分だけ読める) にも保存する
#   . ./keys.sh load      保存してあるキーを読み込む
#
# キーは端末上でだけ入力する。チャットやメモに貼らない。
# 入力中の文字は表示されないので、USB 経由の画面取得にも映らない。
# 使わないサービスは、何も入れずに Enter で飛ばす。

_sumahho_keys() {
  local mode="${1:-}" file="$HOME/.sumahho-chan-keys" name value tmp failed=0
  if [ -z "${BASH_VERSION:-}${ZSH_VERSION:-}" ]; then
    echo "bash か zsh で読み込んでください (入力を隠す read -s を使うため)"; return 1
  fi
  if [ "$mode" = "load" ]; then
    if [ ! -f "$file" ]; then echo "保存されたキーがありません: $file"; return 1; fi
    if . "$file"; then echo "読み込みました: $file"; else echo "読み込めませんでした: $file"; return 1; fi
  else
    for name in ANTHROPIC_API_KEY SAKURA_AI_TOKEN AMIVOICE_APPKEY OPENAI_API_KEY; do
      printf '%s (表示されません。使わなければ Enter): ' "$name"
      IFS= read -rs value || { echo; echo "入力を中止しました"; return 1; }  # read -s は中断しても端末の表示設定を戻す
      echo
      if [ -n "$value" ]; then export "$name=$value"; fi
    done
    if [ "$mode" = "save" ]; then
      # 最初から自分だけ読める一時ファイルに書き、書き終えてから置き換える (既存ファイルの権限に左右されない)
      tmp="$(mktemp "$file.XXXXXX")" || { echo "保存できませんでした: $file"; return 1; }
      for name in ANTHROPIC_API_KEY SAKURA_AI_TOKEN AMIVOICE_APPKEY OPENAI_API_KEY; do
        eval "value=\${$name:-}"
        if [ -n "$value" ]; then  # 値の中の ' は '\'' に直して、単一引用符で囲む
          printf "export %s='%s'\n" "$name" "$(printf '%s' "$value" | sed "s/'/'\\\\''/g")" >> "$tmp" || failed=1
        fi
      done
      if [ "$failed" = 0 ] && mv -f "$tmp" "$file"; then
        echo "保存しました: $file (次回は . ./keys.sh load)"
      else
        rm -f "$tmp"; echo "保存できませんでした: $file"; return 1
      fi
    fi
  fi
  # 設定の有無だけを表示する (値は出さない)
  for name in ANTHROPIC_API_KEY SAKURA_AI_TOKEN AMIVOICE_APPKEY OPENAI_API_KEY; do
    eval "value=\${$name:-}"
    if [ -n "$value" ]; then echo "  $name: 設定あり"; else echo "  $name: なし"; fi
  done
}
_sumahho_keys "${1:-}"
_sumahho_keys_status=$?
unset -f _sumahho_keys
eval "unset _sumahho_keys_status; return $_sumahho_keys_status"
