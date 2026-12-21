"""
อัปเดต HANDOFF.md ให้ตรงกับสถานะจริงบน GitHub

    python scripts/update_handoff.py            # เขียน docs/HANDOFF.md (ค่าเริ่มต้น)
    python scripts/update_handoff.py --check    # แค่บอกว่าจะเปลี่ยนอะไร ไม่เขียนไฟล์
    python scripts/update_handoff.py --no-tests # ข้ามการดึงจำนวนเทสต์จาก CI (เร็ว)
    python scripts/update_handoff.py --push     # อัปเดต + commit + push ถ้ามีอะไรเปลี่ยน
                                                # (ใช้โดย scheduled task ที่รันตอนเปิดเครื่อง)

ดึงจาก GitHub ผ่าน gh CLI (ใช้ credential ที่ login ไว้แล้ว):
  * pin ของ tfex-common ใน requirements.txt บน main ของแต่ละ repo
  * จำนวน PR ที่เปิดอยู่
  * ผล CI ล่าสุดบน main + จำนวนเทสต์ที่ผ่าน (อ่านจาก log ของ run)
  * รายการ tag ของ tfex-common พร้อม sha

เขียนเฉพาะบล็อกระหว่าง marker ในไฟล์:
    <!-- AUTO:STATUS:START --> ... <!-- AUTO:STATUS:END -->
    <!-- AUTO:TAGS:START -->   ... <!-- AUTO:TAGS:END -->
    <!-- AUTO:UPDATED --> ... <!-- /AUTO:UPDATED -->
ส่วนอื่นของเอกสารไม่ถูกแตะ ถ้า marker หาย สคริปต์จะหยุดแทนที่จะเขียนทับทั้งไฟล์

หมายเหตุ: ไฟล์ทั้งหมดเป็น UTF-8 และไฟล์ต้นทางใช้ CRLF — สคริปต์รักษา line ending เดิมไว้
"""
import argparse
import base64
import datetime
import json
import os
import re
import shutil
import subprocess
import sys
from typing import Dict, List, Optional, Tuple

OWNER = "met37818-stack"
BKK = datetime.timezone(datetime.timedelta(hours=7))

# repo → บทบาทที่ใช้ในตาราง (ต้องตรงกับหัวข้อ 1)
REPOS: List[Tuple[str, str]] = [
    ("tfex-common", "shared lib (ใช้ร่วมทุก repo)"),
    ("tfex-eod-collector", "ดึง EOD จาก TFEX/BOT → Turso"),
    ("tfex-intraday-collector", "เก็บ bar 1 นาทีผ่าน Settrade v2 → Turso"),
    ("tfex-quant-analytics", "playbook เช้า + dashboard GitHub Pages"),
]

# คำอธิบายภาษาไทยที่ตั้งใจเขียนไว้ — ใช้แทน annotation ของ tag ถ้ามี
CURATED_TAGS = {
    "v0.1.0": "แยก helper ออกจาก 4 repo (รอบแรก)",
    "v0.1.1": "รับ futures symbol เต็มรูป + ตรวจ quarter code",
    "v0.2.0": "แยก helper ออกมา (calendar / THOR / Turso / Telegram)",
    "v0.3.0": "`execute_pipeline()` (batch), `normalize_url`, redact token",
    "v0.4.0": "`report` — เทมเพลต วัดได้/อนุมาน/แผน + limit 4096",
    "v0.5.0": "`levels` — `Level`, `LevelBook`, `plan_leg`",
    "v0.6.0": "`lifecycle` — `▶️ / ✅ / 🚨` สำหรับงานที่รันนาน",
}

STATUS_RE = re.compile(r"(<!-- AUTO:STATUS:START -->\n)(.*?)(\n<!-- AUTO:STATUS:END -->)", re.S)
TAGS_RE = re.compile(r"(<!-- AUTO:TAGS:START -->\n)(.*?)(\n<!-- AUTO:TAGS:END -->)", re.S)
UPDATED_RE = re.compile(r"(<!-- AUTO:UPDATED -->)(.*?)(<!-- /AUTO:UPDATED -->)")
PASSED_RE = re.compile(r"(\d+) passed")


