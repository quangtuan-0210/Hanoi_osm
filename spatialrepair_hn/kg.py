"""Đồ thị tri thức (KG) DUY NHẤT cho CSDL hanoi_osm. Một file kg_hanoi.json, hai cách dùng:

  - Phương pháp 1, Grounded generation (grounding.py): tra KG để viết GỢI Ý cho LLM TRƯỚC khi sinh SQL
      dùng các phần: lexicon, entity_index + entity_aliases, function_hints
  - Phương pháp 2, SpatialRepair-HN (rules.py / engine.py): tra KG để KIỂM TRA SQL SAU khi sinh
      dùng các phần: tables, names, concepts, aliases, metric_funcs, directional, routing, forbidden_tables, facts, rules

Nguồn dựng: danh mục CSDL (bảng, cột, kiểu hình học, SRID) + dữ liệu thật (miền giá trị, chỉ mục tên,
ranh giới chồng lấn) + từ điển khái niệm (viết tay theo benchmark_prep/tu_dien_khai_niem.md)
+ danh mục hàm PostGIS/pgRouting.
KHÔNG dùng SQL chuẩn của benchmark (tránh rò rỉ đáp án).

Dựng:  python -m spatialrepair_hn.kg "<dsn>" [spatialrepair_hn/kg_hanoi.json]
"""
import json
import os

TABLES = ["adm_tinh", "adm_ward", "poi", "building", "traffic", "water_body", "landuse_area"]
AUX_TABLES = ["traffic_vertices_pgr"]          # bảng phụ của pgRouting
CATEGORY_COLS = {("adm_ward", "type"), ("poi", "type"), ("building", "type"), ("building", "amenity"),
                 ("traffic", "type"), ("traffic", "subtype"), ("traffic", "surface"), ("water_body", "type"),
                 ("landuse_area", "type")}
NAME_TABLES = ["adm_ward", "poi", "water_body", "landuse_area", "traffic", "building"]
KG_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "kg_hanoi.json")

# Tên cũ / tên sai hay gặp -> tên đúng (lịch sử schema: migration 001 bỏ adm_hanoi, hanoi_id)
ALIASES = {"table": {"adm_hanoi": "adm_tinh"}, "column": {"hanoi_id": "tinh_id", "geometry": "geom", "the_geom": "geom",
                                                          "way": "geom"}}

# Hàm đo của PostGIS: với SRID 4326 phải ép ::geography mới ra mét / m²
METRIC_FUNCS = {"st_dwithin": dict(geom_args=[0, 1], dist_arg=2), "st_distance": dict(geom_args=[0, 1]),
                "st_area": dict(geom_args=[0]), "st_length": dict(geom_args=[0]), "st_perimeter": dict(geom_args=[0])}
# Vị từ có hướng: đối số 1 nằm trong đối số 2
DIRECTIONAL = {"st_within": "inner_first", "st_coveredby": "inner_first", "st_contains": "outer_first", "st_covers": "outer_first"}

# ---------------------------------------------------------------- TỪ ĐIỂN KHÁI NIỆM (một bảng, hai cách dùng)
# Mỗi dòng là MỘT khái niệm trong tu_dien_khai_niem.md:
#   pattern / hint : phương pháp 1 dò cụm từ trong câu hỏi và đưa hint cho LLM
#   check          : phương pháp 2 dùng để kiểm tra SQL (K2: sai bảng / sai tập giá trị); None = không kiểm tra
#                    check có pattern riêng, chặt hơn, để tránh báo oan (vd "hồ" đứng trước tên riêng là tên hồ)
# Cụm dài đứng trước cụm ngắn. Thứ tự check dùng "rule_order" để giữ nguyên hành vi đã đo.
def _c(pattern, hint, check=None, ignore_case=False):
    return dict(pattern=pattern, hint=hint, check=check, ignore_case=ignore_case)


def _k(order, pattern, table, column, values):
    return dict(rule_order=order, pattern=pattern, table=table, column=column, values=values)


