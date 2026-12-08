#!/bin/bash
# 本番機（Debian 13）の設定（ADR 0027・0038・0050）。docs/design/cutover.md の順に、root で動かす。何度動かしても同じ結果になる。
# Proxmox VE の VM の中（ADR 0057 の VM-1）でも使う。VM の中では、ふた・充電・ディスクの健康を飛ばす（本物の機械が見えないため。土台は NeoInfra の setup-pve.sh が受け持つ）
#
#   sudo bash setup-host.sh base        OS の設定（更新・ユーザー・ファイアウォール・SSH・ふた・充電・ディスクの健康・見張りへの合図）。この段階では家の LAN から SSH できる
#   sudo bash setup-host.sh install DIR DIR（work・deploy・requirements.txt があるフォルダ）のコードを /opt/neplector に置く。起動も enable もしない
#   sudo bash setup-host.sh tailscale   Tailscale を入れる。ログインは発案者がブラウザで行う
#   sudo --preserve-env=SSH_CONNECTION bash setup-host.sh lockdown    SSH を Tailscale からだけにする。Tailscale 経由でつないでいないと、締め出されるので断る
#   sudo bash setup-host.sh heartbeat   外の見張りサービスの合図の URL を置く（標準入力から1行。ADR 0050 判断2）
#   sudo bash setup-host.sh tunnel      API を公開するための cloudflared を入れる（動かすのは、Tunnel を作ってから。cutover.md の5）
#   sudo bash setup-host.sh admin       見張りの管理画面を動かし、tailscale serve で Tailscale の中にだけ出す（ADR 0054。cutover.md の7）
#   sudo bash setup-host.sh finish      設定のあいだのパスワードなしの sudo を消す
#   sudo bash setup-host.sh check       今の状態を確かめる（変更しない）
set -euo pipefail

ROOT=/opt/neplector
FIXED_KERNEL=6.12.113-1   # CVE-2026-98432 が直った版（ADR 0038 判断2）

need_root() { [ "$(id -u)" = 0 ] || { echo "sudo で動かしてください"; exit 1; }; }
# VM の中か（ADR 0057 判断5）。コンテナの中は想定しない
in_vm() { systemd-detect-virt --vm -q; }

# VM の中のスワップ（ADR 0057 判断7）。VM-1 のメモリは 1GB と小さく、クラウド版の Debian にはスワップが無い。
# 足りなくなったときに bot が強制終了されないよう、1GB のスワップを置く。ふだんは使わない（swappiness 10）
SWAPFILE=/swapfile
vm_swap() {
  if [ ! -f "$SWAPFILE" ]; then
    fallocate -l 1G "$SWAPFILE"
    chmod 600 "$SWAPFILE"
    mkswap -q "$SWAPFILE"
  fi
  grep -q "^$SWAPFILE " /etc/fstab || echo "$SWAPFILE none swap sw 0 0" >> /etc/fstab
  swapon --show=NAME --noheadings | grep -qx "$SWAPFILE" || swapon "$SWAPFILE"
  echo 'vm.swappiness = 10' > /etc/sysctl.d/90-neplector-swap.conf
  sysctl -q -p /etc/sysctl.d/90-neplector-swap.conf
}