def _md_cell(value: str) -> str:
    return str(value).replace("\r", " ").replace("\n", " ").replace("|", "\\|").replace("`", "'")


def _subproc_env() -> Dict[str, str]:
    env = dict(os.environ)
    env["GIT_TERMINAL_PROMPT"] = "0"
    return env


# --------------------------------------------------------------------------- gh
def gh_bin() -> str:
    env = os.environ.get("GH_BIN")
    if env and os.path.exists(env):
        return env
    found = shutil.which("gh")
    if found:
        return found
    default = os.path.expandvars(r"%LOCALAPPDATA%\gh\gh.exe")
    if os.path.exists(default):
        return default
    sys.exit("ไม่พบ gh CLI — ตั้ง GH_BIN หรือติดตั้ง gh ก่อน (winget install GitHub.cli)")


def gh(args: List[str], quiet: bool = True, required: bool = False) -> str:
    try:
        proc = subprocess.run(
            [gh_bin()] + args,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=60,
            env=_subproc_env(),
        )
    except (subprocess.TimeoutExpired, OSError) as exc:
        if required:
            raise RuntimeError(f"gh {' '.join(args[:2])} failed: {exc}") from exc
        if not quiet:
            sys.stderr.write(f"gh error: {exc}\n")
        return ""
    if proc.returncode != 0:
        if required:
            raise RuntimeError(f"gh {' '.join(args[:2])} exited {proc.returncode}: {(proc.stderr or '')[-200:]}")
        if not quiet:
            sys.stderr.write((proc.stderr or "")[-500:])
        return ""
    return proc.stdout.strip()


def gh_json(args: List[str], required: bool = False):
    out = gh(args, required=required)
    if not out:
        if required:
            raise RuntimeError(f"Empty JSON response from gh {' '.join(args[:2])}")
        return None
    try:
        return json.loads(out)
    except json.JSONDecodeError as exc:
        if required:
            raise RuntimeError(f"Invalid JSON from gh {' '.join(args[:2])}") from exc
        return None


# ------------------------------------------------------------------- collectors
def pin_of(repo: str) -> str:
    """commit ที่ pin อยู่ใน requirements.txt บน main ('' ถ้าไม่มี)"""
    raw = gh([
        "api", f"repos/{OWNER}/{repo}/contents/requirements.txt?ref=main", "--jq", ".content"
    ], required=True)
    if not raw:
        return ""
    try:
        text = base64.b64decode(raw).decode("utf-8", "ignore")
    except Exception:
        return ""
    for line in text.splitlines():
        stripped = line.split("#", 1)[0].strip()
        if not stripped:
            continue
        if "tfex-common" in stripped and "@" in stripped:
            return stripped.rsplit("@", 1)[1].strip()
    return ""


def open_prs(repo: str) -> int:
    data = gh_json(["pr", "list", "--repo", f"{OWNER}/{repo}", "--state", "open", "--json", "number"], required=True)
    return len(data or [])


def latest_main_run(repo: str, workflow: str = "tests.yml") -> Dict[str, str]:
    """
    run ที่ "จบแล้ว" ล่าสุดของ **tests workflow** บน main

    ต้องกรองด้วย --workflow เพราะ repo ที่มี workflow เก็บข้อมูล (eod/intraday/quant)
    มักมี run ของตัวเก็บข้อมูลที่ใหม่กว่า tests → ถ้าไม่กรอง ช่อง CI จะสะท้อนสถานะ
    ของตัวเก็บข้อมูล และจำนวนเทสต์จะกลายเป็น None ("?")

    ต้องข้าม run ที่ยัง in_progress: ถ้าเอา run ที่กำลังรันมาแสดงเป็น ⏳ ทุกครั้ง
    เอกสารจะเปลี่ยนค่าไปมา และตัว auto-push จะสร้าง commit ซ้ำ ๆ ทุกครั้งที่ CI เริ่ม
    """
    json_fields = "databaseId,conclusion,status,createdAt,name"
    data = gh_json(["run", "list", "--repo", f"{OWNER}/{repo}", "--branch", "main",
                    "--workflow", workflow, "--limit", "8", "--json", json_fields]) or []
    if not data:
        # fallback: repo ที่ยังไม่มีไฟล์ workflow ชื่อนี้ — ใช้พฤติกรรมเดิม
        data = gh_json(["run", "list", "--repo", f"{OWNER}/{repo}", "--branch", "main",
                        "--limit", "8", "--json", json_fields], required=True) or []
    for run in data:
        if run.get("status") == "completed":
            return run
    return {}


