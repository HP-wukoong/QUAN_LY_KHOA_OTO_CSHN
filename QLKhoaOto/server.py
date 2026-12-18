# -*- coding: utf-8 -*-
"""
QUẢN LÝ KHÓA Ô TÔ CSHN — máy chủ cục bộ
- Chỉ dùng thư viện chuẩn của Python 3.11 (không cần pip).
- Dữ liệu: data/qlkhoa.db (SQLite). Sao lưu: backups/ (+ các thư mục phụ trong config.json).
- Mở: chạy CHAY_TOOL.bat → trình duyệt tự mở http://127.0.0.1:<cổng>
"""
import copy
import datetime as dt
import gzip
import hashlib
import hmac
import json
import os
import secrets
import shutil
import socket
import subprocess
import sqlite3
import sys
import threading
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

VERSION = "2.7.0"
APP_ID = "QLKhoaOtoCSHN"
BASE = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(BASE, "data")              # chỗ cũ (chưa chọn kho) + nhật ký máy chủ
CFG_PATH = os.path.join(BASE, "config.json")
LOG_PATH = os.path.join(DATA_DIR, "server.log")
HTML_PATH = os.path.join(BASE, "app.html")

# ---- KHO DỮ LIỆU: 1 thư mục người dùng chọn, chứa file dữ liệu đang dùng + toàn bộ sao lưu.
#      Đường dẫn kho ghi ở 2 nơi (cạnh tool + %APPDATA%) để cài lại / di chuyển tool vẫn tìm thấy.
KHO_DB = "QLKhoaOto_DuLieu.db"
KHO_MARK = "_KHO_QLKhoaOto.json"
PTR_NAME = "kho.json"


def _appdata_ptr():
    root = os.environ.get("APPDATA") or os.path.join(os.path.expanduser("~"), ".config")
    return os.path.join(root, "QLKhoaOto", PTR_NAME)


def read_ptr():
    for fp in (os.path.join(BASE, PTR_NAME), _appdata_ptr()):
        try:
            with open(fp, "r", encoding="utf-8") as f:
                d = json.load(f)
            if d.get("kho"):
                return d
        except Exception:
            pass
    return {}


def write_ptr(d):
    """Ghi con trỏ kho (ghi tạm rồi đổi tên → không bao giờ dở dang)."""
    ok = 0
    for fp in (os.path.join(BASE, PTR_NAME), _appdata_ptr()):
        try:
            os.makedirs(os.path.dirname(fp), exist_ok=True)
            with open(fp + ".tmp", "w", encoding="utf-8") as f:
                json.dump(d, f, ensure_ascii=False, indent=2)
                f.flush()
                os.fsync(f.fileno())
            os.replace(fp + ".tmp", fp)
            ok += 1
        except Exception:
            pass
    if not ok:
        raise OSError("Không ghi được vị trí kho dữ liệu")


PTR = read_ptr()
KHO = os.path.abspath(PTR["kho"]) if PTR.get("kho") else ""
KHO_ERR = ""          # khác rỗng = không dùng được kho (ổ bị rút, thư mục mất…) → tool không tự tạo dữ liệu trống
RESCUE = {}           # thông tin lần tự cứu dữ liệu lúc khởi động (nếu có)
if KHO and not os.path.isdir(KHO):
    KHO_ERR = f"Không thấy thư mục kho dữ liệu {KHO} — ổ đĩa bị rút ra / đổi ký tự ổ / thư mục bị đổi tên hoặc xóa."
DB_PATH = os.path.join(KHO, KHO_DB) if KHO else os.path.join(DATA_DIR, "qlkhoa.db")
BK_DIR = os.path.join(KHO, "SaoLuu") if KHO else os.path.join(BASE, "backups")

DEFAULT_CFG = {
    "port": 8686,
    "cho_phep_mang_noi_bo": False,   # True: máy khác trong mạng LAN truy cập được (bắt buộc đặt PIN)
    "thu_muc_sao_luu_phu": [],       # vd ["G:\\My Drive\\SaoLuu", "E:\\"] — chép thêm bản sao lưu ra đây
    "giu_ngay_lam_viec": 15,        # bản sao lưu (hằng ngày, Excel, trước khôi phục) giữ trong N ngày làm việc gần nhất, cũ hơn tự xóa
    "giu_toi_thieu": 5,             # luôn giữ ít nhất N file mới nhất mỗi thư mục (dù cũ)
    "giu_ban_hang_ngay": 90,        # (cũ, không còn dùng)
    "giu_ban_theo_thang": 12,
    "giu_so_phien_ban": 400,
    "giu_phien_ban_ngay": 45,
    "tu_cap_nhat": True,
    "may_khac_chi_xem": True,       # máy khác trong mạng: chỉ xem + chọn + xuất file, không sửa/xóa            # tự tải & cài bản mới từ GitHub (sao lưu trước, giữ bản cũ)
    "khoa_man_hinh_sau_phut": 30,
    "tu_mo_trinh_duyet": True,
    "ma_don_vi": "CSHN",            # có trong tên mọi file sao lưu → không lẫn với file khác
    "thu_muc_sao_luu": "",          # để trống = <thư mục tool>\backups
    "github_repo": "HP-wukoong/QUAN_LY_KHOA_OTO_CSHN",
    "github_branch": "main",
    "github_token": "",             # chỉ cần nếu kho GitHub để riêng tư
}

os.makedirs(DATA_DIR, exist_ok=True)
if not KHO_ERR:
    os.makedirs(BK_DIR, exist_ok=True)
WRITE_LOCK = threading.RLock()


def now_iso():
    return dt.datetime.now().isoformat(timespec="seconds")


def log(msg):
    try:
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write(f"{now_iso()} {msg}\n")
    except Exception:
        pass


def load_cfg():
    cfg = dict(DEFAULT_CFG)
    if os.path.exists(CFG_PATH):
        try:
            with open(CFG_PATH, "r", encoding="utf-8") as f:
                cfg.update(json.load(f))
        except Exception as e:
            log(f"config.json lỗi, dùng mặc định: {e}")
    return cfg


def save_cfg(cfg):
    tmp = CFG_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
    os.replace(tmp, CFG_PATH)
    if KHO and not KHO_ERR:                     # bản sao cài đặt trong kho → cài lại tool vẫn khôi phục được
        try:
            with open(os.path.join(KHO, "cai-dat.json"), "w", encoding="utf-8") as f:
                json.dump({k: v for k, v in cfg.items() if k != "github_token"}, f, ensure_ascii=False, indent=2)
        except Exception:
            pass


CFG = load_cfg()
if not os.path.exists(CFG_PATH):
    save_cfg(CFG)


# ---------------------------------------------------------------- SQLite
def connect(path=DB_PATH, ro=False, create=False):
    if ro:
        con = sqlite3.connect(f"file:{urllib.parse.quote(path)}?mode=ro", uri=True, timeout=30)
    elif os.path.abspath(path) == os.path.abspath(DB_PATH) and not create:
        # file dữ liệu chính: KHÔNG BAO GIỜ tự tạo file trống nếu file bị mất (tránh ghi đè bằng dữ liệu rỗng)
        con = sqlite3.connect(f"file:{urllib.parse.quote(path)}?mode=rw", uri=True, timeout=30)
    else:
        con = sqlite3.connect(path, timeout=30)
        con.execute("PRAGMA journal_mode=WAL")
        con.execute("PRAGMA synchronous=FULL")
    con.row_factory = sqlite3.Row
    return con


def init_db():
    con = connect(create=True)
    con.executescript(
        """
        CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT);
        CREATE TABLE IF NOT EXISTS state(id INTEGER PRIMARY KEY CHECK(id=1), rev INTEGER NOT NULL, saved_at TEXT, json TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS revs(rev INTEGER PRIMARY KEY, saved_at TEXT, device TEXT, nk INTEGER, nh INTEGER, reason TEXT, gz BLOB);
        CREATE TABLE IF NOT EXISTS audit(id INTEGER PRIMARY KEY AUTOINCREMENT, t TEXT, rev INTEGER, device TEXT,
            entity TEXT, eid TEXT, label TEXT, action TEXT, field TEXT, old TEXT, new TEXT);
        CREATE INDEX IF NOT EXISTS audit_eid ON audit(eid);
        CREATE INDEX IF NOT EXISTS audit_t ON audit(t);
        """
    )
    if not con.execute("SELECT 1 FROM state WHERE id=1").fetchone():
        con.execute("INSERT INTO state(id, rev, saved_at, json) VALUES(1, 0, '', '')")
    con.commit()
    con.close()


def meta_get(con, k, default=None):
    r = con.execute("SELECT v FROM meta WHERE k=?", (k,)).fetchone()
    return json.loads(r["v"]) if r else default


def meta_set(con, k, v):
    con.execute("INSERT INTO meta(k, v) VALUES(?, ?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (k, json.dumps(v, ensure_ascii=False)))


def read_state(con=None):
    own = con is None
    con = con or connect()
    r = con.execute("SELECT rev, saved_at, json FROM state WHERE id=1").fetchone()
    if own:
        con.close()
    data = json.loads(r["json"]) if r["json"] else None
    return r["rev"], r["saved_at"], data


# ---------------------------------------------------------------- Gộp 3 chiều & nhật ký
ID_COLL = ("khoa", "hv", "gv", "trash")
KEY_COLL = ("madk", "drafts")
NOISY = {"uses", "order", "_id"}


def _idx(lst):
    return {x["id"]: x for x in (lst or []) if isinstance(x, dict) and "id" in x}


class BaseMissing(Exception):
    pass


def _merge_list_by_id(bl, ml, cl):
    """Gộp mảng con có id (vd các lần thu học phí)."""
    if not all(isinstance(x, dict) and "id" in x for x in (bl or []) + (ml or []) + (cl or [])):
        return ml
    b, m, c = _idx(bl), _idx(ml), _idx(cl)
    order = [x["id"] for x in cl or []]
    for i, r in m.items():
        if i not in b or b[i] != r:
            if i not in c:
                order.append(i)
            c[i] = r
    for i in b:
        if i not in m:
            c.pop(i, None)
    return [c[i] for i in order if i in c]


def _merge_rec(b, m, c):
    """Gộp TỪNG TRƯỜNG: trường nào máy gửi đã đổi so với gốc thì lấy của máy gửi, còn lại giữ bản đang có."""
    out = dict(c)
    for f in set(b) | set(m):
        if m.get(f) == b.get(f):
            continue
        if isinstance(m.get(f), list) and isinstance(c.get(f), list):
            out[f] = _merge_list_by_id(b.get(f) or [], m.get(f), c.get(f))
        elif f in m:
            out[f] = m[f]
        else:
            out.pop(f, None)
    return out


def merge3(base, mine, cur):
    """Áp các thay đổi của máy gửi (base→mine) lên bản hiện có (cur): theo từng bản ghi, từng trường."""
    out = copy.deepcopy(cur)
    conflicts = []
    trash_ids = {t.get("data", {}).get("id") for t in cur.get("trash") or [] if isinstance(t, dict)}
    for t in cur.get("trash") or []:
        for h in t.get("hvs") or []:
            trash_ids.add(h.get("id"))
    for c in ID_COLL:
        b, m, cu = _idx(base.get(c)), _idx(mine.get(c)), _idx(cur.get(c))
        order = [x["id"] for x in cur.get(c) or [] if isinstance(x, dict) and "id" in x]
        for i, rec in m.items():
            if i not in b:                      # máy gửi thêm mới
                if i not in cu:
                    if c != "trash" and i in trash_ids:
                        continue
                    order.append(i)
                    cu[i] = rec
                else:
                    cu[i] = _merge_rec({}, rec, cu[i])
            elif b[i] != rec:                    # máy gửi sửa
                if i not in cu:                  # máy khác đã xóa (nằm trong thùng rác) → không cho sống lại
                    conflicts.append((c, i, _label(c, rec), "sua-ban-ghi-da-xoa"))
                    continue
                cu[i] = _merge_rec(b[i], rec, cu[i])
        for i in b:
            if i not in m and i in cu:           # máy gửi xóa
                if cu[i] != b[i] and c != "trash":
                    conflicts.append((c, i, _label(c, cu[i]), "giu-lai-vi-may-khac-vua-sua"))
                    continue
                cu.pop(i, None)
        out[c] = [cu[i] for i in order if i in cu]
    for c in KEY_COLL:
        b, m, cu = base.get(c) or {}, mine.get(c) or {}, dict(cur.get(c) or {})
        for k, v in m.items():
            if k not in b or b[k] != v:
                cu[k] = v
        for k in b:
            if k not in m:
                cu.pop(k, None)
        out[c] = cu
    bs, ms = base.get("settings") or {}, mine.get("settings") or {}
    out["settings"] = dict(cur.get("settings") or {})
    for k, v in ms.items():
        if bs.get(k) != v:
            out["settings"][k] = v
    if mine.get("hang") != base.get("hang"):
        out["hang"] = mine.get("hang")
    # học viên mồ côi (khóa đã bị xóa ở máy khác) → thùng rác
    kids = {k["id"] for k in out.get("khoa") or []}
    orphans = [h for h in out.get("hv") or [] if h.get("khoaId") not in kids]
    if orphans:
        out["hv"] = [h for h in out["hv"] if h.get("khoaId") in kids]
        out.setdefault("trash", [])
        for h in orphans:
            out["trash"].insert(0, {"id": secrets.token_hex(6), "type": "hv", "at": dt.datetime.utcnow().isoformat() + "Z", "label": h.get("hoTen", "") + " (khóa đã xóa)",
                                    "reason": "Khóa bị xóa ở máy khác khi máy này đang sửa", "data": h, "hvs": []})
    seen = {(x.get("t"), x.get("msg")) for x in base.get("log") or []}
    newlog = [x for x in mine.get("log") or [] if (x.get("t"), x.get("msg")) not in seen]
    out["log"] = (newlog + list(cur.get("log") or []))[:600]
    return out, conflicts


def _label(c, rec):
    if c == "hv":
        return rec.get("hoTen", "")
    if c == "khoa":
        try:
            return f"{rec.get('hang')}-{int(rec.get('so')):02d}"
        except Exception:
            return str(rec.get("hang"))
    if c == "gv":
        return rec.get("hoTen", "")
    if c == "trash":
        return rec.get("label", "")
    return ""


def _short(v):
    if v is None:
        return ""
    s = v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)
    return s if len(s) <= 400 else s[:400] + "…"


def diff_audit(old, new):
    rows = []
    for c in ("khoa", "hv", "gv"):
        o, n = _idx(old.get(c)), _idx(new.get(c))
        for i, rec in n.items():
            if i not in o:
                rows.append((c, i, _label(c, rec), "them", "", "", ""))
            else:
                orec = o[i]
                for f in sorted(set(orec) | set(rec)):
                    if f in NOISY:
                        continue
                    if orec.get(f) != rec.get(f):
                        rows.append((c, i, _label(c, rec), "sua", f, _short(orec.get(f)), _short(rec.get(f))))
        for i, rec in o.items():
            if i not in n:
                rows.append((c, i, _label(c, rec), "xoa", "", "", ""))
    om, nm = old.get("madk") or {}, new.get("madk") or {}
    add = sum(1 for k in nm if k not in om)
    chg = sum(1 for k in nm if k in om and nm[k].get("maDK") != om[k].get("maDK"))
    if add or chg:
        rows.append(("madk", "", "Kho mã ĐKI", "sua", "maDK", "", f"+{add} mã mới, {chg} mã đổi"))
    return rows