base() {
  . /etc/os-release
  [ "${VERSION_ID:-}" = 13 ] && [ "${ID:-}" = debian ] || { echo "Debian 13 だけを想定しています（今：${PRETTY_NAME:-不明}）"; exit 1; }
  local admin="${SUDO_USER:-}"
  [ -n "$admin" ] && [ -s "$(getent passwd "$admin" | cut -d: -f6)/.ssh/authorized_keys" ] || {
    echo "SSH の鍵が入っていません。パスワードの SSH を止めると締め出されるので、やめます（VM-1 の鍵は cloud-init で入る。NeoInfra の docs/pve-migration.md の4）"; exit 1; }

  export DEBIAN_FRONTEND=noninteractive
  apt-get update -qq
  apt-get full-upgrade -y -qq
  apt-get install -y -qq python3 python3-venv sqlite3 nftables unattended-upgrades needrestart curl ca-certificates rsync
  # VM の中では、土台からの「止まって」「写すあいだ書くのを待って」を受けるための qemu-guest-agent を入れる。本物の機械ではディスクの健康を見る
  if in_vm; then apt-get install -y -qq qemu-guest-agent; else apt-get install -y -qq smartmontools; fi
  timedatectl set-timezone Asia/Tokyo

  # OS のユーザー（ADR 0025 判断4）。どちらもログインできない
  getent group neplector-data >/dev/null || groupadd --system neplector-data
  id neplector >/dev/null 2>&1 || useradd --system --gid neplector-data --home-dir "$ROOT" --no-create-home --shell /usr/sbin/nologin neplector
  id neplector-api >/dev/null 2>&1 || useradd --system --user-group --home-dir "$ROOT" --no-create-home --shell /usr/sbin/nologin neplector-api
  usermod -aG neplector-data neplector-api

  # 安全のための更新を自動で入れ、再起動が要るものは朝の取り込みの後にする（ADR 0027 判断4）
  cat > /etc/apt/apt.conf.d/20auto-upgrades <<'EOF'
APT::Periodic::Update-Package-Lists "1";
APT::Periodic::Unattended-Upgrade "1";
EOF
  cat > /etc/apt/apt.conf.d/52neplector-upgrades <<'EOF'
Unattended-Upgrade::Automatic-Reboot "true";
Unattended-Upgrade::Automatic-Reboot-Time "05:30";
Unattended-Upgrade::Remove-Unused-Kernel-Packages "true";
// Debian のほかに入れたもの（外とつながるプログラム）も、自動で更新する。名前は `apt-cache policy` の o= で確かめた（2026-11-16）
Unattended-Upgrade::Origins-Pattern {
  "origin=Tailscale";
  "origin=cloudflared";
};
EOF

  # VM の中では、ふた・充電は土台（NeoInfra の setup-pve.sh）が受け持つ
  if in_vm; then
    systemctl enable --now qemu-guest-agent >/dev/null 2>&1 || echo "qemu-guest-agent を動かせませんでした（土台で VM の agent を有効にしてから、もう一度 base）"
    vm_swap
  else
    laptop_setup
  fi

  # SSH：鍵だけ。root は入れない（ADR 0027 判断2）
  cat > /etc/ssh/sshd_config.d/90-neplector.conf <<'EOF'
PasswordAuthentication no
KbdInteractiveAuthentication no
PermitRootLogin no
X11Forwarding no
EOF
  sshd -t
  systemctl reload ssh

  watch_setup

  write_firewall "lan"
  echo "base：完了。次は install"
}

# ふたを閉じても、AC が抜けても止まらない。充電の上限（つなぎっぱなしで電池を傷めない。IdeaPad の機能）
laptop_setup() {
  mkdir -p /etc/systemd/logind.conf.d
  cat > /etc/systemd/logind.conf.d/neplector.conf <<'EOF'
[Login]
HandleLidSwitch=ignore
HandleLidSwitchExternalPower=ignore
HandleLidSwitchDocked=ignore
EOF
  systemctl mask --now sleep.target suspend.target hibernate.target hybrid-sleep.target >/dev/null
  systemctl restart systemd-logind

  cat > /etc/systemd/system/battery-conservation.service <<'EOF'
[Unit]
Description=Limit battery charge (IdeaPad conservation mode)
ConditionPathExistsGlob=/sys/bus/platform/drivers/ideapad_acpi/*/conservation_mode

[Service]
Type=oneshot
ExecStart=/bin/sh -c 'for f in /sys/bus/platform/drivers/ideapad_acpi/*/conservation_mode; do echo 1 > "$f"; done'

[Install]
WantedBy=multi-user.target
EOF
  systemctl daemon-reload
  systemctl enable --now battery-conservation.service >/dev/null || echo "充電の上限を設定できませんでした（動作には影響しません）"
}

