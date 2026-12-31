#!/usr/bin/env python3
"""Send a compact build announcement and ordinary Telegram documents.

The workflow keeps its existing CLI, chat and topic routing. Only the uploaded
Telegram filenames change; the local DIST_DIR and GitHub assets are untouched.
"""
from __future__ import annotations

import argparse
import html
import json
import mimetypes
import os
import re
import sys
import tempfile
import time
import urllib.error
import urllib.request
import uuid
from dataclasses import dataclass
from pathlib import Path

import build_info as bi

HERE = Path(__file__).resolve().parent
RELEASE_LABEL = {"none": "Canary", "Pre-release": "Pre-release", "Release": "Release"}
PROFILE_URL = "https://github.com/nullptr-t-oss"
SUPPORT_URL = "https://t.me/init_user0"
CHUNK = 1024 * 1024


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--banner", help="Legacy option; the compact announcement omits the banner.")
    p.add_argument("--feat", action="append", default=[], dest="feats")
    p.add_argument("--file", action="append", default=[], dest="files")
    p.add_argument("--features-json", default=str(HERE / "features.json"))
    p.add_argument("--product", required=True)
    for name in ("branch", "manifest", "lto", "optimize-level", "kernel-uname",
                 "clang-version", "ksun-version", "release-tag", "ksun-commit-url",
                 "build-time"):
        p.add_argument(f"--{name}", default="")
    p.add_argument("--release-type", default="none", choices=list(RELEASE_LABEL))
    p.add_argument("--build-start", type=int, required=True)
    p.add_argument("--debug-bundle", action="store_true")
    p.add_argument("--bot-token", default=os.environ.get("TELEGRAM_BOT_TOKEN"))
    p.add_argument("--chat-id", default=os.environ.get("TELEGRAM_CHAT_ID"))
    p.add_argument("--thread-id", default=os.environ.get("TELEGRAM_THREAD_ID"))
    p.add_argument("--api-base", default=os.environ.get("TELEGRAM_API_BASE") or "https://api.telegram.org")
    p.add_argument("--dry-run", action="store_true")
    return p.parse_args()


def slug(value: str) -> str:
    return re.sub(r"[^A-Za-z0-9._+-]+", "-", value).strip(".-")


def build_suffix(args: argparse.Namespace, ctx: bi.GitHubContext) -> str:
    device = slug(os.environ.get("CODENAME") or args.product)
    os_name = slug(os.environ.get("OS_SHORT", ""))
    run = slug(ctx.run_number or ctx.run_id or str(args.build_start))
    attempt = slug(os.environ.get("GITHUB_RUN_ATTEMPT", "1")) or "1"
    # The run number and attempt distinguish builds and reruns. The device/OS
    # distinguish matrix jobs in the same workflow.
    return "-".join(x for x in (device, os_name, f"r{run}", f"a{attempt}") if x)


@dataclass(frozen=True)
class Upload:
    path: str
    filename: str
    sha256: str


def uploads_for(entries: list[bi.FileEntry], suffix: str) -> list[Upload]:
    used = set()
    uploads = []
    for entry in entries:
        name = slug(os.path.basename(entry.path)) or "artifact"
        # Keep multi-part archive extensions intact.
        ext = next((e for e in (".tar.gz", ".tar.xz", ".tar.zst", ".tar.bz2")
                    if name.endswith(e)), Path(name).suffix)
        stem = name[:-len(ext)] if ext else name
        base = f"{stem}-{suffix}"
        filename = base + ext
        count = 2
        while filename.lower() in used:
            filename = f"{base}-{count}{ext}"
            count += 1
        used.add(filename.lower())
        uploads.append(Upload(entry.path, filename, entry.sha256))
    return uploads


def checksum_text(uploads: list[Upload]) -> str:
    return "".join(f"{u.sha256}  {u.filename}\n" for u in uploads)


def esc(value: str) -> str:
    return html.escape(value, quote=True)


def short_compiler(value: str) -> str:
    m = re.search(r"clang version\s+([^\s]+)", value, flags=re.I)
    return f"Clang {m.group(1)}" if m else (value[:100] or "Clang N/A")