def save_state(data, base_rev, device, reason=""):
    """Lưu có kiểm soát phiên bản. Trả về (rev, saved_at, merged_data|None)."""
    with WRITE_LOCK:
        con = connect()
        try:
            cur_rev, _, cur = read_state(con)
            merged = None
            conflicts = []
            if cur is not None and base_rev != cur_rev:
                b = con.execute("SELECT gz FROM revs WHERE rev=?", (base_rev,)).fetchone()
                if not b:
                    # Không còn bản gốc để so → KHÔNG được đoán, trả lỗi để máy gửi tải lại
                    raise BaseMissing(cur_rev)
                base = json.loads(gzip.decompress(b["gz"]))
                data, conflicts = merge3(base, data, cur)
                merged = data
                reason = (reason + " " if reason else "") + f"(gộp với rev {cur_rev})"
            rev = cur_rev + 1
            saved_at = now_iso()
            data["rev"] = rev
            data["savedAt"] = saved_at
            txt = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
            con.execute("BEGIN IMMEDIATE")
            con.execute("UPDATE state SET rev=?, saved_at=?, json=? WHERE id=1", (rev, saved_at, txt))
            con.execute(
                "INSERT INTO revs(rev, saved_at, device, nk, nh, reason, gz) VALUES(?,?,?,?,?,?,?)",
                (rev, saved_at, device, len(data.get("khoa") or []), len(data.get("hv") or []), reason, gzip.compress(txt.encode("utf-8"), 6)),
            )
            for (c, i, lb, why) in conflicts:
                con.execute("INSERT INTO audit(t, rev, device, entity, eid, label, action, field, old, new) VALUES(?,?,?,?,?,?,?,?,?,?)",
                            (saved_at, rev, device, c, i, lb, "xung-dot", "", "", why))
            if cur is not None:
                for r in diff_audit(cur, data):
                    con.execute(
                        "INSERT INTO audit(t, rev, device, entity, eid, label, action, field, old, new) VALUES(?,?,?,?,?,?,?,?,?,?)",
                        (saved_at, rev, device) + r,
                    )
            keep = int(CFG.get("giu_so_phien_ban", 400))
            old = (dt.datetime.now() - dt.timedelta(days=int(CFG.get("giu_phien_ban_ngay", 45)))).isoformat(timespec="seconds")
            con.execute("DELETE FROM revs WHERE rev <= ? AND saved_at < ?", (rev - keep, old))
            con.commit()
            return rev, saved_at, merged
        except Exception:
            con.rollback()
            raise
        finally:
            con.close()


# ---------------------------------------------------------------- Sao lưu
def bk_root():
    """Thư mục sao lưu chính: có kho → <kho>\\SaoLuu ; chưa có kho → config 'thu_muc_sao_luu' hoặc <tool>\\backups."""
    if KHO:
        return BK_DIR
    r = (CFG.get("thu_muc_sao_luu") or "").strip()
    return os.path.abspath(r) if r else BK_DIR


def ma_dv():
    s = "".join(ch for ch in str(CFG.get("ma_don_vi") or "CSHN").upper() if ch.isalnum() or ch in "-_")
    return s or "CSHN"


def bk_name(tail):
    """Tên file sao lưu luôn có mã đơn vị để không lẫn với file khác: QLKhoaOto-CSHN_2026-10-16.db"""
    return f"QLKhoaOto-{ma_dv()}_{tail}"


DATE_RE = __import__("re").compile(r"(\d{4}-\d{2}-\d{2})")


def instance_id():
    con = connect()
    iid = meta_get(con, "instance_id")
    if not iid:
        iid = f"{ma_dv()}-{secrets.token_hex(4).upper()}"
        meta_set(con, "instance_id", iid)
        con.commit()
    con.close()
    return iid


def _bk_paths():
    if KHO and not os.path.isdir(KHO):
        # kho tạm mất (ổ rút ra…): tuyệt đối không tạo lại thư mục trống ở đó
        raise OSError(f"Không thấy thư mục kho {KHO}")
    root = bk_root()
    d = os.path.join(root, "hang-ngay")
    m = os.path.join(root, "theo-thang")
    x = os.path.join(root, "excel")
    p = os.path.join(root, "truoc-khi-khoi-phuc")
    for q in (d, m, x, p):
        os.makedirs(q, exist_ok=True)
    return d, m, x, p


def write_info_file(folder):
    """File nhận dạng đặt cạnh các bản sao lưu: của tool nào, đơn vị nào, máy nào, dữ liệu gốc ở đâu."""
    try:
        txt = (f"THƯ MỤC SAO LƯU — QUẢN LÝ KHÓA Ô TÔ ({APP_ID})\r\n"
               f"Mã đơn vị        : {ma_dv()}\r\n"
               f"Mã bản cài (ID)  : {instance_id()}\r\n"
               f"Máy tính         : {socket.gethostname()}\r\n"
               f"Thư mục tool     : {BASE}\r\n"
               f"File dữ liệu gốc : {DB_PATH}\r\n"
               f"Cập nhật lúc     : {now_iso()}\r\n\r\n"
               "Các file .db ở đây là bản sao lưu đầy đủ (mở được bằng tool: Sao lưu & Cài đặt → Khôi phục).\r\n"
               "Tên file: QLKhoaOto-<mã đơn vị>_<ngày>.db ; _dau-ngay = bản đầu ngày ; theo-thang = 1 bản/tháng.\r\n"
               f"Tự dọn: chỉ giữ bản trong {CFG.get('giu_ngay_lam_viec', 15)} ngày làm việc gần nhất (bỏ T7, CN, ngày lễ); theo-thang giữ {CFG.get('giu_ban_theo_thang', 12)} tháng.\r\n"
               "ĐỪNG sửa/xóa tay. File có mã đơn vị hoặc ID khác là của bản cài khác.\r\n")
        with open(os.path.join(folder, "_THONG_TIN_SAO_LUU.txt"), "w", encoding="utf-8-sig") as f:
            f.write(txt)
    except Exception as e:
        log("write_info_file: " + repr(e))


def compact_db_file(fp, keep_audit=False):
    """Làm gọn 1 file sao lưu: bỏ lịch sử phiên bản (revs) — khôi phục chỉ cần dữ liệu (state) —, bỏ nhật ký nếu không cần, rồi VACUUM.
    Trả về số byte giảm được. File không phải của tool / đang lỗi thì bỏ qua."""
    before = _fsize(fp)
    con = sqlite3.connect(fp, timeout=30)
    try:
        con.execute("PRAGMA journal_mode=DELETE")
        tabs = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "state" not in tabs:
            return 0
        n = 0
        if "revs" in tabs:
            n += con.execute("SELECT COUNT(*) FROM revs").fetchone()[0]
            con.execute("DELETE FROM revs")
        if "audit" in tabs and not keep_audit:
            n += con.execute("SELECT COUNT(*) FROM audit").fetchone()[0]
            con.execute("DELETE FROM audit")
        con.commit()
        if n or con.execute("PRAGMA freelist_count").fetchone()[0]:
            con.execute("VACUUM")
    finally:
        con.close()
    return max(0, before - _fsize(fp))


def sqlite_copy(dst, keep_audit=False):
    """Chép CSDL đang dùng ra file sao lưu (đã làm gọn: chỉ dữ liệu, không kèm lịch sử phiên bản)."""
    tmp = dst + ".tmp"
    src = connect()
    out = sqlite3.connect(tmp)
    with out:
        src.backup(out)
    out.execute("PRAGMA journal_mode=DELETE")
    out.close()
    src.close()
    try:
        compact_db_file(tmp, keep_audit=keep_audit)
    except Exception as e:
        log("compact: " + repr(e))
    safe_replace(tmp, dst)


def compact_old_backups():
    """Làm gọn các bản sao lưu cũ (tạo trước v2.6.2 còn kèm lịch sử phiên bản nên rất nặng)."""
    d, m, _, p = _bk_paths()
    dirs = [(d, False), (p, False), (m, True)]
    for r in CFG.get("thu_muc_sao_luu_phu") or []:
        if r and os.path.isdir(r):
            dirs += [(extra_target(r, "hang-ngay"), False), (extra_target(r, "theo-thang"), True)]
    freed = n = 0
    for folder, keep in dirs:
        if not os.path.isdir(folder):
            continue
        for fn in os.listdir(folder):
            if fn.startswith("QLKhoaOto") and fn.endswith(".db"):
                try:
                    f = compact_db_file(os.path.join(folder, fn), keep_audit=keep)
                    if f:
                        freed += f
                        n += 1
                except Exception as e:
                    log(f"compact {fn}: {e!r}")
    if n:
        log(f"Làm gọn {n} bản sao lưu cũ, giảm {freed // 1048576} MB")
    return {"n": n, "freed": freed}


def extra_target(root, sub=""):
    return os.path.join(root, f"QLKhoaOto_SaoLuu_{ma_dv()}", sub) if sub else os.path.join(root, f"QLKhoaOto_SaoLuu_{ma_dv()}")


def copy_to_extra(path, sub):
    res = []
    for root in CFG.get("thu_muc_sao_luu_phu") or []:
        try:
            if not root or not os.path.isdir(root):
                res.append({"dir": root, "ok": False, "err": "không thấy thư mục (USB/Drive chưa cắm?)"})
                continue
            tgt = extra_target(root, sub)
            os.makedirs(tgt, exist_ok=True)
            write_info_file(extra_target(root))
            dst = os.path.join(tgt, os.path.basename(path))
            shutil.copy2(path, dst)
            res.append({"dir": root, "ok": True, "path": dst})
        except Exception as e:
            res.append({"dir": root, "ok": False, "err": str(e)})
    return res


def _holidays():
    try:
        _, _, data = read_state()
        return {(x.get("d") if isinstance(x, dict) else str(x)) for x in ((data or {}).get("settings") or {}).get("ngayNghi") or []}, \
            ((data or {}).get("settings") or {}).get("nghiT7", True) is not False
    except Exception:
        return set(), True


def workday_cutoff(n):
    """Ngày sớm nhất còn nằm trong N ngày làm việc gần nhất (tính cả hôm nay nếu là ngày làm việc)."""
    hol, t7 = _holidays()
    d, c = dt.date.today(), 0
    for _ in range(400):
        if d.weekday() < (5 if t7 else 6) and d.isoformat() not in hol:
            c += 1
            if c >= n:
                break
        d -= dt.timedelta(days=1)
    return d.isoformat()


def prune_folder(folder, cutoff, min_keep):
    """Xóa file sao lưu của tool (QLKhoaOto*.db / .xlsx có ngày trong tên) cũ hơn cutoff; luôn giữ min_keep file mới nhất."""
    if not folder or not os.path.isdir(folder):
        return 0
    fs = []
    for n in os.listdir(folder):
        g = DATE_RE.search(n)
        if n.startswith("QLKhoaOto") and n.endswith((".db", ".xlsx")) and g:
            fs.append((g.group(1), os.path.getmtime(os.path.join(folder, n)), n))
    fs.sort(reverse=True)
    gone = 0
    for date, _, n in fs[min_keep:]:
        if date < cutoff:
            try:
                safe_remove(os.path.join(folder, n))
                gone += 1
            except Exception:
                pass
    # ngày đã qua: chỉ cần bản cuối ngày → bỏ bản "đầu ngày" khi đã có bản cuối ngày cùng ngày
    today = dt.date.today().isoformat()
    names = set(os.listdir(folder))
    for n in list(names):
        if "_dau-ngay" in n and n.endswith(".db"):
            g = DATE_RE.search(n)
            if g and g.group(1) < today and n.replace("_dau-ngay", "") in names:
                try:
                    safe_remove(os.path.join(folder, n))
                    gone += 1
                except Exception:
                    pass
    return gone


def prune_backups():
    n = max(1, int(CFG.get("giu_ngay_lam_viec", 15)))
    keep = max(1, int(CFG.get("giu_toi_thieu", 5)))
    cut = workday_cutoff(n)
    d, _, x, p = _bk_paths()
    gone = sum(prune_folder(f, cut, keep) for f in (d, x, p))
    for root in CFG.get("thu_muc_sao_luu_phu") or []:
        if root and os.path.isdir(root):
            gone += sum(prune_folder(extra_target(root, sub), cut, keep) for sub in ("hang-ngay", "excel"))
    if gone:
        log(f"Dọn {gone} bản sao lưu cũ hơn {cut} ({n} ngày làm việc)")
    return {"cutoff": cut, "deleted": gone, "days": n}


def do_backup(force=False):
    with WRITE_LOCK:
        d, m, _, _ = _bk_paths()
        con = connect()
        rev = con.execute("SELECT rev FROM state WHERE id=1").fetchone()["rev"]
        last = meta_get(con, "last_backup", {}) or {}
        con.close()
        today = dt.date.today().isoformat()
        month = today[:7]
        made = []
        if rev == 0 and not force:
            return {"skipped": "chưa có dữ liệu"}
        write_info_file(bk_root())
        first = os.path.join(d, bk_name(f"{today}_dau-ngay.db"))
        if not os.path.exists(first):
            sqlite_copy(first)
            made.append(first)
        cur = os.path.join(d, bk_name(f"{today}.db"))
        if force or last.get("rev") != rev or not os.path.exists(cur):
            sqlite_copy(cur)
            made.append(cur)
        mon = os.path.join(m, bk_name(f"{month}.db"))
        if not os.path.exists(mon):
            sqlite_copy(mon, keep_audit=True)
            made.append(mon)
        extra = []
        for f in made:
            extra = copy_to_extra(f, "theo-thang" if f.startswith(m) else "hang-ngay")
        # dọn bản cũ: giữ N ngày làm việc gần nhất (chỉ file của tool: QLKhoaOto*)
        pr = prune_backups()
        mons = sorted((n for n in os.listdir(m) if n.startswith("QLKhoaOto") and n.endswith(".db")), key=lambda n: os.path.getmtime(os.path.join(m, n)))
        for n in mons[: max(0, len(mons) - int(CFG.get("giu_ban_theo_thang", 36)))]:
            try:
                safe_remove(os.path.join(m, n))
            except Exception:
                pass
        info = {"t": now_iso(), "rev": rev, "files": [os.path.basename(x) for x in made], "paths": made, "extra": extra, "prune": pr}
        con = connect()
        meta_set(con, "last_backup", info)
        con.commit()
        con.close()
        return info


KINDS = ("hang-ngay", "theo-thang", "truoc-khi-khoi-phuc", "excel")


def list_backups():
    d, m, x, p = _bk_paths()
    out = []
    for kind, folder in zip(KINDS, (d, m, p, x)):
        for n in sorted(os.listdir(folder), reverse=True):
            fp = os.path.join(folder, n)
            if os.path.isfile(fp) and not n.endswith(".tmp") and not n.startswith("_"):
                own = n.startswith(f"QLKhoaOto-{ma_dv()}_") or (n.startswith("QLKhoaOto_") and not n.startswith("QLKhoaOto-"))
                out.append({"kind": kind, "name": n, "path": fp, "folder": folder, "size": os.path.getsize(fp), "own": own,
                            "mtime": dt.datetime.fromtimestamp(os.path.getmtime(fp)).isoformat(timespec="seconds")})
    return out


def backup_file_path(kind, name):
    d, m, x, p = _bk_paths()
    folder = dict(zip(KINDS, (d, m, p, x))).get(kind)
    if not folder or "/" in name or "\\" in name or ".." in name:
        raise ValueError("Tên file không hợp lệ")
    fp = os.path.join(folder, name)
    if not os.path.isfile(fp):
        raise ValueError("Không thấy file sao lưu")
    return fp


def read_backup_db(fp):
    con = connect(fp, ro=True)
    ok = con.execute("PRAGMA integrity_check").fetchone()[0]
    r = con.execute("SELECT rev, saved_at, json FROM state WHERE id=1").fetchone()
    try:
        m = con.execute("SELECT v FROM meta WHERE k='instance_id'").fetchone()
        iid = json.loads(m["v"]) if m else ""
    except Exception:
        iid = ""
    con.close()
    data = json.loads(r["json"]) if r and r["json"] else None
    return ok, r["rev"] if r else 0, r["saved_at"] if r else "", data, iid


# ---------- NẠP DỮ LIỆU CŨ (từ bản cài/thư mục khác) ----------
import re as _re
import tempfile as _tempfile

_OLD_NAME = _re.compile(r"^(qlkhoa\.db|QLKhoaOto.*\.(db|json))$", _re.I)
_SKIP_DIRS = {"windows", "program files", "program files (x86)", "programdata", "$recycle.bin", "system volume information",
              "node_modules", "appdata", "recovery", "perflogs", "msocache", "intel", "amd", "nvidia", "__pycache__", ".git", "ban-cu"}


def parse_app_json(raw):
    """Đọc JSON sao lưu (chịu BOM, bọc {data:..}); trả dict dữ liệu tool hoặc None."""
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8-sig", errors="replace")
    o = json.loads(raw.lstrip("\ufeff"))
    if isinstance(o, dict) and isinstance(o.get("data"), dict) and "khoa" not in o:
        o = o["data"]
    if isinstance(o, dict) and isinstance(o.get("khoa"), list) and isinstance(o.get("hv"), list):
        if o.get("app") in (None, "", APP_ID):
            o["app"] = APP_ID
            return o
    return None


def read_any_db(fp):
    """Đọc file .db bất kỳ của tool (kể cả đang có file -wal đi kèm) bằng bản chép tạm — không đụng file gốc."""
    tmp = _tempfile.mkdtemp(prefix="qlk_imp_")
    try:
        dst = os.path.join(tmp, "x.db")
        shutil.copy2(fp, dst)
        for ext in ("-wal", "-shm"):
            if os.path.exists(fp + ext):
                try:
                    shutil.copy2(fp + ext, dst + ext)
                except Exception:
                    pass
        con = sqlite3.connect(dst, timeout=30)
        con.row_factory = sqlite3.Row
        try:
            r = con.execute("SELECT rev, saved_at, json FROM state WHERE id=1").fetchone()
        except sqlite3.DatabaseError:
            r = None
        con.close()
        if not r or not r["json"]:
            return None
        data = json.loads(r["json"])
        if not isinstance(data, dict) or data.get("app") != APP_ID:
            return None
        data.setdefault("savedAt", r["saved_at"])
        return data
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def read_old_file(fp):
    if fp.lower().endswith(".json"):
        if os.path.getsize(fp) > 300 * 1024 * 1024:
            return None
        with open(fp, "rb") as f:
            return parse_app_json(f.read())
    return read_any_db(fp)


