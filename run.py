"""Chạy cả hai dịch vụ bằng một lệnh (Windows, Linux, macOS):

    python run.py

  1. SpatialRepair-HN API  http://localhost:8001   (tài liệu API: http://localhost:8001/docs)
  2. Chatbox               http://localhost:8000

Ctrl + C để tắt cả hai. Cần có file .env ở thư mục gốc (chép từ .env.example rồi điền).
Muốn chạy riêng từng phần, xem README.md mục "Chạy".
"""
import os
import subprocess
import sys
import time
import urllib.request

ROOT = os.path.dirname(os.path.abspath(__file__))
PY = sys.executable          # dùng đúng Python đang chạy file này (vd venv)
API_PORT = int(os.getenv("SR_API_PORT", "8001"))


def wait_for(url, timeout_s=60):
    t0 = time.time()
    while time.time() - t0 < timeout_s:
        try:
            urllib.request.urlopen(url, timeout=2)
            return True
        except Exception:
            time.sleep(1)
    return False


def main():
    if not os.path.exists(os.path.join(ROOT, ".env")):
        print("Chưa có file .env ở thư mục gốc. Hãy chép .env.example thành .env rồi điền thông tin CSDL và LLM.")
        sys.exit(1)

    procs = []
    try:
        print(f"[1/2] Khởi động SpatialRepair-HN API ở cổng {API_PORT} ...")
        procs.append(subprocess.Popen(
            [PY, "-m", "uvicorn", "spatialrepair_hn.api:app", "--host", "0.0.0.0", "--port", str(API_PORT)],
            cwd=ROOT))
        if wait_for(f"http://localhost:{API_PORT}/health"):
            print(f"      API sẵn sàng: http://localhost:{API_PORT}/docs")
        else:
            print("      API chưa trả lời sau 60 giây; chatbox vẫn chạy nhưng nút SpatialRepair sẽ báo không gọi được API.")

        print("[2/2] Khởi động chatbox ở cổng 8000 ...")
        procs.append(subprocess.Popen([PY, "app.py"], cwd=os.path.join(ROOT, "chatbox")))
        if wait_for("http://localhost:8000/api/info"):
            print("      Chatbox sẵn sàng: http://localhost:8000   (Ctrl + C để tắt cả hai)")

        # dừng khi một trong hai tiến trình tự thoát (vd lỗi khởi động)
        while all(p.poll() is None for p in procs):
            time.sleep(1)
        print("Một dịch vụ đã dừng, tắt dịch vụ còn lại.")
    except KeyboardInterrupt:
        print("\nĐang tắt ...")
    finally:
        for p in procs:
            if p.poll() is None:
                p.terminate()
        for p in procs:
            try:
                p.wait(timeout=10)
            except subprocess.TimeoutExpired:
                p.kill()


if __name__ == "__main__":
    main()