def passed_count(repo: str, run_id) -> Optional[int]:
    if not run_id:
        return None
    log = gh(["run", "view", str(run_id), "--repo", f"{OWNER}/{repo}", "--log"])
    hits = PASSED_RE.findall(log or "")
    return int(hits[-1]) if hits else None


def tags_of(repo: str) -> List[Tuple[str, str, str]]:
    """[(tag, short_sha, subject)] เรียงตามชื่อแบบ version"""
    refs = gh_json(["api", f"repos/{OWNER}/{repo}/git/refs/tags"], required=True) or []
    out = []
    for ref in refs:
        name = ref["ref"].split("/", 2)[-1]
        obj = ref.get("object", {})
        sha = obj.get("sha", "")
        subject = ""
        if obj.get("type") == "tag":
            tag_obj = gh_json(["api", f"repos/{OWNER}/{repo}/git/tags/{sha}"])
            if tag_obj:
                sha = (tag_obj.get("object") or {}).get("sha", sha)
                subject = (tag_obj.get("message") or "").splitlines()[0] if tag_obj.get("message") else ""
        out.append((name, sha[:7], subject))

    def key(item):
        parts = re.findall(r"\d+", item[0])
        is_prerelease = 0 if re.search(r"-(?:alpha|beta|rc)", item[0], re.I) else 1
        return (tuple(int(p) for p in parts[:3]) if parts else (0,), is_prerelease, item[0])

    return sorted(out, key=key)


# ---------------------------------------------------------------------- render
def ci_cell(run: Dict[str, str]) -> str:
    status, conclusion = run.get("status", ""), run.get("conclusion")
    if status and status != "completed":
        return "⏳"
    return {"success": "✅", "failure": "❌", "cancelled": "⚪"}.get(conclusion or "", "—")


def build_status_block(rows: List[dict]) -> str:
    lines = [
        "| repo | บทบาท | pin `tfex-common` | tests | CI บน main | PR ค้าง |",
        "|---|---|---|---|---|---|",
    ]
    total_tests = 0
    for row in rows:
        pin = "—"
        if row["pin"]:
            tag = _md_cell(row.get("pin_tag") or "")
            pin_val = _md_cell(row["pin"])
            pin = f"`{pin_val}`" + (f" ({tag})" if tag else "")
        elif row["repo"] == "tfex-common":
            pin = (
                f"— (tag **{_md_cell(row['latest_tag'])}** = `{_md_cell(row['latest_tag_sha'])}`)"
                if row["latest_tag"] else "—"
            )
        tests = f"**{row['tests']}**" if row["tests"] is not None else "?"
        total_tests += row["tests"] or 0
        lines.append(
            f"| `{_md_cell(row['repo'])}` | {_md_cell(row['role'])} | {pin} | {tests} | {row['ci']} | {row['prs']} |"
        )
    # ไม่พิมพ์ยอดรวมถ้ามี repo ที่ยังไม่รู้จำนวน (โหมด --no-tests) — ตัวเลขปลอมแย่กว่าไม่มี
    if all(row["tests"] is not None for row in rows):
        lines.append("")
        lines.append(f"**รวม {total_tests} tests**")
    return "\n".join(lines)


def build_tags_block(tags: List[Tuple[str, str, str]]) -> str:
    if not tags:
        return "| tag | sha | เพิ่มอะไร |\n|---|---|---|"
    lines = ["| tag | sha | เพิ่มอะไร |", "|---|---|---|"]
    for name, sha, subject in tags:
        note = CURATED_TAGS.get(name) or _md_cell(subject) or "—"
        lines.append(f"| {_md_cell(name)} | `{_md_cell(sha)}` | {note} |")
    return "\n".join(lines)


