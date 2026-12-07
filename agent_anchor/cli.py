from __future__ import annotations

import argparse
import sys
from pathlib import Path

from . import __version__, core
from . import claude
from . import codex
from .core import AnchorError


def _print_run(summary: dict) -> None:
    print(f"$ {summary['command']}")
    print(f"cikis kodu: {summary['exit_code']} | toplam satir: {summary['lines']} | tam log: {summary['log']}")
    for line in summary["head"]:
        print(line)
    if summary["hidden"]:
        print(f"... ({summary['hidden']} satir gizlendi, tam log yukaridaki dosyada)")
        for line in summary["tail"]:
            print(line)
        if summary["error_lines"]:
            print("Hata benzeri satirlar:")
            for line in summary["error_lines"]:
                print(f"  {line}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="anchor", description="Snapshot, kural ozeti ve log kirpma araclari (deterministik).")
    parser.add_argument("--root", type=Path, default=None, help="proje klasoru (varsayilan: mevcut klasor veya ust .anchor)")
    parser.add_argument("--version", action="version", version=__version__)
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("init", help=".anchor klasorunu olustur")

    p_snap = sub.add_parser("snapshot", help="calisma klasorunun anlik kopyasini al")
    p_snap.add_argument("-m", "--label", default="", help="snapshot etiketi")
    p_snap.add_argument("--no-cache", action="store_true", help="onbellegi atla, her dosyanin sha256 ozetini sifirdan hesapla")

    sub.add_parser("snapshots", help="snapshot listesi")

    p_prune = sub.add_parser("prune", help="eski snapshot'lari sil, kullanilmayan blob'lari temizle")
    p_prune.add_argument("--keep", type=int, default=50, help="tutulacak en yeni snapshot sayisi (varsayilan 50)")

    p_restore = sub.add_parser("restore", help="bir snapshot'a geri don (once otomatik yedek alir)")
    p_restore.add_argument("snapshot_id")
    p_restore.add_argument("--clean", action="store_true", help="snapshot'tan sonra eklenen yeni/cop dosyalari temizle")
    p_restore.add_argument("--dry-run", action="store_true", help="hicbir sey yazmadan neyin degisecegini goster")

    p_stat = sub.add_parser("status", help="son snapshot'tan bu yana degisenler")
    p_stat.add_argument("--no-cache", action="store_true", help="onbellegi atla, her dosyanin sha256 ozetini sifirdan hesapla")

    p_rule = sub.add_parser("rule", help="kalici kurallar (compaction sonrasi da kaybolmaz)")
    rule_sub = p_rule.add_subparsers(dest="rule_command", required=True)
    p_add = rule_sub.add_parser("add")
    p_add.add_argument("text")
    rule_sub.add_parser("list")
    p_rm = rule_sub.add_parser("rm")
    p_rm.add_argument("number", type=int)

    sub.add_parser("brief", help="compaction sonrasi yapistirilacak kisa ozet")

    p_run = sub.add_parser("run", help="komutu calistir, tam logu sakla, kirpilmis ozet goster")
    p_run.add_argument("argv", nargs=argparse.REMAINDER, help="-- den sonra komut")

    p_wrap = sub.add_parser("wrap", help="herhangi bir ajani/komutu guvenli snapshot ile sar (hata durumunda aninda geri alma)")
    p_wrap.add_argument("--auto-rollback", action="store_true", help="komut hata verirse (exit != 0) otomatik geri yukle")
    p_wrap.add_argument("--clean", action="store_true", help="otomatik geri yuklemede yeni eklenen cop dosyalari da temizle")
    p_wrap.add_argument("argv", nargs=argparse.REMAINDER, help="-- den sonra calistirilacak komut")

    p_claude = sub.add_parser("claude", help="Claude Code entegrasyonu (.claude/settings.json)")
    claude_sub = p_claude.add_subparsers(dest="claude_command", required=True)
    claude_sub.add_parser("install", help="Bash/PowerShell komutlarindan once otomatik snapshot kancasini ekle")
    claude_sub.add_parser("uninstall", help="sadece agent-anchor'in eklediği kancayi kaldir")

    p_codex = sub.add_parser("codex", help="OpenAI Codex CLI entegrasyonu (.codex/hooks.json)")
    codex_sub = p_codex.add_subparsers(dest="codex_command", required=True)
    codex_sub.add_parser("install", help="Bash/PowerShell komutlarindan once otomatik snapshot kancasini ekle")
    codex_sub.add_parser("uninstall", help="sadece agent-anchor'in eklediği kancayi kaldir")
    return parser


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    parser = build_parser()
    args = parser.parse_args(argv)
    root = args.root.resolve() if args.root else core.find_root(Path.cwd())
    try:
        if args.command == "init":
            core.ensure_layout(root)
            print(f"hazir: {core.anchor_dir(root)}")
        elif args.command == "snapshot":
            rec = core.take_snapshot(root, args.label, use_cache=not args.no_cache)
            print(f"snapshot {rec['id']}: {len(rec['files'])} dosya")
        elif args.command == "snapshots":
            snaps = core.list_snapshots(root)
            if not snaps:
                print("snapshot yok")
            for rec in snaps:
                print(f"{rec['id']}  {len(rec['files']):>5} dosya  {rec['label']}")
        elif args.command == "prune":
            res = core.prune_snapshots(root, args.keep)
            print(f"tutulan: {res['kept']}, silinen snapshot: {res['removed_snapshots']}, silinen blob: {res['removed_blobs']}")
        elif args.command == "restore":
            if args.dry_run:
                pv = core.preview_restore(root, args.snapshot_id)
                print(f"geri yazilacak dosya: {len(pv['would_write'])}")
                for rel in pv["would_write"]:
                    print(f"  [yazilacak] {rel}")
                print(f"--clean ile silinecek yeni dosya: {len(pv['would_delete_with_clean'])}")
                for rel in pv["would_delete_with_clean"]:
                    print(f"  [silinecek] {rel}")
                print("(dry-run: hicbir dosya degistirilmedi)")
                return 0
            res = core.restore_snapshot(root, args.snapshot_id, clean=args.clean)
            print(f"geri yuklenen: {len(res['restored'])} dosya, degismemis: {res['unchanged']}")
            print(f"geri alma oncesi yedek: {res['safety_snapshot']}")
            if res.get("cleaned"):
                print(f"temizlenen yeni dosya: {len(res['cleaned'])}")
                for rel in res["cleaned"]:
                    print(f"  [silindi] {rel}")
            if res["new_since_snapshot"]:
                print("snapshot'tan sonra eklenen dosyalar (silinmedi, elle kontrol edin):")
                for rel in res["new_since_snapshot"]:
                    print(f"  {rel}")
        elif args.command == "status":
            st = core.status(root, use_cache=not args.no_cache)
            print(f"karsilastirma: {st['snapshot']}")
            for label in ("modified", "added", "deleted"):
                for rel in st[label]:
                    print(f"  [{label}] {rel}")
            if not any(st[k] for k in ("modified", "added", "deleted")):
                print("degisiklik yok")
        elif args.command == "rule":
            if args.rule_command == "add":
                print(f"kural {core.add_rule(root, args.text)} eklendi")
            elif args.rule_command == "list":
                rules = core.load_state(root)["rules"]
                for i, rule in enumerate(rules, 1):
                    print(f"{i}. {rule}")
                if not rules:
                    print("kural yok")
            elif args.rule_command == "rm":
                print(f"silindi: {core.remove_rule(root, args.number)}")
        elif args.command == "brief":
            print(core.brief(root))
        elif args.command == "run":
            cmd = args.argv[1:] if args.argv[:1] == ["--"] else args.argv
            summary = core.run_command(root, cmd)
            _print_run(summary)
            return summary["exit_code"]
        elif args.command == "wrap":
            cmd = args.argv[1:] if args.argv[:1] == ["--"] else args.argv
            res = core.wrap_command(root, cmd, auto_rollback=args.auto_rollback, clean=args.clean)
            if res["rolled_back"]:
                print(f"[Anchor] Komut basarisiz oldu (cikis {res['exit_code']}). Otomatik geri alindi -> {res['snapshot_id']}")
            elif res["exit_code"] != 0:
                st = res["status"]
                changed = len(st["modified"]) + len(st["added"]) + len(st["deleted"])
                print(f"[Anchor] Komut hata verdi (cikis {res['exit_code']}). {changed} dosya degisti. Geri almak icin: anchor restore {res['snapshot_id']} --clean")
            else:
                st = res["status"]
                changed = len(st["modified"]) + len(st["added"]) + len(st["deleted"])
                if changed:
                    print(f"[Anchor] Basarili (cikis 0). {changed} dosya degisti. Guvenlik snapshot'i: {res['snapshot_id']}")
            return res["exit_code"]
        elif args.command == "claude":
            if args.claude_command == "install":
                added = claude.install(root)
                print("kanca eklendi" if added else "kanca zaten kurulu")
                print(f"ayar dosyasi: {claude.settings_path(root)}")
            elif args.claude_command == "uninstall":
                removed = claude.uninstall(root)
                print("kanca kaldirildi" if removed else "agent-anchor kancasi bulunamadi")
        elif args.command == "codex":
            if args.codex_command == "install":
                added = codex.install(root)
                print("kanca eklendi" if added else "kanca zaten kurulu")
                print(f"ayar dosyasi: {codex.hooks_path(root)}")
            elif args.codex_command == "uninstall":
                removed = codex.uninstall(root)
                print("kanca kaldirildi" if removed else "agent-anchor kancasi bulunamadi")
    except AnchorError as exc:
        print(f"hata: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
