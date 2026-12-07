# Chatbox — Hỏi đáp không gian & tìm đường Hà Nội

Ứng dụng web cho phép hỏi bằng tiếng Việt về bản đồ Hà Nội. LLM dịch câu hỏi sang SQL không gian (PostGIS / pgRouting),
chạy trên CSDL `hanoi_osm`, rồi trả lời bằng lời và vẽ kết quả lên bản đồ.

## Tính năng

- **Text-to-Spatial-SQL:** câu hỏi tiếng Việt → truy vấn PostGIS (khoảng cách, giao cắt, chứa, vùng đệm, thống kê nhiều bảng).
- **Hỏi nối tiếp:** nhớ ngữ cảnh các lượt trước (vd *"Có bao nhiêu trường ở Yên Hòa?"* → *"Các trường nào?"*).
- **Tìm đường (pgRouting):** Dijkstra có hướng, không đi ngược đường một chiều, không đi vào đường sắt / lối đi bộ;
  chấm 2 điểm A–B trên bản đồ để tìm đường.
- **Bản đồ tương tác:** vẽ điểm, đường, vùng kèm thông tin thuộc tính (Leaflet).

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
3. Tạo file `.env` ở **thư mục gốc** dự án (không đưa lên git):
   ```env
   DB_HOST=localhost
   DB_PORT=5432
   DB_NAME=hanoi_osm
   DB_USER=postgres
   DB_PASSWORD=<mật khẩu>
   LLM_BASE_URL=<địa chỉ máy chủ LLM, dạng .../v1>
   LLM_API_KEY=<khoá>
   LLM_MODEL=<tên mô hình>
   ```
4. Chạy:
   ```bash
   cd chatbox
   python app.py
   ```
   hoặc nhấp đúp `chatbox\run_app.bat`. Mở trình duyệt tại **http://localhost:8000**.
