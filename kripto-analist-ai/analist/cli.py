"""Komut satırı.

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

from . import agent, config, learning, library, news
from .knowledge import KnowledgeBase


def cycle(kb: KnowledgeBase, symbols: list[str]) -> None:
    print(f"[döngü] {news.collect(kb)} yeni haber")
    print(f"[döngü] {library.read_library(kb)} yeni kitap dersi")
    if learning.evaluate_due(kb):
        learning.update_playbook(kb)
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
    sub.add_parser("ogren")
    sub.add_parser("playbook")
    sub.add_parser("istatistik")
    c = sub.add_parser("calistir")
    c.add_argument("--aralik-saat", type=float, default=4)
    c.add_argument("--semboller", default=",".join(config.WATCHLIST))
    args = p.parse_args()

    kb = KnowledgeBase()
    if args.cmd == "haber-tara":
        print(f"{news.collect(kb)} yeni haber kaydedildi")
    elif args.cmd == "kitap-oku":
        print(f"{library.read_library(kb, args.klasor)} ders çıkarıldı")
    elif args.cmd == "analiz":
        print(f"Rapor: {agent.analyze(args.sembol, kb, args.talimat)}")
    elif args.cmd == "ogren":
        n = learning.evaluate_due(kb)
        print(f"{n} tahmin değerlendirildi")
        learning.update_playbook(kb)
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