CONCEPTS = [
    _c(r"toà nhà trường đại học|tòa nhà trường đại học", "building.type = 'university' (toà nhà, không phải số trường)",
       _k(19, r"toà nhà trường đại học", "building", "type", ["university"])),
    _c(r"trường mầm non|nhà trẻ", "building WHERE type = 'kindergarten' OR amenity = 'kindergarten'"),
    _c(r"trường học|\btrường\b", "poi.type = 'school'", _k(1, r"trường học", "poi", "type", ["school"])),
    _c(r"bệnh viện|\bBV\b|cơ sở y tế", "poi.type = 'hospital'", _k(0, r"bệnh viện", "poi", "type", ["hospital"])),
    _c(r"khách sạn", "poi.type = 'hotel'", _k(2, r"khách sạn", "poi", "type", ["hotel"])),
    _c(r"\bchợ\b", "poi.type = 'marketplace'", _k(3, r"\bchợ\b", "poi", "type", ["marketplace"])),
    _c(r"ngân hàng", "poi.type = 'bank'", _k(4, r"ngân hàng", "poi", "type", ["bank"])),
    _c(r"\bATM\b", "poi.type = 'atm'", _k(5, r"\bATM\b", "poi", "type", ["atm"]), ignore_case=True),
    _c(r"nhà hàng|quán ăn", "poi.type = 'restaurant'", _k(6, r"nhà hàng", "poi", "type", ["restaurant"])),
    _c(r"điểm dừng xe buýt", "poi.type = 'bus_stop'", _k(7, r"điểm dừng xe buýt", "poi", "type", ["bus_stop"])),
    _c(r"bến xe", "poi.type = 'bus_station'", _k(9, r"bến xe", "poi", "type", ["bus_station"])),
    _c(r"nhà ga|ga tàu|\bga\b", "poi.type = 'station' (tên ga trong CSDL KHÔNG có chữ 'Ga', vd ga Hà Nội là name = 'Hà Nội')",
       _k(8, r"nhà ga|ga tàu", "poi", "type", ["station"])),
    _c(r"đồn công an|công an", "building.amenity = 'police'"),
    _c(r"uỷ ban|ủy ban", "building WHERE amenity = 'townhall' OR type = 'government'"),
    _c(r"nhà văn hoá|nhà văn hóa", "building.amenity = 'community_centre'"),
    _c(r"công trình thờ tự|chùa|đền", "building WHERE type = 'temple' OR amenity = 'place_of_worship'"),
    _c(r"chung cư", "building.type = 'apartments'", _k(18, r"toà chung cư|chung cư", "building", "type", ["apartments"])),
    _c(r"phòng khám", "building.amenity = 'clinic'"),
    _c(r"công viên", "landuse_area.type = 'park'", _k(13, r"công viên", "landuse_area", "type", ["park"])),
    _c(r"nghĩa trang", "landuse_area.type = 'cemetery'", _k(14, r"nghĩa trang", "landuse_area", "type", ["cemetery"])),
    _c(r"\brừng\b", "landuse_area.type = 'forest'", _k(15, r"khu rừng|diện tích rừng", "landuse_area", "type", ["forest"])),
    _c(r"khu công nghiệp", "landuse_area.type = 'industrial'", _k(16, r"khu công nghiệp", "landuse_area", "type", ["industrial"])),
    _c(r"khu thương mại", "landuse_area.type = 'commercial'", _k(17, r"khu thương mại", "landuse_area", "type", ["commercial"])),
    _c(r"kênh mương", "water_body.type IN ('canal','ditch','drain')",
       _k(12, r"kênh mương", "water_body", "type", ["canal", "ditch", "drain"])),
    _c(r"(?<![A-ZĐ])\bhồ\b", "\"hồ\" = water_body.type IN ('lake','reservoir')",
       _k(10, r"(?<![A-ZĐ])\bhồ\b(?! [A-ZĐ])", "water_body", "type", ["lake", "reservoir"])),
    _c(r"\bao\b", "\"ao\" = water_body.type = 'pond'", _k(11, r"\bao\b", "water_body", "type", ["pond"])),
    _c(r"\bsông\b|\bSông\b|\bKênh\b", "sông/kênh có tên: water_body.type IN ('river','canal','stream'), một con sông gồm nhiều dòng (gộp bằng ST_Union), phần lớn là đường (LineString)"),
    _c(r"\bphường\b", "adm_ward.type = 'Phường'; tên trong CSDL có tiền tố, vd 'Phường Bạch Mai'"),
    _c(r"\bxã\b", "adm_ward.type = 'Xã'; tên trong CSDL có tiền tố, vd 'Xã Phú Nghĩa'"),
    _c(r"cao tốc", "đường cao tốc: traffic.subtype IN ('motorway','motorway_link')"),
    _c(r"quốc lộ", "quốc lộ: traffic.subtype = 'trunk'"),
    _c(r"đường chính", "đường chính: traffic.subtype IN ('primary','secondary')"),
    _c(r"\bcầu\b", "cầu: traffic.is_bridge = true"),
    _c(r"\bhầm\b", "hầm: traffic.is_tunnel = true"),
    _c(r"một chiều", "đường một chiều: traffic.oneway = true; traffic.cost là chiều dài đoạn (mét)"),
]

