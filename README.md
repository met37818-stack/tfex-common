# tfex-common

ไลบรารีกลาง (Shared Library) สำหรับไปป์ไลน์ **TFEX SET50** เวอร์ชัน **`0.6.0`** ใช้ร่วมกันใน 3 repo ปลายทางหลัก:
- `tfex-eod-collector` (ดึงข้อมูลสิ้นวัน, คำนวณ Greeks และจัดการ retention)
- `tfex-intraday-collector` (เก็บข้อมูลระหว่างวันแบบ Hybrid Realtime CDC + REST)
- `tfex-quant-analytics` (วิเคราะห์ Pre-market Radar, Volume Profile และสร้าง Dashboard)

> **ทำไมต้องแยก `tfex-common`?**
> เพื่อป้องกันการก๊อปปี้โค้ดชุดเดียวกัน (เช่น ตารางวันหยุด SET, ตัวแปลงดอกเบี้ย THOR, Turso HTTP pipeline client, Telegram HTML escape/truncation) ไปกระจายหลาย repo จนแก้บั๊กไม่ครบหรือคำนวณไม่ตรงกัน

---

## 1. สถาปัตยกรรมและ Lazy Loading

- **Python:** `requires-python >= 3.9`
- **Dependency:** `requests>=2.32.4` (optional test extra: `pytest>=8.0`)
- **Pure-stdlib & Lazy Import (`tfex_common/__init__.py`):**
  - โมดูลที่ **ไม่พึ่ง `requests`** (โหลดทันทีและใช้งานได้แม้ไม่มี `requests`): `constants`, `calendar`, `thor`, `levels`, `report`
  - โมดูลที่ **โหลดแบบ lazy ผ่าน `__getattr__`** เมื่อเรียกใช้จริง: `turso`, `telegram`, `lifecycle`

### ตารางโมดูลทั้งหมด (8 โมดูล)

| โมดูล | หน้าที่หลัก | ต้องใช้ `requests` | สัญลักษณ์สาธารณะที่ต้อง import จาก submodule โดยตรง (ไม่อยู่ใน `__all__`) |
|---|---|---|---|
| `tfex_common.constants` | ค่าคงที่หลัก, ค่าคอมมิชชัน, `SET_HOLIDAYS` 54 วัน | ไม่ | — |
| `tfex_common.calendar` | วันทำการ, วันหมดอายุสัญญา (penultimate business day), หา front/next series | ไม่ | — |
| `tfex_common.thor` | แปลง/เลือกดอกเบี้ย BOT THOR ตามช่วง DTE | ไม่ | `THOR_TENORS`, `THOR_SQL`, `parse_thor_row` |
| `tfex_common.turso` | Turso HTTP v2 pipeline client, pooling, retry, redact, `to_arg`/`parse_result` | ใช่ | `close_turso_session`, `DEFAULT_TIMEOUT`, `DEFAULT_MAX_ATTEMPTS`, `RETRY_AFTER_CAP` |
| `tfex_common.telegram` | `escape_html`, `send_alert` (4,096 chars), `send_document` (1,024 caption) | ใช่ | `DEFAULT_TIMEOUT`, `TELEGRAM_MAX_CHARS`, `TELEGRAM_CAPTION_LIMIT` |
| `tfex_common.report` | Template รายงาน Telegram (`Report`, `rr`, `bullet`, `sub`) + HTML-safe truncation | ไม่ | `TRUNCATION_NOTICE`, `ICON_*`, `HEADING_*` |
| `tfex_common.levels` | จัดรูปแบบแนวรับ-ต้าน (`Level`, `LevelBook`) และแผนเทรดตรวจทิศทาง (`plan_leg`) | ไม่ | `Target` (type alias) |
| `tfex_common.lifecycle` | แจ้งเตือนเริ่ม/จบ/ล้มเหลว (`Lifecycle`, `run_*`) พร้อม redact secret | ใช่ (ผ่าน `send_alert`) | — |

---

## 2. การติดตั้งและนโยบาย Pin Commit SHA

**นโยบายความปลอดภัย:** ใน repo ปลายทางให้ **pin ด้วย 40-char commit SHA** เสมอ (ห้าม track `main` หรือ tag ที่อาจถูกย้ายได้ เพื่อป้องกันการเปลี่ยนแปลงที่ยังไม่ผ่าน review หลุดขึ้น production)