def _scan_roots():
    home = os.path.expanduser("~")
    roots = [home]
    if os.name == "nt":
        for c in "CDEFGHIJKLMNOPQRSTUVWXYZ":
            d = c + ":\\"
            if os.path.isdir(d):
                roots.append(d)
        for env in ("LOCALAPPDATA",):
            v = os.environ.get(env)
            if v and os.path.isdir(os.path.join(v, "Programs")):
                roots.append(os.path.join(v, "Programs"))
    else:
        roots.append("/tmp")
    return roots


def find_old_data(budget=15.0, max_depth=6, limit=80):
    t0 = time.time()
    own = {os.path.normcase(os.path.abspath(DB_PATH))}
    seen, out = set(), []
    for root in _scan_roots():
        base_depth = root.rstrip("\\/").count(os.sep)
        for dp, dns, fns in os.walk(root):
            if time.time() - t0 > budget or len(out) >= limit:
                break
            depth = dp.rstrip("\\/").count(os.sep) - base_depth
            dns[:] = [d for d in dns if d.lower() not in _SKIP_DIRS and not d.startswith((".", "$")) and depth < max_depth]
            for fn in fns:
                if not _OLD_NAME.match(fn) or fn.lower().endswith("_meta.json"):
                    continue
                fp = os.path.join(dp, fn)
                key = os.path.normcase(os.path.abspath(fp))
                if key in seen or key in own:
                    continue
                seen.add(key)
                try:
                    data = read_old_file(fp)
                except Exception:
                    data = None
                if not data:
                    continue
                out.append({"path": fp, "name": fn, "folder": dp, "size": os.path.getsize(fp),
                            "mtime": dt.datetime.fromtimestamp(os.path.getmtime(fp)).isoformat(timespec="seconds"),
                            "savedAt": data.get("savedAt") or "", "nk": len(data.get("khoa") or []), "nh": len(data.get("hv") or [])})
    out.sort(key=lambda x: (x["nh"] > 0, x["savedAt"] or x["mtime"]), reverse=True)
    return {"files": out, "secs": round(time.time() - t0, 1), "roots": _scan_roots()}


def backup_info(fp):
    """Nhận dạng 1 file sao lưu: có phải của bản cài này không, rev, số khóa/HV, toàn vẹn."""
    ok, rev, saved, data, iid = read_backup_db(fp)
    mine = instance_id()
    return {"path": fp, "integrity": ok, "rev": rev, "savedAt": saved, "instance": iid or "(bản cũ, chưa có ID)",
            "sameInstance": (iid == mine) if iid else None, "myInstance": mine, "app": (data or {}).get("app"),
            "nk": len((data or {}).get("khoa") or []), "nh": len((data or {}).get("hv") or [])}


def verify_latest():
    d, _, _, _ = _bk_paths()
    files = sorted((n for n in os.listdir(d) if n.endswith(".db")), key=lambda n: os.path.getmtime(os.path.join(d, n)), reverse=True)
    res = {"t": now_iso(), "ok": False}
    if not files:
        res["ok"] = None
        res["msg"] = "Chưa có bản sao lưu nào"
    else:
        fp = os.path.join(d, files[0])
        try:
            ok, rev, saved, data, iid = read_backup_db(fp)
            res.update(file=files[0], path=fp, integrity=ok, rev=rev, savedAt=saved, instance=iid,
                       nk=len((data or {}).get("khoa") or []), nh=len((data or {}).get("hv") or []),
                       ok=(ok == "ok" and data is not None and data.get("app") == APP_ID))
            res["msg"] = "Khôi phục được" if res["ok"] else "Bản sao lưu lỗi!"
        except Exception as e:
            res["msg"] = f"Lỗi đọc bản sao lưu: {e}"
    con = connect()
    meta_set(con, "last_verify", res)
    con.commit()
    con.close()
    return res


def pre_restore_backup():
    _, _, _, p = _bk_paths()
    fp = os.path.join(p, bk_name(f"truoc-khoi-phuc_{dt.datetime.now().strftime('%Y-%m-%d_%H%M%S')}.db"))
    sqlite_copy(fp)
    return fp


def all_paths():
    d, m, x, p = _bk_paths()
    ex = []
    for r in CFG.get("thu_muc_sao_luu_phu") or []:
        ex.append({"dir": r, "target": extra_target(r), "ok": bool(r) and os.path.isdir(r)})
    return {"tool": BASE, "db": DB_PATH, "config": CFG_PATH, "log": LOG_PATH, "backupRoot": bk_root(),
            "daily": d, "monthly": m, "excel": x, "preRestore": p, "extra": ex, "maDonVi": ma_dv(),
            "instance": instance_id(), "host": socket.gethostname()}


def open_in_explorer(path):
    """Mở thư mục / chọn file trong Windows Explorer (chỉ đường dẫn thuộc tool hoặc thư mục sao lưu)."""
    path = os.path.abspath(path)
    allowed = [BASE, bk_root()] + [os.path.abspath(r) for r in CFG.get("thu_muc_sao_luu_phu") or [] if r]
    if not any(os.path.normcase(path).startswith(os.path.normcase(a)) for a in allowed):
        raise ValueError("Đường dẫn không thuộc tool")
    if not os.path.exists(path):
        raise ValueError("Không thấy: " + path)
    import subprocess
    if os.name == "nt":
        if os.path.isfile(path):
            subprocess.Popen(["explorer", "/select,", path])
        else:
            os.startfile(path)
    elif sys.platform == "darwin":
        subprocess.Popen(["open", "-R" if os.path.isfile(path) else "", path])
    else:
        subprocess.Popen(["xdg-open", os.path.dirname(path) if os.path.isfile(path) else path])
    return True


# ---------------------------------------------------------------- Cập nhật từ GitHub
GH_DEFAULT = "HP-wukoong/QUAN_LY_KHOA_OTO_CSHN"
UPDATABLE = ("app.html", "server.py", "CHAY_TOOL.bat", "TAO_LOI_TAT_DESKTOP.bat", "DOC_TRUOC_HUONG_DAN.txt")


def gh_raw(path):
    repo = CFG.get("github_repo") or GH_DEFAULT
    br = CFG.get("github_branch") or "main"
    url = f"https://raw.githubusercontent.com/{repo}/{br}/{path}"
    req = urllib.request.Request(url, headers={"User-Agent": "QLKhoaOto/" + VERSION, "Cache-Control": "no-cache"})
    tok = (CFG.get("github_token") or "").strip()
    if tok:
        req.add_header("Authorization", "token " + tok)
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read()


def _vtuple(v):
    try:
        return tuple(int(x) for x in str(v).split("."))
    except Exception:
        return (0,)


def update_check():
    repo = CFG.get("github_repo") or GH_DEFAULT
    try:
        info = json.loads(gh_raw("version.json").decode("utf-8"))
    except urllib.error.HTTPError as e:
        msg = "Không thấy version.json trên GitHub" if e.code == 404 else f"GitHub trả lỗi {e.code}"
        if e.code == 404:
            msg += " (kho riêng tư cần token, hoặc chưa đăng bản phát hành)"
        return {"ok": False, "current": VERSION, "repo": repo, "msg": msg}
    except Exception as e:
        return {"ok": False, "current": VERSION, "repo": repo, "msg": f"Không kết nối được GitHub: {e}"}
    latest = info.get("version", "0")
    return {"ok": True, "current": VERSION, "latest": latest, "newer": _vtuple(latest) > _vtuple(VERSION),
            "notes": info.get("notes", ""), "date": info.get("date", ""), "repo": repo, "files": list((info.get("files") or {}).keys())}


def update_apply():
    info = json.loads(gh_raw("version.json").decode("utf-8"))
    files = info.get("files") or {}
    got = {}
    for name, sha in files.items():
        if name not in UPDATABLE:
            continue
        data = gh_raw("QLKhoaOto/" + name)
        if hashlib.sha256(data).hexdigest() != sha:
            raise ValueError(f"File {name} tải về sai mã kiểm tra — hủy cập nhật, không thay gì")
        got[name] = data
    if "app.html" not in got or "server.py" not in got:
        raise ValueError("Bản cập nhật thiếu app.html/server.py")
    old_dir = os.path.join(bk_root(), "ban-cu", f"v{VERSION}_{dt.datetime.now().strftime('%Y%m%d_%H%M%S')}")
    os.makedirs(old_dir, exist_ok=True)
    for name in got:
        src = os.path.join(BASE, name)
        if os.path.exists(src):
            shutil.copy2(src, os.path.join(old_dir, name))
    for name, data in got.items():
        tmp = os.path.join(BASE, name + ".new")
        with open(tmp, "wb") as f:
            f.write(data)
        os.replace(tmp, os.path.join(BASE, name))
    log(f"Cập nhật {VERSION} → {info.get('version')} ; bản cũ: {old_dir}")
    return {"ok": True, "from": VERSION, "to": info.get("version"), "old": old_dir, "files": list(got)}


def restart_self():
    """Mở lại máy chủ (sau cập nhật): tiến trình mới chờ cổng trống rồi chạy."""
    import subprocess
    if getattr(sys, "frozen", False):          # bản cài (QLKhoaOto.exe)
        args = [sys.executable, "--wait-port", "--no-browser"]
    else:
        args = [sys.executable, os.path.join(BASE, "server.py"), "--wait-port", "--no-browser"]
    kw = {"cwd": BASE}
    if os.name == "nt":
        kw["creationflags"] = 0x00000010  # CREATE_NEW_CONSOLE
    if getattr(sys, "frozen", False):
        # Bản exe (PyInstaller 1 file): tiến trình mới PHẢI tự giải nén lại, không dùng thư mục tạm của tiến trình cũ
        # (thư mục đó bị xóa khi tiến trình cũ thoát → tiến trình mới chết "No module named encodings").
        env = {k: v for k, v in os.environ.items() if not k.upper().startswith(("_MEI", "_PYI", "TCL_LIBRARY", "TK_LIBRARY"))}
        env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
        kw["env"] = env
    try:
        release_kho_dir()
    except Exception:
        pass
    if os.environ.get("QLK_RESTART_LOG"):          # chỉ dùng khi kiểm thử: ghi lại màn hình tiến trình mới
        kw["stdout"] = open(os.path.join(DATA_DIR, f"restart_{int(time.time())}.txt"), "w")
        kw["stderr"] = subprocess.STDOUT
    pr = subprocess.Popen(args, **kw)
    log(f"Khởi động lại: tiến trình mới pid {pr.pid} ({' '.join(args)})")
    threading.Timer(0.8, lambda: os._exit(0)).start()

# ================================================================ KHO DỮ LIỆU · KHÓA CHỐNG XÓA · ĐỒNG BỘ MÂY · CỨU HỘ
import tempfile as _tf

# ---- Mật khẩu xóa (cho mọi thao tác xóa dữ liệu cấp cao). Chỉ lưu dạng băm.
DEL_PW_SALT = b"QLKhoaOto-xoa-v1"


def _pw_hash(pw):
    return hashlib.pbkdf2_hmac("sha256", str(pw).encode("utf-8"), DEL_PW_SALT, 120_000).hex()


DEL_DEFAULT_HASH = "923405ac9a1830c39b3aa73f1e9234b42d551c7167265796be1aa3dd04392148"   # băm PBKDF2 của mật khẩu xóa mặc định (đổi được trong tool)
PW_FAILS = {"n": 0, "until": 0}


def del_pw_ok(pw):
    if time.time() < PW_FAILS["until"]:
        raise PermissionError(f"Nhập sai nhiều lần — thử lại sau {int(PW_FAILS['until'] - time.time())} giây")
    want = CFG.get("mat_khau_xoa_hash") or DEL_DEFAULT_HASH
    ok = hmac.compare_digest(_pw_hash(pw or ""), want)
    if ok:
        PW_FAILS["n"] = 0
    else:
        PW_FAILS["n"] += 1
        if PW_FAILS["n"] >= 5:
            PW_FAILS.update(n=0, until=time.time() + 60)
    return ok


def need_del_pw(pw):
    if not del_pw_ok(pw):
        raise PermissionError("Sai mật khẩu xóa — thao tác bị hủy, không có gì bị xóa.")


# ---- KHÓA CHỐNG XÓA (Windows NTFS): thêm quyền "Từ chối xóa" cho Everyone (SID S-1-1-0, không phụ thuộc ngôn ngữ Windows).
#      Thư mục: cấm xóa/đổi tên chính nó + cấm xóa file con không có quyền xóa riêng. File quan trọng: cấm xóa.
#      Tool tự gỡ khóa đúng file trước khi chính nó cần thay/xóa (xoay vòng sao lưu), rồi khóa lại.
EVERYONE = "*S-1-1-0"
PROT = {"until": 0.0, "err": "", "last": None, "count": 0, "busy": False}


def _icacls(args):
    if os.name != "nt":
        return 1, ""
    try:
        r = subprocess.run(["icacls"] + args, capture_output=True, timeout=30, creationflags=0x08000000)
        return r.returncode, (r.stdout + r.stderr).decode("utf-8", "replace")
    except Exception as e:
        return 1, str(e)


def prot_supported():
    return os.name == "nt"


def prot_active():
    return prot_supported() and CFG.get("khoa_chong_xoa", True) and time.time() >= PROT["until"]


def protect(p):
    if not prot_active() or not p or not os.path.exists(p):
        return False
    rc, out = _icacls([p, "/deny", f"{EVERYONE}:(DE,DC)" if os.path.isdir(p) else f"{EVERYONE}:(DE)"])
    if rc != 0:
        PROT["err"] = (out.strip().splitlines() or ["icacls lỗi"])[-1][:200]
    return rc == 0


def unprotect(p):
    if not prot_supported() or not p or not os.path.exists(p):
        return True
    rc, _ = _icacls([p, "/remove:d", EVERYONE])
    return rc == 0


def is_protected(p):
    if not prot_supported() or not os.path.exists(p):
        return False
    rc, out = _icacls([p])
    return rc == 0 and "DENY" in out.upper()


def safe_remove(p):
    """Xóa 1 file của tool (gỡ khóa chống xóa trước nếu có)."""
    unprotect(p)
    os.remove(p)


def safe_replace(tmp, dst):
    """Thay file đích bằng file tạm (đổi tên nguyên tử) rồi khóa lại."""
    if os.path.exists(dst):
        unprotect(dst)
    os.replace(tmp, dst)
    protect(dst)


def protected_items():
    """Danh sách thư mục/file cấp dữ liệu cao cần khóa chống xóa."""
    items = []
    if KHO and not KHO_ERR:
        items += [KHO, DB_PATH, os.path.join(KHO, KHO_MARK)]
    else:
        items += [DB_PATH]
    root = bk_root()
    if os.path.isdir(root):
        items.append(root)
        for sub in ("hang-ngay", "theo-thang", "truoc-khi-khoi-phuc", "excel"):
            f = os.path.join(root, sub)
            if os.path.isdir(f):
                items.append(f)
                items += [os.path.join(f, n) for n in os.listdir(f) if n.startswith("QLKhoaOto")]
    cd = cloud_dir()
    if cd and os.path.isdir(cd):
        items.append(cd)
        for dp, _, fns in os.walk(cd):
            items += [os.path.join(dp, n) for n in fns if n.startswith("QLKhoaOto") and n.endswith(".db")]
    return [x for x in items if os.path.exists(x)]


def protect_all():
    if not prot_active() or PROT["busy"]:
        return PROT
    PROT["busy"] = True
    try:
        PROT["err"] = ""
        n = sum(1 for x in protected_items() if protect(x))
        PROT.update(count=n, last=now_iso(), dirlock=hold_kho_dir() or bool(DIR_LOCK["h"]))
    finally:
        PROT["busy"] = False
    return PROT


def unprotect_all():
    release_kho_dir()
    for x in protected_items():
        unprotect(x)
    PROT["count"] = 0


DIR_LOCK = {"h": None, "path": ""}


