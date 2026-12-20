"""SpatialRepair-HN chạy thành một dịch vụ riêng (REST API), để chatbox hay bất kỳ hệ thống Text-to-SQL nào gọi qua HTTP.

Chạy (từ thư mục gốc dự án):
    python -m uvicorn spatialrepair_hn.api:app --host 0.0.0.0 --port 8001
Xem tài liệu API tự sinh tại http://localhost:8001/docs

Các đường dẫn:
    GET  /health  -> dịch vụ còn sống không, KG đã nạp chưa, kết nối được CSDL không
    POST /hints   -> Phương pháp 1 (Grounded generation): gợi ý từ KG cho câu hỏi, dùng TRƯỚC khi LLM viết SQL
    POST /repair  -> Phương pháp 2 (SpatialRepair-HN): dò 16 loại lỗi, sửa, chạy thử; dùng SAU khi LLM viết SQL

CSDL để chạy thử bản sửa lấy từ .env ở thư mục gốc: SR_DB_HOST/SR_DB_PORT/SR_DB_NAME/SR_DB_USER/SR_DB_PASSWORD,
không có thì dùng DB_HOST/DB_PORT/DB_NAME/DB_USER/DB_PASSWORD (giống chatbox). Kết nối chỉ đọc, có giới hạn thời gian.
"""
import os
import sys
import time
from typing import List, Optional

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from dotenv import load_dotenv                     # noqa: E402
from fastapi import FastAPI                        # noqa: E402
from pydantic import BaseModel                     # noqa: E402

from spatialrepair_hn import kg as K               # noqa: E402
from spatialrepair_hn.grounding import Grounder    # noqa: E402
from spatialrepair_hn.engine import repair, PgExecutor   # noqa: E402
from spatialrepair_hn.rules import DESCRIPTIONS    # noqa: E402

load_dotenv(os.path.join(ROOT, ".env"))


def _env(name, default=""):
    return os.getenv("SR_" + name) or os.getenv(name) or default


DSN = (f"host={_env('DB_HOST', 'localhost')} port={_env('DB_PORT', '5432')} dbname={_env('DB_NAME', 'hanoi_osm')} "
       f"user={_env('DB_USER', 'postgres')} password={_env('DB_PASSWORD')}")
TIMEOUT_S = int(_env("REPAIR_TIMEOUT_S", "20"))

app = FastAPI(title="SpatialRepair-HN API",
              description="Gợi ý từ KG trước khi sinh SQL và sửa lỗi SQL không gian sau khi sinh, cho CSDL hanoi_osm.")

KG = K.load()                  # một KG duy nhất, dùng chung cho /hints và /repair
GROUNDER = Grounder(kg=KG)


class HintsRequest(BaseModel):
    question: str
    context: Optional[List[str]] = []      # các câu hỏi trước trong hội thoại (nếu có)


class RepairRequest(BaseModel):
    sql: str
    question: str = ""


@app.get("/health")
def health():
    db_ok, err = True, None
    try:
        PgExecutor(DSN, 5).con.close()
    except Exception as e:
        db_ok, err = False, str(e).splitlines()[0]
    return {"status": "ok", "kg_tables": len(KG.get("tables", {})), "db_ok": db_ok, "db_error": err}


@app.post("/hints")
def hints(req: HintsRequest):
    ctx = [{"question_vi": q} for q in (req.context or []) if q]
    return {"hints": GROUNDER.hints(req.question, ctx)}


@app.post("/repair")
def repair_sql(req: RepairRequest):
    t0 = time.time()
    ex = None
    try:
        ex = PgExecutor(DSN, TIMEOUT_S)
        r = repair(req.sql, req.question, KG, ex)
        return {
            "sql_out": r.sql_out if r.changed else req.sql,
            "changed": r.changed,
            "abstained": r.abstained,
            "reason": r.reason,
            "found": sorted({f["code"] for f in r.findings}),
            "edits": r.edits,
            "edits_vi": [f"{c}: {DESCRIPTIONS.get(c, c)}" for c in r.edits],
            "latency_s": round(time.time() - t0, 3),
        }
    except Exception as e:          # lỗi của chính dịch vụ -> trả lại SQL gốc, không làm hỏng câu trả lời
        return {"sql_out": req.sql, "changed": False, "abstained": True, "reason": f"lỗi dịch vụ: {e}",
                "found": [], "edits": [], "edits_vi": [], "latency_s": round(time.time() - t0, 3)}
    finally:
        if ex is not None:
            try:
                ex.con.close()
            except Exception:
                pass