### 2.1 ตัวอย่างการใส่ใน `requirements.txt` ของ repo ปลายทาง
```text
requests==2.34.2
tfex-common @ git+https://github.com/met37818-stack/tfex-common.git@281d4253e718325d55f560632c3380c39f502446
```
> เมื่อมีการ merge PR ใหม่ใน `tfex-common` ให้อัปเดต SHA นี้เป็น merge commit SHA ล่าสุดบน `main` ของ `tfex-common` แล้วรันชุดทดสอบของ repo ปลายทางยืนยันก่อนเปิด PR

### 2.2 การติดตั้งแบบ editable สำหรับพัฒนา/ทดสอบในเครื่อง
```bash
git clone https://github.com/met37818-stack/tfex-common.git
cd tfex-common
python -m pip install -e ".[test]"
```

---

## 3. คู่มือและตัวอย่างใช้งานครบทั้ง 8 โมดูล

### 3.1 `tfex_common.constants`
- **Environment Variable:** `FEE_PER_SIDE_THB` (optional, default `"20.0"`) — อ่านและตรวจสอบตอน import ด้วย `_parse_fee_per_side()`; หากไม่ใช่ตัวเลข, ไม่ finite (`NaN`/`Inf`) หรือ `< 0` จะ raise `ValueError` ทันที
- **ค่าคงที่หลัก:**
  - `BKK_TZ`: `timezone(timedelta(hours=7))` (ประเทศไทยไม่มี DST)
  - `CONTRACT_MULTIPLIER = 200.0` (บาทต่อ 1 จุดดัชนี SET50)
  - `COMMISSION_PER_LEG_PTS = (2.0 * FEE_PER_SIDE_THB) / CONTRACT_MULTIPLIER` (default `0.20` จุด/ขา round-turn)
  - `COMMISSION_2LEG_PTS = 0.40`, `COMMISSION_3LEG_PTS = 0.60`, `COMMISSION_4LEG_PTS = 0.80`
  - `THOR_MAX_PCT = 25.0` (เพดาน sanity check สำหรับดอกเบี้ย % ต่อปี)
  - `CHARM_CLAMP = 5000.0`
  - `SET_HOLIDAYS`: `frozenset[str]` รวม **54 วันหยุด** ครอบคลุมปี 2026–2028 (2026: 21 วัน รวม `2026-10-16` และ `2026-12-16`, 2027: 18 วัน, 2028: 15 วัน)

```python
import os
from tfex_common.constants import (
    BKK_TZ,
    CONTRACT_MULTIPLIER,
    FEE_PER_SIDE_THB,
    COMMISSION_2LEG_PTS,
    SET_HOLIDAYS,
)

print(BKK_TZ, CONTRACT_MULTIPLIER, FEE_PER_SIDE_THB, COMMISSION_2LEG_PTS)
print("จำนวนวันหยุด SET:", len(SET_HOLIDAYS), "2026-12-16" in SET_HOLIDAYS)
```

---

### 3.2 `tfex_common.calendar`
- `MONTH_CODES = {3: "H", 6: "M", 9: "U", 12: "Z"}`, `REVERSE_MONTH_CODES = {"H": 3, "M": 6, "U": 9, "Z": 12}`
- `is_trading_day(d, holidays=SET_HOLIDAYS) -> bool`
- `get_penultimate_business_day(year, month, holidays=SET_HOLIDAYS) -> date`: คืนวันทำการรองสุดท้ายของเดือน หาก `holidays` ไม่มีข้อมูลปี `f"{year:04d}-"` จะส่ง `RuntimeWarning` และพิมพ์ `[CALENDAR] WARNING`
- `get_contract_last_trading_day(year, month, holidays=SET_HOLIDAYS, tz=BKK_TZ) -> datetime`: คืนเวลา `16:30` น. ของวันทำการรองสุดท้าย
- `get_series_expiry_date(series_code, ref_date, holidays=SET_HOLIDAYS) -> date` และ `parse_series_expiry(...) -> datetime`: รับ `"Z26"` หรือ `"S50Z26"` แบบเข้มงวด (หลังตัด `S50` ต้องยาว 3 ตัวอักษรพอดี: `H`/`M`/`U`/`Z` + เลข ASCII 2 หลัก ไม่งั้น raise `ValueError`)
- `resolve_active_series_candidates(now_bkk, holidays=SET_HOLIDAYS) -> tuple[list[str], str, str]`: รับ `date` หรือ `datetime` คืน `(next_4_series, front, next)` (raise `TypeError` สำหรับชนิดอื่น)