def build_message(args: argparse.Namespace, ctx: bi.GitHubContext,
                  uploads: list[Upload]) -> tuple[str, dict]:
    release = RELEASE_LABEL[args.release_type]
    if args.release_tag and args.release_type != "none":
        release += f" · {args.release_tag}"
    os_name = os.environ.get("OS", "") or os.environ.get("OS_SHORT", "")
    attempt = os.environ.get("GITHUB_RUN_ATTEMPT", "1")
    lto = {"thin": "ThinLTO", "full": "FullLTO", "none": "NoLTO"}.get(args.lto, args.lto or "N/A")
    features = bi.load_features(args.feats, args.features_json)
    # Names, not long driver descriptions. Unknown enabled features are still
    # visible in the compact announcement.
    known = {f.id: f.name for group in features.values() for f in group}
    feature_names = ", ".join(dict.fromkeys(known.get(f, f) for f in args.feats))
    if len(feature_names) > 450:
        feature_names = feature_names[:447] + "…"
    started = time.strftime("%d %b %H:%M UTC", time.gmtime(args.build_start))
    ksu = esc(args.ksun_version or "N/A")
    if args.ksun_commit_url.startswith("https://"):
        ksu = f'<a href="{esc(args.ksun_commit_url)}">{ksu}</a>'
    identity = " · ".join(filter(None, (os_name, release, f"Run #{ctx.run_number or ctx.run_id or '?'}", f"Attempt {attempt}")))
    lines = [
        f"🌟 <b>Dragonw1nd | {esc(args.product)}</b>",
        esc(identity),
        f"<code>{esc(args.kernel_uname or 'Kernel version N/A')}</code>",
        f"{esc(lto)} · {esc(args.optimize_level or 'N/A')} · {esc(short_compiler(args.clang_version))}",
        f"KernelSU Next: {ksu}",
    ]
    if feature_names:
        lines.append(f"<b>Features:</b> {esc(feature_names)}")
    duration = args.build_time or bi.format_duration(time.time() - args.build_start)
    lines += [
        f"🕒 {esc(duration)} · {started}",
        f"📦 {len(uploads)} artifact(s)" + (" · SHA256SUMS follows" if uploads else ""),
    ]
    buttons = []
    primary = []
    if ctx.repository and ctx.run_id:
        primary.append({"text": f"Run #{ctx.run_number or ctx.run_id}", "url": ctx.run_url})
    if ctx.repository and ctx.sha:
        primary.append({"text": f"Commit {ctx.short_sha}", "url": ctx.commit_url})
    if primary:
        buttons.append(primary)
    buttons.append([
        {"text": "Project ⭐", "url": f"https://github.com/{ctx.repository}" if ctx.repository else PROFILE_URL},
        {"text": "Support", "url": SUPPORT_URL},
    ])
    return "\n".join(lines), {"inline_keyboard": buttons}


def multipart(fields: dict, upload: Upload):
    """Return a replayable, bounded-memory body factory and exact length.

    The local Bot API server accepts multipart uploads up to its file limit.
    No combined multi-file buffer or temporary copy of partition images.
    """
    boundary = uuid.uuid4().hex
    prefix = bytearray()
    for name, value in fields.items():
        if isinstance(value, (dict, list, bool)):
            value = json.dumps(value)
        prefix += f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode()
    mime = mimetypes.guess_type(upload.filename)[0] or "application/octet-stream"
    prefix += (
        f'--{boundary}\r\nContent-Disposition: form-data; name="document"; '
        f'filename="{upload.filename}"\r\nContent-Type: {mime}\r\n\r\n'
    ).encode()
    ending = f"\r\n--{boundary}--\r\n".encode()
    size = len(prefix) + os.path.getsize(upload.path) + len(ending)

    def body():
        yield bytes(prefix)
        with open(upload.path, "rb") as f:
            for chunk in iter(lambda: f.read(CHUNK), b""):
                yield chunk
        yield ending

    return body, {
        "Content-Type": f"multipart/form-data; boundary={boundary}",
        "Content-Length": str(size),
    }


