# benchmark_prep — Benchmark Text-to-Spatial-SQL tiếng Việt cho Hà Nội (v0.1)

400 câu hỏi tiếng Việt về bản đồ Hà Nội, mỗi câu kèm SQL chuẩn (PostgreSQL + PostGIS + pgRouting) và kết quả chuẩn.
Chỉ dùng 7 bảng của CSDL `hanoi_osm`: `adm_tinh`, `adm_ward`, `poi`, `building`, `traffic`, `water_body`, `landuse_area`.

## Các mức

| Mức | Ý nghĩa | Nhóm câu hỏi (số câu) |
| --- | --- | --- |
| L1 | Một bảng, không cần phép không gian | đếm, liệt kê, lọc, tra cứu (25 mỗi nhóm) |
| L2 | Một phép không gian | điểm trong vùng (35), đo đạc (35), lân cận (30) |
| L3 | Không gian + điều kiện / gộp nhóm | giao cắt (25), giáp ranh (15), khoảng cách (30), tổng hợp (30) |
| L4 | Phức tạp | tìm đường (35), hỏi nối tiếp (30), nhiều phép (35) |

## Thành phần

| File | Vai trò |
| --- | --- |
| `output/bench_v01.jsonl` | Bộ 400 câu: `id`, `level`, `group`, `question_vi`, `context` (lượt hỏi trước), `gold_sql`, `result_signature`, `tolerance`, `answer_columns` |
| `gen_v01.py` | Sinh bộ câu từ khuôn câu + thực thể có thật trong CSDL (seed cố định, sinh lại ra đúng bộ trên) |
| `tu_dien_khai_niem.md` | Từ điển khái niệm: từ tiếng Việt → bảng / cột / giá trị (vd "hồ" = `water_body.type IN ('lake','reservoir')`) |
| `gen_pred.py` | Gọi LLM sinh SQL cho từng câu; prompt chỉ có schema 7 bảng, `--grounded` thêm gợi ý từ KG |
| `eval_bench.py` | Chấm Execution Accuracy (EX) |

## Cách chấm (EX)

- Chạy SQL của mô hình và SQL chuẩn, so **kết quả** (không so chữ), không xét thứ tự dòng, cho phép thừa cột.
- Số so với sai số tương đối 1e-4; số đo (diện tích, chiều dài) 1%.
- Câu tìm đường: độ dài lệch ≤ 10%, hoặc trùng ≥ 80% tên đường.
- Câu "nhất / top k" phải trả mọi nơi đồng hạng; câu "nơi nào" chỉ cần khớp cột tên.
- Câu liệt kê địa điểm: mỗi địa điểm một dòng (hai nơi trùng tên cách nhau > 200 m là hai dòng).

## Chạy

Chạy trong thư mục `benchmark_prep`, `<dsn>` là chuỗi kết nối, vd `"host=localhost dbname=hanoi_osm user=postgres password=..."`.

```bash
# 1. (tuỳ chọn) sinh lại bộ câu -> output/bench_v01.jsonl
python gen_v01.py "<dsn>"

# 2. cho LLM sinh SQL -> output/preds_<model>_v01.jsonl (thêm --grounded -> ..._v01_kg.jsonl)
python gen_pred.py <model> --env .env.ncpt --tag _v01 --workers 6
python gen_pred.py <model> --env .env.ncpt --tag _v01 --workers 6 --grounded

# 3. chấm -> output/eval_<model>_v01.{jsonl,md}
python eval_bench.py "<dsn>" output/preds_<model>_v01.jsonl
```

File `--env` (vd `.env.ncpt`, không đưa lên git) chứa:

```env
LLM_BASE_URL=<địa chỉ máy chủ tương thích OpenAI, dạng .../v1>
LLM_API_KEY=<khoá>
```

`gen_pred.py` chạy lại sẽ bỏ qua câu đã có kết quả và thử lại câu bị lỗi. Để chạy SpatialRepair trên SQL vừa sinh,
xem `../spatialrepair_hn/README.md`.

Các file kết quả (`preds_*`, `eval_*`, `repair_*`, `mutants_*`) không kèm trong repo.