def hold_kho_dir():
    """Giữ 1 'tay cầm' vào thư mục kho (không cho chia sẻ quyền xóa) → Windows Explorer không đổi tên / xóa / di chuyển được thư mục kho khi tool đang chạy."""
    if os.name != "nt" or not KHO or KHO_ERR or DIR_LOCK["h"] or not prot_active():
        return False
    try:
        import ctypes
        from ctypes import wintypes
        CreateFileW = ctypes.windll.kernel32.CreateFileW
        CreateFileW.restype = wintypes.HANDLE
        h = CreateFileW(KHO, 0x80000000, 0x1 | 0x2, None, 3, 0x02000000, None)   # GENERIC_READ, chia sẻ đọc/ghi (KHÔNG chia sẻ xóa), BACKUP_SEMANTICS
        if h and h != wintypes.HANDLE(-1).value:
            DIR_LOCK.update(h=h, path=KHO)
            return True
    except Exception as e:
        log("hold_kho_dir: " + repr(e))
    return False


def release_kho_dir():
    h = DIR_LOCK.get("h")
    if h:
        try:
            import ctypes
            ctypes.windll.kernel32.CloseHandle(h)
        except Exception:
            pass
    DIR_LOCK.update(h=None, path="")


def unlock_for(minutes):
    """Mở khóa tạm (đã nhập mật khẩu): gỡ khóa toàn bộ, tự khóa lại sau N phút."""
    PROT["until"] = time.time() + max(1, min(120, int(minutes))) * 60
    release_kho_dir()
    unprotect_all()
    log(f"Mở khóa chống xóa {minutes} phút")

    def relock():
        if time.time() >= PROT["until"] - 1:
            PROT["until"] = 0.0
            protect_all()
            hold_kho_dir()
            log("Tự khóa chống xóa lại")
    threading.Timer(max(1, PROT["until"] - time.time()) + 1, relock).start()


_VOL_CACHE = {}


def _vol_ps(letter):
    """Dự phòng khi không có ctypes (bản exe cũ): hỏi Windows qua PowerShell, nhớ kết quả."""
    letter = (letter or "").upper()
    if letter in _VOL_CACHE:
        return _VOL_CACHE[letter]
    res = ("", "")
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-Command",
                            f"$v=Get-Volume -DriveLetter {letter} -ErrorAction Stop; Write-Output \"$($v.DriveType)|$($v.FileSystemType)\""],
                           capture_output=True, timeout=15, creationflags=0x08000000)
        a, _, b = r.stdout.decode("utf-8", "replace").strip().partition("|")
        res = ({"fixed": "fixed", "removable": "removable", "network": "network", "cd-rom": "cdrom", "ram": "ramdisk"}.get(a.strip().lower(), "?"), b.strip())
    except Exception:
        pass
    _VOL_CACHE[letter] = res
    return res


# ---- Ổ đĩa: loại ổ, hệ thống file (dùng ctypes nếu có; bản exe cũ thiếu thì bỏ qua)
def drive_info(path):
    info = {"root": "", "type": "?", "fs": "", "free": None, "total": None, "system": False}
    try:
        path = os.path.abspath(path)
        root = os.path.splitdrive(path)[0] + "\\" if os.name == "nt" else "/"
        info["root"] = root
        du = shutil.disk_usage(path if os.path.exists(path) else root)
        info.update(free=du.free, total=du.total)
        sysd = (os.environ.get("SystemDrive") or "C:").upper()
        info["system"] = os.name == "nt" and root.upper().startswith(sysd)
        if os.name == "nt":
            if path.startswith("\\\\"):
                info["type"] = "network"
                return info
            try:
                import ctypes
                t = ctypes.windll.kernel32.GetDriveTypeW(root)
                info["type"] = {2: "removable", 3: "fixed", 4: "network", 5: "cdrom", 6: "ramdisk"}.get(t, "?")
                buf = ctypes.create_unicode_buffer(64)
                if ctypes.windll.kernel32.GetVolumeInformationW(root, None, 0, None, None, None, buf, 64):
                    info["fs"] = buf.value
            except Exception:
                t, fs = _vol_ps(root[:1])
                info["type"], info["fs"] = t or "?", fs or ""
        else:
            info["type"] = "fixed"
    except Exception:
        pass
    return info


# ---- ĐỒNG BỘ MÂY: thư mục Google Drive / OneDrive / Dropbox trên máy — chép ngay sau mỗi lần lưu
CLOUD = {"last": None, "rev": None, "err": "", "busy": False, "file": ""}
_cloud_timer = {"t": None}


def cloud_root():
    return (CFG.get("thu_muc_may") or "").strip()


def cloud_dir():
    r = cloud_root()
    return os.path.join(r, f"QLKhoaOto_{ma_dv()}") if r else ""


def find_cloud_dirs():
    """Tìm thư mục đồng bộ mây có trên máy."""
    out, seen = [], set()

    def add(kind, p):
        if p and os.path.isdir(p) and os.path.normcase(p) not in seen:
            seen.add(os.path.normcase(p))
            out.append({"kind": kind, "path": p})
    home = os.path.expanduser("~")
    if os.name == "nt":
        for c in "DEFGHIJKLMNOPQRSTUVWXYZ":
            for n in ("My Drive", "Drive của tôi", "Mi unidad", "Meine Ablage"):
                add("Google Drive", f"{c}:\\{n}")
    for n in ("Google Drive", "Google Drive\\My Drive", "My Drive"):
        add("Google Drive", os.path.join(home, n))
    for env in ("OneDrive", "OneDriveConsumer", "OneDriveCommercial"):
        add("OneDrive", os.environ.get(env, ""))
    add("OneDrive", os.path.join(home, "OneDrive"))
    add("Dropbox", os.path.join(home, "Dropbox"))
    return out


def in_cloud_folder(p):
    p = os.path.normcase(os.path.abspath(p))
    for c in find_cloud_dirs():
        if p.startswith(os.path.normcase(c["path"])):
            return c
    return None


def cloud_sync_now():
    """Chép bản gọn (chỉ dữ liệu) lên thư mục mây: 1 file 'mới nhất' + 1 file/ngày. Ghi tạm rồi đổi tên → không dở dang."""
    root = cloud_root()
    if not root or KHO_ERR or MOVE.get("running"):
        return CLOUD
    if CLOUD["busy"]:
        return CLOUD
    CLOUD["busy"] = True
    tmpd = None
    try:
        if not os.path.isdir(root):
            raise OSError(f"Không thấy thư mục mây {root} — Google Drive/OneDrive chưa chạy, chưa đăng nhập hoặc đã đổi ổ")
        tgt = cloud_dir()
        day = os.path.join(tgt, "TheoNgay")
        os.makedirs(day, exist_ok=True)
        tmpd = _tf.mkdtemp(prefix="qlk_may_")
        t = os.path.join(tmpd, "x.db")
        src = connect()
        out = sqlite3.connect(t)
        with out:
            src.backup(out)
        rev = src.execute("SELECT rev FROM state WHERE id=1").fetchone()["rev"]
        out.execute("PRAGMA journal_mode=DELETE")
        out.close()
        src.close()
        compact_db_file(t)
        today = dt.date.today().isoformat()
        for dst in (os.path.join(tgt, f"QLKhoaOto-{ma_dv()}_MOI-NHAT.db"), os.path.join(day, bk_name(f"{today}.db"))):
            shutil.copyfile(t, dst + ".tmp")
            safe_replace(dst + ".tmp", dst)
        ok, r2, _, _, _ = read_backup_db(os.path.join(tgt, f"QLKhoaOto-{ma_dv()}_MOI-NHAT.db"))
        if ok != "ok" or r2 != rev:
            raise OSError("Bản trên mây đọc lại không khớp — sẽ thử lại lần lưu sau")
        try:
            with open(os.path.join(tgt, "_DOC_TRUOC.txt"), "w", encoding="utf-8-sig") as f:
                f.write("BẢN ĐỒNG BỘ MÂY — QUẢN LÝ KHÓA Ô TÔ\r\n"
                        f"QLKhoaOto-{ma_dv()}_MOI-NHAT.db : dữ liệu mới nhất (tự cập nhật ngay sau mỗi lần lưu)\r\n"
                        "TheoNgay\\ : mỗi ngày 1 bản.\r\n"
                        "Cứu hộ: mở tool → 🛡 Dữ liệu → Cứu hộ, hoặc kéo thả file .db vào cửa sổ tool.\r\n")
        except Exception:
            pass
        prune_folder(day, workday_cutoff(max(15, int(CFG.get("giu_ngay_lam_viec", 15)))), 5)
        CLOUD.update(last=now_iso(), rev=rev, err="", file=tgt)
    except Exception as e:
        CLOUD["err"] = str(e)
        log("cloud_sync: " + repr(e))
    finally:
        CLOUD["busy"] = False
        if tmpd:
            shutil.rmtree(tmpd, ignore_errors=True)
    return CLOUD


def schedule_cloud(delay=4.0):
    """Gọi sau mỗi lần lưu: gom các lần lưu liên tiếp, chép lên mây sau ~4 giây."""
    if not cloud_root():
        return
    t = _cloud_timer["t"]
    if t:
        t.cancel()
    _cloud_timer["t"] = threading.Timer(delay, cloud_sync_now)
    _cloud_timer["t"].daemon = True
    _cloud_timer["t"].start()


# ---- KIỂM TRA THƯ MỤC ĐÍCH (khi chọn / chuyển kho)
def _same_or_inside(a, b):
    a, b = os.path.normcase(os.path.abspath(a)), os.path.normcase(os.path.abspath(b))
    return a == b or a.startswith(b.rstrip("\\/") + os.sep)


def kho_need_bytes():
    n = sum(_fsize(DB_PATH + x) for x in ("", "-wal"))
    root = bk_root()
    if os.path.isdir(root):
        for dp, _, fns in os.walk(root):
            if os.path.basename(dp) == "ban-cu":
                continue
            n += sum(_fsize(os.path.join(dp, f)) for f in fns)
    return n


def kho_check(path):
    """Trả về {ok, path, errs[], warns[], drive, need}. errs → không cho chuyển; warns → báo nguy hiểm, vẫn cho chọn."""
    errs, warns = [], []
    path = os.path.abspath(os.path.expandvars(str(path or "").strip().strip('"')))
    res = {"path": path, "errs": errs, "warns": warns}
    if not str(path).strip() or len(path) < 3:
        errs.append("Chưa chọn thư mục.")
        return {**res, "ok": False}
    if os.name == "nt" and not (path[1:3] == ":\\" or path.startswith("\\\\")):
        errs.append("Đường dẫn phải bắt đầu bằng ổ đĩa, vd D:\\QLKhoaOto_DuLieu.")
    cur_home = KHO or os.path.dirname(DB_PATH)
    if KHO and _same_or_inside(path, KHO):
        errs.append("Đây chính là kho đang dùng (hoặc nằm bên trong nó).")
    if KHO and _same_or_inside(KHO, path):
        errs.append("Kho hiện tại nằm bên trong thư mục này — hãy chọn thư mục khác.")
    if _same_or_inside(path, BASE):
        errs.append("Không đặt kho trong thư mục chương trình (gỡ/cập nhật tool có thể xóa mất).")
    low = path.lower()
    if any(x in low for x in ("\\windows\\", "\\program files", "\\appdata\\local\\temp", "\\$recycle.bin")):
        errs.append("Thư mục hệ thống/tạm của Windows — không an toàn cho dữ liệu.")
    if os.path.exists(os.path.join(path, KHO_DB)) and not _same_or_inside(path, cur_home):
        errs.append("Thư mục này đã có kho dữ liệu khác — dùng nút \"Liên kết kho có sẵn\" thay vì chuyển vào đây.")
    c = in_cloud_folder(path)
    if c:
        errs.append(f"Thư mục nằm trong {c['kind']} ({c['path']}). File dữ liệu đang mở mà bị đồng bộ mây dễ hỏng — hãy chọn thư mục thường trên ổ máy, rồi bật \"Đồng bộ lên mây\" riêng.")
    d = drive_info(path)
    res["drive"] = d
    need = kho_need_bytes()
    res["need"] = need
    if d["type"] == "network":
        errs.append("Ổ mạng: dữ liệu SQLite trên ổ mạng dễ hỏng khi mất mạng — chọn ổ trên máy này.")
    if d["type"] == "removable":
        warns.append("USB / ổ rời: rút ra lúc tool đang chạy là tool ngừng và có thể hỏng file. Chỉ nên dùng ổ cố định.")
    if d["type"] == "cdrom":
        errs.append("Ổ đĩa CD/DVD — không ghi được.")
    if d.get("fs") and d["fs"].upper() not in ("NTFS", "REFS"):
        warns.append(f"Ổ định dạng {d['fs']} — không khóa chống xóa được (chỉ NTFS mới khóa được).")
    if d["system"] and os.name == "nt":
        others = [x for x in "DEFGH" if os.path.isdir(f"{x}:\\") and drive_info(f"{x}:\\")["type"] == "fixed"]
        if others:
            warns.append(f"Ổ hệ thống {d['root'][:2]}: cài lại / hỏng Windows dễ mất dữ liệu. Nên dùng ổ {others[0]}:.")
    if d["free"] is not None and d["free"] < need * 2 + 200 * 1048576:
        errs.append(f"Ổ còn trống {d['free'] // 1048576} MB — không đủ (cần ít nhất {(need * 2) // 1048576 + 200} MB).")
    if not errs:
        try:
            os.makedirs(path, exist_ok=True)
            t = os.path.join(path, ".qlk_thu_ghi")
            with open(t, "w") as f:
                f.write("x")
            os.remove(t)
        except Exception as e:
            errs.append(f"Không ghi được vào thư mục: {e}")
    return {**res, "ok": not errs}


# ---- CHUYỂN KHO: sao chép → kiểm tra khớp → chuyển sang kho mới → khởi động lại → dọn kho cũ
MOVE = {"running": False, "step": 0, "total": 7, "msg": "", "pct": 0, "err": "", "done": False, "target": "", "log": []}
MOVE_STEPS = ["Kiểm tra thư mục đích", "Sao chép file dữ liệu", "Sao chép các bản sao lưu", "Kiểm tra khớp từng file",
              "Ghi nhận kho mới", "Khởi động lại trên kho mới", "Dọn thư mục cũ"]


def _mv(step, msg, pct=None):
    MOVE.update(step=step, msg=msg)
    if pct is not None:
        MOVE["pct"] = pct
    MOVE["log"].append(f"{now_iso()[11:]} {msg}")
    log("Chuyển kho: " + msg)


