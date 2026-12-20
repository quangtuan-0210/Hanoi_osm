# SpatialRepair-HN

Bản SpatialRepair cho CSDL `hanoi_osm` (PostgreSQL + PostGIS + pgRouting). Cùng thiết kế với SpatialRepair trên FloodSQL:
**KG → phát hiện lỗi → sửa cục bộ trên AST → tìm kiếm chùm → kiểm chứng bằng cách chạy thử → không đạt thì từ chối**. Không gọi LLM.

## Thành phần

| File | Vai trò |
|---|---|
| `kg.py` | Dựng KG **duy nhất** từ CSDL: 7 bảng, cột, vai trò (hình học / tên / khoá / phân loại), kiểu hình học và SRID, miền giá trị của các cột phân loại, chỉ mục tên địa danh, số cặp phường chồng lấn, từ điển khái niệm, bí danh địa danh, luật hàm, quy tắc tìm đường. Không dùng SQL chuẩn của benchmark. |
| `kg_hanoi.json` | KG đã dựng, dùng chung cho cả hai phương pháp |
| `grounding.py` | Phương pháp 1 (Grounded generation): tra KG, viết gợi ý riêng cho từng câu hỏi trước khi LLM sinh SQL |
| `rules.py` | 16 loại lỗi (nhóm S, R, K, Q, G, T), mỗi loại có hàm phát hiện và hàm sửa; T2 phát hiện từ thông báo lỗi của PostgreSQL |
| `engine.py` | Vòng sửa: tìm kiếm chùm (rộng 4, tối đa 4 vòng), kiểm chứng trên PostgreSQL, từ chối nếu không đạt |
| `mutate.py` | Gài lỗi vào SQL chuẩn để tạo kho SQL lỗi có nhãn |
| `experiments.py` | Chạy thực nghiệm |
| `api.py` | Dịch vụ REST (FastAPI): `/hints`, `/repair`, `/health`; chatbox gọi qua HTTP |

## Một KG, hai cách dùng

| Phần trong `kg_hanoi.json` | Phương pháp 1: gợi ý cho LLM (trước khi sinh) | Phương pháp 2: SpatialRepair (sau khi sinh) |
|---|---|---|
| Từ điển khái niệm (`CONCEPTS` trong `kg.py`, theo `tu_dien_khai_niem.md`) | `lexicon`: cụm từ → câu gợi ý | `concepts`: cụm từ → bảng / cột / giá trị để kiểm tra (K2) |
| Địa danh | `entity_index` + `entity_aliases` (Hồ Gươm → Hồ Hoàn Kiếm) | `names`: kiểm tra tên có thật, đúng bảng (K1, K3, K5) |
| Luật hàm | `function_hints`: viết thành lời | `metric_funcs`, `directional`, `routing`, `rules`: kiểm tra (S1–S3, R1–R2) |
| Schema | (đã có trong prompt) | `tables`, `aliases`, `forbidden_tables` (G, K1) |

Từ điển khái niệm chỉ viết **một lần** trong `kg.py`; mỗi khái niệm có phần gợi ý và (nếu có) phần kiểm tra.
Phần kiểm tra dùng mẫu chặt hơn để tránh báo oan, vd "hồ" đứng trước tên riêng ("Hồ Tây") là tên hồ, không phải khái niệm.

## Bảng lỗi

| Nhóm | Mã | Lỗi | Phát hiện dựa vào |
|---|---|---|---|
| S – không gian | S1 | Thiếu `::geography` trong hàm đo (ra độ thay vì mét) | KG: SRID 4326, đơn vị độ |
| | S2 | `ST_Touches` để tìm phường giáp nhau | KG: 66 cặp phường chồng lấn → phải dùng `ST_Intersects` |
| | S3 | Đảo đối số `ST_Within` (vùng nằm trong điểm) | KG: kiểu hình học |
| R – tìm đường | R1 | Tìm đường vô hướng | KG: quy tắc tìm đường |
| | R2 | Đồ thị tìm đường có đường sắt / lối đi bộ | KG: quy tắc tìm đường |
| K – dữ liệu, khái niệm | K1 | Giá trị phân loại không có trong dữ liệu (`'hospitals'`) | KG: miền giá trị |
| | K2 | Khái niệm sai bảng / sai tập giá trị; tra tên địa danh nhầm bảng | KG: từ điển khái niệm + chỉ mục tên |
| | K3 | `ILIKE '%Hồ Tây%'` trùng nhiều nơi | KG: chỉ mục tên |
| | K4 | Đếm đoạn thay vì đếm con đường | câu hỏi "bao nhiêu con đường / cây cầu" |
| | K5* | Tên địa danh thiếu tiền tố (`'Liên Minh'` thay vì `'Xã Liên Minh'`) | KG: chỉ mục tên |
| Q – hiểu sai ý câu hỏi | Q1 | `ORDER BY … LIMIT k` làm mất đồng hạng | câu hỏi "nhất / top k" |
| | Q2 | Sai đơn vị: m/km, m²/km², bán kính "2 km" viết thành 2 | câu hỏi + hàm đo |
| | Q3 | `JOIN` thường làm mất phường có 0 khi hỏi "ít nhất" / "trung bình mỗi phường" | câu hỏi + cấu trúc truy vấn |
| G – schema | G | Bảng / cột không tồn tại (`adm_hanoi`, `geometry`, `pois`) | KG: schema + tên cũ |
| T – kiểu dữ liệu | T1* | `ROUND(double precision, n)` không có trong PostgreSQL, phải ép `::numeric` | AST: kiểu trả về của hàm đo |
| | T2* | Cột không gộp, không có trong `GROUP BY` (chỉ lộ ra khi chạy) | Thông báo lỗi của PostgreSQL; chỉ bật khi SQL gốc chạy lỗi, mỗi ứng viên cũng được chạy |

