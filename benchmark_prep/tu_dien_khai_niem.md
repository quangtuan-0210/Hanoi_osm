# Từ điển khái niệm: từ tiếng Việt → bảng / cột / giá trị trong `hanoi_osm`

Bản v1. Mọi con số lấy từ CSDL sau migration.
Mục đích: khi viết câu hỏi và SQL chuẩn cho benchmark, **một khái niệm luôn ứng với đúng một cách viết SQL**,
để SQL chuẩn không mâu thuẫn nhau và SpatialRepair có luật để kiểm tra.


---

## 1. Hành chính

| Từ trong câu hỏi | Bảng | Điều kiện | Ghi chú |
|---|---|---|---|
| Hà Nội, thành phố, toàn thành phố | `adm_tinh` | (1 dòng duy nhất, `code='01'`) | ✅ Thường không cần lọc gì; dùng khi cần ranh giới thành phố |
| phường | `adm_ward` | `type = 'Phường'` | ✅ 51 phường |
| xã | `adm_ward` | `type = 'Xã'` | ✅ 70 xã |
| đơn vị hành chính, phường/xã, khu vực hành chính | `adm_ward` | (không lọc `type`) | ✅ 121 đơn vị |
| "phường Bạch Mai", "xã Phú Nghĩa" | `adm_ward` | `name = 'Phường Bạch Mai'` | ✅ Tên trong CSDL **có tiền tố** "Phường "/"Xã " |
| quận, huyện, thị xã | — | — | ⚠️ **Không có** trong CSDL (đã sáp nhập 2 cấp). Không đặt câu hỏi về quận/huyện ✅ |

"Ở trong phường X" = `ST_Within(obj.geom, w.geom)` (hoặc `ST_Intersects` với đường/sông, vì chúng có thể vắt qua ranh giới).
✅ Luôn tính bằng hình học, không dùng cột `water_body.ward_id` (thiếu ~28%).

## 2. Địa điểm (POI) và công trình

Có **hai nguồn**: `poi` (điểm, 11.867 dòng, 10 loại) và `building` (đa giác nhà, 221.245 dòng, có cả `type` và `amenity`).
Hai nguồn **trùng nhau một phần**: ví dụ 134 điểm trường học trong `poi` nằm đè lên một toà nhà `building.type='school'`.

### 2a. Loại chỉ có trong `poi` (dùng `poi`, ✅)

| Từ | Điều kiện | Số dòng |
|---|---|---|
| điểm dừng xe buýt, trạm xe buýt | `poi.type='bus_stop'` | 4.993 |
| bến xe (khách) | `poi.type='bus_station'` | 28 |
| nhà ga, ga tàu | `poi.type='station'` | 42 — ⚠️ tên **không có chữ "Ga"** (ga Hà Nội là `name='Hà Nội'`); `'Ga Hà Nội'` là điểm dừng xe buýt |
| nhà hàng, quán ăn | `poi.type='restaurant'` | 1.991 |
| cây ATM | `poi.type='atm'` | 1.442 |
| ngân hàng, chi nhánh ngân hàng | `poi.type='bank'` | 569 |
| chợ | `poi.type='marketplace'` | 227 |

### 2b. Loại có ở **cả hai** bảng

| Từ | `poi` | `building` |
|---|---|---|
| trường học | `type='school'` 1.686 | `type='school'` 1.954 (120 có tên) |
| bệnh viện | `type='hospital'` 226 | `type='hospital'` 667 (160 có tên) |
| khách sạn | `type='hotel'` 663 | `type='hotel'` 80 |

Ví dụ lệch: "Bệnh viện Bạch Mai" có trong `poi` nhưng không có toà nhà nào trong `building` mang tên đó.
Không gộp được hai bảng để đếm: một trường có thể gồm nhiều toà nhà (1.820 toà `school` không đè lên điểm `poi` nào), nên đếm `building` là đếm **toà nhà**, không phải đếm **trường**.
→ ✅ Chốt: **đếm / tìm theo tên / khoảng cách → dùng `poi`**; chỉ dùng `building` khi câu hỏi nói rõ về **toà nhà** ("toà nhà bệnh viện", "diện tích khuôn viên").