# 入ってくるつながりは基本すべて拒否（ADR 0027 判断2）。mode=lan のあいだだけ、家の LAN からの SSH を許す
write_firewall() {
  local lan_rule=""
  if [ "$1" = lan ]; then
    lan_rule='    tcp dport 22 ip saddr { 10.0.0.0/8, 172.16.0.0/12, 192.168.0.0/16 } accept comment "setup only"'
  fi
  cat > /etc/nftables.conf <<EOF
#!/usr/sbin/nft -f
flush ruleset
table inet filter {
  chain input {
    type filter hook input priority 0; policy drop;
    iif lo accept
    ct state established,related accept
    ct state invalid drop
    meta l4proto { icmp, ipv6-icmp } limit rate 10/second accept
    iifname "tailscale0" tcp dport 22 accept
$lan_rule
    udp dport 41641 accept comment "tailscale direct"
    limit rate 5/minute log prefix "neplector-drop: " level info
  }
  chain forward {
    type filter hook forward priority 0; policy drop;
  }
  chain output {
    type filter hook output priority 0; policy accept;
  }
}
EOF
  nft -c -f /etc/nftables.conf
  systemctl enable nftables >/dev/null
  systemctl restart nftables
}

# 外の見張りへの合図とディスクの健康（ADR 0050）。合図の URL は heartbeat で置く。置くまでは何も送らない
HEARTBEAT_ENV=/etc/neplector/heartbeat.env
watch_setup() {
  install -d -m 700 /etc/neplector

  # 5分ごとに、本体と API の両方が動いているときだけ合図を送る
  # 動いているかの確かめは、絞った状態の外（+、root）で行う。DynamicUser の中では systemctl が
  # systemd につながれず（Transport endpoint is not connected）、いつも「動いていない」になっていた（2026-11-17）。
  # 動いていなければ ExecCondition が 1〜254 を返し、合図を送らずに飛ばす（失敗にはしない）。
  # healthchecks.io は、無い見張りの URL にも 200 で「OK (not found)」と返すので、返事が「OK」ちょうどのときだけ成功にする
  cat > /etc/systemd/system/neplector-heartbeat.service <<'EOF'
[Unit]
Description=Tell the outside watcher that Neplector is running (ADR 0050)
ConditionPathExists=/etc/neplector/heartbeat.env
After=network-online.target
Wants=network-online.target

[Service]
Type=oneshot
DynamicUser=yes
EnvironmentFile=/etc/neplector/heartbeat.env
ExecCondition=+/bin/systemctl is-active -q neplector neplector-api
ExecStart=/bin/sh -c 'r=$$(curl -fsS -m 10 --retry 2 "$$HEARTBEAT_URL") || exit 1; [ "$$r" = OK ] || { echo "heartbeat not accepted: $$r" >&2; exit 1; }'
NoNewPrivileges=yes
ProtectSystem=strict
ProtectHome=yes
PrivateTmp=yes
PrivateDevices=yes
RestrictAddressFamilies=AF_INET AF_INET6 AF_UNIX
EOF
  cat > /etc/systemd/system/neplector-heartbeat.timer <<'EOF'
[Unit]
Description=Every 5 minutes, tell the outside watcher that Neplector is running (ADR 0050)

[Timer]
# 時計の5分おき（OnUnitActiveSec だと、合図を飛ばしたあとに次が来ないことがある）
OnCalendar=*:0/5

[Install]
WantedBy=timers.target
EOF

  # ディスクに悪い兆しがあれば、合図の URL に /fail で知らせる（ディスクの名前と兆しの種類だけ）
  cat > /usr/local/sbin/neplector-disk-alert <<'EOF'
#!/bin/sh
# smartd が悪い兆しを見つけたときに呼ばれる（ADR 0050 判断4）
[ -r /etc/neplector/heartbeat.env ] || exit 0
. /etc/neplector/heartbeat.env
exec curl -fsS -m 10 --retry 3 -o /dev/null --data-raw "disk ${SMARTD_DEVICE:-?}: ${SMARTD_FAILTYPE:-?}" "$HEARTBEAT_URL/fail"
EOF
  chmod 755 /usr/local/sbin/neplector-disk-alert
  systemctl daemon-reload
  systemctl enable --now neplector-heartbeat.timer >/dev/null
  # VM の中のディスクは仮のもので、健康は見られない。土台（NeoInfra の setup-pve.sh heartbeat）が見る
  in_vm && return 0
  # すべてのディスクを見る。週に1回（日曜 3時）短い自己検査。止まっているディスクは起こさない。続くあいだは1日1回知らせる
  cat > /etc/smartd.conf <<'EOF'
# ADR 0050 判断4（setup-host.sh が書く）
DEVICESCAN -a -o on -S on -n standby,q -s (S/../../7/03) -W 4,50,60 -m root -M daily -M exec /usr/local/sbin/neplector-disk-alert
EOF
  systemctl enable smartmontools >/dev/null
  systemctl restart smartmontools || echo "smartmontools を動かせませんでした（ディスクの健康を見られません。journalctl -u smartmontools）"
}

