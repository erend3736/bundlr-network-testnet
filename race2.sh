#!/bin/bash
# race2: compare two WS-over-CDN outbounds (A = new host, B = existing). Read-only on production.
X=/usr/local/x-ui/bin/xray-linux-amd64
MAIN=/usr/local/x-ui/bin/config.json
UF=/root/ist_uuid.txt
AHOST=cdn2.mavibulut42.com
[ -s "$UF" ] || { echo "!! $UF yok. Once Istanbul'dan gelen satiri yapistir."; exit 1; }

# eski test dosyalarini temizle
rm -f /root/ist_b64.txt /root/th_race.sh /root/netbench.sh /root/netdiag.sh /root/t_ist.json /root/t_fr.json

echo "=== on kontrol: Cloudflare -> A ulasiyor mu? ==="
code=$(curl -s -o /dev/null -w '%{http_code}' --max-time 10 https://$AHOST/ws)
echo "  https://$AHOST/ws -> $code  (400 = iyi, 52x = Cloudflare A'ya ulasamiyor)"

python3 - "$MAIN" "$UF" "$AHOST" <<'PY'
import json,sys,copy
c=json.load(open(sys.argv[1])); uid=open(sys.argv[2]).read().strip(); host=sys.argv[3]
obs=c.get('outbounds',[])
b=next((o for o in obs if str(o.get('tag','')).lower()=='frankfurt'),None)
if b is None: print("!! frankfurt outbound yok"); sys.exit(1)
a=copy.deepcopy(b)
s=a['settings']
if 'vnext' in s:
    s['vnext'][0]['address']=host; s['vnext'][0]['users'][0]['id']=uid
else:
    s['address']=host; s['id']=uid
ss=a.get('streamSettings',{})
if 'wsSettings' in ss: ss['wsSettings']['host']=host
if 'tlsSettings' in ss: ss['tlsSettings']['serverName']=host
a['tag']='istanbul'
def mk(o,port): return {"log":{"loglevel":"warning"},"inbounds":[{"listen":"127.0.0.1","port":port,"protocol":"socks","settings":{"udp":True}}],"outbounds":[o]}
json.dump(mk(a,10901),open('/root/ta.json','w')); json.dump(mk(b,10902),open('/root/tb.json','w'))
print("-> test ayarlari hazir")
PY
[ -s /root/ta.json ] || exit 1

$X run -c /root/ta.json >/tmp/xa.log 2>&1 & PA=$!
$X run -c /root/tb.json >/tmp/xb.log 2>&1 & PB=$!
sleep 3

lat(){ curl -s -o /dev/null -x socks5h://127.0.0.1:$1 -w '%{time_total}' --max-time 10 https://www.google.com/generate_204 2>/dev/null; }
dl(){ curl -s -o /dev/null -x socks5h://127.0.0.1:$1 -w '%{speed_download}' --max-time 30 "$2" 2>/dev/null; }
ig(){ curl -s -I -o /dev/null -x socks5h://127.0.0.1:$1 -w '%{time_appconnect}s kod=%{http_code}' --max-time 10 https://www.instagram.com/ 2>/dev/null; }
mbps(){ awk "BEGIN{printf \"%.1f\", ${1:-0}*8/1000000}"; }

declare -A SUM OK
echo ""; echo "=== gecikme (Google 204), 5 tur, sirayla ==="
for r in 1 2 3 4 5; do
  for P in 10901:A 10902:B; do p=${P%:*}; n=${P#*:}
    t=$(lat $p); if [ -n "$t" ] && [ "$t" != "0.000000" ]; then SUM[$n]=$(awk "BEGIN{print ${SUM[$n]:-0}+$t}"); OK[$n]=$(( ${OK[$n]:-0}+1 )); else t="HATA"; fi
    printf "  tur %d  %s: %s\n" $r $n "$t"
  done
done

for P in 10901:A 10902:B; do p=${P%:*}; n=${P#*:}
  [ "$n" = A ] && name="A = ISTANBUL (Cloudflare)" || name="B = FRANKFURT (Cloudflare)"
  echo ""; echo "===== $name ====="
  if [ "${OK[$n]:-0}" -gt 0 ]; then echo "  ORTALAMA GECIKME: $(awk "BEGIN{printf \"%.3f\", ${SUM[$n]}/${OK[$n]}}")s (${OK[$n]}/5 basarili)"; else echo "  ORTALAMA GECIKME: HEPSI BASARISIZ"; fi
  echo "  instagram baglanti: $(ig $p)"
  echo "  indirme (ovh 10MB):   $(mbps $(dl $p https://proof.ovh.net/files/10Mb.dat)) Mbps"
  echo "  indirme (cf 10MB):    $(mbps $(dl $p 'https://speed.cloudflare.com/__down?bytes=10000000')) Mbps"
done

kill $PA $PB 2>/dev/null
rm -f /root/ta.json /root/tb.json
echo ""; echo "=== bitti ==="
[ "${OK[A]:-0}" -eq 0 ] && { echo "--- A log (son 8) ---"; tail -8 /tmp/xa.log; }