```python
import datetime
from tfex_common.calendar import (
    is_trading_day,
    get_series_expiry_date,
    parse_series_expiry,
    resolve_active_series_candidates,
)

today = datetime.date(2026, 12, 21)
print("Trading day?", is_trading_day(today))
print("Expiry S50Z26:", get_series_expiry_date("S50Z26", today))
print("LTD (aware):", parse_series_expiry("Z26", today).isoformat())
cands, front, nxt = resolve_active_series_candidates(today)
print("Candidates:", cands, "| Front:", front, "| Next:", nxt)
```

---

### 3.3 `tfex_common.thor`
- **ค่าคงที่ (import จาก `tfex_common.thor`):**
  - `THOR_TENORS = ("overnight", "1m", "3m", "6m")`
  - `THOR_SQL = "SELECT thor_rate, thor_1m_avg, thor_3m_avg, thor_6m_avg FROM eod_thor_rates ORDER BY trade_date DESC LIMIT 1;"`
- `to_decimal_rate(val, label="") -> Optional[float]`:
  - แปลง % ต่อปีเป็นทศนิยม (เช่น `2.25` → `0.0225`)
  - คืน `None` เมื่อเป็น `None`, `bool`, string ว่าง/`"-"`/`"N/A"`/`"null"`/`"None"`, ไม่ finite หรือ `<= 0`
  - raise `ValueError` เมื่อค่า `> THOR_MAX_PCT` (25.0) หรือแปลงเป็นตัวเลขไม่ได้
- `select_dynamic_thor_rate(thor_record, dte) -> tuple[float, str]`: เลือก tenor ตามลำดับ fallback:

| ช่วง DTE | ลำดับ fallback |
|---|---|
| `dte <= 30` | `1m` → `overnight` → `3m` → `6m` |
| `30 < dte <= 90` | `3m` → `1m` → `overnight` → `6m` |
| `90 < dte <= 180` | `6m` → `3m` → `1m` → `overnight` |
| `dte > 180` | `6m` → `3m` → `overnight` → `1m` |

- `parse_thor_row(row) -> dict[str, Optional[float]]`
- `fetch_thor_rates_record(execute_sql, pipeline_url, auth_token, sql=THOR_SQL) -> dict[str, Optional[float]]` (raise `ValueError` หากไม่พบแถวหรือทุก tenor เป็น `None`)

```python
from tfex_common.thor import (
    THOR_SQL,
    to_decimal_rate,
    parse_thor_row,
    select_dynamic_thor_rate,
    fetch_thor_rates_record,
)
from tfex_common.turso import execute_sql

print(to_decimal_rate("2.25", "1m"))  # 0.0225
print(to_decimal_rate("N/A"))         # None

rec = parse_thor_row([2.00, 2.05, 2.15, None])
rate, label = select_dynamic_thor_rate(rec, dte=45)
print(rate, label)  # 0.0215, "3M" (หรือ tenor ตามลำดับที่พบ)

# ดึงตรงจาก Turso
# thor_rec = fetch_thor_rates_record(execute_sql, pipeline_url, token, sql=THOR_SQL)
```

---

### 3.4 `tfex_common.turso`
- **ค่าคงที่ (import จาก `tfex_common.turso`):** `DEFAULT_TIMEOUT = 25`, `DEFAULT_MAX_ATTEMPTS = 3`, `RETRY_AFTER_CAP = 30.0`
- **URL & Security Validation:**
  - `normalize_url(raw_url, path="/v2/pipeline", allow_insecure_http=False) -> str`:
    - แปลง `libsql://` → `https://` และเติม `https://` ให้ bare host
    - **raise `ValueError`** หากว่าง, ไม่มี hostname, มี query/fragment (`?`/`#`), หรือเป็น `http://` ที่ไม่ใช่ loopback (`localhost`/`127.0.0.1`/`::1`) โดยไม่ตั้ง `allow_insecure_http=True`
  - `redact(text, token, extra_url=None) -> str`: แทนที่ `token` ด้วย `***` และเมื่อส่ง `extra_url` จะแทนที่ URL เต็มด้วย `<turso-url>` และ hostname ด้วย `<turso-host>`