heartbeat_set() {
  local url
  read -r url || true
  [[ "$url" =~ ^https://[A-Za-z0-9./:_-]+$ ]] || { echo "https:// で始まる URL を1行で渡してください"; exit 1; }
  install -d -m 700 /etc/neplector
  ( umask 077; printf 'HEARTBEAT_URL=%s\n' "$url" > "$HEARTBEAT_ENV" )
  watch_setup   # 合図の処理の設定も新しくする（何度行ってもよい）
  echo "heartbeat：合図の URL を置きました。いま1回送ります"
  if systemctl start neplector-heartbeat.service && [ "$(systemctl show -p Result --value neplector-heartbeat.service)" = success ]; then
    echo "heartbeat：送りました。見張りの画面の Events に OK が増えたことを確かめてください（本体か API が止まっていると、送らずに飛ばします）"
  else
    echo "heartbeat：送れませんでした。sudo journalctl -u neplector-heartbeat -n 20 を見てください（URL の見張りが無いと、ここで止まります）"
  fi
}

install_code() {
  local from="${1:?コードのフォルダを指定してください}"
  [ -d "$from/work/neplector" ] && [ -f "$from/requirements.txt" ] || { echo "$from に work/neplector と requirements.txt がありません"; exit 1; }
  mkdir -p "$ROOT"
  rsync -a --delete --exclude __pycache__ --exclude tests "$from/work/" "$ROOT/work/"
  install -m 644 "$from/requirements.txt" "$ROOT/requirements.txt"
  chown -R root:root "$ROOT/work" "$ROOT/requirements.txt"
  chmod -R go-w "$ROOT/work"
  chmod 755 "$ROOT"
  [ -x "$ROOT/.venv/bin/python" ] || python3 -m venv "$ROOT/.venv"
  "$ROOT/.venv/bin/pip" install -q -r "$ROOT/requirements.txt"
  fix_permissions
  install -m 644 "$from/deploy/neplector.service" "$from/deploy/neplector-api.service" "$from/deploy/neplector-admin.service" /etc/systemd/system/
  systemctl daemon-reload
  # ここでは enable しない。enable すると、再起動のたびに起動しようとし、data を置いている途中でも動き出す（2026-11-16 に本物の Debian で分かった）。
  # 起動と enable は、切り替えのとき（cutover.md の3）に `systemctl enable --now` で行う。すでに動いているものは、そのまま
  echo "install：完了（起動も、再起動のあとの自動起動も、まだ設定していません。すでに動かしているなら、今の状態のままです）"
}

# data の権限（ADR 0025 判断4）。API は data を読めるが、private.db と .env は読めない
fix_permissions() {
  mkdir -p "$ROOT/data/api" "$ROOT/data/logs" "$ROOT/data/admin"
  chown -R neplector:neplector-data "$ROOT/data"
  find "$ROOT/data" -type d -exec chmod 2750 {} +
  find "$ROOT/data" -type f -exec chmod 640 {} +
  chmod 2770 "$ROOT/data/api" "$ROOT/data/logs" "$ROOT/data/admin"
  find "$ROOT/data" -maxdepth 1 -name 'private.db*' -exec chmod 600 {} +
  # API が書き足すファイルは、API のユーザーのものにする。本体のものにすると、API が問い合わせの記録を書けずに止まる
  # （別の機械から移したファイルと、動いている機械で permissions をやり直したとき。2026-11-16）
  local name
  for name in logs/api-access.jsonl api/alerts.jsonl api/places.json api/stopped.json admin/passkeys.json admin/enroll.json admin/machine-history.jsonl; do
    if [ -f "$ROOT/data/$name" ]; then chown neplector-api:neplector-data "$ROOT/data/$name"; fi
  done
  if [ -f "$ROOT/.env" ]; then chown neplector:neplector "$ROOT/.env" 2>/dev/null || chown neplector "$ROOT/.env"; chmod 600 "$ROOT/.env"; fi
}

tailscale_install() {
  local codename; codename=$(. /etc/os-release; echo "$VERSION_CODENAME")
  curl -fsSL "https://pkgs.tailscale.com/stable/debian/$codename.noarmor.gpg" -o /usr/share/keyrings/tailscale-archive-keyring.gpg
  curl -fsSL "https://pkgs.tailscale.com/stable/debian/$codename.tailscale-keyring.list" -o /etc/apt/sources.list.d/tailscale.list
  apt-get update -qq
  apt-get install -y -qq tailscale
  systemctl enable --now tailscaled >/dev/null
  echo "Tailscale を入れました。発案者が次を打って、出た URL をブラウザで開いてログインします： sudo tailscale up"
}

# API を公開するための Cloudflare Tunnel（ADR 0026 判断4・0027 判断1・2）。内側から Cloudflare へつなぎに行くだけで、入り口は開けない。
# ここで入れるのは、プログラム・専用のユーザー・systemd の設定まで。Tunnel を作ること（Cloudflare へのログインが要る）は cutover.md の5
tunnel_install() {
  curl -fsSL https://pkg.cloudflare.com/cloudflare-main.gpg -o /usr/share/keyrings/cloudflare-main.gpg
  echo 'deb [signed-by=/usr/share/keyrings/cloudflare-main.gpg] https://pkg.cloudflare.com/cloudflared any main' > /etc/apt/sources.list.d/cloudflared.list
  apt-get update -qq
  DEBIAN_FRONTEND=noninteractive apt-get install -y -qq cloudflared
  id cloudflared >/dev/null 2>&1 || useradd --system --user-group --home-dir /nonexistent --no-create-home --shell /usr/sbin/nologin cloudflared
  # 設定（config.yml）と Tunnel の鍵（<ID>.json）を置く場所。cloudflared のユーザーは読めるだけ
  install -d -m 750 -o root -g cloudflared /etc/cloudflared
  cat > /etc/systemd/system/cloudflared.service <<'EOF'
[Unit]
Description=Cloudflare Tunnel for the Neplector API (ADR 0027)
After=network-online.target
Wants=network-online.target
ConditionPathExists=/etc/cloudflared/config.yml

[Service]
Type=simple
User=cloudflared
Group=cloudflared
ExecStart=/usr/bin/cloudflared --no-autoupdate --config /etc/cloudflared/config.yml tunnel run
Restart=always
RestartSec=5
TimeoutStopSec=15

# 破られたときに届く範囲を狭くする。書ける場所は無い。Neplector の data も .env も読めない（持ち主とグループが別）
NoNewPrivileges=yes
ProtectSystem=strict
ProtectHome=yes
PrivateTmp=yes
PrivateDevices=yes
ProtectKernelTunables=yes
ProtectKernelModules=yes
ProtectKernelLogs=yes
ProtectControlGroups=yes
ProtectClock=yes
RestrictSUIDSGID=yes
RestrictNamespaces=yes
LockPersonality=yes
RestrictAddressFamilies=AF_INET AF_INET6 AF_UNIX AF_NETLINK
InaccessiblePaths=-/opt/neplector/.env -/opt/neplector/data

[Install]
WantedBy=multi-user.target
EOF
  systemctl daemon-reload
  echo "tunnel：cloudflared $(cloudflared --version 2>/dev/null | awk '{print $3}') を入れました（まだ動かしていません）。Tunnel を作る手順は cutover.md の5"
}

lockdown() {
  command -v tailscale >/dev/null && tailscale status >/dev/null 2>&1 || { echo "Tailscale がつながっていません"; exit 1; }
  # sudo は SSH_CONNECTION を消すので、--preserve-env=SSH_CONNECTION を付けて呼ぶ（2026-11-16 に本物の Debian で分かった）
  local connection="${SSH_CONNECTION:-}"
  [ -n "$connection" ] || { echo "どこからつないでいるか分かりません。次のように呼んでください： sudo --preserve-env=SSH_CONNECTION bash $0 lockdown"; exit 1; }
  local client="${connection%% *}"
  case "$client" in
    100.*) ;;
    *) echo "今の SSH は Tailscale 経由ではありません（$client）。このまま閉じると締め出されるので、やめます"; exit 1 ;;
  esac
  write_firewall "tailscale-only"
  echo "lockdown：完了。SSH は Tailscale からだけです"
}