# ---------------------------------------------------------------- ĐỊA DANH (phương pháp 1)
# Bí danh thường gặp -> (bảng, tên đúng trong CSDL[, chỉ_khi_đứng_một_mình]). Lưu ý trung thực: soạn cùng lúc với benchmark.
# chỉ_khi_đứng_một_mình = True: bỏ qua khi ngay sau là một tên riêng viết hoa ("bờ hồ Tây" là hồ Tây, không phải Hồ Gươm).
ENTITY_ALIASES = {
    "hồ gươm": ("water_body", "Hồ Hoàn Kiếm"), "bờ hồ": ("water_body", "Hồ Hoàn Kiếm", True),
    "bệnh viện việt đức": ("poi", "Bệnh viện Hữu nghị Việt Đức"), "bệnh viện 108": ("poi", "Bệnh viện Trung ương Quân đội 108"),
    "bệnh viện xanh pôn": ("poi", "Bệnh viện Đa khoa Xanh Pôn"), "bệnh viện đại học y": ("poi", "Bệnh viện Đại học Y Hà Nội"),
    "viện nhi trung ương": ("poi", "Bệnh viện Nhi Trung ương"),
}
# Từ chung, không coi là địa danh dù có đối tượng mang đúng tên đó
ENTITY_STOP = ["hà nội", "phường", "xã", "hồ", "chợ", "cầu", "ga", "trường", "bệnh viện", "đường", "phố"]
# Chỉ mục địa danh (tên, loại) cho phương pháp 1. Đường: chỉ đường bộ (type 'highway').
ENTITY_INDEX_SQL = {
    "poi": "SELECT DISTINCT name, type FROM poi WHERE name IS NOT NULL",
    "water_body": "SELECT DISTINCT name, type FROM water_body WHERE name IS NOT NULL",
    "landuse_area": "SELECT DISTINCT name, type FROM landuse_area WHERE name IS NOT NULL",
    "adm_ward": "SELECT name, type FROM adm_ward",
    "traffic": "SELECT DISTINCT name, NULL FROM traffic WHERE name IS NOT NULL AND type = 'highway'",
}