- **Type Encoding / Decoding:**
  - `to_arg(val)`: รองรับ `None` (`null`), numpy scalars (`.item()`), `bool`/`int` (`integer`), `bytes`/`bytearray` (`blob` base64), `Decimal` (finite → `float`, non-finite → `null`), `float` (`NaN`/`Inf` → `null`), และอื่นๆ (`text`)
  - `parse_result(result_item) -> tuple[list[str], list[list[Any]]]`: แปลง `null`, `blob` (base64 decode), `integer`, `float` กลับเป็นชนิด Python
- **Retry & Session Pooling:**
  - `execute_sql(pipeline_url, auth_token, sql, args=None, max_attempts=3, timeout=25, retry_on_read_timeout=True)`
  - `execute_pipeline(pipeline_url, auth_token, requests_list=None, payload=None, max_attempts=3, timeout=25, retry_on_read_timeout=True)`
  - ตรวจ `max_attempts > 0`, `pipeline_url`, non-empty `auth_token`, `sql`/`requests` ไม่ว่าง
  - Retry เฉพาะ `requests.RequestException`, HTTP `429`, HTTP `>= 500`, และ JSON เสียบน HTTP 200 (เคารพ `Retry-After` ทั้งตัวเลขและ HTTP-date สูงสุด `30s`, ไม่งั้น exponential backoff `min(2**(attempt-1), 8)`)
  - **แนะนำสำหรับคำสั่งเขียน (INSERT/UPDATE/DELETE):** ตั้ง `retry_on_read_timeout=False` เพื่อป้องกันการ retry ซ้ำหลัง server commit ไปแล้ว
  - ใช้ thread-local `requests.Session` พร้อม `HTTPAdapter(pool_connections=4, pool_maxsize=4)` และปิดอัตโนมัติตอนจบโปรเซสผ่าน `atexit` หรือปิดเองใน worker thread ด้วย `close_turso_session()`

```python
import os
from tfex_common.turso import (
    normalize_url,
    execute_sql,
    execute_pipeline,
    to_arg,
    parse_result,
    redact,
    close_turso_session,
)

url = normalize_url(os.environ["TURSO_DATABASE_URL"])
token = os.environ["TURSO_AUTH_TOKEN"]

try:
    cols, rows = execute_sql(
        url,
        token,
        "SELECT trade_date, thor_rate FROM eod_thor_rates ORDER BY trade_date DESC LIMIT ?;",
        args=[5],
        max_attempts=1,  # read หนักๆ ลด retry amplification
    )
    print(cols, rows)

    # ตัวอย่าง batch write ที่ไม่ retry เมื่อ ReadTimeout
    results = execute_pipeline(
        url,
        token,
        requests_list=[
            {
                "type": "execute",
                "stmt": {
                    "sql": "INSERT OR IGNORE INTO example_tbl (k, v, raw) VALUES (?, ?, ?);",
                    "args": [to_arg("a"), to_arg(1.25), to_arg(b"\x01\x02")],
                },
            },
            {"type": "close"},
        ],
        retry_on_read_timeout=False,
    )
    print(parse_result(results[0]))
except Exception as exc:
    print("Error:", redact(str(exc), token, extra_url=url))
finally:
    close_turso_session()
```

---

### 3.5 `tfex_common.telegram`
- **ค่าคงที่ (import จาก `tfex_common.telegram`):** `DEFAULT_TIMEOUT = 25`, `TELEGRAM_MAX_CHARS = 4096`, `TELEGRAM_CAPTION_LIMIT = 1024`
- `escape_html(text) -> str`: รักษาเฉพาะแท็ก Telegram ที่อนุญาต (`b`, `i`, `code`, `pre`, `a href="http(s)://..."`) ด้วย random nonce tokenization (`secrets.token_hex(8)`) แล้ว escape `&`, `<`, `>` ส่วนเกินทั้งหมด
- `send_alert(bot_token, chat_id, message_html, timeout=25, escape=False, max_attempts=2) -> bool`: ตรวจรูปแบบ token (ห้ามมี whitespace, `/`, `?`, `#`), ตัดข้อความแบบ HTML-safe ที่ `4096` ตัวอักษร, ปิด web page preview, retry เมื่อ exception / 429 / 5xx (cap `Retry-After` ที่ `5s`), ไม่ raise exception และ redact token ใน log
- `send_document(bot_token, chat_id, file_bytes, filename, caption=None, content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", timeout=25, escape=False, max_attempts=2) -> bool`: ส่งไฟล์แนบพร้อม `caption` HTML-safe สูงสุด `1024` ตัวอักษร