def _sha(fp):
    h = hashlib.sha256()
    with open(fp, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def write_marker(home):
    m = {"app": APP_ID, "ma_don_vi": ma_dv(), "instance": instance_id(), "created": now_iso(), "host": socket.gethostname(),
         "note": "Kho dữ liệu của tool Quản lý khóa ô tô. ĐỪNG xóa / đổi tên thư mục này."}
    with open(os.path.join(home, KHO_MARK), "w", encoding="utf-8") as f:
        json.dump(m, f, ensure_ascii=False, indent=2)
    with open(os.path.join(home, "_DOC_TRUOC.txt"), "w", encoding="utf-8-sig") as f:
        f.write("KHO DỮ LIỆU — QUẢN LÝ KHÓA Ô TÔ\r\n\r\n"
                f"{KHO_DB} : dữ liệu đang dùng (tool tự lưu ngay khi có thay đổi)\r\n"
                "SaoLuu\\   : bản sao lưu tự động (hằng ngày, theo tháng, trước khi khôi phục, Excel)\r\n"
                f"{KHO_MARK} : dấu nhận biết kho — tool dùng để tự tìm lại kho\r\n\r\n"
                "Các file/thư mục quan trọng đã KHÓA CHỐNG XÓA. Muốn xóa / chuyển: dùng tool (🛡 Dữ liệu) và nhập mật khẩu xóa.\r\n"
                "Cài lại máy / cài lại tool: mở tool → 🛡 Dữ liệu → \"Liên kết kho có sẵn\" → chọn thư mục này.\r\n")


def _move_worker(target):
    old_db, old_bk, old_kho = DB_PATH, bk_root(), KHO
    made = []
    try:
        MOVE.update(running=True, done=False, err="", step=0, pct=0, target=target, log=[])
        _mv(1, "Kiểm tra thư mục đích…", 2)
        chk = kho_check(target)
        if not chk["ok"]:
            raise OSError(" ".join(chk["errs"]))
        os.makedirs(target, exist_ok=True)
        # 2. file dữ liệu — chụp nhất quán bằng SQLite backup (khóa ghi trong lúc chụp)
        _mv(2, "Sao chép file dữ liệu…", 8)
        new_db = os.path.join(target, KHO_DB)
        with WRITE_LOCK:
            src = connect()
            src.execute("PRAGMA wal_checkpoint(FULL)")
            st = src.execute("SELECT rev, json FROM state WHERE id=1").fetchone()
            want_rev, want_sha = st["rev"], hashlib.sha256(st["json"].encode("utf-8")).hexdigest()
            out = sqlite3.connect(new_db + ".tmp")
            with out:
                src.backup(out)
            out.execute("PRAGMA journal_mode=DELETE")
            out.close()
            src.close()
            made.append(new_db + ".tmp")
            con = sqlite3.connect(new_db + ".tmp")
            ok = con.execute("PRAGMA integrity_check").fetchone()[0]
            r = con.execute("SELECT rev, json FROM state WHERE id=1").fetchone()
            con.close()
            if ok != "ok" or r[0] != want_rev or hashlib.sha256(r[1].encode("utf-8")).hexdigest() != want_sha:
                raise OSError("Bản chép file dữ liệu không khớp bản gốc — đã dừng, kho cũ giữ nguyên")
            if os.path.exists(new_db):
                unprotect(new_db)
            os.replace(new_db + ".tmp", new_db)
            made.remove(new_db + ".tmp")
            made.append(new_db)
            MOVE["freeze"] = True          # từ đây chặn lưu mới cho tới khi chuyển xong
        # 3+4. sao lưu: chép từng file + so SHA-256
        files = []
        if os.path.isdir(old_bk):
            for dp, _, fns in os.walk(old_bk):
                rel = os.path.relpath(dp, old_bk)
                if rel.split(os.sep)[0] == "ban-cu":
                    continue
                files += [(os.path.join(dp, f), os.path.join(target, "SaoLuu", rel, f)) for f in fns if not f.endswith((".tmp", "-journal"))]
        tot = sum(_fsize(a) for a, _ in files) or 1
        done = 0
        for i, (a, b) in enumerate(files):
            os.makedirs(os.path.dirname(b), exist_ok=True)
            if os.path.exists(b):
                unprotect(b)
            shutil.copy2(a, b)
            made.append(b)
            if _fsize(a) != _fsize(b) or _sha(a) != _sha(b):
                raise OSError(f"File {os.path.basename(a)} chép sang không khớp — đã dừng, kho cũ giữ nguyên")
            done += _fsize(a)
            if i % 5 == 0 or i == len(files) - 1:
                _mv(3, f"Sao chép sao lưu {i + 1}/{len(files)} file ({done // 1048576}/{tot // 1048576} MB)…", 12 + int(70 * done / tot))
        _mv(4, f"Đã kiểm tra khớp {len(files) + 1} file (SHA-256).", 84)
        # 5. ghi nhận kho mới (con trỏ) — thời điểm chuyển; kho cũ vẫn còn nguyên
        _mv(5, "Ghi nhận kho mới…", 88)
        write_marker(target)
        made.append(os.path.join(target, KHO_MARK))
        cleanup = {"db": old_db, "bk": old_bk, "kho": old_kho, "t": now_iso()}
        write_ptr({"kho": target, "app": APP_ID, "set": now_iso(), "cleanup": cleanup})
        CFG["thu_muc_sao_luu"] = ""
        save_cfg(CFG)
        _mv(6, "Khởi động lại trên kho mới…", 94)
        MOVE.update(done=True, pct=96)
        threading.Timer(1.0, restart_self).start()
    except Exception as e:
        MOVE.update(err=str(e), running=False, freeze=False)
        log("Chuyển kho LỖI: " + repr(e))
        for f in reversed(made):               # chỉ xóa đúng những gì vừa tạo ở thư mục mới
            try:
                safe_remove(f)
            except Exception:
                pass


def start_move(target):
    if MOVE.get("running"):
        raise RuntimeError("Đang chuyển kho")
    target = os.path.abspath(str(target).strip().strip('"'))
    threading.Thread(target=_move_worker, args=(target,), daemon=True).start()


def cleanup_old_kho():
    """Chạy sau khi đã khởi động thành công trên kho mới: dọn đúng các file của tool ở chỗ cũ."""
    c = PTR.get("cleanup")
    if not c or KHO_ERR or not KHO:
        return
    removed, kept = 0, []
    try:
        old_db, old_bk = c.get("db"), c.get("bk")
        if old_db and not _same_or_inside(old_db, KHO):
            for x in ("", "-wal", "-shm"):
                if os.path.exists(old_db + x):
                    safe_remove(old_db + x)
                    removed += 1
        if old_bk and os.path.isdir(old_bk) and not _same_or_inside(old_bk, KHO):
            unprotect(old_bk)
            for dp, dns, fns in os.walk(old_bk, topdown=False):
                unprotect(dp)
                for f in fns:
                    fp = os.path.join(dp, f)
                    if f.startswith("QLKhoaOto") or f in ("_THONG_TIN_SAO_LUU.txt",) or os.path.basename(dp) == "ban-cu" or "ban-cu" in dp:
                        try:
                            safe_remove(fp)
                            removed += 1
                        except Exception:
                            kept.append(fp)
                    else:
                        kept.append(fp)
                try:
                    os.rmdir(dp)
                except OSError:
                    pass
        ok_kho = c.get("kho")
        if ok_kho and os.path.isdir(ok_kho) and not _same_or_inside(ok_kho, KHO):
            unprotect(ok_kho)
            for f in (KHO_MARK, "_DOC_TRUOC.txt", "cai-dat.json"):
                if os.path.exists(os.path.join(ok_kho, f)):
                    try:
                        safe_remove(os.path.join(ok_kho, f))
                        removed += 1
                    except Exception:
                        pass
            try:
                os.rmdir(ok_kho)
            except OSError:
                pass
        PTR.pop("cleanup", None)
        PTR["cleaned"] = {"t": now_iso(), "removed": removed, "kept": kept[:20], "from": c.get("kho") or os.path.dirname(c.get("db") or "")}
        write_ptr(PTR)
        log(f"Dọn kho cũ: xóa {removed} file của tool, giữ lại {len(kept)} file khác")
    except Exception as e:
        log("cleanup_old_kho: " + repr(e))


def kho_watchdog():
    """Canh kho mỗi 5 giây: thư mục kho bị đổi tên → tự tìm lại cạnh đó và liên kết; ổ bị rút → báo ngay; file dữ liệu mất → tự cứu."""
    global KHO_ERR
    lost_msg = f"Thư mục kho {KHO} vừa biến mất khi tool đang chạy — ổ bị rút ra, bị đổi tên hoặc bị chuyển đi."
    while True:
        time.sleep(5)
        try:
            if not KHO or MOVE.get("running"):
                continue
            if not os.path.isdir(KHO):
                par = os.path.dirname(KHO.rstrip("\\/"))
                cand = []
                if os.path.isdir(par):
                    for d in os.listdir(par):
                        fp = os.path.join(par, d)
                        if os.path.isfile(os.path.join(fp, KHO_MARK)) and os.path.isfile(os.path.join(fp, KHO_DB)):
                            try:
                                with open(os.path.join(fp, KHO_MARK), encoding="utf-8") as f:
                                    mk = json.load(f)
                            except Exception:
                                mk = {}
                            if mk.get("app") == APP_ID:
                                cand.append((mk.get("instance") == INSTANCE.get("id"), fp))
                cand.sort(reverse=True)
                if cand and cand[0][0]:
                    log(f"Kho bị đổi tên {KHO} → {cand[0][1]}: tự liên kết lại")
                    write_ptr({**PTR, "kho": cand[0][1], "set": now_iso(), "renamedFrom": KHO})
                    restart_self()
                    return
                if KHO_ERR != lost_msg:
                    KHO_ERR = lost_msg
                    log("MẤT KHO: " + KHO_ERR)
                continue
            if KHO_ERR == lost_msg and os.path.isfile(DB_PATH):
                KHO_ERR = ""
                log("Kho đã có lại — chạy tiếp bình thường")
            if not KHO_ERR and not os.path.exists(DB_PATH):
                with WRITE_LOCK:
                    startup_rescue()
        except Exception as e:
            log("watchdog: " + repr(e))


INSTANCE = {"id": ""}


def link_kho(path):
    path = os.path.abspath(str(path).strip().strip('"'))
    db = os.path.join(path, KHO_DB)
    if not os.path.isfile(db):
        raise ValueError(f"Thư mục này không có file {KHO_DB} — không phải kho dữ liệu của tool.")
    ok, rev, saved, data, iid = read_backup_db(db)
    if ok != "ok" or not data:
        raise ValueError("File dữ liệu trong kho bị lỗi — dùng Cứu hộ để khôi phục từ bản sao lưu.")
    write_ptr({"kho": path, "app": APP_ID, "set": now_iso()})
    CFG["thu_muc_sao_luu"] = ""
    save_cfg(CFG)
    log(f"Liên kết kho {path} (rev {rev})")
    return {"rev": rev, "savedAt": saved, "nk": len(data.get("khoa") or []), "nh": len(data.get("hv") or [])}


def find_kho_dirs(budget=10.0):
    """Tìm các kho dữ liệu có trên máy (theo file dấu _KHO_QLKhoaOto.json)."""
    t0, out = time.time(), []
    for root in _scan_roots():
        base_depth = root.rstrip("\\/").count(os.sep)
        for dp, dns, fns in os.walk(root):
            if time.time() - t0 > budget:
                break
            depth = dp.rstrip("\\/").count(os.sep) - base_depth
            dns[:] = [d for d in dns if d.lower() not in _SKIP_DIRS and not d.startswith((".", "$")) and depth < 5]
            if KHO_MARK in fns and KHO_DB in fns:
                try:
                    ok, rev, saved, data, iid = read_backup_db(os.path.join(dp, KHO_DB))
                    out.append({"path": dp, "ok": ok == "ok", "savedAt": saved, "rev": rev, "nk": len((data or {}).get("khoa") or []),
                                "nh": len((data or {}).get("hv") or []), "current": bool(KHO) and _same_or_inside(dp, KHO) and _same_or_inside(KHO, dp)})
                except Exception:
                    out.append({"path": dp, "ok": False})
    return out


# ---- CỨU HỘ: khởi động thấy file dữ liệu mất/hỏng → tự lấy bản tốt mới nhất (sao lưu trong kho / bản mây)
def _db_good(fp, need_data=True):
    """(dùng được?, rev, lưu lúc). need_data=False: chỉ cần file đọc được (kể cả dữ liệu trống của bản cài mới)."""
    try:
        con = sqlite3.connect(f"file:{urllib.parse.quote(fp)}?mode=ro", uri=True, timeout=10)
        ok = con.execute("PRAGMA quick_check").fetchone()[0]
        r = con.execute("SELECT rev, saved_at, json FROM state WHERE id=1").fetchone()
        con.close()
        if ok != "ok" or r is None:
            return False, 0, ""
        if need_data:
            return bool(r[2]) and json.loads(r[2]).get("app") == APP_ID, r[0], r[1]
        return True, r[0], r[1]
    except Exception:
        return False, 0, ""


def rescue_candidates():
    """Mọi bản có thể cứu: sao lưu trong kho, bản mây, thư mục phụ — mới nhất trước."""
    cands = []
    root = bk_root()
    for sub in ("hang-ngay", "truoc-khi-khoi-phuc", "theo-thang"):
        f = os.path.join(root, sub)
        if os.path.isdir(f):
            cands += [(os.path.join(f, n), sub) for n in os.listdir(f) if n.startswith("QLKhoaOto") and n.endswith(".db")]
    cd = cloud_dir()
    if cd and os.path.isdir(cd):
        for dp, _, fns in os.walk(cd):
            cands += [(os.path.join(dp, n), "may") for n in fns if n.startswith("QLKhoaOto") and n.endswith(".db")]
    for r in CFG.get("thu_muc_sao_luu_phu") or []:
        t = extra_target(r) if r else ""
        if t and os.path.isdir(t):
            for dp, _, fns in os.walk(t):
                cands += [(os.path.join(dp, n), "phu") for n in fns if n.startswith("QLKhoaOto") and n.endswith(".db")]
    cands.sort(key=lambda x: os.path.getmtime(x[0]), reverse=True)
    return cands


def startup_rescue():
    """Gọi trước init_db. Không bao giờ tạo dữ liệu trống đè lên khi còn bản để cứu."""
    global KHO_ERR
    if KHO_ERR:
        return
    exists = os.path.exists(DB_PATH)
    if exists and _db_good(DB_PATH, need_data=False)[0]:
        return
    if not exists and not KHO and not rescue_candidates():
        return                                  # cài mới hoàn toàn: tạo dữ liệu trống bình thường
    reason = "không thấy file dữ liệu" if not exists else "file dữ liệu bị hỏng / không đọc được"
    good = []
    for fp, kind in rescue_candidates()[:40]:
        ok, rev, saved = _db_good(fp)
        if ok:
            good.append((rev, saved, fp, kind))
        if len(good) >= 12:
            break
    good.sort(key=lambda x: (x[0], x[1]), reverse=True)     # bản có số phiên bản cao nhất = mới nhất
    for rev, saved, fp, kind in good:
        try:
            if exists:
                bad = DB_PATH.replace(".db", f"_HONG_{dt.datetime.now().strftime('%Y%m%d_%H%M%S')}.db")
                unprotect(DB_PATH)
                os.replace(DB_PATH, bad)
            for x in ("-wal", "-shm"):
                if os.path.exists(DB_PATH + x):
                    try:
                        os.replace(DB_PATH + x, DB_PATH + x + ".hong")
                    except Exception:
                        pass
            shutil.copy2(fp, DB_PATH + ".tmp")
            os.replace(DB_PATH + ".tmp", DB_PATH)
            RESCUE.update(t=now_iso(), reason=reason, src=fp, kind=kind, rev=rev, savedAt=saved, bad=bad if exists else "")
            log(f"TỰ CỨU DỮ LIỆU: {reason} → lấy {fp} (lưu lúc {saved})")
            return
        except Exception as e:
            log("startup_rescue: " + repr(e))
    if KHO:
        KHO_ERR = f"Kho {KHO}: {reason} và không tìm thấy bản sao lưu nào còn tốt để tự cứu. Dùng Cứu hộ → Tìm dữ liệu trên máy."


def recover_into(path, src):
    """Đường lui cuối: tạo kho mới tại <path> từ 1 bản sao lưu còn tốt (khi kho cũ mất hẳn)."""
    path = os.path.abspath(str(path).strip().strip('"'))
    src = os.path.abspath(str(src).strip().strip('"'))
    ok, rev, saved = _db_good(src)
    if not ok:
        raise ValueError("Bản sao lưu đã chọn không đọc được — chọn bản khác.")
    if os.path.exists(os.path.join(path, KHO_DB)):
        raise ValueError("Thư mục đã có kho dữ liệu — dùng Liên kết kho có sẵn.")
    if in_cloud_folder(path):
        raise ValueError("Không đặt kho trong thư mục đồng bộ mây.")
    os.makedirs(os.path.join(path, "SaoLuu"), exist_ok=True)
    shutil.copy2(src, os.path.join(path, KHO_DB + ".tmp"))
    os.replace(os.path.join(path, KHO_DB + ".tmp"), os.path.join(path, KHO_DB))
    write_marker_basic(path)
    write_ptr({"kho": path, "app": APP_ID, "set": now_iso(), "recoveredFrom": src})
    log(f"CỨU HỘ: tạo kho {path} từ {src} (rev {rev}, {saved})")
    return {"rev": rev, "savedAt": saved}


def write_marker_basic(home):
    with open(os.path.join(home, KHO_MARK), "w", encoding="utf-8") as f:
        json.dump({"app": APP_ID, "ma_don_vi": ma_dv(), "created": now_iso(), "host": socket.gethostname()}, f, ensure_ascii=False, indent=2)


def pick_folder(title, start=""):
    """Hộp thoại chọn thư mục của Windows (PowerShell, không cần thư viện thêm). Trả '' nếu bấm Hủy."""
    if os.name != "nt":
        return ""
    t = title.replace("'", "''")
    st = (start or "").replace("'", "''")
    ps = ("[Console]::OutputEncoding=[Text.Encoding]::UTF8;Add-Type -AssemblyName System.Windows.Forms;"
          "$o=New-Object System.Windows.Forms.Form -Property @{TopMost=$true;ShowInTaskbar=$false;WindowState='Minimized'};"
          f"$f=New-Object System.Windows.Forms.FolderBrowserDialog;$f.Description='{t}';$f.ShowNewFolderButton=$true;"
          + (f"if(Test-Path '{st}'){{$f.SelectedPath='{st}'}};" if st else "")
          + "if($f.ShowDialog($o) -eq 'OK'){Write-Output $f.SelectedPath}")
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-STA", "-ExecutionPolicy", "Bypass", "-Command", ps], capture_output=True, timeout=600,
                           creationflags=0x08000000)
        return r.stdout.decode("utf-8", "replace").strip().splitlines()[-1].strip() if r.stdout.strip() else ""
    except Exception as e:
        log("pick_folder: " + repr(e))
        return ""


