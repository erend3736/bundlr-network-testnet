#!/bin/bash
# Diagnose proxy-A (from base64 file) with debug logging.
X=/usr/local/x-ui/bin/xray-linux-amd64
AFILE=/root/ist_b64.txt
[ -s "$AFILE" ] || { echo "!! $AFILE yok"; exit 1; }

base64 -d "$AFILE" > /root/td.json 2>/dev/null
python3 - <<'PY'
import json
c=json.load(open('/root/td.json'))
c['log']={'loglevel':'debug'}
rs=c['outbounds'][0]['streamSettings']['realitySettings']
u=c['outbounds'][0]['settings']['vnext'][0]
print("-> hedef     :", u['address'], ":", u['port'])
print("-> serverName:", rs.get('serverName'))
print("-> publicKey :", rs.get('publicKey'), "(uzunluk", len(rs.get('publicKey','')),")")
print("-> shortId   :", rs.get('shortId'))
print("-> flow      :", u['users'][0].get('flow'))
json.dump(c,open('/root/td.json','w'))
PY

echo ""
echo "=== xray baslatiliyor (debug) ==="
$X run -c /root/td.json >/tmp/td.log 2>&1 & P=$!
sleep 2
echo "-> test istegi gonderiliyor..."
curl -s -o /dev/null -x socks5h://127.0.0.1:10901 --max-time 12 -w 'curl sonuc: %{http_code} / %{time_total}s\n' https://www.google.com/generate_204 2>&1
sleep 1
kill $P 2>/dev/null
echo ""
echo "=== DEBUG LOG (son 35 satir) ==="
tail -35 /tmp/td.log
rm -f /root/td.json