```python
import os
from tfex_common.telegram import escape_html, send_alert, send_document

token = os.environ["TELEGRAM_BOT_TOKEN"]
chat_id = os.environ["TELEGRAM_CHAT_ID"]

msg = escape_html("<b>alert</b>: spread < 0.5 & vol > 100")
ok = send_alert(token, chat_id, msg, escape=False, max_attempts=2)

# แนบไฟล์รายงาน
# send_document(token, chat_id, b"col1,col2\n1,2\n", "summary.csv", caption="<b>Summary</b>", escape=False)
```

---

### 3.6 `tfex_common.report`
- `rr(target, entry, stop) -> str`: คำนวณอัตราส่วน Risk:Reward รูปแบบ `"1:{ratio:.1f}"` (คืน `"n/a"` เมื่อ input ไม่ valid หรือ `(t - e) * (e - s) <= 0`)
- `bullet(text, indent="  ")`, `sub(text, indent="    ")`
- `Report`: dataclass จัดโครงสร้างข้อความเป็น 5 ส่วน (`measured`, `inferred`, `plan`, `pending`, `watch`); `build_telegram(limit=4096)` จะลดรายการเสริมใน `measured` แล้ว `inferred` ก่อน หากยังเกินจะตัดแบบ HTML-safe พร้อมต่อท้าย `TRUNCATION_NOTICE` (ไม่ import `requests`)

```python
from tfex_common.report import Report, bullet, sub, rr

rep = Report(title="SET50 Pre-market", subtitle="2026-12-21", ready_sections=2)
rep.add_measured(bullet("Futures ref: <code>920.0</code>"))
rep.add_measured(sub("DTE: <code>8</code> วัน"))
rep.add_inferred(bullet("Gamma regime: Positive (ราคาแกว่งกรอบ)"))
rep.add_plan(bullet(f"Long 915 -> 925 / SL 910 (R:R {rr(925, 915, 910)})"))
rep.add_pending("IV Percentile 60D")
rep.add_watch("จับตา volume ช่วงเปิดตลาด 09:45")

html_msg = rep.build_telegram()
print(html_msg)
```

---

### 3.7 `tfex_common.levels`
- `Level(price, oi=None, label="", digits=0)`: `.render()` จัดรูปแบบ `<code>950</code> (OI 1,200)` และแปลงค่า `None`/`bool`/non-finite เป็น `<code>n/a</code>`
- `LevelBook(res2, res1, sup1, sup2, put_wall=None, call_wall=None, max_pain=None)`: มี `.ladder_line()`, `.walls_line()`, `.levels()`, `.nearest(price)` (raise `ValueError` หาก `price` ไม่ finite)
- `plan_leg(side, entry_lo, entry_hi, stop, targets, style="เข้า", emoji="", entry_digits=1, stop_digits=0) -> str`:
  - `side` ต้องเป็น `"long"` หรือ `"short"` เท่านั้น (ไม่งั้น raise `ValueError`)
  - ตรวจทิศทางอย่างเข้มงวด: `long` ต้องเป็น `stop < entry_ref < target`, `short` ต้องเป็น `stop > entry_ref > target` (ถ้ากลับทิศจะแสดง `R:R n/a`)
  - `targets` รับ float หรือ `(price, note)` (raise `ValueError` หาก tuple/list ว่าง)

```python
from tfex_common.levels import Level, LevelBook, plan_leg

book = LevelBook(
    res2=Level(950, oi=5200),
    res1=Level(935, oi=8100),
    sup1=Level(910, oi=7400),
    sup2=Level(895, oi=4800),
    put_wall=900,
    call_wall=950,
    max_pain=920,
)
print(book.ladder_line())
print(book.walls_line())
print("Nearest to 913:", book.nearest(913.0))

print(plan_leg("long", 910.0, 912.0, 905.0, [(925.0, "แนวต้านย่อย"), 935.0]))
print(plan_leg("short", 933.0, 935.0, 940.0, [920.0, 910.0]))
```

---