# ---- TRẠNG THÁI + CẢNH BÁO (hiện trên tiêu đề và trang 🛡 Dữ liệu)
def kho_status():
    st = {"linked": bool(KHO) and not KHO_ERR, "kho": KHO, "err": KHO_ERR, "db": DB_PATH, "bk": bk_root(), "base": BASE,
          "rescue": RESCUE, "cleaned": PTR.get("cleaned"), "move": {k: v for k, v in MOVE.items()},
          "cloud": {"root": cloud_root(), "dir": cloud_dir(), **CLOUD}, "found": [],
          "prot": {"supported": prot_supported(), "on": bool(CFG.get("khoa_chong_xoa", True)), "until": PROT["until"], "count": PROT["count"],
                   "err": PROT["err"], "last": PROT["last"]}}
    alerts = []

    def A(level, title, why, fix="", act=""):
        alerts.append({"level": level, "title": title, "why": why, "fix": fix, "act": act})
    if KHO_ERR:
        A("danger", "Mất kết nối kho dữ liệu", KHO_ERR, "Cắm lại ổ đĩa rồi bấm F5, hoặc Liên kết lại kho / Cứu hộ từ bản sao lưu.", "link")
    elif not KHO:
        A("danger", "Chưa chọn kho dữ liệu", f"Dữ liệu đang nằm trong thư mục chương trình ({os.path.dirname(DB_PATH)}). Gỡ / cài lại tool hoặc cài lại Windows có thể làm mất dữ liệu.",
          "Chọn 1 thư mục trên ổ D: (hoặc ổ khác) làm kho dữ liệu.", "choose")
    if RESCUE:
        A("danger", "Đã tự cứu dữ liệu lúc khởi động", f"Lý do: {RESCUE.get('reason')}. Tool đã lấy bản {os.path.basename(RESCUE.get('src', ''))} (lưu lúc {RESCUE.get('savedAt', '')}). Các thay đổi sau thời điểm đó cần kiểm tra lại.",
          "Kiểm tra số khóa / học viên. Cần bản khác thì vào Cứu hộ.")
    d = drive_info(KHO or DB_PATH) if not KHO_ERR else {}
    st["drive"] = d
    if KHO and not KHO_ERR:
        if d.get("type") == "removable":
            A("warn", "Kho đang ở USB / ổ rời", "Rút ổ ra khi tool đang chạy là tool ngừng và file dữ liệu có thể hỏng.", "Chuyển kho sang ổ cố định (D:, E:).", "move")
        if d.get("type") == "network":
            A("danger", "Kho đang ở ổ mạng", "SQLite trên ổ mạng dễ hỏng khi mạng chập chờn.", "Chuyển kho về ổ của máy này.", "move")
        if d.get("system"):
            A("warn", f"Kho nằm trên ổ hệ thống {d.get('root', '')[:2]}", "Cài lại hoặc hỏng Windows dễ làm mất dữ liệu trên ổ này.", "Chuyển kho sang ổ D: (nếu máy có).", "move")
        c = in_cloud_folder(KHO)
        if c:
            A("danger", f"Kho nằm trong thư mục {c['kind']}", "File dữ liệu đang mở mà bị đồng bộ mây liên tục dễ hỏng / xung đột.", "Chuyển kho ra thư mục thường, rồi bật Đồng bộ lên mây.", "move")
    if d.get("free") is not None:
        if d["free"] < 1 << 30:
            A("danger", "Ổ đĩa sắp đầy", f"Chỉ còn {d['free'] // 1048576} MB — sao lưu và lưu dữ liệu có thể thất bại.", "Dọn ổ đĩa hoặc chuyển kho sang ổ khác.", "move")
        elif d["free"] < 3 << 30:
            A("warn", "Ổ đĩa còn ít chỗ", f"Còn {d['free'] // 1048576} MB.", "Dọn bớt file trên ổ.")
    if not cloud_root():
        A("warn", "Chưa đồng bộ lên mây", "Dữ liệu chỉ nằm trên 1 máy: hỏng ổ cứng, mất máy, virus mã hóa là mất hết.", "Bật Đồng bộ lên mây (Google Drive / OneDrive trên máy).", "cloud")
    elif CLOUD["err"]:
        A("danger", "Đồng bộ mây đang lỗi", CLOUD["err"], "Kiểm tra Google Drive/OneDrive đang chạy, đã đăng nhập; rồi bấm Đồng bộ ngay.", "cloud")
    if prot_supported() and not CFG.get("khoa_chong_xoa", True):
        A("warn", "Khóa chống xóa đang tắt", "File dữ liệu và sao lưu có thể bị xóa nhầm trong Windows Explorer.", "Bật lại Khóa chống xóa.", "prot")
    elif prot_supported() and PROT["until"] > time.time():
        A("warn", "Đang mở khóa chống xóa tạm thời", f"Tự khóa lại lúc {dt.datetime.fromtimestamp(PROT['until']).strftime('%H:%M')}.", "Khóa lại ngay khi xong việc.", "prot")
    elif prot_supported() and PROT["err"]:
        A("warn", "Không khóa chống xóa được một số mục", PROT["err"], "Ổ FAT32/exFAT hoặc ổ mây không hỗ trợ khóa — chỉ ổ NTFS mới khóa được.")
    try:
        if not KHO_ERR:
            con = connect()
            lv = meta_get(con, "last_verify", None)
            lb = meta_get(con, "last_backup", None)
            con.close()
            if lv and lv.get("ok") is False:
                A("danger", "Bản sao lưu gần nhất không khôi phục được", lv.get("msg", ""), "Bấm Sao lưu ngay rồi Kiểm tra khôi phục.")
            st["lastBackup"] = lb.get("t") if lb else None
    except Exception:
        pass
    low = BASE.lower()
    if "\\temp\\" in low or ".zip" in low or "\\appdata\\local\\temp" in low:
        A("danger", "Tool đang chạy từ thư mục tạm / file nén", f"{BASE} — Windows có thể tự xóa thư mục này.", "Cài bằng bộ cài hoặc giải nén ra thư mục cố định.")
    if MOVE.get("err"):
        A("danger", "Chuyển kho thất bại", MOVE["err"] + " — kho cũ vẫn giữ nguyên, không mất dữ liệu.", "Sửa lỗi rồi thử lại.", "move")
    sug = os.path.join(os.path.expanduser("~"), "Documents", "QLKhoaOto_DuLieu")
    if os.name == "nt":
        for c in "DEFG":
            if os.path.isdir(f"{c}:\\") and drive_info(f"{c}:\\").get("type") == "fixed":
                sug = f"{c}:\\QLKhoaOto_DuLieu"
                break
    st["suggest"] = sug
    st["alerts"] = alerts
    st["level"] = "danger" if any(a["level"] == "danger" for a in alerts) else "warn" if alerts else "ok"
    return st


# ---------------------------------------------------------------- BỘ NHỚ (dung lượng tool dùng)
def _dir_size(path, pred=None):
    n = c = 0
    if path and os.path.isdir(path):
        for dp, _, fns in os.walk(path):
            for fn in fns:
                if pred and not pred(fn):
                    continue
                try:
                    n += os.path.getsize(os.path.join(dp, fn))
                    c += 1
                except OSError:
                    pass
    return n, c


def _fsize(p):
    try:
        return os.path.getsize(p)
    except OSError:
        return 0


def storage_info():
    d, m, x, p = _bk_paths()
    root = bk_root()
    con = connect()
    try:
        rv = con.execute("SELECT COUNT(*), COALESCE(SUM(LENGTH(gz)),0), MIN(saved_at) FROM revs").fetchone()
        au = con.execute("SELECT COUNT(*), COALESCE(SUM(LENGTH(COALESCE(old,''))+LENGTH(COALESCE(new,''))+LENGTH(COALESCE(label,''))+80),0), MIN(t) FROM audit").fetchone()
        st = con.execute("SELECT LENGTH(json) FROM state WHERE id=1").fetchone()
        pg = con.execute("PRAGMA page_count").fetchone()[0] * con.execute("PRAGMA page_size").fetchone()[0]
        free_pg = con.execute("PRAGMA freelist_count").fetchone()[0] * con.execute("PRAGMA page_size").fetchone()[0]
    finally:
        con.close()
    db_total = _fsize(DB_PATH) + _fsize(DB_PATH + "-wal") + _fsize(DB_PATH + "-shm")
    prog = sum(_fsize(os.path.join(BASE, n)) for n in os.listdir(BASE) if os.path.isfile(os.path.join(BASE, n)))
    if getattr(sys, "frozen", False):
        prog += _fsize(sys.executable) if os.path.dirname(sys.executable) != BASE else 0
    cats = [
        {"id": "db", "name": "Dữ liệu đang dùng", "size": db_total, "count": 1, "path": DATA_DIR,
         "detail": {"state": st[0] if st else 0, "revs": rv[1], "revsN": rv[0], "revsFrom": rv[2], "audit": au[1], "auditN": au[0], "auditFrom": au[2], "free": free_pg, "file": pg}},
        {"id": "hang-ngay", "name": "Sao lưu hằng ngày", "path": d},
        {"id": "theo-thang", "name": "Sao lưu theo tháng", "path": m},
        {"id": "excel", "name": "Excel tổng hợp", "path": x},
        {"id": "truoc", "name": "Trước khi khôi phục", "path": p},
        {"id": "bancu", "name": "Bản chương trình cũ", "path": os.path.join(root, "ban-cu")},
        {"id": "log", "name": "Nhật ký máy chủ", "size": _fsize(LOG_PATH), "count": 1, "path": DATA_DIR},
        {"id": "prog", "name": "Chương trình", "size": prog, "count": 0, "path": BASE},
    ]
    for c in cats:
        if "size" not in c:
            c["size"], c["count"] = _dir_size(c["path"])
    extra = []
    for r in CFG.get("thu_muc_sao_luu_phu") or []:
        if r and os.path.isdir(r):
            sz, n = _dir_size(extra_target(r, ""), lambda f: f.startswith("QLKhoaOto"))
            extra.append({"path": r, "size": sz, "count": n})
    try:
        du = shutil.disk_usage(BASE)
        disk = {"total": du.total, "used": du.used, "free": du.free, "drive": os.path.splitdrive(BASE)[0] or "/"}
    except Exception:
        disk = None
    return {"cats": cats, "total": sum(c["size"] for c in cats), "extra": extra, "disk": disk,
            "cfg": {"days": CFG.get("giu_ngay_lam_viec", 15), "months": CFG.get("giu_ban_theo_thang", 12),
                    "revDays": CFG.get("giu_phien_ban_ngay", 45), "revKeep": CFG.get("giu_so_phien_ban", 400)}}


def _vacuum_live():
    with WRITE_LOCK:
        con = connect()
        try:
            con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            con.execute("VACUUM")
            con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        finally:
            con.close()


def storage_clean(what, opt=None):
    """Dọn theo từng loại. Mọi thao tác chỉ xóa thứ có thể tạo lại / đã quá hạn giữ; dữ liệu đang dùng không bị đụng."""
    if what == "vacuum":
        do_backup(force=True)                     # sao lưu trước (đo dung lượng sau bước này)
    before = storage_info()["total"]
    msg = ""
    if what == "prune":
        r = prune_backups()
        d, m, _, _ = _bk_paths()
        mons = sorted(n for n in os.listdir(m) if n.startswith("QLKhoaOto") and n.endswith(".db"))
        keepm = max(1, int(CFG.get("giu_ban_theo_thang", 12)))
        for n in mons[:-keepm]:
            try:
                safe_remove(os.path.join(m, n))
            except OSError:
                pass
        c = compact_old_backups()
        msg = (f"Đã xóa {r['deleted']} bản sao lưu cũ hơn {r['cutoff']} / bản đầu ngày thừa" + (f", làm gọn {c['n']} bản cũ" if c["n"] else "")
               + f"; bản theo tháng giữ {keepm} tháng")
    elif what == "revs":
        days = max(1, int((opt or {}).get("days") or 30))
        old = (dt.datetime.now() - dt.timedelta(days=days)).isoformat(timespec="seconds")
        with WRITE_LOCK:
            con = connect()
            try:
                cur = con.execute("SELECT MAX(rev) FROM revs").fetchone()[0] or 0
                n = con.execute("DELETE FROM revs WHERE saved_at < ? AND rev < ?", (old, cur - 20)).rowcount
                con.commit()
            finally:
                con.close()
        _vacuum_live()
        msg = f"Đã xóa {n} phiên bản cũ hơn {days} ngày (luôn giữ 20 bản gần nhất)"
    elif what == "audit":
        days = max(30, int((opt or {}).get("days") or 365))
        old = (dt.datetime.now() - dt.timedelta(days=days)).isoformat(timespec="seconds")
        with WRITE_LOCK:
            con = connect()
            try:
                n = con.execute("DELETE FROM audit WHERE t < ?", (old,)).rowcount
                con.commit()
            finally:
                con.close()
        _vacuum_live()
        msg = f"Đã xóa {n} dòng nhật ký thay đổi cũ hơn {days} ngày"
    elif what == "vacuum":
        _vacuum_live()
        msg = "Đã thu gọn file dữ liệu (đã sao lưu trước)"
    elif what == "bancu":
        bc = os.path.join(bk_root(), "ban-cu")
        ds = sorted((os.path.join(bc, n) for n in os.listdir(bc)) if os.path.isdir(bc) else [], key=os.path.getmtime)
        for q in ds[:-1]:
            shutil.rmtree(q, ignore_errors=True) if os.path.isdir(q) else os.remove(q)
        msg = f"Đã xóa {max(0, len(ds) - 1)} bản chương trình cũ (giữ 1 bản gần nhất để quay lại)"
    elif what == "log":
        try:
            with open(LOG_PATH, "rb") as f:
                f.seek(max(0, _fsize(LOG_PATH) - 200_000))
                tail = f.read()
            with open(LOG_PATH, "wb") as f:
                f.write(tail)
        except OSError:
            pass
        msg = "Đã rút gọn nhật ký máy chủ (giữ phần gần nhất)"
    else:
        raise ValueError("Không rõ mục cần dọn")
    after = storage_info()
    freed = max(0, before - after["total"])
    if not freed:
        msg += {"prune": f" — không có bản nào quá hạn: mọi bản đều trong {CFG.get('giu_ngay_lam_viec', 15)} ngày làm việc gần nhất (giảm số ngày giữ nếu muốn xóa thêm)",
                "bancu": " — chỉ còn 1 bản cũ nhất cần giữ để quay lại",
                "revs": " — không có phiên bản nào cũ hơn số ngày đã chọn",
                "audit": " — không có nhật ký nào cũ hơn số ngày đã chọn",
                "vacuum": " — file đã gọn sẵn", "log": " — nhật ký còn nhỏ"}.get(what, "")
    log("Bộ nhớ: " + msg)
    return {"ok": True, "msg": msg, "freed": freed, "info": after}


# ---------------------------------------------------------------- TỰ CẬP NHẬT
AUTO_UPD = {"checked": None, "latest": None, "applied": None, "err": "", "busy": False}
LAST_WRITE = {"t": 0.0}


def auto_update(restart=True):
    """Kiểm tra GitHub; có bản mới thì sao lưu → cài → (chờ lúc rảnh) khởi động lại."""
    if AUTO_UPD["busy"]:
        return {"ok": False, "msg": "Đang cập nhật"}
    if KHO_ERR:
        return {"ok": False, "msg": "Chưa kết nối kho dữ liệu — tạm hoãn cập nhật"}
    AUTO_UPD["busy"] = True
    try:
        r = update_check()
        AUTO_UPD.update(checked=now_iso(), latest=r.get("latest"), err="" if r.get("ok") else r.get("msg", ""))
        if not r.get("ok") or not r.get("newer"):
            return {"ok": True, "newer": False, **r}
        do_backup(force=True)
        u = update_apply()
        AUTO_UPD["applied"] = {"from": u["from"], "to": u["to"], "t": now_iso()}
        if restart:
            def later():
                for _ in range(300):                 # chờ tối đa ~5 phút cho lúc không ai đang lưu
                    if time.time() - LAST_WRITE["t"] > 15:
                        break
                    time.sleep(1)
                log(f"Tự cập nhật xong {u['from']} → {u['to']} — khởi động lại")
                restart_self()
            threading.Thread(target=later, daemon=True).start()
        return {"ok": True, "newer": True, **u}
    except Exception as e:
        AUTO_UPD["err"] = str(e)
        log("auto_update: " + repr(e))
        return {"ok": False, "msg": str(e)}
    finally:
        AUTO_UPD["busy"] = False


def auto_update_loop():
    time.sleep(60)
    while True:
        if CFG.get("tu_cap_nhat", True):
            auto_update()
        time.sleep(3 * 3600)


