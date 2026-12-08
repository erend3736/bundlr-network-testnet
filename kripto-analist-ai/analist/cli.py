"""Komut satırı.

    python -m analist.cli firsat [kisa|orta|uzun]          # bütün piyasada al-sat fırsatı
    python -m analist.cli takip                            # sinyalleri birkaç saniyede bir izle
    python -m analist.cli sinyaller
    python -m analist.cli haber-tara
    python -m analist.cli kitap-oku [--klasor kutuphane]
    python -m analist.cli analiz BTC/USDT [--talimat "..."]
    python -m analist.cli ogren
    python -m analist.cli playbook
    python -m analist.cli istatistik
    python -m analist.cli calistir [--aralik-saat 4]     # sürekli döngü
"""
from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

from . import agent, config, learning, library, news, scanner, tracker
from .knowledge import KnowledgeBase


def cycle(kb: KnowledgeBase, symbols: list[str]) -> None:
    print(f"[döngü] {len(news.collect(kb))} yeni haber")
    print(f"[döngü] {library.read_library(kb)} yeni kitap dersi")
    learning.learn_all(kb)
    for s in symbols:
        try:
            print(f"[döngü] rapor: {agent.analyze(s, kb)}")
        except Exception as exc:  # bir sembolün hatası döngüyü durdurmasın
            print(f"[döngü] {s} analizi başarısız: {exc}")


def main() -> None:
    p = argparse.ArgumentParser(prog="analist", description="Kripto Analist AI")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("haber-tara")
    k = sub.add_parser("kitap-oku")
    k.add_argument("--klasor", type=Path, default=config.LIBRARY_DIR)
    a = sub.add_parser("analiz")
    a.add_argument("sembol")
    a.add_argument("--talimat", default="")
    f = sub.add_parser("firsat")
    f.add_argument("mod", nargs="?", default="orta", choices=list(scanner.MODES))
    sub.add_parser("takip")
    sub.add_parser("sinyaller")
    sub.add_parser("ogren")
    sub.add_parser("playbook")
    sub.add_parser("istatistik")
    c = sub.add_parser("calistir")
    c.add_argument("--aralik-saat", type=float, default=4)
    c.add_argument("--semboller", default=",".join(config.WATCHLIST))
    args = p.parse_args()

    kb = KnowledgeBase()
    if args.cmd == "haber-tara":
        new = news.collect(kb)
        print(f"{len(new)} yeni haber kaydedildi")
        for name, (ok, msg, _) in sorted(news.feed_status.items()):
            print(f"  {'✅' if ok else '❌'} {name}: {msg}")
    elif args.cmd == "kitap-oku":
        print(f"{library.read_library(kb, args.klasor)} ders çıkarıldı")
    elif args.cmd == "analiz":
        print(f"Rapor: {agent.analyze(args.sembol, kb, args.talimat)}")
    elif args.cmd == "firsat":
        report, sigs = agent.find_opportunities(kb, args.mod)
        print(report)
        for sig in sigs:
            print("\n" + agent.signal_text(sig))
    elif args.cmd == "takip":
        while True:
            for msg in tracker.check(kb):
                print(msg["text"])
            time.sleep(config.TRACK_SECONDS)
    elif args.cmd == "sinyaller":
        for sig in kb.open_signals():
            print(f"#{sig['id']} {sig.get('yon', 'long').upper()} {sig['sembol']} {sig['durum']} giriş {sig['giris_alt']}-{sig['giris_ust']} "
                  f"stop {sig['stop_guncel']} H1 {sig['hedef1']} H2 {sig['hedef2']}")
        print(json.dumps(kb.signal_stats(), ensure_ascii=False, indent=2))
    elif args.cmd == "ogren":
        print(f"{learning.learn_all(kb)} sonuçtan ders çıkarıldı")
    elif args.cmd == "playbook":
        print(kb.playbook())
    elif args.cmd == "istatistik":
        print(json.dumps(kb.stats(), ensure_ascii=False, indent=2))
    elif args.cmd == "calistir":
        symbols = [s.strip() for s in args.semboller.split(",") if s.strip()]
        while True:
            cycle(kb, symbols)
            print(f"[döngü] {args.aralik_saat} saat bekleniyor…")
            time.sleep(args.aralik_saat * 3600)


if __name__ == "__main__":
    main()
