#!/usr/bin/env bash
# L1 의 시험용 Samba 서버를 띄우고 바꾼다. 계정과 파일은 합성이고 작업이 끝나면 사라진다.
#   samba.sh start          SMB3, 서명, NTLMv2, 암호화
#   samba.sh no-encryption  암호화를 하지 않는 서버
#   samba.sh no-ntlm        NTLM 을 받지 않는 서버(Kerberos 만 허용)
#   samba.sh stop
set -euo pipefail
port=4455
mode=$1

pkill -x smbd || true
for _ in $(seq 40); do pgrep -x smbd > /dev/null || break; sleep 0.25; done
[ "$mode" = stop ] && exit 0

encrypt=desired ntlm=ntlmv2-only
case $mode in
  start) ;;
  no-encryption) encrypt=off ;;
  no-ntlm) ntlm=disabled ;;
  *) echo "모르는 방식: $mode" >&2; exit 2 ;;
esac
cat > /etc/samba/smb.conf <<CONF
[global]
server min protocol = SMB3
server signing = mandatory
server smb encrypt = $encrypt
ntlm auth = $ntlm
smb ports = $port
[scan]
path = /srv/scan
read only = no
CONF
smbd -D
for _ in $(seq 40); do
  if (: < "/dev/tcp/127.0.0.1/$port") 2> /dev/null; then exit 0; fi
  sleep 0.25
done
echo "파일 서버가 뜨지 않았다" >&2
exit 1
