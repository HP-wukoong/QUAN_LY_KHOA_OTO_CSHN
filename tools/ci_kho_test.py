# -*- coding: utf-8 -*-
"""Kiểm thử thật trên Windows (GitHub Actions): kho dữ liệu, khóa chống xóa NTFS, đồng bộ mây, chuyển kho qua ổ khác, tự cứu dữ liệu.
Chạy: python tools/ci_kho_test.py <thư mục có QLKhoaOto.exe + server.py + app.html>"""
import json, os, shutil, subprocess, sys, time, urllib.request, urllib.error
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

APP = os.path.abspath(sys.argv[1])
os.environ["QLK_RESTART_LOG"] = "1"
U = "http://127.0.0.1:8686"
PW = "11111998"
FAIL = []


import http.cookiejar
OPENER = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()), urllib.request.ProxyHandler({}))


def api(p, body=None, timeout=60):
    req = urllib.request.Request(U + p, data=json.dumps(body).encode() if body is not None else None,
                                 headers={"X-QLK": "1", "Content-Type": "application/json"}, method="POST" if body is not None else "GET")
    try:
        with OPENER.open(req, timeout=timeout) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        try:
            return {"HTTP": e.code, **json.loads(e.read() or b"{}")}
        except Exception:
            return {"HTTP": e.code}


def check(cond, msg):
    print(("  ✓ " if cond else "  ✗ ") + msg, flush=True)
    if not cond:
        FAIL.append(msg)


PROC = {}


def start():
    PROC["p"] = subprocess.Popen([os.path.join(APP, "QLKhoaOto.exe"), "--no-browser"], cwd=APP, creationflags=0x00000010)
    for _ in range(60):
        time.sleep(0.5)
        try:
            if api("/api/ping").get("app") == "QLKhoaOtoCSHN":
                return
        except Exception:
            pass
    raise SystemExit("máy chủ không chạy")


def stop():
    subprocess.run(["taskkill", "/F", "/IM", "QLKhoaOto.exe"], capture_output=True)
    time.sleep(1.5)


def wait_kho(path, sec=40):
    for _ in range(sec * 2):
        time.sleep(0.5)
        try:
            s = api("/api/kho/status")
            if s.get("linked") and os.path.normcase(s.get("kho", "")) == os.path.normcase(path):
                return s
        except Exception:
            pass
    try:
        return api("/api/kho/status")
    except Exception as e:
        print("   !! máy chủ không trả lời:", e)
        print(subprocess.run(["tasklist", "/FI", "IMAGENAME eq QLKhoaOto.exe"], capture_output=True, text=True).stdout)
        try:
            print(open(os.path.join(APP, "data", "server.log"), encoding="utf-8").read()[-3000:])
            for f in os.listdir(os.path.join(APP, "data")):
                if f.startswith("restart_"):
                    print("--- " + f + "\n" + open(os.path.join(APP, "data", f), encoding="utf-8", errors="replace").read()[-3000:])
        except Exception:
            pass
        return {}


def deny(p):
    r = subprocess.run(["icacls", p], capture_output=True)
    return b"DENY" in r.stdout.upper()


def try_delete_file(p):
    subprocess.run(["cmd", "/c", "del", "/f", "/q", p], capture_output=True)
    subprocess.run(["powershell", "-NoProfile", "-Command", f"Remove-Item -LiteralPath '{p}' -Force -ErrorAction SilentlyContinue"], capture_output=True)
    return not os.path.exists(p)


def seed():
    data = {"app": "QLKhoaOtoCSHN", "ver": 2, "settings": {}, "hang": [], "gv": [], "madk": {}, "drafts": {}, "trash": [], "log": [],
            "khoa": [{"id": f"k{i}", "hang": "BSS", "so": i} for i in range(1, 6)],
            "hv": [{"id": f"h{i}", "khoaId": f"k{i % 5 + 1}", "hoTen": f"HOC VIEN {i}", "cccd": f"0520{i:08d}"} for i in range(1, 301)]}
    r = api("/api/state", {"data": data, "baseRev": 0, "reason": "seed"})
    return r


print("== 1. Cài mới: chưa có kho")
start()
s = api("/api/kho/status")
check(not s["linked"] and any(a["title"].startswith("Chưa chọn kho") for a in s["alerts"]), "báo 'Chưa chọn kho dữ liệu'")
r = seed()
check("rev" in r, f"lưu dữ liệu mẫu (rev {r.get('rev')})")
api("/api/backup/now", {})
d = api("/api/kho/check", {"path": "D:\\QLK_Kho_Test"})
print("  ổ D:", d.get("drive"))
check(d.get("ok"), "thư mục D:\\QLK_Kho_Test hợp lệ")
check(d.get("drive", {}).get("type") == "fixed" and d["drive"].get("fs") == "NTFS", f"nhận đúng ổ cố định NTFS: {d.get('drive')}")
bad = api("/api/kho/check", {"path": APP + "\\kho"})
check(not bad.get("ok"), "chặn đặt kho trong thư mục chương trình")