\* K5, T1 và T2 được bổ sung **sau** khi phân tích lỗi thật của mô hình `sgl/qwen38-flash-next` trên benchmark; cần kiểm chứng lại trên mô hình khác.

## Lỗi chỉ lộ ra khi chạy (T2)

Giống S7 bên SpatialRepair-FloodSQL: nếu SQL gốc chạy lỗi trên PostgreSQL, thông báo lỗi được đổi thành mã lỗi
(`check_runtime` trong `rules.py`), và mỗi ứng viên trong tìm kiếm chùm cũng được chạy để lấy lỗi mới. Nhờ vậy câu có
hai lỗi nối nhau (vd `ROUND(double)` rồi đến thiếu `GROUP BY`) được sửa cả hai. SQL gốc chạy được thì không có bước này,
nên hành vi trên SQL đúng không đổi. Kho SQL lỗi có 60 đột biến T2 (bỏ một cột khỏi `GROUP BY`).

## Chạy

Cần `sqlglot` và `psycopg2-binary` (có trong `requirements.txt` ở thư mục gốc). Chạy từ **thư mục gốc** dự án:

```
python -m spatialrepair_hn.experiments kg      "host=localhost dbname=hanoi_osm user=postgres password=..."   # dựng kg_hanoi.json (cả hai phương pháp)
python -m spatialrepair_hn.grounding "Hồ nào gần Hồ Gươm nhất?"                          # xem thử gợi ý của phương pháp 1
python -m spatialrepair_hn.experiments mutants "<dsn>"
python -m spatialrepair_hn.experiments run     "<dsn>"                                   # kho SQL lỗi + 400 SQL chuẩn
python -m spatialrepair_hn.experiments run     "<dsn>" benchmark_prep/output/preds_sgl_qwen38-flash-next_v01.jsonl   # sửa SQL của LLM
```

Kết quả ghi vào `benchmark_prep/output/` (`mutants_v01.jsonl`, `repair_mut_v01.md`, `repair_<model>.md`); các file này không kèm trong repo.
`kg_hanoi.json` có sẵn trong repo nên `grounding` và bộ sửa chạy được mà không cần dựng lại KG; chỉ bước chạy thử và chấm cần CSDL.

## Chạy thành dịch vụ (API)

```
python -m uvicorn spatialrepair_hn.api:app --host 0.0.0.0 --port 8001
```

Tài liệu tự sinh ở `http://localhost:8001/docs`. CSDL để chạy thử bản sửa đọc từ `.env` ở thư mục gốc
(`SR_DB_*`, không có thì `DB_*`), kết nối chỉ đọc.

| Đường dẫn | Vào | Ra |
|---|---|---|
| `GET /health` | — | KG đã nạp, kết nối CSDL được không |
| `POST /hints` | `{"question": "...", "context": ["câu trước", ...]}` | `{"hints": [...]}` |
| `POST /repair` | `{"sql": "...", "question": "..."}` | `{"sql_out", "changed", "abstained", "reason", "found", "edits", "edits_vi", "latency_s"}` |

Ví dụ: `ILIKE '%hai bà trưng%'` cho câu "Những phường/xã nào có Phố Hai Bà Trưng chạy qua?" khớp cả "Đường Hai Bà Trưng"
ở xã khác (4 phường/xã); `/repair` trả về `t.name = 'Phố Hai Bà Trưng'` với `edits = ["K3"]` (2 phường).

## Lưu ý khi đọc kết quả

Bộ gài lỗi và bộ phát hiện do cùng một người thiết kế theo cùng bảng lỗi, nên điểm trên kho SQL lỗi là **cận trên**
(giống RQ3 bên FloodSQL). Thước đo thực tế là sửa SQL do LLM sinh ra trên 400 câu.

Luật hàm của Bước 1 (`function_hints`) từng khớp từ khoá có phân biệt hoa/thường, nên câu bắt đầu bằng chữ hoa
("Những … nào", "Trong phường …", "Đi từ …") không nhận gợi ý. Đã sửa trong `grounding.py` (khớp không phân biệt hoa/thường);
105/400 câu benchmark nhận gợi ý khác. Số liệu "+KG" đã công bố được đo bằng bản cũ.
