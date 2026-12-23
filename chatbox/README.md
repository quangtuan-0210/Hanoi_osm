# Chatbox — Hỏi đáp không gian & tìm đường Hà Nội

Ứng dụng web cho phép hỏi bằng tiếng Việt về bản đồ Hà Nội. LLM dịch câu hỏi sang SQL không gian (PostGIS / pgRouting),
chạy trên CSDL `hanoi_osm`, rồi trả lời bằng lời và vẽ kết quả lên bản đồ.

## Tính năng

- **Text-to-Spatial-SQL:** câu hỏi tiếng Việt → truy vấn PostGIS (khoảng cách, giao cắt, chứa, vùng đệm, thống kê nhiều bảng).
- **Hỏi nối tiếp:** nhớ ngữ cảnh các lượt trước (vd *"Có bao nhiêu trường ở Yên Hòa?"* → *"Các trường nào?"*).
- **Tìm đường (pgRouting):** Dijkstra có hướng, không đi ngược đường một chiều, không đi vào đường sắt / lối đi bộ;
  chấm 2 điểm A–B trên bản đồ để tìm đường.
- **Bản đồ tương tác:** vẽ điểm, đường, vùng kèm thông tin thuộc tính (Leaflet).
- **So sánh trước / sau SpatialRepair:** câu trả lời luôn dùng **nguyên SQL của LLM**. Dưới mỗi câu trả lời (kể cả khi SQL
  chạy lỗi) có nút **"Kiểm tra bằng SpatialRepair"**: chatbox gọi dịch vụ riêng **SpatialRepair-HN API**
  (`spatialrepair_hn/api.py`, cổng 8001) qua HTTP. Nếu có sửa, giao diện hiện mã lỗi, kết quả hai bên (dòng chỉ có trước
  sửa gạch đỏ, dòng chỉ có sau sửa tô xanh), câu trả lời mới, nút đổi bản đồ **Trước sửa / Sau sửa** và **So sánh SQL**
  (phần bị bỏ / thêm được tô màu). Câu hỏi nối tiếp sau đó dùng SQL đã sửa.
- **Gợi ý KG (tuỳ chọn):** ô "Gửi kèm gợi ý KG cho LLM (Bước 1)" dưới khung nhập; bật thì chatbox gọi `/hints` trước khi
  LLM viết SQL. Mặc định theo `USE_KG_HINTS` trong `.env`.

```text
câu hỏi → [POST /hints] → LLM viết SQL → chạy SQL → LLM trả lời
                                   └─ bấm nút → POST /repair → chạy SQL đã sửa → so sánh trước / sau
                (/hints, /repair: SpatialRepair-HN API, dịch vụ riêng)
```

## Công nghệ

| Thành phần | Công nghệ | Vai trò |
| :--- | :--- | :--- |
| Backend | Python, FastAPI, Uvicorn | API `/api/ask`, điều phối |
| CSDL | PostgreSQL + PostGIS + pgRouting | Dữ liệu không gian, đồ thị đường |
| LLM | OpenAI API client, máy chủ tương thích OpenAI (Qwen) | Dịch câu hỏi sang SQL, tóm tắt kết quả |
| Frontend | HTML, Tailwind CSS, Leaflet.js | Giao diện chat + bản đồ |

## Cấu trúc

```text
chatbox/
├── app.py          # máy chủ FastAPI, phục vụ API và giao diện
├── config.py       # đọc cấu hình từ ../.env
├── database.py     # kết nối PostgreSQL, chạy SQL, đổi hình học sang GeoJSON
├── llm.py          # prompt Text-to-SQL, ngữ cảnh hội thoại, sinh câu trả lời
├── spatial_layer.py# client HTTP gọi SpatialRepair-HN API (/hints, /repair)
├── run_app.bat     # khởi động nhanh trên Windows
└── static/         # giao diện web (index.html, logo, icon)
```

## Cài đặt và chạy

1. Chuẩn bị CSDL `hanoi_osm` (xem README ở thư mục gốc).
2. Cài thư viện ở thư mục gốc dự án:
   ```bash
   python -m venv venv
   .\venv\Scripts\activate
   pip install -r requirements.txt
   ```
3. Tạo file `.env` ở **thư mục gốc** dự án (không đưa lên git), chép từ `.env.example`:
   ```env
   DB_HOST=localhost
   DB_PORT=5432
   DB_NAME=hanoi_osm
   DB_USER=postgres
   DB_PASSWORD=<mật khẩu>
   LLM_BASE_URL=<địa chỉ máy chủ LLM, dạng .../v1>
   LLM_API_KEY=<khoá>
   LLM_MODEL=<tên mô hình>
   SR_API_URL=http://localhost:8001   # địa chỉ SpatialRepair-HN API
   USE_KG_HINTS=0                     # 1 = ô "Gửi kèm gợi ý KG" được tích sẵn
   USE_SPATIALREPAIR=1                # 0 để tắt nút kiểm tra bằng SpatialRepair
   ```
4. Chạy cả hai bằng `python run.py` ở thư mục gốc, hoặc chạy SpatialRepair-HN API trước (cửa sổ thứ nhất), rồi
   chatbox (cửa sổ thứ hai):
   ```bash
   python -m uvicorn spatialrepair_hn.api:app --port 8001     # ở thư mục gốc
   cd chatbox && python app.py
   ```
   Mở trình duyệt tại **http://localhost:8000**.
