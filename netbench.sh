#!/bin/bash
# netbench: compares two local SOCKS outbounds (A vs B) for latency + throughput.
# Reads an existing proxy config; does not modify production routing.
X=/usr/local/x-ui/bin/xray-linux-amd64
MAIN=/usr/local/x-ui/bin/config.json
AFILE=/root/ist_b64.txt

echo "=== A vs B karsilastirma ==="
[ -s "$AFILE" ] || { echo "!! $AFILE yok/bos"; exit 1; }
[ -x "$X" ] || { echo "!! xray yok: $X"; exit 1; }

# A config (socks :10901) from base64 file
base64 -d "$AFILE" > /root/ta.json 2>/dev/null
python3 -c "import json;json.load(open('/root/ta.json'))" 2>/dev/null && echo "-> A config OK" || { echo "!! A config BOZUK"; exit 1; }
AIP=$(python3 -c "import json;print(json.load(open('/root/ta.json'))['outbounds'][0]['settings']['vnext'][0]['address'])")

# B config (socks :10902) from main config's first real outbound (tag 'frankfurt' if present)
python3 - "$MAIN" <<'PY'
import json,sys
c=json.load(open(sys.argv[1]))
obs=c.get('outbounds',[])
b=next((o for o in obs if str(o.get('tag','')).lower()=='frankfurt'),None)
if b is None:
    b=next((o for o in obs if o.get('protocol') not in ('freedom','blackhole','dns')),None)
t={"log":{"loglevel":"warning"},
 "inbounds":[{"listen":"127.0.0.1","port":10902,"protocol":"socks","settings":{"udp":True}}],
 "outbounds":[b]}
json.dump(t,open('/root/tb.json','w'))
print("-> B outbound tag:", b.get('tag') if b else "YOK")
PY

timeout 5 bash -c "echo >/dev/tcp/$AIP/443" 2>/dev/null && echo "-> A $AIP:443 ACIK" || echo "-> !! A $AIP:443 KAPALI (firewall?)"

$X run -c /root/ta.json >/tmp/xa.log 2>&1 & PA=$!
$X run -c /root/tb.json >/tmp/xb.log 2>&1 & PB=$!
sleep 3

testp(){
  local name=$1 port=$2 sum=0 ok=0
  echo ""; echo "===== $name ====="
  for i in 1 2 3; do
    t=$(curl -s -o /dev/null -x socks5h://127.0.0.1:$port -w '%{time_total}' --max-time 15 https://www.google.com/generate_204 2>/dev/null)
    if [ -n "$t" ] && [ "$t" != "0.000000" ]; then echo "  gecikme #$i: ${t}s"; sum=$(awk "BEGIN{print $sum+$t}"); ok=$((ok+1)); else echo "  gecikme #$i: BASARISIZ"; fi
  done
  [ $ok -gt 0 ] && echo "  >> ORTALAMA GECIKME: $(awk "BEGIN{printf \"%.3f\", $sum/$ok}")s"
  ig=$(curl -s -o /dev/null -x socks5h://127.0.0.1:$port -w '%{time_total}' --max-time 20 https://www.instagram.com/ 2>/dev/null)
  echo "  instagram acilis: ${ig:-BASARISIZ}s"
  sp=$(curl -s -o /dev/null -x socks5h://127.0.0.1:$port -w '%{speed_download}' --max-time 45 'https://speed.cloudflare.com/__down?bytes=20000000' 2>/dev/null)
  if [ -n "$sp" ] && [ "$sp" != "0" ]; then echo "  >> INDIRME HIZI: $(awk "BEGIN{printf \"%.1f\", $sp*8/1000000}") Mbps"; else echo "  >> INDIRME: BASARISIZ"; fi
}
testp "A = ISTANBUL (direkt Reality)" 10901
testp "B = FRANKFURT (Cloudflare WS)" 10902

kill $PA $PB 2>/dev/null
rm -f /root/ta.json /root/tb.json
echo ""; echo "=== bitti ==="