print("== 2. Chọn kho lần đầu (D:)")
r = api("/api/kho/move", {"path": "D:\\QLK_Kho_Test"})
check(r.get("ok"), f"bắt đầu chuyển {r}")
s = wait_kho("D:\\QLK_Kho_Test")
check(s.get("linked"), f"đã liên kết kho D: ({s.get('kho')})")
time.sleep(8)
db = "D:\\QLK_Kho_Test\\QLKhoaOto_DuLieu.db"
check(os.path.exists(db), "file dữ liệu ở kho mới")
check(api("/api/rev").get("rev") == r.get("rev", api("/api/rev").get("rev")), "dữ liệu đọc được trên kho mới")
check(not os.path.exists(os.path.join(APP, "data", "qlkhoa.db")), "đã dọn file dữ liệu ở chỗ cũ")

print("== 3. Khóa chống xóa")
check(deny(db) and deny("D:\\QLK_Kho_Test"), "file dữ liệu + thư mục kho có quyền 'cấm xóa'")
check(not try_delete_file(db), "del / Remove-Item KHÔNG xóa được file dữ liệu")
subprocess.run(["powershell", "-NoProfile", "-Command", "Remove-Item -LiteralPath 'D:\\QLK_Kho_Test' -Recurse -Force -ErrorAction SilentlyContinue"], capture_output=True)
check(os.path.exists(db), "xóa cả thư mục kho cũng KHÔNG mất file dữ liệu")
rn = subprocess.run(["cmd", "/c", "ren", "D:\\QLK_Kho_Test", "QLK_doi_ten"], capture_output=True)
check(os.path.exists("D:\\QLK_Kho_Test"), "không đổi tên được thư mục kho (tool đang giữ khóa thư mục)")
if not os.path.exists("D:\\QLK_Kho_Test") and os.path.exists("D:\\QLK_doi_ten"):
    os.rename("D:\\QLK_doi_ten", "D:\\QLK_Kho_Test"); time.sleep(8)
for i in range(5):
    rr = api("/api/rev")
    data = api("/api/state")["data"]
    data["hv"][0]["ghiChu"] = f"sua {i}"
    w = api("/api/state", {"data": data, "baseRev": rr["rev"], "reason": f"sua {i}"})
    check("rev" in w, f"vẫn lưu được khi đang khóa (rev {w.get('rev')})")
    b = api("/api/backup/now", {})
    check("files" in b, f"vẫn sao lưu (ghi đè file đã khóa) được: {b.get('files') or b}")
c = api("/api/storage/clean", {"what": "prune"})
check(c.get("HTTP") == 403, "dọn bộ nhớ KHÔNG có mật khẩu bị chặn")
c = api("/api/storage/clean", {"what": "prune", "pw": PW})
check(c.get("ok"), "dọn bộ nhớ có mật khẩu chạy được")
u = api("/api/kho/unlock", {"pw": "sai"})
check(u.get("HTTP") == 403, "mở khóa sai mật khẩu bị chặn")
u = api("/api/kho/unlock", {"pw": PW, "minutes": 1})
check(u.get("ok") and not deny(db), "mở khóa tạm đúng mật khẩu → gỡ quyền cấm xóa")
api("/api/kho/unlock", {"pw": PW, "relock": True})
check(deny(db), "khóa lại ngay được")
print("== 3b. Đổi tên thư mục kho khi đã mở khóa → tool tự tìm lại")
api("/api/kho/unlock", {"pw": PW, "minutes": 2})
time.sleep(1)
rn = subprocess.run(["cmd", "/c", "ren", "D:\\QLK_Kho_Test", "QLK_Kho_Moi"], capture_output=True)
check(os.path.exists("D:\\QLK_Kho_Moi"), "khi mở khóa thì đổi tên được")
s2 = wait_kho("D:\\QLK_Kho_Moi", 40)
check(s2.get("linked"), f"tool tự nhận ra kho bị đổi tên và liên kết lại: {s2.get('kho')}")
time.sleep(6)
api("/api/kho/unlock", {"pw": PW, "relock": True})
rn = subprocess.run(["cmd", "/c", "ren", "D:\\QLK_Kho_Moi", "QLK_Kho_Test"], capture_output=True)
check(os.path.exists("D:\\QLK_Kho_Moi"), "khóa lại → không đổi tên được nữa")
db = "D:\\QLK_Kho_Moi\\QLKhoaOto_DuLieu.db"