### 2c. Loại chỉ có trong `building`

| Từ | Điều kiện | Số dòng |
|---|---|---|
| trường đại học | `building.type='university'` | 590 |
| trường cao đẳng | `building.type='college'` | 153 |
| trường mầm non, nhà trẻ | `building.type='kindergarten'` (+ `amenity='kindergarten'` 24) | 313 |
| chùa, đền, đình (công trình thờ tự) | `building.type='temple' OR building.amenity='place_of_worship'` ✅ | 373 / 371 |
| chung cư | `building.type='apartments'` | 2.340 |
| nhà ở, nhà dân | `building.type IN ('house','detached','residential','terrace')` ✅ | |
| ký túc xá | `building.type='dormitory'` | 164 |
| nhà máy, nhà xưởng | `building.type='industrial'` | 469 |
| kho | `building.type='warehouse'` | 181 |
| công an, đồn công an | `building.amenity='police'` | 113 |
| uỷ ban, trụ sở UBND | `building.amenity='townhall' OR building.type='government'` ✅ | 113 |
| nhà văn hoá | `building.amenity='community_centre'` | 205 |
| phòng khám | `building.amenity='clinic'` | 53 |
| hiệu thuốc, nhà thuốc | `building.amenity='pharmacy'` | 25 ⚠️ rất ít (OSM thường vẽ hiệu thuốc là điểm, không phải toà nhà) → không hỏi đếm toàn thành phố |
| quán cà phê | `building.amenity='cafe'` | 85 ⚠️ rất ít, cùng lý do |
| cây xăng | `building.amenity='fuel'` | 91 |
| bưu điện | `building.amenity='post_office'` | 36 |
| thư viện | `building.amenity='library'` | 34 |
| toà án | `building.amenity='courthouse'` | 26 |

⚠️ 196.949 toà nhà có `type='yes'` (không rõ loại). Câu "có bao nhiêu toà nhà" = đếm **tất cả**, không lọc `type`.

## 3. Giao thông (`traffic`)

| Từ | Điều kiện |
|---|---|
| đường, đường bộ, tuyến đường | `type='highway'` (230.445) ✅ — **không** gồm đường sắt |
| đường sắt | `type='railway'` (593) |
| đường cao tốc | `subtype='motorway'` (+ `motorway_link`) |
| quốc lộ / đường trục chính | `subtype='trunk'` ✅ |
| đường chính | `subtype IN ('primary','secondary')` ✅ |
| ngõ, ngách, hẻm | `subtype IN ('residential','service')` ✅ |
| đường đi bộ | `subtype IN ('footway','path','steps')` |
| cầu | `is_bridge = true` (4.714 đoạn) ✅ |
| hầm, hầm chui | `is_tunnel = true` (556 đoạn) ✅ |
| đường một chiều | `oneway = true` (12.598 đoạn) ✅ |
| đường trải nhựa | `surface='asphalt'` ⚠️ 193.131 đoạn NULL, chỉ hỏi kiểu "trong số đoạn có thông tin…" |

⚠️ **Một con đường = nhiều đoạn.** "Đường Giải Phóng" có 93 đoạn; cộng thêm hàng chục "Ngõ … Đường Giải Phóng".
→ "đường Giải Phóng" = `name = 'Đường Giải Phóng'` (khớp **chính xác**, không dùng `ILIKE '%Giải Phóng%'`).
→ "chiều dài đường X" = `SUM(ST_Length(geom::geography))` trên mọi đoạn cùng tên.
→ "có bao nhiêu con đường" = `COUNT(DISTINCT name)`, **không** phải `COUNT(*)` ✅.