class Telegram:
    def __init__(self, args: argparse.Namespace):
        self.args = args
        self.route = {"chat_id": args.chat_id}
        if args.thread_id:
            self.route["message_thread_id"] = int(args.thread_id)

    def warning(self, message: str) -> None:
        # Avoid dumping token-bearing request URLs or full server responses.
        secret = self.args.bot_token
        if secret:
            message = message.replace(secret, "[redacted]")
        print(f"::warning::[telegram] {message}", file=sys.stderr)

    def request(self, method: str, fields: dict, upload: Upload | None = None) -> bool:
        fields = {**self.route, **fields}
        url = f"{self.args.api_base.rstrip('/')}/bot{self.args.bot_token}/{method}"
        if upload:
            factory, headers = multipart(fields, upload)
        else:
            payload = json.dumps(fields).encode()
            factory = lambda: payload
            headers = {"Content-Type": "application/json"}
        for attempt in range(3):
            try:
                req = urllib.request.Request(url, data=factory(), headers=headers, method="POST")
                # Large partition/debug uploads can legitimately take minutes.
                with urllib.request.urlopen(req, timeout=900) as resp:
                    result = json.load(resp)
                status = 200
            except urllib.error.HTTPError as e:
                status = e.code
                try:
                    result = json.load(e)
                except (ValueError, OSError):
                    result = {}
                finally:
                    e.close()
            except (OSError, ValueError) as e:
                # A timeout may occur *after* Telegram accepted the document.
                # Blind retry would create duplicate messages.
                self.warning(f"{method}: delivery uncertain ({type(e).__name__}); not retried")
                return False
            if isinstance(result, dict) and result.get("ok") is True:
                return True
            result = result if isinstance(result, dict) else {}
            if status == 429 or result.get("error_code") == 429:
                retry = result.get("parameters", {}).get("retry_after", 3)
                if isinstance(retry, int) and 0 <= retry <= 120 and attempt < 2:
                    time.sleep(retry + 1)
                    continue
            self.warning(f"{method} rejected (HTTP {status}): {result.get('description', 'No API description')}")
            return False
        return False

    def message(self, text: str, keyboard: dict | None = None, quiet: bool = False) -> bool:
        fields = {"text": text, "parse_mode": "HTML",
                  "link_preview_options": {"is_disabled": True},
                  "disable_notification": quiet}
        if keyboard:
            fields["reply_markup"] = keyboard
        return self.request("sendMessage", fields)

    def document(self, upload: Upload, caption: str = "") -> bool:
        fields = {"disable_notification": True}
        if caption:
            fields.update(caption=caption, parse_mode="HTML")
        ok = self.request("sendDocument", fields, upload)
        if ok:
            print(f"[telegram] Uploaded {upload.filename}")
        else:
            self.warning(f"Could not confirm upload: {upload.filename}")
        return ok


def deliver(args: argparse.Namespace, ctx: bi.GitHubContext, uploads: list[Upload],
            suffix: str) -> None:
    tg = Telegram(args)
    if args.debug_bundle:
        # A single native debug document, without a duplicated build card.
        for upload in uploads:
            caption = (f"{esc(args.product)} · Debug · Run #{esc(ctx.run_number or ctx.run_id or '?')}\n"
                       f"SHA256: <code>{upload.sha256}</code>")
            tg.document(upload, caption)
        return

    summary, keyboard = build_message(args, ctx, uploads)
    tg.message(summary, keyboard)
    sent, failed = [], []
    for upload in uploads:
        if tg.document(upload):
            sent.append(upload)
        else:
            failed.append(upload.filename)
    if sent:
        # Include the exact Telegram filenames, so SHA256SUMS can be checked
        # directly after downloading. Never list an unconfirmed upload.
        with tempfile.TemporaryDirectory(prefix="tg-checksums-") as tmp:
            name = f"SHA256SUMS-{suffix}.txt"
            path = Path(tmp) / name
            path.write_text(checksum_text(sent), encoding="utf-8")
            if not tg.document(Upload(str(path), name, bi.sha256_file(str(path))), "SHA256 checksums"):
                failed.append(name)
    if failed:
        tg.message("⚠️ <b>Unconfirmed Telegram uploads</b>\n"
                   + "\n".join(esc(name) for name in failed)
                   + (f'\n<a href="{esc(ctx.run_url)}">Use GitHub Actions artifacts</a>'
                      if ctx.repository and ctx.run_id else ""), quiet=True)
    print(f"[telegram] Confirmed {len(sent)}/{len(uploads)} artifact uploads.")


def main() -> None:
    args = parse_args()
    if not args.dry_run and (not args.bot_token or not args.chat_id):
        sys.exit("telegram.py: bot token and chat id are required unless --dry-run")
    try:
        ctx = bi.github_context()
        suffix = build_suffix(args, ctx)
        uploads = uploads_for(bi.collect_files(args.files), suffix)
        if args.dry_run:
            if not args.debug_bundle:
                summary, keyboard = build_message(args, ctx, uploads)
                print(summary)
                print(json.dumps(keyboard, indent=2))
            print("\n--- Native sendDocument uploads / SHA256SUMS ---")
            print(checksum_text(uploads), end="")
            return
        deliver(args, ctx, uploads, suffix)
    except Exception as e:
        # Notifications are deliberately non-fatal to a successful kernel CI.
        print(f"::warning::[telegram] Unexpected notification error ({type(e).__name__})", file=sys.stderr)


if __name__ == "__main__":
    main()