def resolve_pin_tag(pin: str, tags: List[Tuple[str, str, str]]) -> str:
    cleaned = str(pin or "").strip()
    if not cleaned:
        return ""
    for name, sha, _ in tags:
        if cleaned == sha or cleaned == name or (len(cleaned) >= 7 and cleaned.startswith(sha)):
            return name
    return ""


def git_bin() -> str:
    """หา git ให้ได้แม้รันจาก context ที่ PATH ไม่ครบ (startup / scheduled task)"""
    env = os.environ.get("GIT_BIN")
    if env and os.path.exists(env):
        return env
    found = shutil.which("git")
    if found:
        return found
    for cand in (r"C:\Program Files\Git\cmd\git.exe",
                 r"C:\Program Files (x86)\Git\cmd\git.exe",
                 os.path.expandvars(r"%LOCALAPPDATA%\Programs\Git\cmd\git.exe")):
        if os.path.exists(cand):
            return cand
    sys.exit("ไม่พบ git — ตั้ง GIT_BIN หรือติดตั้ง Git for Windows")


def _git(root: str, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [git_bin(), "-C", root] + list(args),
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        env=_subproc_env(),
    )


def _git_root(path: str) -> str:
    out = _git(os.path.dirname(os.path.abspath(path)), "rev-parse", "--show-toplevel")
    return out.stdout.strip() if out.returncode == 0 else ""


def push_changes(path: str) -> int:
    """
    Commit + push เฉพาะเมื่อไฟล์เปลี่ยนจริง และไม่มีไฟล์อื่นค้างอยู่ใน index
    """
    root = _git_root(path)
    if not root:
        print("[PUSH] ไม่ใช่ git repo — ข้าม")
        return 1
    rel = os.path.relpath(os.path.abspath(path), root)
    staged_before = _git(root, "diff", "--cached", "--name-only")
    if staged_before.returncode != 0:
        print("[PUSH] ตรวจสอบ git index ไม่สำเร็จ")
        return 1
    unrelated = [ln.strip() for ln in staged_before.stdout.splitlines() if ln.strip() and ln.strip() != rel]
    if unrelated:
        print(f"[PUSH] พบไฟล์อื่นที่ staged ค้างอยู่ ({unrelated}) — ยกเลิกเพื่อความปลอดภัย")
        return 1
    add_res = _git(root, "add", "--", rel)
    if add_res.returncode != 0:
        print("[PUSH] git add ไม่สำเร็จ:", (add_res.stderr or "")[:200])
        return 1
    if _git(root, "diff", "--cached", "--quiet", "--", rel).returncode == 0:
        print("[PUSH] ไม่มีอะไรให้ commit")
        return 0
    commit = _git(root, "commit", "-q", "-m", "docs: refresh handoff status (auto)", "--", rel)
    if commit.returncode != 0:
        print("[PUSH] commit ไม่สำเร็จ:", (commit.stderr or "")[:200])
        return 1
    push = _git(root, "push", "-q")
    if push.returncode != 0:
        print("[PUSH] push ไม่สำเร็จ:", (push.stderr or "")[:200])
        return 1
    print("[PUSH] commit + push แล้ว")
    return 0


def default_doc_path() -> str:
    """หา HANDOFF.md: docs/ ก่อน แล้วค่อยข้างสคริปต์ แล้วค่อยราก repo"""
    here = os.path.dirname(os.path.abspath(__file__))
    for rel in (os.path.join(here, "..", "docs", "HANDOFF.md"),
                os.path.join(here, "..", "HANDOFF.md"),
                os.path.join(here, "HANDOFF.md")):
        if os.path.exists(rel):
            return os.path.normpath(rel)
    return os.path.normpath(os.path.join(here, "..", "docs", "HANDOFF.md"))


