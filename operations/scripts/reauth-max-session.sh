#!/usr/bin/env bash
# На сервере сбора от root, с терминалом для SMS и пароля двухэтапной проверки.
# После входа переключением управляет systemd, даже если SSH уже закрылся.
set -Eeuo pipefail
umask 077

instance=${1:-max}
[[ $EUID -eq 0 ]] || { echo "запустите от root" >&2; exit 64; }
[[ $instance =~ ^[a-zA-Z0-9][a-zA-Z0-9_.-]*$ ]] || { echo "неверный экземпляр" >&2; exit 64; }
[[ $# -le 1 || ( $# -eq 2 && $2 == --activate ) ]] || { echo "лишние аргументы" >&2; exit 64; }
unit="m-ranked-target-collector@${instance}.service"
job="m-ranked-reauth-${instance}.service"
user="m-ranked-collector-${instance}"
state="/var/lib/m-ranked/collectors/${instance}"
auth="/etc/m-ranked/credentials/collector-${instance}-auth.env"
[[ -f $auth ]] || { echo "нет $auth, запустите на сервере сборщиков" >&2; exit 65; }
release=$(systemctl show -p WorkingDirectory --value "$unit")
[[ -n $release && -x "$release/.venv/bin/python" ]] || { echo "нет окружения релиза: $release" >&2; exit 65; }
phone=$(sed -n 's/^MAX_USER_PHONE=//p' "$auth")
[[ -n $phone ]] || { echo "в $auth нет MAX_USER_PHONE" >&2; exit 65; }

# Номер доступен только в окружении дочернего процесса. Файлы сессий
# открывает и заменяет их владелец, без привилегий root.
session_step() {
  MAX_USER_PHONE="$phone" runuser -u "$user" -- env -C "$release" \
    "$release/.venv/bin/python" -m operations.scripts.max_session "$1" "$state"
}

if [[ ${2:-} == --activate ]]; then
  session_step verify
  # Сторож берёт ту же блокировку перед restart. Дескриптор файла
  # окружения открываем только для чтения и закрываем перед runuser.
  exec 8<"/etc/m-ranked/collector-${instance}.env"
  flock -w 90 8
  # Даже при ошибке замены на диске остаётся целый файл сессии.
  trap 'systemctl start "$unit"' EXIT
  systemctl stop "$unit"
  session_step activate 8<&-
  systemctl start "$unit"
  trap - EXIT
  systemctl is-active --quiet "$unit"
  exit 0
fi

[[ -t 0 ]] || { echo "нужен интерактивный терминал (ssh -t)" >&2; exit 64; }
exec 9>"/run/m-ranked-reauth-${instance}.lock"
if ! flock -n 9 || systemctl is-active --quiet "$job"; then
  echo "Вход или переключение MAX уже выполняется. Журнал: journalctl -u $job" >&2
  exit 75
fi
session_step prepare
unset phone

# Не передаём терминал или его каналы службе. --wait даёт оператору код
# завершения, пока он на связи. Разрыв останавливает только ожидание.
echo "Сессия готова. Остановка сборщика может занять минуту. Журнал: journalctl -u $job"
if ! systemd-run --quiet --wait --collect --service-type=exec --unit="$job" \
     --property=NoNewPrivileges=yes --property=PrivateTmp=yes --property=ProtectHome=yes \
     --property=ProtectSystem=strict --property="ReadWritePaths=$state" \
     --property=MemoryMax=128M --property=TasksMax=32 --property=RestrictAddressFamilies=AF_UNIX \
     /bin/bash "$(realpath "$0")" "$instance" --activate; then
  echo "Ошибка переключения. Проверьте journalctl -u $job и systemctl status $unit" >&2
  exit 1
fi
echo "Сессия заменена, сборщик запущен. Проверяю вход MAX (до 45 секунд)."
invocation=$(systemctl show -p InvocationID --value "$unit")
for attempt in {1..9}; do
  sleep 5
  outcome=$(journalctl "_SYSTEMD_INVOCATION_ID=$invocation" -o cat --no-pager -n 500 |
    awk '/client started profile=/ {s="ok"} /error=login.token|FAIL_LOGIN_TOKEN/ {s="failed"} END {print s}')
  case "$outcome" in
    ok) echo "MAX принял сессию сборщика."; exit 0 ;;
    failed) echo "MAX отклонил сессию сборщика." >&2; exit 1 ;;
  esac
done
echo "Подтверждения входа ещё нет. Проверить опросы: journalctl -fu $unit"