print("== 4. Đồng bộ mây (thư mục giả lập Google Drive)")
cloud = "C:\\GDrive_test\\My Drive"
os.makedirs(cloud, exist_ok=True)
r = api("/api/kho/cloud", {"path": cloud})
check(r.get("ok"), f"bật đồng bộ mây: {r.get('cloud', {}).get('err', '')}")
mf = os.path.join(cloud, "QLKhoaOto_CSHN", "QLKhoaOto-CSHN_MOI-NHAT.db")
check(os.path.exists(mf), "có file MOI-NHAT trên mây")
rr = api("/api/rev")
data = api("/api/state")["data"]
data["hv"][1]["ghiChu"] = "doi de dong bo"
w = api("/api/state", {"data": data, "baseRev": rr["rev"], "reason": "x"})
time.sleep(8)
cs = api("/api/kho/status")["cloud"]
check(cs.get("rev") == w.get("rev") and not cs.get("err"), f"tự đồng bộ ngay sau khi lưu (rev mây {cs.get('rev')} = {w.get('rev')})")
check(api("/api/kho/cloud", {"path": ""}).get("HTTP") == 403, "tắt đồng bộ mây cần mật khẩu")

print("== 5. Chuyển kho sang ổ C: (cần mật khẩu), dọn ổ D:")
tgt = os.path.join(os.environ["USERPROFILE"], "Documents", "QLK_Kho_C")
check(api("/api/kho/move", {"path": tgt}).get("HTTP") == 403, "chuyển kho không mật khẩu bị chặn")
r = api("/api/kho/move", {"path": tgt, "pw": PW})
check(r.get("ok"), f"bắt đầu chuyển: {r}")
s = wait_kho(tgt)
check(s.get("linked"), f"đã sang kho {s.get('kho')}")
time.sleep(10)
check(not os.path.exists(db), "đã dọn file dữ liệu ở D: sau khi chuyển thành công")
check(api("/api/rev").get("rev", 0) >= w.get("rev", 0), "dữ liệu đầy đủ ở kho mới")

print("== 6. Tự cứu dữ liệu khi file bị mất")
rev_before = api("/api/rev")["rev"]
api("/api/backup/now", {})
stop()
ndb = os.path.join(tgt, "QLKhoaOto_DuLieu.db")
subprocess.run(["icacls", ndb, "/remove:d", "*S-1-1-0"], capture_output=True)
os.remove(ndb)
start()
s = api("/api/kho/status")
check(bool(s.get("rescue")) and os.path.exists(ndb), f"tự lấy lại dữ liệu từ: {os.path.basename(s.get('rescue', {}).get('src', ''))}")
check(api("/api/rev").get("rev") == rev_before, "khôi phục đúng bản mới nhất")

print("== 7. Mất thư mục kho (ổ bị rút) → không tạo dữ liệu trống")
stop()
subprocess.run(["icacls", tgt, "/remove:d", "*S-1-1-0"], capture_output=True)
os.rename(tgt, tgt + "_RUT")
start()
p = api("/api/ping")
check(bool(p.get("khoErr")) and api("/api/state").get("HTTP") == 503, "báo mất kết nối kho, chặn đọc/ghi")
check(not os.path.exists(tgt), "KHÔNG tự tạo kho trống")
os.rename(tgt + "_RUT", tgt)
r = api("/api/kho/link", {"path": tgt})
check(r.get("ok"), "liên kết lại kho khi cắm lại")
s = wait_kho(tgt)
check(s.get("linked"), "chạy lại bình thường")

print("== 8. Mạng LAN: máy khác vào bằng IP và bằng tên máy")
r = api("/api/pin", {"new": "2468"})
check(r.get("ok"), f"đặt PIN {r}")
check(api("/api/login", {"pin": "2468"}).get("ok"), "đăng nhập bằng PIN")
r = api("/api/config", {"cho_phep_mang_noi_bo": True})
check(r.get("HTTP") is None, f"bật dùng chung mạng {r if r.get('HTTP') else ''}")
stop()
start()
lan = None
import socket
host = socket.gethostname()
for u in [f"http://{host}:8686/api/ping"]:
    try:
        with OPENER.open(u, timeout=5) as rr:
            lan = json.loads(rr.read())
    except Exception as e:
        lan = {"err": str(e)}
check(lan.get("app") == "QLKhoaOtoCSHN", f"vào được bằng tên máy {host}: {lan}")
ips = api("/api/ping").get("ips") or []
ok_ip = False
for ip in ips:
    try:
        with OPENER.open(f"http://{ip}:8686/api/ping", timeout=5) as rr:
            ok_ip = json.loads(rr.read()).get("lan") is True
            break
    except Exception as e:
        print("   ", ip, e)
check(ok_ip, f"vào được bằng IP {ips}")
stop()
print()
if FAIL:
    print("THẤT BẠI:", *FAIL, sep="\n - ")
    sys.exit(1)
print("TẤT CẢ ĐẠT")