**Tìm đường (pgRouting):** dùng `traffic` với `cost`/`reverse_cost` (đơn vị mét), `directed := true`. ✅ Đồ thị chỉ gồm `type='highway' AND subtype NOT IN ('footway','path','steps')`. ✅ Điểm đầu/cuối gắn vào **đoạn đường gần nhất** trong đồ thị đó (`ORDER BY t.geom <-> điểm LIMIT 1`, lấy `t.source`), không gắn vào đỉnh gần nhất (dễ rơi vào lối đi bộ cô lập). Cần chạy migration 002 trước.
Đoạn một chiều có `reverse_cost < 0` → pgRouting tự chặn chiều ngược khi `directed := true`.

## 4. Mặt nước (`water_body`)

| Từ | Điều kiện | Ghi chú |
|---|---|---|
| hồ | `type IN ('lake','reservoir')` ✅ | `lake` 989, `reservoir` 113 |
| ao | `type='pond'` | 2.409 |
| sông | `type='river'` | 285 dạng đường + 81 dạng đa giác |
| kênh, mương | `type IN ('canal','ditch','drain')` ✅ | |
| suối | `type='stream'` | |

⚠️ `type='water'` (3.027) là mặt nước **không rõ loại**, phần lớn không tên.
⚠️ Sông Hồng chỉ có **dạng đường** (15 dòng `river` + 3 dòng bị gắn nhầm `drain`) → **không hỏi diện tích sông**, chỉ hỏi chiều dài hoặc khoảng cách.
⚠️ "Hồ Tây" và "Hồ Tây Mỗ" là hai hồ khác nhau → khớp tên **chính xác**.
✅ "Diện tích hồ" dùng `ST_Area(geom::geography)`, không dùng cột `area_m2`.

## 5. Sử dụng đất (`landuse_area`)

| Từ | `type` |
|---|---|
| khu dân cư | `residential` |
| đất nông nghiệp, ruộng | `farmland` |
| rừng | `forest` |
| khu thương mại | `commercial` |
| công viên | `park` (667, 234 có tên) |
| nghĩa trang | `cemetery` |
| khu công nghiệp | `industrial` |
| vườn, đất trồng trọt nhỏ | `allotments` |
| bãi cỏ | `meadow` |

## 6. Quan hệ không gian

| Cụm từ | SQL | Ghi chú |
|---|---|---|
| trong, thuộc, nằm ở | `ST_Within(a, b)` (điểm/đa giác) · `ST_Intersects` (đường) | |
| giáp, tiếp giáp (2 phường) | `a.id <> b.id AND ST_Intersects(a.geom, b.geom)` | ✅ Không dùng `ST_Touches`: ranh giới phường bị chồng lấn (66 cặp) nên `ST_Touches` bỏ sót |
| đi qua, cắt qua | `ST_Intersects(line, poly)` | |
| gần, gần nhất | `ORDER BY a.geom <-> b.geom LIMIT k` | ✅ dùng toán tử `<->` để tận dụng GiST |
| trong vòng X m / km | `ST_DWithin(a::geography, b::geography, X)` | ✅ **luôn ép `::geography`** để đơn vị là mét (SRID 4326 tính bằng độ) |
| khoảng cách | `ST_Distance(a::geography, b::geography)` | đơn vị mét |
| diện tích | `ST_Area(geom::geography)` | m²; đổi km² chia 1e6 |
| chiều dài | `ST_Length(geom::geography)` | m |
| đường đi ngắn nhất | `pgr_dijkstra` trên `traffic` | xem mục 3 |

✅ **Chỉ dùng 7 bảng đã thiết kế:** `adm_tinh`, `adm_ward`, `poi`, `building`, `traffic`, `water_body`, `landuse_area` (tất cả SRID 4326). **Không** lấy dữ liệu từ các bảng `planet_osm_*`. Bảng `traffic_vertices_pgr` chỉ là bảng phụ của pgRouting.

## 7. Từ chỉ số lượng và xếp hạng

| Cụm từ | SQL |
|---|---|
| bao nhiêu, số lượng | `COUNT(*)` (hoặc `COUNT(DISTINCT …)` nếu có JOIN dễ đếm trùng) |
| nhiều nhất, ít nhất | `WHERE n = (SELECT MAX/MIN(n) …)` — trả mọi dòng đồng hạng ✅ |
| top 5, 5 … lớn nhất | `RANK() OVER (ORDER BY … DESC) <= 5` (giữ đồng hạng ở vị trí thứ 5) ✅ |
| trung bình | `AVG(…)` |
| tổng | `SUM(…)` |