# ---------------------------------------------------------------- LUẬT HÀM (phương pháp 1 viết thành lời; phương pháp 2 kiểm tra
# bằng metric_funcs / directional / routing / rules). Gợi ý xuất hiện khi câu hỏi khớp mọi mẫu trong "all" và không khớp mẫu nào
# trong "none". "id" để luật khác tham chiếu ("not_hint": không thêm nếu gợi ý đó đã được kích hoạt).
ROUTING_Q = r"(đi|đường|quãng đường).*(từ).*(đến|tới|sang)"
FUNCTION_HINTS = [
    dict(all=[r"cách|gần|bán kính|trong vòng|xa nhất"],
         hint="Khoảng cách tính bằng mét: ST_Distance / ST_DWithin trên ::geography (SRID 4326 là độ). "
              "Khoảng cách tới hồ hay vùng tính tới mép, dùng nguyên hình học của nó."),
    dict(all=[r"diện tích|rộng bao nhiêu|km²|m²|mét vuông|phần trăm|%"],
         hint="Diện tích: ST_Area(geom::geography) ra m²; km² = m² / 1e6. 'Phần nằm trong' = ST_Intersection."),
    dict(all=[r"dài bao nhiêu|chiều dài|bao nhiêu km(?![²2])|mấy km(?![²2])"], none=[r"đi từ|đến|tới|sang"],
         hint="Chiều dài: ST_Length(geom::geography) ra mét; km = / 1000. Một con đường gồm nhiều đoạn cùng tên: cộng tất cả."),
    dict(all=[r"\b(trong|ở|thuộc|nằm)\b", r"(?i)phường|xã"],
         hint="Đối tượng nằm trong phường/xã: ST_Within(obj.geom, ward.geom); đường, sông đi qua: ST_Intersects."),
    dict(all=[r"giáp|chung ranh giới"],
         hint="Phường/xã giáp nhau: ST_Intersects(a.geom, b.geom) AND a.id <> b.id (ranh giới chồng lấn, ST_Touches bỏ sót)."),
    dict(all=[r"(?i)\bnhất\b|\btop\b|nhiều hơn|gần hơn"], none=[ROUTING_Q],
         hint="Câu 'nhất / top k / hơn': trả về mọi kết quả đồng hạng (so với MAX/MIN hoặc RANK), không dùng LIMIT."),
    dict(all=[r"bao nhiêu (con đường|cây cầu|hầm)"],
         hint="Đếm con đường / cây cầu = COUNT(DISTINCT name), không đếm số đoạn."),
    dict(all=[r"liệt kê|những .* nào|gần .* nhất"],
         hint="Danh sách địa điểm chỉ lấy nơi có tên (name IS NOT NULL), không tính chính địa điểm được hỏi."),
    dict(all=[ROUTING_Q],
         hint="Tìm đường: pgr_dijkstra trên traffic; chỉ đường bộ (type 'highway', bỏ subtype 'footway','path','steps'); "
              "cost = chiều dài (mét), reverse_cost = -1 ở đoạn một chiều nên tìm có hướng; "
              "đỉnh là source/target; gắn mỗi địa điểm vào source của đoạn đường bộ gần nhất; với hồ dùng ST_PointOnSurface."),
]

ROUTE_EDGE_SQL = ("SELECT id, source, target, cost, reverse_cost FROM traffic WHERE type = 'highway' "
                  "AND subtype NOT IN ('footway', 'path', 'steps')")


