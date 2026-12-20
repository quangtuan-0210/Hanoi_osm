"""Client gọi dịch vụ SpatialRepair-HN API (spatialrepair_hn/api.py) qua HTTP.

Chatbox KHÔNG import code sửa lỗi: nó chỉ gửi câu hỏi / SQL sang API và nhận kết quả.
  Trước khi LLM viết SQL : POST {SR_API_URL}/hints   -> gợi ý từ KG
  Sau khi LLM viết SQL   : POST {SR_API_URL}/repair  -> SQL đã sửa (đã chạy thử) hoặc SQL gốc

Cấu hình trong .env ở thư mục gốc:
  SR_API_URL=http://localhost:8001      địa chỉ dịch vụ
  USE_KG_HINTS=1                        0 để tắt gợi ý
  USE_SPATIALREPAIR=1                   0 để tắt sửa lỗi
Dịch vụ không chạy hoặc lỗi -> chatbox vẫn trả lời bằng SQL của LLM như trước, kèm ghi chú.
"""
import json
import os
import urllib.request

SR_API_URL = os.getenv("SR_API_URL", "http://localhost:8001").rstrip("/")
TIMEOUT_S = float(os.getenv("SR_API_TIMEOUT_S", "60"))


def _on(name):
    return os.getenv(name, "1").strip().lower() not in ("0", "false", "no", "off")


USE_KG_HINTS = _on("USE_KG_HINTS")
USE_SPATIALREPAIR = _on("USE_SPATIALREPAIR")


def _post(path, payload):
    req = urllib.request.Request(SR_API_URL + path, data=json.dumps(payload).encode("utf-8"),
                                 headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=TIMEOUT_S) as r:
        return json.loads(r.read().decode("utf-8"))


def api_status():
    """'off' nếu tắt trong .env, 'ok' nếu API trả lời /health, 'down' nếu không gọi được."""
    if not (USE_KG_HINTS or USE_SPATIALREPAIR):
        return "off"
    try:
        with urllib.request.urlopen(SR_API_URL + "/health", timeout=3) as r:
            return "ok" if json.loads(r.read().decode("utf-8")).get("status") == "ok" else "down"
    except Exception:
        return "down"


def kg_hints(question, history=None):
    """Gợi ý cho câu hỏi hiện tại; các câu hỏi trước trong hội thoại được gửi làm ngữ cảnh."""
    if not USE_KG_HINTS:
        return []
    context = [h["question"] for h in (history or [])[-4:] if h.get("question")]
    try:
        return _post("/hints", {"question": question, "context": context}).get("hints", [])
    except Exception:
        return []          # API không chạy -> hỏi LLM không kèm gợi ý


def question_with_hints(question, hints):
    if not hints:
        return question
    # Lời nhắc chung chỉ đi kèm khi có gợi ý (không nằm trong system prompt, để lúc tắt gợi ý thì LLM chạy đúng prompt gốc)
    return (question + "\n\nGợi ý từ đồ thị tri thức (KG), lấy từ CSDL thật. Khi gợi ý đưa tên chính xác, lọc bằng = trên tên đó "
            "thay cho ILIKE '%...%':\n" + "\n".join("- " + h for h in hints))


def repair_sql(sql, question):
    """Trả về (SQL dùng để chạy, thông tin sửa để hiện trên giao diện)."""
    info = {"enabled": USE_SPATIALREPAIR, "changed": False, "edits": [], "edits_vi": [], "reason": "",
            "sql_original": sql, "api": SR_API_URL}
    if not USE_SPATIALREPAIR or not sql:
        return sql, info
    try:
        r = _post("/repair", {"sql": sql, "question": question})
    except Exception as e:
        info["reason"] = f"không gọi được SpatialRepair API ({SR_API_URL}): {e}"
        return sql, info
    info.update({k: r.get(k) for k in ("changed", "abstained", "reason", "found", "edits", "edits_vi", "latency_s")})
    return (r["sql_out"] if r.get("changed") else sql), info