def backup_loop():
    while True:
        try:
            if MOVE.get("running"):
                time.sleep(30)
                continue
            do_backup()
            if cloud_root():
                rev, _, _ = read_state()
                if CLOUD.get("rev") != rev or CLOUD.get("err"):
                    cloud_sync_now()
            con = connect()
            lv = meta_get(con, "last_verify", None)
            con.close()
            if not lv or lv.get("ok") is None or lv.get("t", "") < (dt.datetime.now() - dt.timedelta(days=30)).isoformat():
                if any(n.endswith(".db") for n in os.listdir(_bk_paths()[0])):
                    verify_latest()
        except Exception as e:
            log("backup_loop: " + repr(e))
        time.sleep(10 * 60)


# ---------------------------------------------------------------- PIN & phiên đăng nhập
SESS = {}
FAILS = {"n": 0, "until": 0}


def pin_hash(pin, salt=None):
    salt = salt or secrets.token_hex(16)
    h = hashlib.pbkdf2_hmac("sha256", pin.encode("utf-8"), bytes.fromhex(salt), 200_000).hex()
    return {"salt": salt, "h": h}


def _pin_rec():
    """PIN lưu trong file dữ liệu; có bản đệm trong config để vẫn đăng nhập được khi kho tạm mất kết nối."""
    if KHO_ERR:
        return CFG.get("pin_cache")
    try:
        con = connect()
        ph = meta_get(con, "pin", None)
        con.close()
    except Exception:
        return CFG.get("pin_cache")              # file dữ liệu tạm không mở được → vẫn trả lời bình thường
    if (ph or None) != (CFG.get("pin_cache") or None):
        CFG["pin_cache"] = ph
        save_cfg(CFG)
    return ph


def pin_ok(pin):
    ph = _pin_rec()
    if not ph:
        return True
    return hmac.compare_digest(pin_hash(pin, ph["salt"])["h"], ph["h"])


def need_pin():
    return bool(_pin_rec())


# ---------------------------------------------------------------- HTTP
BIND = {"host": "127.0.0.1", "port": 0}   # địa chỉ máy chủ ĐANG nghe thực tế (để biết đã bật LAN chưa)


def local_ips():
    """Mọi IPv4 nội bộ của máy (không cần Internet): ưu tiên dải LAN 192.168./10./172.16-31."""
    ips = set()
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("10.255.255.255", 1))          # không gửi gói nào, chỉ để lấy card mạng chính
        ips.add(s.getsockname()[0])
        s.close()
    except Exception:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ips.add(info[4][0])
    except Exception:
        pass
    ips = {i for i in ips if not i.startswith(("127.", "169.254.", "0."))}
    pri = lambda i: (0 if i.startswith("192.168.") else 1 if i.startswith("10.") else 2 if i.startswith("172.") else 3, i)
    return sorted(ips, key=pri)


FW_RULE = "QLKhoaOto - dung chung mang noi bo"


def firewall_state(port):
    """Windows: kiểm tra đã có luật tường lửa mở cổng chưa (không cần quyền admin). Khác Windows: None."""
    if os.name != "nt":
        return None
    try:
        r = subprocess.run(["netsh", "advfirewall", "firewall", "show", "rule", f"name={FW_RULE}"], capture_output=True, timeout=8,
                           creationflags=0x08000000)
        return r.returncode == 0 and str(port).encode() in r.stdout
    except Exception:
        return None


def firewall_open(port):
    """Mở cổng trên tường lửa Windows — hiện hộp thoại UAC để người dùng bấm Yes."""
    if os.name != "nt":
        return {"ok": False, "err": "Chỉ dùng trên Windows"}
    cmd = (f'netsh advfirewall firewall delete rule name="{FW_RULE}" & '
           f'netsh advfirewall firewall add rule name="{FW_RULE}" dir=in action=allow protocol=TCP localport={port} profile=any')
    ps = ["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-Command",
          f"Start-Process cmd -Verb RunAs -WindowStyle Hidden -Wait -ArgumentList '/c {cmd}'"]
    try:
        r = subprocess.run(ps, capture_output=True, timeout=120, creationflags=0x08000000)
        if r.returncode != 0:
            return {"ok": False, "err": "Chưa mở được (có thể đã bấm No ở hộp thoại quyền quản trị)."}
    except Exception as e:
        return {"ok": False, "err": str(e)}
    st = firewall_state(port)
    return {"ok": bool(st), "err": "" if st else "Chưa thấy luật tường lửa — thử lại và bấm Yes ở hộp thoại."}


RO_ALLOWED = ("/api/restore/preview", "/api/backup/info", "/api/pw/check")
KHO_OK_PREFIX = ("/api/kho", "/api/pick-folder", "/api/open", "/api/lan", "/api/import", "/api/restart", "/api/pw", "/api/update")   # POST chỉ-đọc mà máy "chỉ xem" vẫn được gọi


