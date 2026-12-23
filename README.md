# Hanoi OSM — Hỏi đáp không gian Hà Nội bằng tiếng Việt

Dự án gồm ba phần, cùng chạy trên CSDL `hanoi_osm` (OpenStreetMap Hà Nội, PostgreSQL + PostGIS + pgRouting):

| Thư mục | Nội dung |
| --- | --- |
| [`chatbox/`](chatbox/README.md) | Ứng dụng web: hỏi bằng tiếng Việt, LLM dịch sang SQL không gian, trả lời và vẽ lên bản đồ, tìm đường A–B; gọi SpatialRepair-HN API để lấy gợi ý và sửa SQL |
| [`benchmark_prep/`](benchmark_prep/README.md) | Benchmark Text-to-Spatial-SQL tiếng Việt v0.1: 400 câu, 4 mức, SQL chuẩn, bộ sinh SQL bằng LLM và bộ chấm EX |
| [`spatialrepair_hn/`](spatialrepair_hn/README.md) | Đồ thị tri thức (KG) dùng chung cho hai phương pháp: gợi ý cho LLM trước khi sinh SQL (Grounded generation) và SpatialRepair-HN sửa SQL sau khi sinh (16 mã lỗi, không gọi LLM); chạy được thành dịch vụ REST riêng (`api.py`, cổng 8001) |

## Quy trình

```text
Câu hỏi tiếng Việt
  → Bước 1: gợi ý từ KG          (spatialrepair_hn/grounding.py, bật/tắt được)
  → Bước 2: LLM viết SQL          (benchmark_prep/gen_pred.py)
  → Bước 3: SpatialRepair-HN      (spatialrepair_hn/engine.py, bật/tắt được)
  → Chạy SQL, chấm EX             (benchmark_prep/eval_bench.py)
```

Kết quả với `sgl/qwen38-flash-next` trên 400 câu (EX %):

| Cách chạy | L1 | L2 | L3 | L4 | Tổng |
| --- | --- | --- | --- | --- | --- |
| Gốc (chỉ schema) | 74 | 64 | 63 | 57 | 64,5 |
| + SpatialRepair | 77 | 67 | 76 | 69 | 72,3 |
| + KG | 89 | 79 | 84 | 55 | 76,8 |
| + KG + SpatialRepair | 89 | 82 | 84 | 75 | 82,5 |

Ba mã lỗi K5, T1, T2 được thêm sau khi xem lỗi của chính mô hình này, nên phần tăng của SpatialRepair cần kiểm chứng
trên mô hình khác. Chi tiết và giới hạn: xem báo cáo của dự án.

## CSDL `hanoi_osm` (7 bảng)

| Bảng | Nội dung |
| --- | --- |
| `adm_tinh` | Ranh giới thành phố Hà Nội |
| `adm_ward` | 121 phường / xã (Hà Nội chỉ còn 2 cấp hành chính) |
| `poi` | Điểm quan tâm: trường, bệnh viện, chợ, ngân hàng, nhà ga, điểm dừng xe buýt… |
| `building` | Toà nhà, có `type` và `amenity` |
| `traffic` | Đường bộ và đường sắt, đã tách tại giao điểm, có topology pgRouting (`source`, `target`, `cost`, `reverse_cost`) |
| `water_body` | Sông, hồ, ao, kênh mương |
| `landuse_area` | Công viên, nghĩa trang, rừng, khu công nghiệp, khu thương mại |

Mọi hình học dùng SRID 4326.

## Cài đặt

1. **Python ≥ 3.10**, ở thư mục gốc:
   ```bash
   python -m venv venv
   .\venv\Scripts\activate          # Linux/macOS: source venv/bin/activate
   pip install -r requirements.txt
   ```
2. **PostgreSQL** có tiện ích `postgis` và `pgrouting`. File sao lưu CSDL (`hanoi_osm.backup`) không kèm trong repo
   vì quá giới hạn dung lượng của GitHub; khi có file:
   ```bash
   createdb -U postgres hanoi_osm
   pg_restore -U postgres -d hanoi_osm hanoi_osm.backup
   ```
3. **File cấu hình** (không đưa lên git, đã có trong `.gitignore`):
   - `.env` ở thư mục gốc cho chatbox và SpatialRepair-HN API: chép từ mẫu rồi điền thông tin CSDL và LLM.
     ```bash
     cp .env.example .env              # Windows: copy .env.example .env
     ```
   - `benchmark_prep/.env.ncpt` (hoặc tên khác, truyền qua `--env`) cho `gen_pred.py`; cần `LLM_BASE_URL`,
     `LLM_API_KEY`, `LLM_MODEL` như trong mẫu.

## Chạy

Một lệnh, ở thư mục gốc (đã kích hoạt venv), bật cả hai dịch vụ; Ctrl + C để tắt:

```bash
python run.py
```

| Dịch vụ | Địa chỉ |
|---|---|
| Chatbox | http://localhost:8000 |
| SpatialRepair-HN API | http://localhost:8001 (tài liệu: http://localhost:8001/docs) |

Hoặc chạy riêng từng phần, mỗi lệnh một cửa sổ terminal:

```bash
python -m uvicorn spatialrepair_hn.api:app --port 8001     # 1. API, ở thư mục gốc
cd chatbox && python app.py                                # 2. chatbox
```

Chatbox vẫn chạy khi không có API (chỉ nút "Kiểm tra bằng SpatialRepair" báo không gọi được). Chạy benchmark và thực
nghiệm SpatialRepair: xem [`benchmark_prep/README.md`](benchmark_prep/README.md) và
[`spatialrepair_hn/README.md`](spatialrepair_hn/README.md).

## Cấu trúc

```text
.
├── chatbox/            # ứng dụng web FastAPI + Leaflet
├── benchmark_prep/     # benchmark v0.1, sinh SQL bằng LLM, chấm EX
│   └── output/bench_v01.jsonl
├── spatialrepair_hn/   # KG, Grounded generation, SpatialRepair-HN, kho SQL lỗi
│   └── kg_hanoi.json
├── run.py              # python run.py: bật SpatialRepair-HN API (8001) và chatbox (8000)
├── .env.example        # mẫu file .env
├── requirements.txt
└── README.md
```

Các file kết quả chạy thực nghiệm (`preds_*`, `eval_*`, `repair_*`, `mutants_*`) không kèm trong repo.