# 見張りの管理画面（ADR 0054）。コードを install したあと、neplector.toml に [admin] を書いてから動かす。
# 前もって発案者が、Tailscale の管理画面で MagicDNS と HTTPS の証明書をオンにしておく
admin_setup() {
  grep -q '^\[admin\]' "$ROOT/data/neplector.toml" 2>/dev/null || { echo "先に neplector.toml に [admin]（tailscale_login・origin・services）を書いてください（cutover.md の7）"; exit 1; }
  command -v tailscale >/dev/null && tailscale status >/dev/null 2>&1 || { echo "Tailscale がつながっていません"; exit 1; }
  fix_permissions
  local rules mode=tailscale-only
  rules=$(nft list chain inet filter input 2>/dev/null || true)
  grep -q 'setup only' <<<"$rules" && mode=lan
  write_firewall "$mode"
  systemctl enable --now neplector-admin >/dev/null
  tailscale serve --bg --https=443 http://127.0.0.1:8788
  echo "admin：管理画面を動かし、Tailscale の中に出しました。パスキーの登録は cutover.md の7"
}

finish() {
  # パスワードの無いユーザーで、パスワードなしの sudo を消すと、二度と管理者の操作ができなくなる。
  # クラウド版の Debian（VM-1）のユーザーは、はじめパスワードを持たない（ADR 0057。NeoInfra の docs/pve-migration.md の4）
  local admin="${SUDO_USER:-}"
  if [ -n "$admin" ] && [ "$(passwd -S "$admin" 2>/dev/null | awk '{print $2}')" != P ]; then
    echo "$admin にパスワードがありません。消すと sudo が使えなくなるので、やめます（発案者が画面で passwd $admin を打ってから、もう一度）"; exit 1
  fi
  rm -f /etc/sudoers.d/90-setup /etc/sudoers.d/90-cloud-init-users
  # cloud-init（最初の起動で設定を入れる仕組み）を止める。動かしたままだと、起動のたびに鍵やユーザーを入れ直しうる
  if [ -d /etc/cloud ]; then touch /etc/cloud/cloud-init.disabled; fi
  echo "finish：パスワードなしの sudo を消しました。次から sudo にはパスワードが要ります"
}