def _write_atomic(path: str, content: str) -> None:
    import tempfile

    parent = os.path.dirname(os.path.abspath(path))
    fd, tmp_path = tempfile.mkstemp(prefix=".handoff_", dir=parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
            fh.write(content)
        os.replace(tmp_path, path)
    except Exception:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


# ------------------------------------------------------------------------ main
def main() -> int:
    ap = argparse.ArgumentParser(description="อัปเดตบล็อกสถานะใน HANDOFF.md จาก GitHub")
    ap.add_argument("--file", default="", help="path ของ HANDOFF.md (ค่าเริ่มต้น: docs/HANDOFF.md ใน repo นี้)")
    ap.add_argument("--check", action="store_true", help="ไม่เขียนไฟล์ แค่รายงานว่าจะเปลี่ยนอะไร")
    ap.add_argument("--no-tests", action="store_true", help="ข้ามการดึงจำนวนเทสต์จาก CI log")
    ap.add_argument("--push", action="store_true",
                    help="commit + push อัตโนมัติเมื่อเนื้อหาเปลี่ยน (สำหรับ scheduled task)")
    args = ap.parse_args()

    path = args.file or default_doc_path()
    if args.push:
        root = _git_root(path)
        if root:
            pulled = _git(root, "pull", "-q", "--ff-only")
            if pulled.returncode != 0:
                print("[PUSH] pull ไม่ผ่าน (มี commit ค้างในเครื่อง?) — ข้ามรอบนี้")
                return 1
    if not os.path.exists(path):
        sys.exit(f"ไม่พบไฟล์: {path}")

    with open(path, encoding="utf-8", newline="") as fh:
        original = fh.read()
    crlf = "\r\n" in original
    doc = original.replace("\r\n", "\n")

    if not (STATUS_RE.search(doc) and TAGS_RE.search(doc) and UPDATED_RE.search(doc)):
        sys.exit("ไม่พบ marker AUTO ในไฟล์ — เพิ่ม marker ก่อน (จะได้ไม่เขียนทับทั้งเอกสาร)")

    try:
        tags = tags_of("tfex-common")
        if not tags:
            raise RuntimeError("No tags returned for tfex-common")
        latest_tag = tags[-1]

        rows = []
        for repo, role in REPOS:
            run = latest_main_run(repo)
            pin = pin_of(repo) if repo != "tfex-common" else ""
            rows.append({
                "repo": repo,
                "role": role,
                "pin": pin,
                "pin_tag": resolve_pin_tag(pin, tags) if pin else "",
                "latest_tag": latest_tag[0],
                "latest_tag_sha": latest_tag[1],
                "tests": None if args.no_tests else passed_count(repo, run.get("databaseId")),
                "ci": ci_cell(run),
                "prs": open_prs(repo),
            })
            print(f"  {repo:<26} pin={pin or '-':<8} tests={rows[-1]['tests']} ci={rows[-1]['ci']} prs={rows[-1]['prs']}")
    except RuntimeError as exc:
        print(f"[ABORT] ดึงข้อมูลจาก GitHub ไม่สำเร็จ — ไม่เขียนทับ HANDOFF.md ({exc})")
        return 1

    status_block = build_status_block(rows)
    tags_block = build_tags_block(tags)

    # อัปเดตเนื้อหาก่อน แล้วค่อยแตะ timestamp เฉพาะเมื่อมีอะไรเปลี่ยนจริง
    # (ไม่งั้นทุก run จะเขียนไฟล์ใหม่เพราะเวลาขยับ -> diff รก)
    new_doc = STATUS_RE.sub(lambda m: m.group(1) + status_block + m.group(3), doc, count=1)
    new_doc = TAGS_RE.sub(lambda m: m.group(1) + tags_block + m.group(3), new_doc, count=1)

    if new_doc == doc:
        print("ไม่มีอะไรเปลี่ยน")
        return 0

    updated = datetime.datetime.now(BKK).strftime("%Y-%m-%d %H:%M ICT")
    new_doc = UPDATED_RE.sub(lambda m: m.group(1) + updated + m.group(3), new_doc, count=1)

    if args.check:
        import difflib
        for line in list(difflib.unified_diff(doc.splitlines(), new_doc.splitlines(),
                                              "ก่อน", "หลัง", lineterm=""))[:60]:
            print(line)
        print("\n(--check: ไม่ได้เขียนไฟล์)")
        return 0

    _write_atomic(path, new_doc.replace("\n", "\r\n") if crlf else new_doc)
    print(f"อัปเดตแล้ว: {path} ({updated})")
    if args.push:
        return push_changes(path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