def build(dsn):
    import psycopg2
    con = psycopg2.connect(dsn); con.set_client_encoding("UTF8"); cur = con.cursor()
    q = lambda s: (cur.execute(s), cur.fetchall())[1]
    kg = {"tables": {}, "aliases": ALIASES, "metric_funcs": METRIC_FUNCS, "directional": DIRECTIONAL,
          # phương pháp 2: phần kiểm tra của từ điển khái niệm, giữ thứ tự luật đã đo
          "concepts": [dict(pattern=k["pattern"], table=k["table"], column=k["column"], values=k["values"])
                       for k in sorted((c["check"] for c in CONCEPTS if c["check"]), key=lambda k: k["rule_order"])],
          # phương pháp 1: phần gợi ý của cùng từ điển đó
          "lexicon": [dict(pattern=c["pattern"], hint=c["hint"], ignore_case=c["ignore_case"]) for c in CONCEPTS],
          "entity_aliases": ENTITY_ALIASES, "entity_stop": ENTITY_STOP, "entity_index": {},
          "function_hints": FUNCTION_HINTS,
          "routing": {"edge_sql": ROUTE_EDGE_SQL, "edge_table": "traffic", "vertex_table": "traffic_vertices_pgr",
                      "one_way_marker": "reverse_cost = -1", "directed": True},
          "forbidden_tables": ["planet_osm_point", "planet_osm_line", "planet_osm_polygon", "planet_osm_roads"],
          "names": {}, "facts": {}}
    for t in TABLES + AUX_TABLES:
        cols = q(f"""SELECT a.attname, format_type(a.atttypid, a.atttypmod) FROM pg_attribute a
                     WHERE a.attrelid = '{t}'::regclass AND a.attnum > 0 AND NOT a.attisdropped ORDER BY a.attnum""")
        n = q(f"SELECT COUNT(*) FROM {t}")[0][0]
        tab = {"rows": n, "aux": t in AUX_TABLES, "columns": {}}
        for c, typ in cols:
            info = {"dtype": typ}
            if typ.startswith("geometry"):
                kinds = q(f"SELECT DISTINCT ST_GeometryType({c}) FROM {t} WHERE {c} IS NOT NULL")
                info.update(role="geometry", srid=q(f"SELECT ST_SRID({c}) FROM {t} WHERE {c} IS NOT NULL LIMIT 1")[0][0],
                            kinds=sorted(k[0].replace("ST_", "").upper() for k in kinds), unit="degree")
            elif c == "name":
                info["role"] = "name"
            elif c in ("id", "osm_id") or c.endswith("_id") or c in ("source", "target"):
                info["role"] = "key"
            elif (t, c) in CATEGORY_COLS:
                vals = q(f"SELECT {c}, COUNT(*) FROM {t} WHERE {c} IS NOT NULL GROUP BY 1 ORDER BY 2 DESC LIMIT 300")
                info.update(role="category", values={v: k for v, k in vals})
            else:
                info["role"] = "attribute"
            tab["columns"][c] = info
        kg["tables"][t] = tab
    for t in NAME_TABLES:
        kg["names"][t] = {n: k for n, k in q(f"SELECT name, COUNT(*) FROM {t} WHERE name IS NOT NULL GROUP BY 1")}
    for t, sql in ENTITY_INDEX_SQL.items():
        kg["entity_index"][t] = [[n, k] for n, k in q(sql)]
    kg["facts"]["ward_overlap_pairs"] = q("""SELECT COUNT(*) FROM adm_ward a JOIN adm_ward b
                                             ON a.id < b.id AND ST_Overlaps(a.geom, b.geom)""")[0][0]
    kg["facts"]["ward_touch_pairs"] = q("""SELECT COUNT(*) FROM adm_ward a JOIN adm_ward b
                                           ON a.id < b.id AND ST_Touches(a.geom, b.geom)""")[0][0]
    kg["facts"]["ward_intersect_pairs"] = q("""SELECT COUNT(*) FROM adm_ward a JOIN adm_ward b
                                               ON a.id < b.id AND ST_Intersects(a.geom, b.geom)""")[0][0]
    # luật suy ra từ dữ liệu: ranh giới chồng lấn -> "giáp" phải dùng ST_Intersects
    kg["rules"] = {"adjacency_predicate": "ST_Intersects" if kg["facts"]["ward_overlap_pairs"] > 0 else "ST_Touches"}
    con.close()
    return kg


def load(path=KG_PATH):
    kg = json.load(open(path, encoding="utf-8"))
    kg["_names_lower"] = {t: {n.lower(): n for n in d} for t, d in kg["names"].items()}
    return kg


if __name__ == "__main__":
    import sys
    kg = build(sys.argv[1])
    out = sys.argv[2] if len(sys.argv) > 2 else KG_PATH
    json.dump(kg, open(out, "w", encoding="utf-8"), ensure_ascii=False)
    print({t: len(v["columns"]) for t, v in kg["tables"].items()}, kg["facts"], kg["rules"],
          {t: len(v) for t, v in kg["names"].items()})