check() {
  local bad=0
  say() { if [ "$1" = ok ]; then echo "  OK  $2"; else echo "  NG  $2"; bad=1; fi; }
  local version; version=$(uname -v | sed -n 's/.*Debian \([^ ]*\).*/\1/p')
  if dpkg --compare-versions "${version:-0}" ge "$FIXED_KERNEL"; then say ok "kernel $version（$FIXED_KERNEL 以上）"; else say ng "kernel ${version:-不明} は $FIXED_KERNEL より古い。更新して再起動する"; fi
  [ "$(sshd -T 2>/dev/null | awk '/^passwordauthentication/{print $2}')" = no ] && say ok "SSH はパスワードで入れない" || say ng "SSH にパスワードで入れる"
  [ "$(sshd -T 2>/dev/null | awk '/^permitrootlogin/{print $2}')" = no ] && say ok "SSH に root で入れない" || say ng "SSH に root で入れる"
  # 出力は先に変数へ取る。`nft ... | grep -q` は、grep が見つけてすぐ閉じると nft が途中で止められ、pipefail で「失敗」に見える（2026-11-16 に本物の Debian で起きた）
  local rules listening
  rules=$(nft list chain inet filter input 2>/dev/null || true)
  listening=$(ss -ltnH 2>/dev/null | awk '{print $4}' || true)
  systemctl is-active -q nftables && grep -q 'policy drop' <<<"$rules" && say ok "ファイアウォール：入ってくるものは基本拒否" || say ng "ファイアウォールが効いていない"
  grep -q 'setup only' <<<"$rules" && say ng "家の LAN からの SSH がまだ開いている（lockdown の前）" || say ok "家の LAN からの SSH は閉じている"
  [ -e /etc/sudoers.d/90-setup ] || [ -e /etc/sudoers.d/90-cloud-init-users ] && say ng "パスワードなしの sudo が残っている（finish の前）" || say ok "パスワードなしの sudo は無い"
  if [ -d /etc/cloud ]; then [ -e /etc/cloud/cloud-init.disabled ] && say ok "cloud-init は止めてある" || say ng "cloud-init が動く（finish の前）"; fi
  systemctl is-enabled -q unattended-upgrades && say ok "自動更新" || say ng "自動更新が無効"
  if in_vm; then
    systemctl is-active -q qemu-guest-agent && say ok "qemu-guest-agent が動いている（VM の中）" || say ng "qemu-guest-agent が動いていない（土台で agent を有効にしたか）"
    swapon --show=NAME --noheadings | grep -qx "$SWAPFILE" && say ok "スワップがある（VM の中）" || say ng "スワップが無い（base をやり直す）"
    local swap_used; swap_used=$(free -m | awk '/^Swap:/{print $3}')
    [ "${swap_used:-0}" -lt 100 ] && say ok "スワップをほとんど使っていない（${swap_used:-0}MB）" || say ng "スワップを ${swap_used}MB 使っている（メモリが足りない。土台で VM-1 のメモリを増やす。ADR 0057 判断7）"
  else
    [ "$(systemctl is-enabled sleep.target 2>/dev/null)" = masked ] && say ok "ふたを閉じても止まらない" || say ng "スリープが有効"
  fi
  if [ -f "$ROOT/.env" ]; then
    [ "$(stat -c %a "$ROOT/.env")" = 600 ] && say ok ".env は持ち主だけ" || say ng ".env の権限が広い"
    runuser -u neplector-api -- test -r "$ROOT/.env" && say ng "API のユーザーが .env を読める" || say ok "API のユーザーは .env を読めない"
  fi
  if [ -f "$ROOT/data/private.db" ]; then
    [ "$(stat -c %a "$ROOT/data/private.db")" = 600 ] && say ok "private.db は持ち主だけ" || say ng "private.db の権限が広い"
    runuser -u neplector-api -- test -r "$ROOT/data/private.db" && say ng "API のユーザーが private.db を読める" || say ok "API のユーザーは private.db を読めない"
    [ "$(stat -c %G "$ROOT/data/shared.db")" = neplector-data ] && say ok "shared.db のグループ" || say ng "shared.db のグループが違う（読めなくなる）"
  fi
  if [ -f "$ROOT/data/logs/api-access.jsonl" ]; then
    runuser -u neplector-api -- test -w "$ROOT/data/logs/api-access.jsonl" && say ok "API のユーザーが問い合わせの記録を書ける" || say ng "API のユーザーが問い合わせの記録を書けない（permissions をやり直す）"
  fi
  if in_vm; then echo "  --  ディスクの健康は、土台（NeoInfra の setup-pve.sh check）で見る"
  else systemctl is-active -q smartmontools && say ok "ディスクの健康を見ている" || say ng "smartmontools が動いていない"; fi
  # 2か所目の写し（ADR 0053）。設定に backup_dir を書いたあとだけ見る。写しは毎時なので、2時間のあいだに1つも無ければおかしい
  local backup_dir recent
  backup_dir=$(sed -n 's/^backup_dir *= *"\(.*\)" *$/\1/p' "$ROOT/data/neplector.toml" 2>/dev/null || true)
  if [ -n "$backup_dir" ]; then
    mountpoint -q "$backup_dir" && say ok "写しの HDD がつながっている（$backup_dir）" || say ng "写しの HDD がつながっていない（$backup_dir）"
    recent=$(find "$backup_dir" -maxdepth 1 -name 'neplector-backup-*.bin' -mmin -130 -print -quit 2>/dev/null || true)
    [ -n "$recent" ] && say ok "HDD に、この2時間の写しがある" || say ng "HDD に、この2時間の写しが無い"
  else
    echo "  --  HDD への写しは、まだ設定していない（cutover.md の6）"
  fi
  if [ -s "$HEARTBEAT_ENV" ] && systemctl is-active -q neplector-heartbeat.timer; then say ok "外の見張りへの合図が設定されている"; else say ng "外の見張りへの合図が設定されていない（heartbeat）"; fi
  systemctl is-failed -q neplector-heartbeat.service && say ng "最後の合図が失敗した（journalctl -u neplector-heartbeat）" || say ok "最後の合図は失敗していない"
  for unit in neplector neplector-api; do
    systemctl is-active -q "$unit" && say ok "$unit が動いている" || echo "  --  $unit は動いていない"
  done
  if [ -f /etc/cloudflared/config.yml ]; then
    systemctl is-active -q cloudflared && say ok "cloudflared（API の公開）が動いている" || say ng "cloudflared（API の公開）が動いていない"
  else
    echo "  --  API はまだ公開していない（cutover.md の5）"
  fi
  grep -Eq '^(0\.0\.0\.0|\[::\]|\*):8787$' <<<"$listening" && say ng "API が外に向いて待っている" || say ok "API は機械の外に向いて待っていない"
  if systemctl is-enabled -q neplector-admin 2>/dev/null; then
    systemctl is-active -q neplector-admin && say ok "管理画面が動いている" || say ng "管理画面が動いていない（journalctl -u neplector-admin）"
    grep -Eq '^(0\.0\.0\.0|\[::\]|\*):8788$' <<<"$listening" && say ng "管理画面が外に向いて待っている" || say ok "管理画面は機械の外に向いて待っていない"
    local served; served=$(tailscale serve status 2>/dev/null || true)
    grep -q '127.0.0.1:8788' <<<"$served" && say ok "管理画面は tailscale serve で出ている" || say ng "管理画面が tailscale serve で出ていない"
    grep -qi 'funnel on' <<<"$served" && say ng "管理画面がインターネットに出ている（tailscale funnel）" || say ok "管理画面はインターネットに出ていない"
  else
    echo "  --  管理画面は、まだ動かしていない（cutover.md の7）"
  fi
  return "$bad"
}

need_root
case "${1:-}" in
  base) base ;;
  install) install_code "${2:-}" ;;
  permissions) fix_permissions ;;
  tailscale) tailscale_install ;;
  lockdown) lockdown ;;
  tunnel) tunnel_install ;;
  heartbeat) heartbeat_set ;;
  admin) admin_setup ;;
  finish) finish ;;
  check) check ;;
  *) sed -n 2,12p "$0"; exit 2 ;;
esac