class H(BaseHTTPRequestHandler):
    server_version = "QLKhoaOto/" + VERSION

    def log_message(self, fmt, *args):
        pass

    # ---- tiện ích
    def _send(self, code, body=b"", ctype="application/json; charset=utf-8", headers=None):
        if isinstance(body, (dict, list)):
            body = json.dumps(body, ensure_ascii=False).encode("utf-8")
        elif isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self):
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n) if n else b""
        return json.loads(raw.decode("utf-8")) if raw else {}

    def _raw(self):
        n = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(n) if n else b""

    def _host_ok(self):
        host = (self.headers.get("Host") or "").split(":")[0]
        if host in ("127.0.0.1", "localhost"):
            return True
        hn = socket.gethostname().lower()
        return bool(CFG.get("cho_phep_mang_noi_bo")) and (host in local_ips() or host.startswith("192.168.") or host.startswith("10.") or host.startswith("172.")
                                                         or host.lower() in (hn, hn + ".local", hn + ".lan", hn + ".home"))

    def _token(self):
        ck = self.headers.get("Cookie") or ""
        for part in ck.split(";"):
            k, _, v = part.strip().partition("=")
            if k == "qlk":
                return v
        return ""

    def _is_local(self):
        return self.client_address[0] in ("127.0.0.1", "::1")

    def _readonly(self):
        return (not self._is_local()) and bool(CFG.get("may_khac_chi_xem", True))

    def _authed(self):
        if not need_pin():
            return True
        t = self._token()
        s = SESS.get(t)
        idle = int(CFG.get("khoa_man_hinh_sau_phut", 30)) * 60
        if s and time.time() - s < idle:
            SESS[t] = time.time()
            return True
        SESS.pop(t, None)
        return False

    def _device(self):
        return (self.headers.get("X-Device") or self.client_address[0])[:60]

    # ---- định tuyến
    def do_GET(self):
        self._route("GET")

    def do_POST(self):
        self._route("POST")

    def _route(self, method):
        try:
            if not self._host_ok():
                return self._send(403, {"err": "Host không hợp lệ"})
            u = urllib.parse.urlparse(self.path)
            path, q = u.path, urllib.parse.parse_qs(u.query)
            if method == "GET" and path in ("/", "/index.html"):
                with open(HTML_PATH, "rb") as f:
                    return self._send(200, f.read(), "text/html; charset=utf-8")
            if not path.startswith("/api/"):
                return self._send(404, {"err": "không có"})
            if method == "POST" and self.headers.get("X-QLK") != "1":
                return self._send(403, {"err": "thiếu header"})
            if path == "/api/ping":
                return self._send(200, {"ok": True, "app": APP_ID, "version": VERSION, "needPin": need_pin(), "authed": self._authed(),
                                        "readonly": self._readonly(), "khoErr": KHO_ERR, "linked": bool(KHO) and not KHO_ERR, "local": self._is_local(),
                                        "lan": bool(CFG.get("cho_phep_mang_noi_bo")), "ips": local_ips(), "port": CFG["port"],
                                        "idleMin": CFG.get("khoa_man_hinh_sau_phut", 30)})
            if path == "/api/login" and method == "POST":
                if time.time() < FAILS["until"]:
                    return self._send(429, {"err": f"Sai nhiều lần, thử lại sau {int(FAILS['until'] - time.time())} giây"})
                pin = str(self._json().get("pin", ""))
                if pin_ok(pin):
                    FAILS["n"] = 0
                    t = secrets.token_hex(24)
                    SESS[t] = time.time()
                    return self._send(200, {"ok": True}, headers={"Set-Cookie": f"qlk={t}; HttpOnly; SameSite=Strict; Path=/"})
                FAILS["n"] += 1
                if FAILS["n"] >= 5:
                    FAILS["until"] = time.time() + 30
                    FAILS["n"] = 0
                return self._send(401, {"err": "Sai mã PIN"})
            if path == "/api/logout" and method == "POST":
                SESS.pop(self._token(), None)
                return self._send(200, {"ok": True})
            if not self._authed():
                return self._send(401, {"err": "Cần nhập mã PIN"})
            if method == "POST" and self._readonly() and path not in RO_ALLOWED:
                return self._send(403, {"err": "Máy này chỉ được xem — không sửa, xóa được. Muốn sửa hãy làm trên máy chủ.", "readonly": True})
            if KHO_ERR and not path.startswith(KHO_OK_PREFIX):
                return self._send(503, {"err": "Chưa kết nối được kho dữ liệu: " + KHO_ERR, "khoErr": True})
            return self._api(method, path, q)
        except PermissionError as e:
            return self._send(403, {"err": str(e)})
        except Exception as e:
            log("ERR " + self.path + " " + traceback.format_exc())
            try:
                return self._send(500, {"err": str(e)})
            except Exception:
                pass

    def _api(self, method, path, q):
        r = self._api_kho(method, path, q)
        if r is not False:
            return r
        return self._api_main(method, path, q)

    def _local_only(self):
        if not self._is_local():
            raise PermissionError("Chỉ làm được trên máy chủ (máy chạy tool)")

    def _api_kho(self, method, path, q):
        """Kho dữ liệu, khóa chống xóa, đồng bộ mây, chuyển kho, cứu hộ, mật khẩu xóa."""
        if not (path.startswith("/api/kho") or path.startswith("/api/pw") or path == "/api/pick-folder"):
            return False
        b = self._json() if method == "POST" else {}
        if path == "/api/kho/status":
            return self._send(200, kho_status())
        if path == "/api/pw/check" and method == "POST":
            need_del_pw(b.get("pw"))
            return self._send(200, {"ok": True})
        self._local_only()
        if path == "/api/pw/change" and method == "POST":
            need_del_pw(b.get("old"))
            new = str(b.get("new") or "")
            if len(new) < 4:
                raise ValueError("Mật khẩu mới tối thiểu 4 ký tự")
            CFG["mat_khau_xoa_hash"] = _pw_hash(new)
            save_cfg(CFG)
            log("Đổi mật khẩu xóa")
            return self._send(200, {"ok": True})
        if path == "/api/pick-folder" and method == "POST":
            return self._send(200, {"path": pick_folder(str(b.get("title") or "Chọn thư mục"), str(b.get("start") or ""))})
        if path == "/api/kho/check" and method == "POST":
            return self._send(200, kho_check(b.get("path")))
        if path == "/api/kho/move" and method == "POST":
            if KHO:                             # đã có kho: chuyển kho = sẽ dọn kho cũ → cần mật khẩu xóa
                need_del_pw(b.get("pw"))
            chk = kho_check(b.get("path"))
            if not chk["ok"]:
                return self._send(400, {"err": " ".join(chk["errs"]), "check": chk})
            start_move(chk["path"])
            return self._send(200, {"ok": True})
        if path == "/api/kho/move":
            return self._send(200, MOVE)
        if path == "/api/kho/link" and method == "POST":
            r = link_kho(b.get("path"))
            threading.Timer(0.8, restart_self).start()
            return self._send(200, {"ok": True, **r})
        if path == "/api/kho/recover" and method == "POST":
            r = recover_into(b.get("path"), b.get("src"))
            threading.Timer(0.8, restart_self).start()
            return self._send(200, {"ok": True, **r})
        if path == "/api/kho/scan":
            return self._send(200, {"found": find_kho_dirs()})
        if path == "/api/kho/cloud/detect":
            return self._send(200, {"dirs": find_cloud_dirs()})
        if path == "/api/kho/cloud" and method == "POST":
            root = str(b.get("path") or "").strip().strip('"')
            if root:
                if not os.path.isdir(root):
                    raise ValueError(f"Không thấy thư mục {root}")
                if KHO and _same_or_inside(root, KHO):
                    raise ValueError("Thư mục mây không được nằm trong kho dữ liệu")
            elif cloud_root():
                need_del_pw(b.get("pw"))         # tắt đồng bộ mây = bỏ 1 lớp bảo vệ
            CFG["thu_muc_may"] = root
            CLOUD.update(err="", last=None, rev=None)
            save_cfg(CFG)
            log("Đồng bộ mây: " + (root or "TẮT"))
            r = cloud_sync_now() if root else CLOUD
            return self._send(200, {"ok": not r.get("err"), "cloud": r})
        if path == "/api/kho/cloud/sync" and method == "POST":
            return self._send(200, {"cloud": cloud_sync_now()})
        if path == "/api/kho/protect" and method == "POST":
            on = bool(b.get("on"))
            if not on:
                need_del_pw(b.get("pw"))
            CFG["khoa_chong_xoa"] = on
            save_cfg(CFG)
            if on:
                PROT["until"] = 0.0
                protect_all()
            else:
                unprotect_all()
            log("Khóa chống xóa: " + ("BẬT" if on else "TẮT"))
            return self._send(200, {"ok": True, "prot": PROT})
        if path == "/api/kho/unlock" and method == "POST":
            need_del_pw(b.get("pw"))
            if b.get("relock"):
                PROT["until"] = 0.0
                protect_all()
            else:
                unlock_for(int(b.get("minutes") or 15))
            return self._send(200, {"ok": True})
        if path == "/api/kho/rescue":
            out = []
            for fp, kind in rescue_candidates()[:30]:
                ok, rev, saved = _db_good(fp)
                if ok:
                    _, _, _, data, _ = read_backup_db(fp)
                    out.append({"path": fp, "kind": kind, "name": os.path.basename(fp), "rev": rev, "savedAt": saved,
                                "nk": len(data.get("khoa") or []), "nh": len(data.get("hv") or [])})
                if len(out) >= 12:
                    break
            return self._send(200, {"points": out})
        return self._send(404, {"err": "không có API này"})

    def _api_main(self, method, path, q):
        if path == "/api/state" and method == "GET":
            rev, saved, data = read_state()
            return self._send(200, {"rev": rev, "savedAt": saved, "data": data})
        if path in ("/api/state", "/api/restore") and method == "POST" and MOVE.get("freeze"):
            return self._send(423, {"err": "Đang chuyển kho dữ liệu — thay đổi sẽ tự lưu lại sau ít giây"})
        if path == "/api/state" and method == "POST":
            LAST_WRITE["t"] = time.time()
            body = self._json()
            data = body.get("data")
            if not isinstance(data, dict) or data.get("app") != APP_ID:
                return self._send(400, {"err": "Dữ liệu không hợp lệ"})
            try:
                rev, saved, merged = save_state(data, int(body.get("baseRev", -1)), self._device(), str(body.get("reason", ""))[:200])
            except BaseMissing as e:
                return self._send(409, {"err": "base_missing", "rev": e.args[0]})
            schedule_cloud()
            return self._send(200, {"rev": rev, "savedAt": saved, "merged": merged is not None, "data": merged})
        if path == "/api/rev":
            rev, saved, _ = read_state()
            return self._send(200, {"rev": rev, "savedAt": saved})
        if path == "/api/audit":
            sql, args = "SELECT * FROM audit WHERE 1=1", []
            if q.get("eid"):
                sql += " AND eid=?"
                args.append(q["eid"][0])
            if q.get("entity"):
                sql += " AND entity=?"
                args.append(q["entity"][0])
            if q.get("q"):
                sql += " AND (label LIKE ? OR new LIKE ? OR old LIKE ?)"
                args += ["%" + q["q"][0] + "%"] * 3
            sql += " ORDER BY id DESC LIMIT ?"
            args.append(int((q.get("limit") or ["300"])[0]))
            con = connect()
            rows = [dict(r) for r in con.execute(sql, args)]
            con.close()
            return self._send(200, rows)
        if path == "/api/revs":
            con = connect()
            rows = [dict(r) for r in con.execute("SELECT rev, saved_at, device, nk, nh, reason FROM revs ORDER BY rev DESC LIMIT 200")]
            con.close()
            return self._send(200, rows)
        if path.startswith("/api/revs/"):
            con = connect()
            r = con.execute("SELECT gz FROM revs WHERE rev=?", (int(path.rsplit("/", 1)[1]),)).fetchone()
            con.close()
            if not r:
                return self._send(404, {"err": "không có phiên bản này"})
            return self._send(200, gzip.decompress(r["gz"]))
        if path == "/api/backups":
            con = connect()
            info = {"files": list_backups(), "last": meta_get(con, "last_backup"), "verify": meta_get(con, "last_verify"),
                    "extra": CFG.get("thu_muc_sao_luu_phu") or [], "dir": bk_root(), "db": DB_PATH, "paths": all_paths(),
                    "extraStatus": [{"dir": d, "ok": bool(d) and os.path.isdir(d)} for d in CFG.get("thu_muc_sao_luu_phu") or []]}
            con.close()
            return self._send(200, info)
        if path == "/api/paths":
            return self._send(200, all_paths())
        if path == "/api/import/scan" and method == "POST":
            return self._send(200, find_old_data())
        if path == "/api/import/path" and method == "POST":
            fp = str(self._json().get("path", "")).strip().strip('"')
            if not fp or not os.path.isfile(fp) or not fp.lower().endswith((".db", ".json")):
                return self._send(404, {"err": "Không thấy file: " + fp})
            try:
                data = read_old_file(fp)
            except Exception as e:
                return self._send(400, {"err": "Không đọc được file: " + str(e)})
            if not data:
                return self._send(400, {"err": "File không chứa dữ liệu của tool này"})
            return self._send(200, {"data": data})
        if path == "/api/import/upload" and method == "POST":
            raw = self._raw()
            name = urllib.parse.unquote(self.headers.get("X-Filename") or "file")
            try:
                if name.lower().endswith(".json") or raw[:1] in (b"{", b"\xef"):
                    data = parse_app_json(raw)
                else:
                    if not raw.startswith(b"SQLite format 3"):
                        return self._send(400, {"err": "File không phải cơ sở dữ liệu SQLite (.db) của tool"})
                    tmp = _tempfile.mkdtemp(prefix="qlk_up_")
                    try:
                        fp = os.path.join(tmp, "up.db")
                        with open(fp, "wb") as f:
                            f.write(raw)
                        data = read_any_db(fp)
                    finally:
                        shutil.rmtree(tmp, ignore_errors=True)
            except Exception as e:
                return self._send(400, {"err": "Không đọc được file: " + str(e)})
            if not data:
                return self._send(400, {"err": "File không chứa dữ liệu của tool này (có thể là file meta hoặc file khác)"})
            return self._send(200, {"data": data})
        if path == "/api/backup/info" and method == "POST":
            b = self._json()
            fp = backup_file_path(b.get("kind"), b.get("name"))
            return self._send(200, backup_info(fp))
        if path == "/api/open" and method == "POST":
            if self.client_address[0] not in ("127.0.0.1", "::1"):
                return self._send(403, {"err": "Chỉ mở thư mục được trên chính máy chạy tool"})
            open_in_explorer(str(self._json().get("path", "")))
            return self._send(200, {"ok": True})
        if path == "/api/update/check":
            return self._send(200, update_check())
        if path == "/api/update/apply" and method == "POST":
            try:
                do_backup(force=True)
                return self._send(200, update_apply())
            except Exception as e:
                return self._send(400, {"err": str(e)})
        if path == "/api/storage" and method == "GET":
            return self._send(200, storage_info())
        if path == "/api/storage/clean" and method == "POST":
            if self.client_address[0] not in ("127.0.0.1", "::1"):
                return self._send(403, {"err": "Chỉ dọn bộ nhớ được trên chính máy chạy tool"})
            b = self._json()
            need_del_pw(b.get("pw"))
            try:
                return self._send(200, storage_clean(str(b.get("what", "")), b))
            except Exception as e:
                return self._send(400, {"err": str(e)})
        if path == "/api/update/status" and method == "GET":
            return self._send(200, {"version": VERSION, "auto": bool(CFG.get("tu_cap_nhat", True)), **AUTO_UPD,
                                    "local": self.client_address[0] in ("127.0.0.1", "::1")})
        if path == "/api/update/auto" and method == "POST":
            if self.client_address[0] not in ("127.0.0.1", "::1"):
                return self._send(403, {"err": "Chỉ cập nhật trên máy chủ"})
            return self._send(200, auto_update(restart=False))
        if path == "/api/lan" and method == "GET":
            port = BIND["port"] or CFG.get("port", 8686)
            return self._send(200, {"on": bool(CFG.get("cho_phep_mang_noi_bo")), "listening": BIND["host"] == "0.0.0.0", "port": port,
                                    "ips": local_ips(), "host": socket.gethostname(), "pin": need_pin(), "fw": firewall_state(port), "ro": bool(CFG.get("may_khac_chi_xem", True)),
                                    "local": self.client_address[0] in ("127.0.0.1", "::1"), "you": self.client_address[0], "os": os.name})
        if path == "/api/lan/selftest":
            port = BIND["port"] or CFG.get("port", 8686)
            res = []
            for h in local_ips() + [socket.gethostname()]:
                u = f"http://{h}:{port}/api/ping"
                try:
                    with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(u, timeout=4) as rr:
                        ok = json.loads(rr.read().decode("utf-8")).get("app") == APP_ID
                    res.append({"url": u, "ok": ok, "err": "" if ok else "không phải tool"})
                except Exception as e:
                    res.append({"url": u, "ok": False, "err": "chưa mở cổng mạng (cần bật & khởi động lại)" if BIND["host"] != "0.0.0.0" else str(e)[:120]})
            return self._send(200, {"results": res, "fw": firewall_state(port)})
        if path == "/api/lan/firewall" and method == "POST":
            if self.client_address[0] not in ("127.0.0.1", "::1"):
                return self._send(403, {"err": "Chỉ mở tường lửa được trên chính máy chạy tool"})
            return self._send(200, firewall_open(BIND["port"] or CFG.get("port", 8686)))
        if path == "/api/restart" and method == "POST":
            if self.client_address[0] not in ("127.0.0.1", "::1"):
                return self._send(403, {"err": "Chỉ khởi động lại trên máy chạy tool"})
            self._send(200, {"ok": True})
            restart_self()
            return
        if path == "/api/backup/now" and method == "POST":
            return self._send(200, do_backup(force=True))
        if path == "/api/backup/verify" and method == "POST":
            return self._send(200, verify_latest())
        if path == "/api/backup/xlsx" and method == "POST":
            name = bk_name(f"{dt.date.today().isoformat()}.xlsx")
            if not name.endswith(".xlsx"):
                return self._send(400, {"err": "tên file"})
            _, _, x, _ = _bk_paths()
            fp = os.path.join(x, name)
            with open(fp, "wb") as f:
                f.write(self._raw())
            extra = copy_to_extra(fp, "excel")
            con = connect()
            meta_set(con, "last_xlsx", {"t": now_iso(), "name": name})
            con.commit()
            con.close()
            prune_backups()
            return self._send(200, {"ok": True, "name": name, "extra": extra})
        if path == "/api/meta" and method == "GET":
            con = connect()
            out = {k: meta_get(con, k) for k in ("last_backup", "last_verify", "last_xlsx")}
            con.close()
            return self._send(200, out)
        if path == "/api/restore/preview" and method == "POST":
            b = self._json()
            if b.get("rev"):
                con = connect()
                r = con.execute("SELECT gz FROM revs WHERE rev=?", (int(b["rev"]),)).fetchone()
                con.close()
                data = json.loads(gzip.decompress(r["gz"])) if r else None
            else:
                _, _, _, data, _ = read_backup_db(backup_file_path(b.get("kind"), b.get("name")))
            if not data:
                return self._send(404, {"err": "Không đọc được dữ liệu"})
            return self._send(200, {"data": data})
        if path == "/api/restore" and method == "POST":
            b = self._json()
            data = b.get("data")
            if not isinstance(data, dict) or data.get("app") != APP_ID:
                return self._send(400, {"err": "Dữ liệu không hợp lệ"})
            pre = pre_restore_backup()
            rev, _, _ = read_state()
            rev, saved, _ = save_state(data, rev, self._device(), "KHÔI PHỤC: " + str(b.get("label", ""))[:150])
            schedule_cloud(1.0)
            return self._send(200, {"rev": rev, "savedAt": saved, "pre": os.path.basename(pre)})
        if path == "/api/config" and method == "GET":
            return self._send(200, {**CFG, "github_token": "***" if CFG.get("github_token") else "", "_ips": local_ips(), "_needPin": need_pin(), "_paths": all_paths()})
        if path == "/api/config" and method == "POST":
            b = self._json()
            if "thu_muc_sao_luu_phu" in b:
                CFG["thu_muc_sao_luu_phu"] = [str(x).strip() for x in b["thu_muc_sao_luu_phu"] if str(x).strip()][:6]
            if "cho_phep_mang_noi_bo" in b:
                if b["cho_phep_mang_noi_bo"] and not need_pin():
                    return self._send(400, {"err": "Phải đặt mã PIN trước khi cho máy khác trong mạng truy cập"})
                CFG["cho_phep_mang_noi_bo"] = bool(b["cho_phep_mang_noi_bo"])
            if "ma_don_vi" in b:
                CFG["ma_don_vi"] = str(b["ma_don_vi"]).strip()[:20] or "CSHN"
            if "thu_muc_sao_luu" in b:
                v = str(b["thu_muc_sao_luu"]).strip()
                if v:
                    try:
                        os.makedirs(v, exist_ok=True)
                        t = os.path.join(v, ".qlk_test")
                        open(t, "w").close()
                        os.remove(t)
                    except Exception as e:
                        return self._send(400, {"err": f"Không ghi được vào thư mục {v}: {e}"})
                CFG["thu_muc_sao_luu"] = v
            for k in ("github_repo", "github_branch", "github_token"):
                if k in b and b[k] != "***":
                    CFG[k] = str(b[k]).strip()
            if "may_khac_chi_xem" in b:
                CFG["may_khac_chi_xem"] = bool(b["may_khac_chi_xem"])
            if "tu_cap_nhat" in b:
                CFG["tu_cap_nhat"] = bool(b["tu_cap_nhat"])
            for k in ("giu_ngay_lam_viec", "giu_ban_hang_ngay", "giu_ban_theo_thang", "khoa_man_hinh_sau_phut"):
                if k in b:
                    CFG[k] = max(1, int(b[k]))
            save_cfg(CFG)
            return self._send(200, {"ok": True, "note": "Đổi chế độ mạng cần tắt và mở lại tool" if "cho_phep_mang_noi_bo" in b else ""})
        if path == "/api/pin" and method == "POST":
            b = self._json()
            if need_pin() and not pin_ok(str(b.get("old", ""))):
                return self._send(401, {"err": "Mã PIN cũ không đúng"})
            new = str(b.get("new", ""))
            con = connect()
            if new:
                if len(new) < 4:
                    con.close()
                    return self._send(400, {"err": "PIN tối thiểu 4 ký tự"})
                meta_set(con, "pin", pin_hash(new))
            else:
                if CFG.get("cho_phep_mang_noi_bo"):
                    con.close()
                    return self._send(400, {"err": "Đang mở cho mạng nội bộ — tắt chế độ đó trước khi bỏ PIN"})
                con.execute("DELETE FROM meta WHERE k='pin'")
            con.commit()
            con.close()
            SESS.clear()
            t = secrets.token_hex(24)
            SESS[t] = time.time()
            return self._send(200, {"ok": True}, headers={"Set-Cookie": f"qlk={t}; HttpOnly; SameSite=Strict; Path=/"})
        if path.startswith("/api/khoa/") and path.endswith(".json"):
            # Liên thông: danh sách HV của 1 khóa cho tool khác (vd sổ nhật ký / DAT)
            code = urllib.parse.unquote(path[len("/api/khoa/"):-5]).upper()
            _, _, data = read_state()
            data = data or {}
            k = next((k for k in data.get("khoa") or [] if f"{k.get('hang')}-{int(k.get('so') or 0):02d}" == code), None)
            if not k:
                return self._send(404, {"err": "không có khóa " + code})
            gv = {g["id"]: g for g in data.get("gv") or []}
            hv = [h for h in data.get("hv") or [] if h.get("khoaId") == k["id"]]
            hv.sort(key=lambda h: h.get("order") if h.get("order") is not None else 10 ** 9)
            return self._send(200, {"khoa": code, "hang": k.get("hang"), "ngayKG": k.get("ngayKG"), "ngayBG": k.get("ngayBG"),
                                    "hocVien": [{"stt": i + 1, "hoTen": h.get("hoTen"), "ngaySinh": h.get("ngaySinh"), "cccd": h.get("cccd"),
                                                 "sdt": h.get("sdt"), "maDKI": h.get("maDK"), "trangThai": h.get("tt") or "hoc",
                                                 "giaoVien": (gv.get(h.get("gvId")) or {}).get("hoTen") or h.get("gvGoc") or h.get("gvText")}
                                                for i, h in enumerate(hv)]})
        return self._send(404, {"err": "không có API này"})


# ---------------------------------------------------------------- Khởi động
def port_is_ours(port):
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/ping", timeout=2) as r:
            return json.loads(r.read().decode("utf-8")).get("app") == APP_ID
    except Exception:
        return False


def main():
    try:
        sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    except Exception:
        pass
    log(f"Bắt đầu v{VERSION} pid {os.getpid()} {' '.join(sys.argv[1:])} kho={KHO or '-'}")
    startup_rescue()
    if not KHO_ERR:
        init_db()
    port = int(CFG.get("port", 8686))
    bind = "0.0.0.0" if CFG.get("cho_phep_mang_noi_bo") else "127.0.0.1"
    url = f"http://127.0.0.1:{port}/"
    waiting = "--wait-port" in sys.argv          # khởi động lại: chờ tiến trình cũ nhả cổng, KHÔNG nhảy sang cổng khác
    if not waiting and port_is_ours(port):
        print("Tool đang chạy rồi — mở trình duyệt.")
        if CFG.get("tu_mo_trinh_duyet", True):
            webbrowser.open(url)
        return
    srv = None
    deadline = time.time() + (20 if waiting else 0)
    while srv is None:
        try:
            srv = ThreadingHTTPServer((bind, port), H)
        except OSError:
            if time.time() < deadline:
                time.sleep(0.3)
                continue
            break
    if srv is None:
        for p in range(port + 1, port + 20):
            try:
                srv = ThreadingHTTPServer((bind, p), H)
                port = p
                url = f"http://127.0.0.1:{port}/"
                CFG["port"] = port
                break
            except OSError:
                continue
        else:
            print("Không mở được cổng mạng nào.")
            return
    srv.daemon_threads = True
    BIND.update(host=bind, port=port)
    threading.Thread(target=auto_update_loop, daemon=True).start()
    if not KHO_ERR:
        threading.Thread(target=backup_loop, daemon=True).start()

        try:
            INSTANCE["id"] = instance_id()
        except Exception:
            pass
        threading.Thread(target=kho_watchdog, daemon=True).start()

        def after_start():
            time.sleep(4)
            for fn in (cleanup_old_kho, lambda: KHO and write_marker(KHO) if not os.path.exists(os.path.join(KHO, KHO_MARK)) else None,
                       protect_all, cloud_sync_now):
                try:
                    fn()
                except Exception as e:
                    log("after_start: " + repr(e))
            time.sleep(16)
            try:
                compact_old_backups()
                prune_backups()
                protect_all()
            except Exception as e:
                log("after_start2: " + repr(e))
        threading.Thread(target=after_start, daemon=True).start()
    log(f"Khởi động v{VERSION} tại {bind}:{port}")
    print("=" * 60)
    print(f" QUẢN LÝ KHÓA Ô TÔ CSHN  v{VERSION}")
    print(f" Mở trình duyệt: {url}")
    if CFG.get("cho_phep_mang_noi_bo"):
        for ip in local_ips():
            print(f" Máy khác trong mạng: http://{ip}:{port}/")
    if KHO_ERR:
        print(" !!! " + KHO_ERR)
        print(" !!! Mở trình duyệt để Liên kết lại kho / Cứu hộ.")
    else:
        print(f" Kho dữ liệu: {KHO or '(chưa chọn — đang ở thư mục chương trình)'}")
        print(f" File dữ liệu: {DB_PATH}")
        print(f" Sao lưu : {bk_root()}   (mã đơn vị {ma_dv()}, ID {instance_id()})")
    print(" ĐỪNG TẮT CỬA SỔ NÀY khi đang dùng tool (thu nhỏ được).")
    print("=" * 60)
    if CFG.get("tu_mo_trinh_duyet", True) and "--no-browser" not in sys.argv:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        try:
            if not KHO_ERR:
                do_backup()
        except Exception:
            pass


if __name__ == "__main__":
    main()