### 3.8 `tfex_common.lifecycle`
- อ่าน `TELEGRAM_BOT_TOKEN` และ `TELEGRAM_CHAT_ID` เป็นค่า default เมื่อไม่ส่ง `bot_token`/`chat_id` (ถ้าไม่ครบจะคืน `False` เงียบๆ)
- `safe_error_text(error, extra_secret=None) -> str`: ลบ `bot<num>:...`, bare Telegram token, `Bearer ...`, JWT (`eyJ...`), URL (`http(s)/ws(s)/libsql://...`) และ `extra_secret` (ความยาว `>= 8`) แล้วจำกัดไม่เกิน 300 ตัวอักษร
- ฟังก์ชันเดี่ยว: `run_started(...)`, `run_finished(...)`, `run_failed(...)` (HTML-escape ทุกฟิลด์อัตโนมัติ)
- Context manager `Lifecycle(job, mode="", detail=None, enabled=True, bot_token=None, chat_id=None)`:
  - ใช้ `time.monotonic()` คำนวณ `elapsed()`
  - จัดการ `SystemExit(0)` → `run_finished`, `SystemExit(non-zero)` หรือ `SystemExit("ข้อความ")` → `run_failed(..., exit_code=...)`
  - Unhandled exception → `run_failed` แล้ว propagate exception เดิมออกไปเสมอ

```python
from tfex_common.lifecycle import Lifecycle, safe_error_text

with Lifecycle("my-tfex-job", mode="daily", detail={"target": "2026-12-21"}) as life:
    # ทำงานหลัก...
    life.finished(summary={"rows_written": 120})

print(safe_error_text("GET https://db.example/v2/pipeline Bearer abc.def.ghi", extra_secret="MY_SECRET_KEY"))
```

---

## 4. สคริปต์บำรุงรักษา (`scripts/`)

| สคริปต์ | หน้าที่ | Flags / Env Vars สำคัญ |
|---|---|---|
| `scripts/update_handoff.py` | ดึงสถานะ pin, open PRs, CI run ล่าสุด, และ tags จาก GitHub ผ่าน `gh` CLI แล้วอัปเดตบล็อก `<!-- AUTO:... -->` ใน `docs/HANDOFF.md` แบบ atomic write | `--file <path>`, `--check` (ไม่เขียนไฟล์), `--no-tests`, `--push` (commit+push เฉพาะเมื่อไม่มีไฟล์อื่นค้าง staged); env: `GH_BIN`, `GIT_BIN` |
| `scripts/handoff_refresh_loop.py` | รัน `update_handoff.py --push` เป็นรอบๆ (timeout 600s ต่อรอบ) | `--once`, `--interval-hours <float>` (default `3.0`, min sleep `0.25h`), `--log <path>`, `--verbose` |
| `scripts/startup.vbs.example` | ตัวอย่างไฟล์ Startup ของ Windows สำหรับรัน `handoff_refresh_loop.py` แบบซ่อนหน้าต่างด้วย `pythonw.exe` (ต้องบันทึกเป็น ASCII ไม่มี BOM) | — |

```bash
# ตรวจดู diff ของ HANDOFF.md โดยยังไม่เขียนทับ
python scripts/update_handoff.py --check

# อัปเดตแบบไม่ดึง log จำนวนเทสต์จาก CI
python scripts/update_handoff.py --no-tests

# รัน refresh loop 1 รอบพร้อม log ละเอียด
python scripts/handoff_refresh_loop.py --once --verbose
```

---

## 5. การรันทดสอบและ CI

CI (`.github/workflows/tests.yml`) รันบน Python 3.11 ด้วย `pip install -e ".[test]"` และ `python -m pytest -q`:

```bash
# รันชุดทดสอบทั้งหมด (154 tests)
python -m pytest -q

# รันชุดทดสอบ turso แบบ standalone (31 tests)
python tests/test_turso.py
```

---

## 6. หมายเหตุสำคัญเรื่อง Validation (ตั้งแต่ v0.6.0 / Hardening)

- `turso.normalize_url`: ปฏิเสธ non-loopback `http://`, missing host, และ query/fragment
- `turso.execute_sql` / `execute_pipeline`: ปฏิเสธ `auth_token` ว่าง
- `calendar._split_series_code`: บังคับรูปแบบรหัส 3 ตัวอักษร (`H`/`M`/`U`/`Z` + ตัวเลข ASCII 2 หลักหลังตัด `S50`)
- `constants`: ปฏิเสธ `FEE_PER_SIDE_THB` ที่ติดลบหรือไม่ finite
- `levels.plan_leg`: บังคับทิศทาง stop/entry/target (ถ้าย้อนทิศจะได้ `R:R n/a`) และ `LevelBook.nearest` ปฏิเสธ `price` ที่ไม่ finite
- `lifecycle.Lifecycle.__exit__`: `SystemExit("msg")` รายงานเป็น `run_failed(..., exit_code=1)`
