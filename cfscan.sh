#!/bin/bash
# cfscan: find CDN edge IPs that reach a websocket endpoint reliably from this host.
# Usage: bash cfscan.sh <domain>     (read-only, changes nothing)
D="$1"; [ -n "$D" ] || { echo "kullanim: bash cfscan.sh alanadi"; exit 1; }
CUR=$(getent ahostsv4 "$D" | awk '{print $1}' | sort -u | tr '\n' ' ')
echo "=== $D su an su IP'lere cozuluyor: $CUR ==="

PFX="104.16 104.17 104.18 104.19 104.20 104.21 104.22 104.24 104.25 104.26 104.27 172.64 172.65 172.66 172.67 162.159 188.114.96 188.114.97 188.114.98 188.114.99 141.101.64 141.101.90 108.162.192 108.162.210 190.93.240 190.93.244 173.245.48 173.245.58 103.21.244 103.22.200 103.31.4"
LIST=$(for ip in $CUR; do echo $ip; done
for p in $PFX; do
  n=$(echo $p | tr -cd '.' | wc -c)
  for k in 1 2; do
    if [ $n -eq 1 ]; then echo "$p.$((RANDOM%256)).$((RANDOM%254+1))"; else echo "$p.$((RANDOM%254+1))"; fi
  done
done | sort -u)

probe(){ # ip tries -> "ok avg ip"
  local ip=$1 n=$2 ok=0 sum=0 i r c t
  for i in $(seq 1 $n); do
    r=$(curl -s -o /dev/null -w '%{http_code} %{time_total}' --max-time 4 --resolve "$D:443:$ip" "https://$D/ws" 2>/dev/null)
    c=${r% *}; t=${r#* }
    if [ "$c" = "400" ]; then ok=$((ok+1)); sum=$(awk "BEGIN{print $sum+$t}"); fi
  done
  if [ $ok -gt 0 ]; then printf "%d %.3f %s\n" $ok $(awk "BEGIN{print $sum/$ok}") $ip; else printf "0 9.999 %s\n" $ip; fi
}
export -f probe; export D

echo "=== 1. tur: $(echo "$LIST" | wc -l) IP, her biri 4 deneme (1-2 dk) ==="
R1=$(echo "$LIST" | xargs -P 10 -I{} bash -c 'probe {} 4' | sort -k1,1nr -k2,2n)
echo "  en iyi 8:"; echo "$R1" | head -8 | awk '{printf "   %d/4  ort %ss  %s\n",$1,$2,$3}'
echo "  su anki IP(ler):"; for ip in $CUR; do echo "$R1" | awk -v ip=$ip '$3==ip{printf "   %d/4  ort %ss  %s\n",$1,$2,$3}'; done

TOP=$(echo "$R1" | awk '$1==4' | head -3 | awk '{print $3}')
[ -z "$TOP" ] && TOP=$(echo "$R1" | head -3 | awk '{print $3}')
echo ""; echo "=== 2. tur: en iyi 3 + su anki, her biri 15 deneme (kararlilik) ==="
for ip in $TOP $CUR; do probe $ip 15; done | sort -k1,1nr -k2,2n | awk '{printf "   %2d/15  ort %ss  %s\n",$1,$2,$3}'
echo ""; echo "=== bitti ==="
