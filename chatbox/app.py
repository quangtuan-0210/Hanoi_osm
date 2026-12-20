import os
from fastapi import FastAPI, HTTPException
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse
from pydantic import BaseModel
import uvicorn

# Import các module nội bộ
from database import execute_query
from llm import translate_text_to_sql, generate_natural_answer
from spatial_layer import kg_hints, question_with_hints, repair_sql, api_status, USE_KG_HINTS, USE_SPATIALREPAIR
from config import Config

# Khởi tạo ứng dụng FastAPI
app = FastAPI(title="Hanoi Text-to-SQL Spatial Map")

from typing import List, Optional

# Khai báo cấu trúc dữ liệu gửi lên từ Client
class QuestionRequest(BaseModel):
    question: str
    history: Optional[List[dict]] = []
    use_hints: Optional[bool] = None      # bật/tắt gợi ý KG từ giao diện; None = theo .env


class RepairRequest(BaseModel):
    question: str
    sql: str
    history: Optional[List[dict]] = []

# Khai báo API Endpoint nhận câu hỏi và xử lý
@app.post("/api/ask")
async def ask_question(request: QuestionRequest):
    user_question = request.question.strip()
    history = request.history or []
    if not user_question:
        raise HTTPException(status_code=400, detail="Câu hỏi không được để trống")
    
    try:
        # Bước 1 (tuỳ chọn): tra KG lấy gợi ý riêng cho câu hỏi (tên địa danh đúng, bảng/giá trị, luật hàm)
        use_hints = USE_KG_HINTS if request.use_hints is None else request.use_hints
        hints = kg_hints(user_question, history) if use_hints else []

        # Bước 2: LLM dịch câu hỏi (kèm gợi ý nếu có) sang SQL, có ngữ cảnh lịch sử
        sql_query = translate_text_to_sql(question_with_hints(user_question, hints), history=history)

        # Câu trả lời dùng NGUYÊN SQL của LLM. SpatialRepair chỉ chạy khi người dùng bấm nút "Kiểm tra bằng SpatialRepair"
        # (POST /api/repair), để thấy rõ kết quả trước và sau khi sửa.
        repair_info = {"hints": hints, "use_hints": use_hints}

        # Bước 3: Thực thi SQL dưới PostGIS
        db_result = execute_query(sql_query)
        
        if not db_result["success"]:
            # Nếu chạy SQL bị lỗi, trả về lỗi SQL kèm theo câu lệnh đã dịch để debug
            return {
                "success": False,
                "sql": sql_query,
                "answer": f"Đã dịch sang câu lệnh SQL nhưng thực thi gặp lỗi ở cơ sở dữ liệu.",
                "columns": [],
                "rows": [],
                "geojson": None,
                "error": db_result["error"],
                "repair": repair_info
            }
            
        # Bước 4: Gửi kết quả truy vấn sang LLM để sinh câu trả lời tự nhiên (có ngữ cảnh lịch sử)
        sample_results = db_result["rows"][:150]
        natural_answer = generate_natural_answer(user_question, sql_query, sample_results, history=history)

        
        return {
            "success": True,
            "sql": sql_query,
            "answer": natural_answer,
            "columns": db_result["columns"],
            "rows": db_result["rows"],
            "geojson": db_result["geojson"],
            "error": None,
            "repair": repair_info
        }
        
    except Exception as e:
        return {
            "success": False,
            "sql": None,
            "answer": f"Đã xảy ra lỗi hệ thống khi xử lý câu hỏi: {str(e)}",
            "columns": [],
            "rows": [],
            "geojson": None,
            "error": str(e)
        }

@app.post("/api/repair")
async def repair_answer(request: RepairRequest):
    """Gọi SpatialRepair-HN API cho SQL của LLM. Nếu có sửa: chạy SQL đã sửa và sinh câu trả lời mới để so sánh."""
    question = request.question.strip()
    sql_before = (request.sql or "").strip()
    if not question or not sql_before:
        raise HTTPException(status_code=400, detail="Thiếu câu hỏi hoặc SQL")
    sql_after, info = repair_sql(sql_before, question)
    out = {"changed": bool(info.get("changed")), "reason": info.get("reason", ""), "found": info.get("found") or [],
           "edits": info.get("edits") or [], "edits_vi": info.get("edits_vi") or [], "latency_s": info.get("latency_s"),
           "api_ok": not (info.get("reason") or "").startswith("không gọi được"),
           "sql_before": sql_before, "sql_after": sql_after, "after": None, "enabled": USE_SPATIALREPAIR}
    if not out["changed"]:
        return out
    db = execute_query(sql_after)
    after = {"success": db["success"], "error": db.get("error"), "columns": db.get("columns") or [],
             "rows": db.get("rows") or [], "geojson": db.get("geojson"), "answer": ""}
    if db["success"]:
        try:
            after["answer"] = generate_natural_answer(question, sql_after, after["rows"][:150], history=request.history or [])
        except Exception as e:
            after["answer"] = f"(Không sinh được câu trả lời: {e})"
    out["after"] = after
    return out


@app.get("/api/info")
async def info():
    """Tên mô hình đang dùng (từ .env), trạng thái SpatialRepair-HN API và cấu hình mặc định, cho thanh tiêu đề."""
    return {"model": Config.LLM_MODEL, "spatialrepair": api_status(),
            "kg_hints_default": USE_KG_HINTS, "spatialrepair_enabled": USE_SPATIALREPAIR}

# Mount thư mục static phục vụ giao diện Web Frontend
static_dir = os.path.join(os.path.dirname(__file__), "static")
os.makedirs(static_dir, exist_ok=True)

app.mount("/static", StaticFiles(directory=static_dir), name="static")

@app.get("/")
async def read_index():
    """Trả về trang chủ index.html."""
    index_path = os.path.join(static_dir, "index.html")
    if not os.path.exists(index_path):
        # Trả về trang thông báo tạm nếu chưa tạo index.html
        return {"message": "Backend đang hoạt động. Vui lòng tạo file index.html trong thư mục static."}
    return FileResponse(index_path)

if __name__ == "__main__":
    uvicorn.run("app:app", host="0.0.0.0", port=8000, reload=True)