## 8. Tên địa danh và biến thể

- Tên trong CSDL có biến thể hoa/thường và dấu: `BIDV` (202) / `Bidv` (1); `Toà A` / `Tòa A`; một ít tên không chuẩn Unicode NFC (poi 15, traffic 12).
- **Không thể bỏ dấu khi so khớp:** `Đường Láng` (59) và `Đường làng` (2) là hai thứ khác nhau; `Đường Yên Phụ` / `Đường Yên Phú`.
- Đề xuất ✅: SQL chuẩn dùng **tên chính xác như trong CSDL** (`name = '…'`); câu hỏi tiếng Việt được phép viết tự nhiên hơn ("phố Yên Phụ", "đường Láng"), và đó là việc của mô hình phải ánh xạ đúng.
- Tên chung kiểu ngân hàng ("BIDV", "Vietcombank") ứng với hàng trăm điểm → câu hỏi phải dạng đếm / gần nhất, không hỏi "BIDV ở đâu".

---

## 8b. Quy ước kết quả (benchmark v0)

- Câu **liệt kê / gần nhất** chỉ trả địa điểm **có tên** (`name IS NOT NULL`), không tính chính địa điểm được hỏi.
- "k … gần nhất": `RANK() OVER (ORDER BY khoảng_cách) <= k` (giữ đồng hạng).
- "Đường ngắn nhất đi qua những con đường nào": các đường **có tên**, đi trên đó ≥ 200 m, theo thứ tự đi.
- **Chấm điểm:** số đo (diện tích, chiều dài, tỷ lệ) cho sai số tương đối 1%; tìm đường: độ dài ±10% **và** trùng ≥ 80% các đoạn đường của lộ trình chuẩn.

## 9. Quyết định đã chốt (27/11/2026)

1. **Trường học / bệnh viện / khách sạn:** dùng `poi`; `building` chỉ khi hỏi về toà nhà (xem 2b).
2. **Quận/huyện:** loại khỏi benchmark (Hà Nội hiện chỉ còn 2 cấp: thành phố → phường/xã).
3. **Thuộc phường nào:** luôn tính bằng hình học (`ST_Within`/`ST_Intersects`), không dùng `water_body.ward_id`.
4. **"Hồ"** = `type IN ('lake','reservoir')`, không tính `water`.
5. **"Kênh/mương"** = gộp `type IN ('canal','ditch','drain')`.
6. **"Đường chính", "quốc lộ", "ngõ":** chọn theo `subtype`.
   - đường cao tốc = `motorway`, `motorway_link`
   - quốc lộ / trục chính = `trunk`
   - đường chính = `primary`, `secondary`
   - ngõ, ngách = `residential`, `service`
7. **"Có bao nhiêu con đường"** = `COUNT(DISTINCT name)`, bỏ đoạn không tên.
8. **Chùa/đền/công trình thờ tự** = `building.type='temple' OR building.amenity='place_of_worship'`.
9. **Diện tích / chiều dài** = `ST_Area/ST_Length(geom::geography)`, không dùng cột `area_m2`, `length_m`.
10. **Đồng hạng:** SQL chuẩn **trả về mọi dòng bằng nhau**, không dùng `LIMIT 1` (tránh kết quả ngẫu nhiên).
    - Mẫu: `WITH c AS (…) SELECT * FROM c WHERE n = (SELECT MAX(n) FROM c)`; top-k dùng `RANK() … WHERE rk <= k`.
    - Ví dụ thật: Phường Yên Hòa và Phường Từ Liêm cùng 29 trường học → câu "thứ hai" trả cả 2.
11. **Nhà dân** = `building.type IN ('house','detached','residential','terrace')`; **uỷ ban** = `amenity='townhall' OR type='government'`.
