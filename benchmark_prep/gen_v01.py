"""Sinh bộ benchmark Hanoi Text2SpatialSQL v0.1: 400 câu, 100 câu mỗi mức.

Thay đổi so với bản v0 (đã bỏ):
 1. Lọc địa danh "rác": tên phải có dấu tiếng Việt, không chứa số nhà/địa chỉ, không là tên chung chung
    ("Khach San", "Nhà nghỉ"...); hồ phải bắt đầu bằng "Hồ"/"Đầm" (loại "Hố Đống Đa").
 2. Viết rõ câu mơ hồ: "cách bờ hồ", "phần sông nằm trong địa giới Hà Nội", "phần mặt nước nằm trong phường",
    "có tên chứa cụm ...".
 3. Bỏ câu đếm "đoạn đường" (phụ thuộc cách cắt đường của migration 002); thay bằng tổng chiều dài.
 4. Bỏ câu "trung bình mỗi phường" (lệch vì thiếu 5 xã, POI nằm ngoài mọi phường).
 5. Câu tự nhiên hơn: tên gọi đời thường (Hồ Gươm, BV Bạch Mai, ga Hà Nội...), viết thường tiền tố
    ("phường Bạch Mai", "phố Huế"), nhiều cách diễn đạt cho mỗi khuôn.
 6. Thêm câu khó cho mức 1–3: gộp nhóm, phủ định ("không có"), so sánh hai nơi, nhiều điều kiện.
Chỉ dùng 7 bảng đã thiết kế. Chạy: python gen_v01.py "<dsn>"
"""
import json, re, sys, random
from collections import defaultdict, Counter
from decimal import Decimal
import time
import psycopg2

VERSION = "v0.1"
SCHEMA_VERSION = "hanoi_osm_v1 (migration 001+002)"
rnd = random.Random(20261202)
pick = rnd.choice


def lit(s):
    return "'" + s.replace("'", "''") + "'"


# ---------------------------------------------------------------- khái niệm
# (khoá, tên tiếng Việt, bảng, điều kiện, biểu thức hình học 4326, có điểm tên?)
POI = {
    "hospital":   ("bệnh viện", "poi", "type = 'hospital'"),
    "school":     ("trường học", "poi", "type = 'school'"),
    "restaurant": ("nhà hàng", "poi", "type = 'restaurant'"),
    "atm":        ("cây ATM", "poi", "type = 'atm'"),
    "bank":       ("ngân hàng", "poi", "type = 'bank'"),
    "hotel":      ("khách sạn", "poi", "type = 'hotel'"),
    "market":     ("chợ", "poi", "type = 'marketplace'"),
    "bus_stop":   ("điểm dừng xe buýt", "poi", "type = 'bus_stop'"),
    "station":    ("nhà ga", "poi", "type = 'station'"),
    "bus_station":("bến xe khách", "poi", "type = 'bus_station'"),
}
BLD = {
    "police":     ("đồn công an", "building", "amenity = 'police'"),
    "townhall":   ("trụ sở uỷ ban", "building", "(amenity = 'townhall' OR type = 'government')"),
    "community":  ("nhà văn hoá", "building", "amenity = 'community_centre'"),
    "worship":    ("công trình thờ tự", "building", "(type = 'temple' OR amenity = 'place_of_worship')"),
    "apartments": ("toà chung cư", "building", "type = 'apartments'"),
    "kindergarten":("trường mầm non", "building", "(type = 'kindergarten' OR amenity = 'kindergarten')"),
    "uni_bld":    ("toà nhà trường đại học", "building", "type = 'university'"),
    "clinic":     ("phòng khám", "building", "amenity = 'clinic'"),
}
LAND = {
    "park":       ("công viên", "landuse_area", "type = 'park'"),
    "cemetery":   ("nghĩa trang", "landuse_area", "type = 'cemetery'"),
    "forest":     ("khu rừng", "landuse_area", "type = 'forest'"),
    "industrial": ("khu công nghiệp", "landuse_area", "type = 'industrial'"),
    "commercial": ("khu thương mại", "landuse_area", "type = 'commercial'"),
}
WATER = {
    "lake":  ("hồ", "water_body", "type IN ('lake','reservoir')"),
    "pond":  ("ao", "water_body", "type = 'pond'"),
    "canal": ("kênh mương", "water_body", "type IN ('canal','ditch','drain')"),
}
POINTLIKE = {**POI, **BLD}

ROAD_GRAPH = ("SELECT id, source, target, cost, reverse_cost FROM traffic "
              "WHERE type = ''highway'' AND subtype NOT IN (''footway'', ''path'', ''steps'')")
DRIVABLE = "t.type = 'highway' AND t.subtype NOT IN ('footway','path','steps')"

# ---------------------------------------------------------------- CSDL
class DB:
    def __init__(self, dsn):
        self.con = psycopg2.connect(dsn)
        self.con.set_client_encoding("UTF8")
        self.con.autocommit = True
        self.cur = self.con.cursor()
        self.cur.execute("SET statement_timeout = '20s'")

    def rows(self, sql):
        self.cur.execute(sql)
        return self.cur.fetchall()

    def run(self, sql):
        t = time.time()
        try:
            self.cur.execute(sql)
            r = self.cur.fetchall()
            cols = [d[0] for d in self.cur.description]
            return r, cols, None, time.time() - t
        except Exception as e:
            return None, None, str(e).splitlines()[0], time.time() - t


# ---------------------------------------------------------------- thực thể
def load_entities(db):
    E = {}
    E["wards"] = [r[0] for r in db.rows("SELECT name FROM adm_ward ORDER BY name")]
    E["phuong"] = [r[0] for r in db.rows("SELECT name FROM adm_ward WHERE type='Phường' ORDER BY name")]
    # POI có tên duy nhất trong toàn bảng poi (tránh mơ hồ)
    uniq = db.rows("""SELECT name, type, ST_X(geom), ST_Y(geom) FROM poi p WHERE name IS NOT NULL
                      AND (SELECT COUNT(*) FROM poi q WHERE q.name = p.name) = 1
                      AND type IN ('hospital','school','hotel','station','bus_station','marketplace')
                      AND length(name) BETWEEN 8 AND 60 ORDER BY name""")
    E["poi_uniq"] = uniq
    # POI nội thành (khung quanh trung tâm) để hỏi tìm đường
    E["poi_center"] = [u for u in uniq if 105.76 < u[2] < 105.88 and 20.96 < u[3] < 21.08
                       and u[1] in ('hospital', 'station', 'bus_station', 'marketplace', 'hotel')]
    E["lakes"] = [r[0] for r in db.rows("""SELECT name FROM water_body WHERE type IN ('lake','reservoir')
        AND name IS NOT NULL GROUP BY name HAVING COUNT(*) = 1
        AND MAX(ST_Area(geom::geography)) > 30000 ORDER BY name""")]
    E["lakes_center"] = [r[0] for r in db.rows("""SELECT name FROM water_body WHERE type IN ('lake','reservoir')
        AND name IS NOT NULL GROUP BY name HAVING COUNT(*) = 1 AND MAX(ST_Area(geom::geography)) > 30000
        AND ST_X(ST_Centroid(ST_Collect(geom))) BETWEEN 105.78 AND 105.87
        AND ST_Y(ST_Centroid(ST_Collect(geom))) BETWEEN 20.97 AND 21.07 ORDER BY name""")]
    E["parks"] = [r[0] for r in db.rows("""SELECT name FROM landuse_area WHERE type='park' AND name IS NOT NULL
        GROUP BY name HAVING COUNT(*) = 1 AND MAX(ST_Area(geom::geography)) > 20000 ORDER BY name""")]
    E["rivers"] = [r[0] for r in db.rows("""SELECT name FROM water_body WHERE type IN ('river','canal','stream')
        AND name ~ '^(Sông|Kênh) ' AND ST_GeometryType(geom) = 'ST_LineString'
        GROUP BY name HAVING SUM(ST_Length(geom::geography)) > 3000 ORDER BY name""")]
    E["roads"] = [r[0] for r in db.rows("""SELECT name FROM traffic WHERE type='highway'
        AND subtype IN ('trunk','primary','secondary','tertiary') AND name ~ '^(Đường|Phố|Đại lộ|Quốc lộ) '
        GROUP BY name HAVING COUNT(*) >= 6 ORDER BY name""")]
    E["bridges"] = [r[0] for r in db.rows("""SELECT name FROM traffic WHERE is_bridge AND name ~ '^Cầu '
        AND name !~ '(vượt|đi bộ|cạn)' GROUP BY name ORDER BY name""")]
    E["adj"] = defaultdict(list)
    for a, b in db.rows("""SELECT a.name, b.name FROM adm_ward a JOIN adm_ward b ON a.id <> b.id AND ST_Intersects(a.geom, b.geom)"""):
        E["adj"][a].append(b)
    E["river_wards"] = defaultdict(list)
    for rv, w in db.rows("""WITH r AS (SELECT name, ST_Union(geom) AS geom FROM water_body WHERE type IN ('river','canal','stream')
            AND name ~ '^(Sông|Kênh) ' GROUP BY name) SELECT r.name, w.name FROM r JOIN adm_ward w ON ST_Intersects(w.geom, r.geom)"""):
        E["river_wards"][rv].append(w)
    return E


TABLES = ["adm_tinh", "adm_ward", "poi", "building", "traffic", "water_body", "landuse_area"]  # chỉ 7 bảng đã thiết kế
def meta(sql):
    tabs = sorted({t for t in TABLES if re.search(rf"\b{t}\b", sql)})
    ops = sorted(set(re.findall(r"\b(ST_\w+|pgr_\w+)", sql)) | ({"<->"} if "<->" in sql else set()))
    return tabs, ops



VI = re.compile(r"[àáảãạăằắẳẵặâầấẩẫậèéẻẽẹêềếểễệìíỉĩịòóỏõọôồốổỗộơờớởỡợùúủũụưừứửữựỳýỷỹỵđ]", re.I)
JUNK = re.compile(r"\d|street|\bstr\b|\bno\.|khach san$|nha nghi|^khách sạn$|^nhà nghỉ$|homestay|hostel|^hotel|apartment|residence", re.I)

# Địa danh nổi tiếng: (bảng, tên trong CSDL, type, tên gọi đời thường)
FAMOUS = [
    ("lake", "Hồ Hoàn Kiếm", None, "Hồ Gươm"), ("lake", "Hồ Tây", None, "Hồ Tây"),
    ("lake", "Hồ Trúc Bạch", None, "hồ Trúc Bạch"), ("lake", "Hồ Thiền Quang", None, "hồ Thiền Quang"),
    ("lake", "Hồ Giảng Võ", None, "hồ Giảng Võ"), ("lake", "Hồ Bảy Mẫu", None, "hồ Bảy Mẫu"),
    ("lake", "Hồ Văn Chương", None, "hồ Văn Chương"), ("lake", "Hồ Định Công", None, "hồ Định Công"),
    ("poi", "Bệnh viện Bạch Mai", "hospital", "BV Bạch Mai"),
    ("poi", "Bệnh viện Hữu nghị Việt Đức", "hospital", "bệnh viện Việt Đức"),
    ("poi", "Bệnh viện Trung ương Quân đội 108", "hospital", "bệnh viện 108"),
    ("poi", "Bệnh viện Đa khoa Xanh Pôn", "hospital", "bệnh viện Xanh Pôn"),
    ("poi", "Bệnh viện Đại học Y Hà Nội", "hospital", "bệnh viện Đại học Y"),
    ("poi", "Bệnh viện Nhi Trung ương", "hospital", "Viện Nhi Trung ương"),
    ("poi", "Bệnh viện K", "hospital", "bệnh viện K"), ("poi", "Bệnh viện E", "hospital", "bệnh viện E"),
    ("poi", "Bệnh viện Thanh Nhàn", "hospital", "bệnh viện Thanh Nhàn"),
    ("poi", "Bến xe Mỹ Đình", "bus_station", "bến xe Mỹ Đình"), ("poi", "Bến xe Giáp Bát", "bus_station", "bến xe Giáp Bát"),
    ("poi", "Bến xe Gia Lâm", "bus_station", "bến xe Gia Lâm"), ("poi", "Bến xe Nước Ngầm", "bus_station", "bến xe Nước Ngầm"),
    ("poi", "Bến xe Yên Nghĩa", "bus_station", "bến xe Yên Nghĩa"),
    ("poi", "Hà Nội", "station", "ga Hà Nội"), ("poi", "Long Biên", "station", "ga Long Biên"),
    ("poi", "Giáp Bát", "station", "ga Giáp Bát"),
    ("poi", "Chợ Đồng Xuân", "marketplace", "chợ Đồng Xuân"), ("poi", "Chợ Long Biên", "marketplace", "chợ Long Biên"),
    ("poi", "Chợ Hôm", "marketplace", "chợ Hôm"),
]


class Place:
    def __init__(self, kind, name, ptype, say, famous=False):
        self.kind, self.name, self.ptype, self.say, self.famous = kind, name, ptype, say, famous

    def src(self, point=False):
        if self.kind == "poi":
            return f"SELECT geom FROM poi WHERE name = {lit(self.name)} AND type = {lit(self.ptype)}"
        g = "ST_PointOnSurface(geom) AS geom" if point else "geom"
        return f"SELECT {g} FROM water_body WHERE name = {lit(self.name)} AND type IN ('lake','reservoir')"

    def near(self):          # cách nói khi đo khoảng cách
        return f"bờ {self.say[0].lower() + self.say[1:]}" if self.kind == "lake" and not self.say.startswith("Hồ Gươm") \
            else ("bờ Hồ Gươm" if self.say == "Hồ Gươm" else self.say)


def say_ward(w):
    """'Phường Bạch Mai' -> 'phường Bạch Mai' hoặc giữ nguyên."""
    return pick([w, w[0].lower() + w[1:]])


def say_road(r):
    for p in ("Đường ", "Phố "):
        if r.startswith(p):
            return pick([r, p.lower() + r[len(p):]])
    return r


def cap(s):
    return s[0].upper() + s[1:]



def places(name_col, geom_col, frm, where, eps=200):
    """Liệt kê theo ĐỊA ĐIỂM, không theo tên: hai nơi trùng tên cách nhau > eps mét là hai dòng;
    các bản ghi trùng tên trong vòng eps mét (dữ liệu OSM vẽ trùng, công viên nhiều mảnh) gộp làm một."""
    return (f"SELECT name FROM (SELECT {name_col} AS name, ST_ClusterDBSCAN(ST_Transform({geom_col}, 32648), "
            f"eps := {eps}, minpoints := 1) OVER (PARTITION BY {name_col}) AS c FROM {frm} WHERE {where}) s "
            f"GROUP BY name, c ORDER BY name")

def load(db):
    E = load_entities(db)
    good = []
    for name, typ, x, y in db.rows("""SELECT name, type, ST_X(geom), ST_Y(geom) FROM poi p WHERE name IS NOT NULL
            AND type IN ('hospital','school','hotel','station','bus_station','marketplace')
            AND (SELECT COUNT(*) FROM poi q WHERE q.name = p.name AND q.type = p.type) = 1
            AND length(name) BETWEEN 6 AND 50"""):
        if VI.search(name) and not JUNK.search(name):
            say = f"ga {name}" if typ == "station" and not name.lower().startswith("ga ") else name
            good.append((Place("poi", name, typ, say), x, y))
    E["places_poi"] = [g[0] for g in good]
    E["places_center"] = [g[0] for g in good if 105.76 < g[1] < 105.88 and 20.96 < g[2] < 21.08
                          and g[0].ptype in ("hospital", "station", "bus_station", "marketplace")]
    E["lakes"] = [l for l in E["lakes"] if re.match(r"^(Hồ|Đầm) ", l)]
    E["places_lake"] = [Place("lake", l, None, l) for l in E["lakes"]]
    fam = []
    for kind, name, typ, say in FAMOUS:
        q = (f"SELECT COUNT(*) FROM poi WHERE name = {lit(name)} AND type = {lit(typ)}" if kind == "poi" else
             f"SELECT COUNT(*) FROM water_body WHERE name = {lit(name)} AND type IN ('lake','reservoir')")
        if db.rows(q)[0][0] == 1:
            fam.append(Place(kind, name, typ, say, True))
    E["famous"] = fam
    E["famous_center"] = fam
    # tên phường/xã bỏ tiền tố mà không trùng
    shorts = Counter(w.split(" ", 1)[1] for w in E["wards"])
    E["ward_short_ok"] = {w for w in E["wards"] if shorts[w.split(" ", 1)[1]] == 1}
    print("địa danh tốt:", len(E["places_poi"]), "hồ:", len(E["lakes"]), "nổi tiếng:", len(fam), flush=True)
    return E


def any_place(E, famous_p=0.4, kinds=("poi", "lake")):
    pool = [p for p in E["famous"] if p.kind in kinds] if rnd.random() < famous_p else \
        ([p for p in E["places_poi"]] if "poi" in kinds else []) + ([p for p in E["places_lake"]] if "lake" in kinds else [])
    return pick(pool)


C = []


def add(level, group, intent, q, sql, **kw):
    C.append(dict(level=level, group=group, intent=intent, question_vi=q, gold_sql=" ".join(sql.split()), **kw))


def xc(cond, a="x"):
    return re.sub(r"\b(type|amenity)\b", rf"{a}.\1", cond)


# ================================================================ MỨC 1: không dùng phép không gian
def gen_L1(E):
    allc = {**POI, **BLD, **LAND, **WATER}
    for k, (vi, t, cond) in allc.items():
        add(1, "thuoc_tinh_dem", f"count_type_{t}", pick([f"Hà Nội có bao nhiêu {vi}?", f"Có tất cả bao nhiêu {vi} ở Hà Nội?",
                                                     f"Thành phố có tổng cộng bao nhiêu {vi}?", f"Đếm giúp mình số {vi} ở Hà Nội."]),
            f"SELECT COUNT(*) FROM {t} WHERE {cond}")
    for typ in ("Phường", "Xã"):
        add(1, "thuoc_tinh_dem", "count_ward_type", f"Hà Nội hiện có bao nhiêu {typ.lower()}?",
            f"SELECT COUNT(*) FROM adm_ward WHERE type = {lit(typ)}")
    # khó hơn: gộp nhóm
    add(1, "thuoc_tinh_dem", "group_poi_type", "Mỗi loại địa điểm (trường học, bệnh viện, ATM...) có bao nhiêu điểm? Liệt kê theo loại.",
        "SELECT type, COUNT(*) AS n FROM poi GROUP BY type ORDER BY n DESC")
    add(1, "thuoc_tinh_dem", "group_poi_type_top", "Loại địa điểm nào có nhiều điểm nhất trong dữ liệu?",
        "WITH c AS (SELECT type, COUNT(*) AS n FROM poi GROUP BY type) SELECT type, n FROM c WHERE n = (SELECT MAX(n) FROM c)")
    add(1, "thuoc_tinh_dem", "group_water_type", "Mỗi loại mặt nước có bao nhiêu đối tượng có tên?",
        "SELECT type, COUNT(*) AS n FROM water_body WHERE name IS NOT NULL GROUP BY type ORDER BY n DESC")
    add(1, "thuoc_tinh_dem", "group_road_class", "Đường cao tốc, quốc lộ và đường chính: mỗi loại có bao nhiêu con đường có tên?",
        """SELECT subtype, COUNT(DISTINCT name) AS n FROM traffic WHERE type = 'highway' AND name IS NOT NULL
           AND subtype IN ('motorway','trunk','primary','secondary') GROUP BY subtype ORDER BY n DESC""")
    add(1, "thuoc_tinh_dem", "group_landuse_top", "Loại sử dụng đất nào có nhiều khu nhất?",
        "WITH c AS (SELECT type, COUNT(*) AS n FROM landuse_area GROUP BY type) SELECT type, n FROM c WHERE n = (SELECT MAX(n) FROM c)")
    for vi, cond in [("cây cầu có tên", "is_bridge AND name IS NOT NULL"), ("hầm có tên", "is_tunnel AND name IS NOT NULL"),
                     ("con đường cao tốc có tên", "subtype IN ('motorway','motorway_link') AND name IS NOT NULL")]:
        add(1, "thuoc_tinh_dem", "count_distinct_road", f"Hà Nội có bao nhiêu {vi}?",
            f"SELECT COUNT(DISTINCT name) FROM traffic WHERE type = 'highway' AND {cond}")
    # đếm có điều kiện
    for kw in ["Phở", "Bún", "Lẩu", "Cơm", "Nướng", "Chay", "Bia", "Gà"]:
        add(1, "thuoc_tinh_loc", "count_name_kw", pick([f"Có bao nhiêu nhà hàng có tên chứa chữ '{kw}'?",
                                                         f"Bao nhiêu quán ăn/nhà hàng mà tên có từ '{kw}'?"]),
            f"SELECT COUNT(*) FROM poi WHERE type = 'restaurant' AND name ILIKE {lit('%' + kw + '%')}")
    for brand in ["BIDV", "Vietcombank", "Agribank", "Techcombank", "VPBank", "TPBank", "VietinBank"]:
        add(1, "thuoc_tinh_loc", "count_brand_atm", pick([f"Có bao nhiêu cây ATM của {brand} ở Hà Nội?",
                                                          f"Hà Nội có mấy cây ATM {brand}?"]),
            f"SELECT COUNT(*) FROM poi WHERE type = 'atm' AND name ILIKE {lit('%' + brand + '%')}")
    for k in ("bus_stop", "school", "restaurant", "hotel"):
        vi, t, cond = POI[k]
        add(1, "thuoc_tinh_loc", "count_unnamed", f"Có bao nhiêu {vi} trong dữ liệu chưa được đặt tên?",
            f"SELECT COUNT(*) FROM {t} WHERE {cond} AND name IS NULL")
    for kw in ["BIDV", "Vietcombank", "Agribank"]:
        add(1, "thuoc_tinh_loc", "count_not_brand", f"Có bao nhiêu cây ATM có tên nhưng không phải của {kw}?",
            f"SELECT COUNT(*) FROM poi WHERE type = 'atm' AND name IS NOT NULL AND name NOT ILIKE {lit('%' + kw + '%')}")
    for sub, svi in [("motorway", "đường cao tốc"), ("trunk", "quốc lộ"), ("primary", "đường chính")]:
        add(1, "thuoc_tinh_loc", "count_bridge_by_class", f"Có bao nhiêu cây cầu (có tên) nằm trên {svi}?",
            f"SELECT COUNT(DISTINCT name) FROM traffic WHERE type = 'highway' AND subtype = {lit(sub)} AND is_bridge AND name IS NOT NULL")
        add(1, "thuoc_tinh_loc", "len_oneway_class", f"Tổng chiều dài các đoạn {svi} một chiều là bao nhiêu km?",
            f"SELECT SUM(cost) / 1000 AS km FROM traffic WHERE type = 'highway' AND subtype = {lit(sub)} AND oneway",
            tolerance={"rel": 0.01})
    # liệt kê
    for k in ("bus_station", "station"):
        vi, t, cond = POI[k]
        add(1, "thuoc_tinh_liet_ke", f"list_{k}", pick([f"Liệt kê tên các {vi} ở Hà Nội.", f"Hà Nội có những {vi} nào?"]),
            places("name", "geom", t, f"{cond} AND name IS NOT NULL"))
    for kw in ["Nhi", "Đa khoa", "Phụ sản", "Mắt", "Y học cổ truyền", "Quân", "Ung bướu", "Tim", "Răng"]:
        add(1, "thuoc_tinh_liet_ke", "list_hospital_kw", pick([f"Liệt kê các bệnh viện có tên chứa cụm '{kw}'.",
                                                               f"Những bệnh viện nào có chữ '{kw}' trong tên?"]),
            places("name", "geom", "poi", f"type = 'hospital' AND name ILIKE {lit('%' + kw + '%')}"))
    for kw in ["Chu Văn An", "Nguyễn Trãi", "Lê Quý Đôn", "Trần Phú", "Nguyễn Du", "Kim Đồng", "Đoàn Thị Điểm", "Lý Thường Kiệt"]:
        add(1, "thuoc_tinh_liet_ke", "list_school_kw", pick([f"Những trường học nào có tên chứa cụm '{kw}'?",
                                                             f"Liệt kê các trường có chữ '{kw}' trong tên."]),
            places("name", "geom", "poi", f"type = 'school' AND name ILIKE {lit('%' + kw + '%')}"))
    for kw in ["Long Biên", "Thăng Long", "Vĩnh Tuy", "Chương Dương", "Nhật Tân", "Thanh Trì"]:
        add(1, "thuoc_tinh_liet_ke", "list_bridge_kw", f"Liệt kê tên các đoạn cầu có tên chứa '{kw}'.",
            f"SELECT DISTINCT name FROM traffic WHERE is_bridge AND name ILIKE {lit('%' + kw + '%')} ORDER BY name")
    for kw in ["Hoà Bình", "Thống Nhất", "Cầu Giấy", "Yên Sở", "Nghĩa Đô", "Thủ Lệ"]:
        add(1, "thuoc_tinh_liet_ke", "list_park_kw", f"Liệt kê các công viên có tên chứa '{kw}'.",
            places("name", "geom", "landuse_area", f"type = 'park' AND name ILIKE {lit('%' + kw + '%')}"))
    # tra cứu thuộc tính
    for w in rnd.sample(sorted(E["ward_short_ok"]), 16):
        short = w.split(" ", 1)[1]
        add(1, "thuoc_tinh_tra_cuu", "ward_type", pick([f"{short} là phường hay xã?", f"{short} thuộc loại đơn vị hành chính nào?"]),
            f"SELECT type FROM adm_ward WHERE name = {lit(w)}")
    for r in rnd.sample(E["roads"], 14):
        add(1, "thuoc_tinh_tra_cuu", "road_subtype", pick([f"{cap(say_road(r))} được xếp vào loại đường nào?",
                                                           f"{cap(say_road(r))} là loại đường gì (theo phân loại)?"]),
            f"SELECT DISTINCT subtype FROM traffic WHERE name = {lit(r)} AND type = 'highway' ORDER BY subtype")
    for r in rnd.sample(E["roads"], 16):
        add(1, "thuoc_tinh_tra_cuu", "road_oneway_len", pick([f"Phần một chiều của {say_road(r)} dài tổng cộng bao nhiêu km?",
                                                              f"Trên {say_road(r)}, tổng chiều dài đường một chiều là bao nhiêu km?"]),
            f"SELECT SUM(cost) / 1000 AS km FROM traffic WHERE name = {lit(r)} AND type = 'highway' AND oneway",
            tolerance={"rel": 0.01})
    for r in rnd.sample(E["roads"], 10):
        add(1, "thuoc_tinh_tra_cuu", "road_surface", f"Mặt đường của {say_road(r)} được ghi nhận là những loại nào?",
            f"SELECT DISTINCT surface FROM traffic WHERE name = {lit(r)} AND surface IS NOT NULL ORDER BY surface")


# ================================================================ MỨC 2: một phép không gian
def gen_L2(E):
    pt = list(POINTLIKE.items())
    for _ in range(60):
        w = pick(E["wards"]); k, (vi, t, cond) = pick(pt); ws = say_ward(w)
        add(2, "diem_trong_vung", "pip_count", pick([f"{cap(ws)} có bao nhiêu {vi}?", f"Trong {ws} có mấy {vi}?",
                                                     f"Đếm số {vi} nằm trong {ws}.", f"Ở {ws} có bao nhiêu {vi} vậy?"]),
            f"SELECT COUNT(*) FROM {t} x JOIN adm_ward w ON ST_Within(x.geom, w.geom) WHERE w.name = {lit(w)} AND {xc(cond)}", entity=w)
    for p in rnd.sample(E["places_poi"], 30) + [f for f in E["famous"] if f.kind == "poi"]:
        add(2, "diem_trong_vung", "poi_in_which_ward", pick([f"{cap(p.say)} nằm ở phường/xã nào?", f"{cap(p.say)} thuộc phường nào?"]),
            f"""SELECT w.name FROM adm_ward w JOIN poi p ON ST_Within(p.geom, w.geom)
                WHERE p.name = {lit(p.name)} AND p.type = {lit(p.ptype)} ORDER BY w.name""", entity=p.name)
    for _ in range(25):   # phủ định / có-không
        w = pick(E["wards"]); k = pick(["hospital", "market", "station", "bus_station", "hotel", "bank"]); vi, t, cond = POI[k]
        add(2, "diem_trong_vung", "pip_exists", pick([f"{cap(say_ward(w))} có {vi} nào không?", f"Trong {say_ward(w)} có {vi} không?"]),
            f"SELECT EXISTS (SELECT 1 FROM poi x JOIN adm_ward w ON ST_Within(x.geom, w.geom) WHERE w.name = {lit(w)} AND {xc(cond)})",
            entity=w)
    for _ in range(25):   # so sánh hai phường
        a, b = rnd.sample(E["wards"], 2); k = pick(["school", "hospital", "restaurant", "bank", "bus_stop", "market"]); vi, t, cond = POI[k]
        add(2, "diem_trong_vung", "pip_compare", pick([f"{cap(say_ward(a))} hay {say_ward(b)} có nhiều {vi} hơn?",
                                                       f"Giữa {say_ward(a)} và {say_ward(b)}, nơi nào nhiều {vi} hơn?"]),
            f"""WITH c AS (SELECT w.name, COUNT(x.*) AS n FROM adm_ward w LEFT JOIN poi x ON ST_Within(x.geom, w.geom) AND {xc(cond)}
                WHERE w.name IN ({lit(a)}, {lit(b)}) GROUP BY w.name)
                SELECT name, n FROM c WHERE n = (SELECT MAX(n) FROM c)""", entity=[a, b], answer_columns=[0])
    # lân cận
    for _ in range(70):
        k = pick(["hospital", "school", "atm", "bank", "hotel", "market", "bus_stop", "restaurant"]); vi, t, cond = POI[k]
        n = pick([1, 1, 3, 5]); p = any_place(E)
        ref = p.near()
        q = (pick([f"{cap(vi)} nào gần {ref} nhất?", f"Gần {ref} nhất có {vi} nào?"]) if n == 1 else
             pick([f"{n} {vi} gần {ref} nhất là những nơi nào?", f"Tìm {n} {vi} gần {ref} nhất."]))
        add(2, "lan_can", "knn", q,
            f"""WITH a AS ({p.src()}), d AS (SELECT x.name, ST_Distance(x.geom::geography, a.geom::geography) AS m
                FROM {t} x, a WHERE {xc(cond)} AND x.name IS NOT NULL AND x.name <> {lit(p.name)}),
                r AS (SELECT *, RANK() OVER (ORDER BY m) AS rk FROM d)
                SELECT name, m FROM r WHERE rk <= {n} ORDER BY m, name""", entity=p.name, k=n, answer_columns=[0])
    # đo đạc
    for l in rnd.sample(E["places_lake"], 20) + [f for f in E["famous"] if f.kind == "lake"]:
        add(2, "do_dac", "lake_area", pick([f"Diện tích {l.say} là bao nhiêu km²?", f"{cap(l.say)} rộng bao nhiêu km²?",
                                            f"{cap(l.say)} có diện tích bao nhiêu km²?"]),
            f"SELECT ST_Area(geom::geography) / 1e6 AS km2 FROM water_body WHERE name = {lit(l.name)} AND type IN ('lake','reservoir')",
            entity=l.name, tolerance={"rel": 0.01})
    for p in rnd.sample(E["parks"], 15):
        add(2, "do_dac", "park_area", pick([f"{p} có diện tích bao nhiêu m²?", f"{p} rộng bao nhiêu mét vuông?"]),
            f"SELECT ST_Area(geom::geography) AS m2 FROM landuse_area WHERE name = {lit(p)} AND type = 'park'", entity=p, tolerance={"rel": 0.01})
    for w in rnd.sample(E["wards"], 15):
        add(2, "do_dac", "ward_area", pick([f"Diện tích {say_ward(w)} là bao nhiêu km²?", f"{cap(say_ward(w))} rộng bao nhiêu km²?"]),
            f"SELECT ST_Area(geom::geography) / 1e6 AS km2 FROM adm_ward WHERE name = {lit(w)}", entity=w, tolerance={"rel": 0.01})
    for r in rnd.sample(E["roads"], 20):
        add(2, "do_dac", "road_length", pick([f"{cap(say_road(r))} dài bao nhiêu km?", f"Tổng chiều dài {say_road(r)} là bao nhiêu km?"]),
            f"SELECT SUM(ST_Length(geom::geography)) / 1000 AS km FROM traffic WHERE name = {lit(r)} AND type = 'highway'",
            entity=r, tolerance={"rel": 0.01})
    for r in E["rivers"]:
        add(2, "do_dac", "river_length_hn", pick([f"Phần {r} nằm trong địa giới Hà Nội dài bao nhiêu km?",
                                                  f"Đoạn {r} chảy trong địa phận Hà Nội dài khoảng bao nhiêu km?"]),
            f"""SELECT SUM(ST_Length(ST_Intersection(r.geom, t.geom)::geography)) / 1000 AS km FROM water_body r, adm_tinh t
                WHERE r.name = {lit(r)} AND r.type IN ('river','canal','stream') AND ST_GeometryType(r.geom) = 'ST_LineString'""",
            entity=r, tolerance={"rel": 0.01})


# ================================================================ MỨC 3: không gian + điều kiện / gộp nhóm
def gen_L3(E):
    for _ in range(120):
        k = pick(["hospital", "school", "atm", "bank", "hotel", "market", "bus_stop", "restaurant"]); vi, t, cond = POI[k]
        r = pick([300, 500, 1000, 2000]); p = any_place(E); rt = f"{r} m" if r < 1000 else f"{r // 1000} km"
        ref = p.near()
        if rnd.random() < 0.6:
            add(3, "khoang_cach", "count_within", pick([f"Có bao nhiêu {vi} cách {ref} không quá {rt}?",
                                                        f"Trong vòng {rt} quanh {ref} có mấy {vi}?",
                                                        f"Đếm số {vi} trong bán kính {rt} tính từ {ref}."]),
                f"""SELECT COUNT(*) FROM {t} x, ({p.src()}) a WHERE {xc(cond)} AND x.name IS DISTINCT FROM {lit(p.name)}
                    AND ST_DWithin(x.geom::geography, a.geom::geography, {r})""", entity=p.name)
        else:
            add(3, "khoang_cach", "list_within", pick([f"Liệt kê các {vi} cách {ref} không quá {rt}.",
                                                       f"Những {vi} nào nằm trong vòng {rt} quanh {ref}?"]),
                places("x.name", "x.geom", f"{t} x, ({p.src()}) a",
                       f"{xc(cond)} AND x.name IS NOT NULL AND x.name <> {lit(p.name)} AND ST_DWithin(x.geom::geography, a.geom::geography, {r})"),
                entity=p.name)
    for _ in range(25):   # nhiều điều kiện + phủ định
        w = pick(E["wards"]); k = pick(["school", "hospital", "market"]); vi, t, cond = POI[k]; r = pick([300, 500])
        add(3, "khoang_cach", "pip_no_busstop", pick([f"Trong {say_ward(w)}, có bao nhiêu {vi} không có điểm dừng xe buýt nào trong vòng {r} m?",
                                                      f"Ở {say_ward(w)}, mấy {vi} cách điểm dừng xe buýt gần nhất hơn {r} m?"]),
            f"""SELECT COUNT(*) FROM poi x JOIN adm_ward w ON ST_Within(x.geom, w.geom) WHERE w.name = {lit(w)} AND {xc(cond)}
                AND NOT EXISTS (SELECT 1 FROM poi b WHERE b.type = 'bus_stop' AND ST_DWithin(b.geom::geography, x.geom::geography, {r}))""",
            entity=w)
    for _ in range(25):   # so sánh khoảng cách
        p = any_place(E, 0.6); k = pick(["hospital", "market", "bus_station", "station"]); vi, t, cond = POI[k]
        cands = [x for x in E["places_poi"] + E["famous"] if x.kind == "poi" and x.ptype == POI[k][2].split("'")[1]]
        if len(cands) < 2:
            continue
        a, b = rnd.sample(cands, 2)
        add(3, "khoang_cach", "closer_of_two", pick([f"{cap(a.say)} hay {b.say} gần {p.near()} hơn?",
                                                     f"Giữa {a.say} và {b.say}, nơi nào gần {p.near()} hơn?"]),
            f"""WITH r AS ({p.src()}), d AS (SELECT x.name, ST_Distance(x.geom::geography, r.geom::geography) AS m FROM poi x, r
                WHERE (x.name = {lit(a.name)} AND x.type = {lit(a.ptype)}) OR (x.name = {lit(b.name)} AND x.type = {lit(b.ptype)}))
                SELECT name, m FROM d WHERE m = (SELECT MIN(m) FROM d)""", entity=[a.name, b.name, p.name], answer_columns=[0])
    # giao cắt
    for rv in E["rivers"]:
        riv = f"SELECT ST_Union(geom) AS geom FROM water_body WHERE name = {lit(rv)} AND type IN ('river','canal','stream')"
        add(3, "giao_cat", "bridges_over_river", pick([f"Những cây cầu nào bắc qua {rv}?", f"Liệt kê các cầu bắc qua {rv}."]),
            f"""WITH r AS ({riv}), b AS (SELECT name, geom FROM traffic WHERE is_bridge AND name IS NOT NULL AND type = 'highway')
                SELECT DISTINCT b.name FROM b, r WHERE ST_Intersects(b.geom, r.geom) ORDER BY b.name""", entity=rv)
        add(3, "giao_cat", "river_wards", pick([f"{rv} chảy qua những phường, xã nào?", f"Những phường/xã nào có {rv} đi qua?"]),
            f"WITH r AS ({riv}) SELECT w.name FROM adm_ward w, r WHERE ST_Intersects(w.geom, r.geom) ORDER BY w.name", entity=rv)
    for rd in rnd.sample(E["roads"], 30):
        add(3, "giao_cat", "road_wards", pick([f"{cap(say_road(rd))} đi qua những phường, xã nào?",
                                               f"Những phường/xã nào có {say_road(rd)} chạy qua?"]),
            f"""WITH r AS (SELECT ST_Union(geom) AS geom FROM traffic WHERE name = {lit(rd)} AND type = 'highway')
                SELECT w.name FROM adm_ward w, r WHERE ST_Intersects(w.geom, r.geom) ORDER BY w.name""", entity=rd)
    for b in rnd.sample(E["bridges"], min(15, len(E["bridges"]))):
        add(3, "giao_cat", "bridge_crosses", f"{b} bắc qua sông, kênh nào?",
            f"""WITH b AS (SELECT ST_Union(geom) AS geom FROM traffic WHERE name = {lit(b)} AND is_bridge)
                SELECT DISTINCT w.name FROM water_body w, b WHERE w.name IS NOT NULL
                AND w.type IN ('river','canal','stream','ditch','drain') AND ST_Intersects(w.geom, b.geom) ORDER BY w.name""", entity=b)
    # tổng hợp, xếp hạng
    for k, (vi, t, cond) in list(POINTLIKE.items()):
        for scope, svi, wc in [("all", "phường, xã", "TRUE"), ("Phường", "phường", "w.type = 'Phường'"), ("Xã", "xã", "w.type = 'Xã'")]:
            mx = pick(["MAX", "MAX", "MIN"])
            add(3, "tong_hop", "ward_argmax" if mx == "MAX" else "ward_argmin",
                pick([f"{cap(svi)} nào có {'nhiều' if mx == 'MAX' else 'ít'} {vi} nhất?",
                      f"Ở Hà Nội, {svi} nào có số {vi} {'nhiều' if mx == 'MAX' else 'ít'} nhất?"]),
                f"""WITH c AS (SELECT w.name, COUNT(x.*) AS n FROM adm_ward w LEFT JOIN {t} x ON ST_Within(x.geom, w.geom) AND {xc(cond)}
                    WHERE {wc} GROUP BY w.name) SELECT name, n FROM c WHERE n = (SELECT {mx}(n) FROM c) ORDER BY name""", answer_columns=[0])
        add(3, "tong_hop", "ward_top5", pick([f"5 phường, xã có nhiều {vi} nhất là những nơi nào?", f"Top 5 phường/xã nhiều {vi} nhất?"]),
            f"""WITH c AS (SELECT w.name, COUNT(x.*) AS n FROM adm_ward w JOIN {t} x ON ST_Within(x.geom, w.geom) AND {xc(cond)}
                GROUP BY w.name), r AS (SELECT *, RANK() OVER (ORDER BY n DESC) AS rk FROM c)
                SELECT name, n FROM r WHERE rk <= 5 ORDER BY n DESC, name""", answer_columns=[0])
    for typ, tvi in [("Phường", "phường"), ("Xã", "xã")]:
        for mx, mvi in [("MAX", "lớn"), ("MIN", "nhỏ")]:
            add(3, "tong_hop", "ward_area_rank", f"{cap(tvi)} nào có diện tích {mvi} nhất?",
                f"""WITH c AS (SELECT name, ST_Area(geom::geography) / 1e6 AS km2 FROM adm_ward WHERE type = {lit(typ)})
                    SELECT name, km2 FROM c WHERE km2 = (SELECT {mx}(km2) FROM c)""", answer_columns=[0])
    for k, (vi, t, cond) in list(LAND.items()) + list(WATER.items())[:2]:
        add(3, "tong_hop", "ward_area_of_type", f"Phường, xã nào có tổng diện tích {vi} (phần nằm trong ranh giới) lớn nhất?",
            f"""WITH c AS (SELECT w.name, SUM(ST_Area(ST_Intersection(w.geom, x.geom)::geography)) / 1e6 AS km2
                FROM adm_ward w JOIN {t} x ON ST_Intersects(w.geom, x.geom) WHERE {xc(cond)} GROUP BY w.name)
                SELECT name, km2 FROM c WHERE km2 = (SELECT MAX(km2) FROM c)""", answer_columns=[0], tolerance={"rel": 0.01})
    for k in ("hospital", "school", "market", "bank", "hotel"):   # phủ định ở mức gộp nhóm
        vi, t, cond = POI[k]
        add(3, "tong_hop", "wards_without", pick([f"Những phường nào không có {vi} nào?", f"Liệt kê các phường không có {vi}."]),
            f"""SELECT w.name FROM adm_ward w WHERE w.type = 'Phường' AND NOT EXISTS (SELECT 1 FROM poi x
                WHERE {xc(cond)} AND ST_Within(x.geom, w.geom)) ORDER BY w.name""")
    # giáp ranh
    for w in rnd.sample(E["wards"], 25):
        add(3, "giap_ranh", "neighbors", pick([f"Những phường, xã nào giáp {say_ward(w)}?", f"{cap(say_ward(w))} tiếp giáp với những đâu?"]),
            f"""SELECT b.name FROM adm_ward a JOIN adm_ward b ON a.id <> b.id AND ST_Intersects(a.geom, b.geom)
                WHERE a.name = {lit(w)} ORDER BY b.name""", entity=w)
    for w in rnd.sample(E["wards"], 15):
        add(3, "giap_ranh", "neighbor_count", f"{cap(say_ward(w))} giáp với bao nhiêu phường, xã?",
            f"""SELECT COUNT(*) FROM adm_ward a JOIN adm_ward b ON a.id <> b.id AND ST_Intersects(a.geom, b.geom)
                WHERE a.name = {lit(w)}""", entity=w)
    for i in range(30):
        a = pick(E["wards"])
        b = pick(E["adj"][a]) if i % 2 == 0 and E["adj"].get(a) else pick([x for x in E["wards"] if x != a])
        add(3, "giap_ranh", "is_adjacent", pick([f"{cap(say_ward(a))} có giáp {say_ward(b)} không?",
                                                 f"{cap(say_ward(a))} và {say_ward(b)} có chung ranh giới không?"]),
            f"""SELECT EXISTS (SELECT 1 FROM adm_ward a JOIN adm_ward b ON ST_Intersects(a.geom, b.geom)
                WHERE a.name = {lit(a)} AND b.name = {lit(b)})""")


# ================================================================ MỨC 4
def route_core(a, b):
    return f"""WITH s AS (SELECT t.source AS id FROM traffic t, ({a.src(True)}) a WHERE {DRIVABLE} ORDER BY t.geom <-> a.geom LIMIT 1),
        e AS (SELECT t.source AS id FROM traffic t, ({b.src(True)}) b WHERE {DRIVABLE} ORDER BY t.geom <-> b.geom LIMIT 1)"""


def gen_L4(E):
    places = E["places_center"] + [p for p in E["famous"]] + [p for p in E["places_lake"] if p.name in E["lakes_center"]]
    for _ in range(90):
        a, b = rnd.sample(places, 2)
        if rnd.random() < 0.7:
            add(4, "dinh_tuyen", "route_length", pick([f"Đi từ {a.say} đến {b.say} theo đường ngắn nhất thì bao nhiêu km?",
                                                       f"Quãng đường ngắn nhất từ {a.say} tới {b.say} dài bao nhiêu km?",
                                                       f"Mình muốn đi từ {a.say} sang {b.say}, đường ngắn nhất dài mấy km?"]),
                route_core(a, b) + f""" SELECT SUM(r.cost) / 1000 AS km FROM pgr_dijkstra('{ROAD_GRAPH}', (SELECT id FROM s),
                    (SELECT id FROM e), directed := true) r""", entity=[a.name, b.name], tolerance={"rel": 0.10, "edge_overlap": 0.80},
                _route=(a, b))
        else:
            add(4, "dinh_tuyen", "route_roads", pick([f"Đường ngắn nhất từ {a.say} đến {b.say} đi qua những con đường nào?",
                                                      f"Từ {a.say} tới {b.say} thì đi theo những đường nào là ngắn nhất?"]),
                route_core(a, b) + f""", r AS (SELECT r.seq, t.name, r.cost FROM pgr_dijkstra('{ROAD_GRAPH}', (SELECT id FROM s),
                    (SELECT id FROM e), directed := true) r JOIN traffic t ON t.id = r.edge)
                    SELECT name, SUM(cost) AS m FROM r WHERE name IS NOT NULL GROUP BY name HAVING SUM(cost) >= 200 ORDER BY MIN(seq)""",
                entity=[a.name, b.name], tolerance={"edge_overlap": 0.80}, _route=(a, b))
    # đa lượt
    for _ in range(25):
        w = pick(E["wards"]); k = pick(["hospital", "school", "market", "bank", "hotel"]); vi, t, cond = POI[k]; l = any_place(E, 0.5, ("lake",))
        prev_q = pick([f"Liệt kê các {vi} ở {say_ward(w)}.", f"{cap(say_ward(w))} có những {vi} nào?"])
        prev_sql = f"SELECT x.name FROM poi x JOIN adm_ward w ON ST_Within(x.geom, w.geom) WHERE w.name = {lit(w)} AND {xc(cond)} AND x.name IS NOT NULL ORDER BY x.name"
        add(4, "da_luot", "followup_nearest", pick([f"Trong số đó, {vi} nào gần {l.near()} nhất?", f"Cái nào trong số đó gần {l.near()} nhất?"]),
            f"""WITH x AS (SELECT x.name, x.geom FROM poi x JOIN adm_ward w ON ST_Within(x.geom, w.geom)
                WHERE w.name = {lit(w)} AND {xc(cond)} AND x.name IS NOT NULL), a AS ({l.src()}),
                d AS (SELECT x.name, ST_Distance(x.geom::geography, a.geom::geography) AS m FROM x, a)
                SELECT name, m FROM d WHERE m = (SELECT MIN(m) FROM d)""",
            context=[{"question_vi": prev_q, "gold_sql": " ".join(prev_sql.split())}], entity=[w, l.name], answer_columns=[0])
    for _ in range(25):
        w1, w2 = rnd.sample(E["wards"], 2); k = pick(list(POINTLIKE)); vi, t, cond = POINTLIKE[k]
        mk = lambda w: f"SELECT COUNT(*) FROM {t} x JOIN adm_ward w ON ST_Within(x.geom, w.geom) WHERE w.name = {lit(w)} AND {xc(cond)}"
        add(4, "da_luot", "followup_ellipsis", pick([f"Còn {say_ward(w2)} thì sao?", f"Thế {say_ward(w2)} có bao nhiêu?"]),
            mk(w2), context=[{"question_vi": f"{cap(say_ward(w1))} có bao nhiêu {vi}?", "gold_sql": " ".join(mk(w1).split())}], entity=[w1, w2])
    for _ in range(15):
        p = any_place(E, 0.5, ("poi",)); k = pick(["atm", "bank", "bus_stop", "restaurant", "hotel"]); vi, t, cond = POI[k]
        mk = lambda r: f"SELECT COUNT(*) FROM poi x, ({p.src()}) a WHERE {xc(cond)} AND ST_DWithin(x.geom::geography, a.geom::geography, {r})"
        add(4, "da_luot", "followup_shrink", pick(["Nếu chỉ tính trong 300 m thì còn bao nhiêu?", "Thu hẹp xuống 300 m thì có bao nhiêu?"]),
            mk(300), context=[{"question_vi": f"Có bao nhiêu {vi} trong bán kính 1 km quanh {p.say}?", "gold_sql": " ".join(mk(1000).split())}],
            entity=p.name)
    for _ in range(10):
        l1, l2 = rnd.sample(E["places_lake"] + [f for f in E["famous"] if f.kind == "lake"], 2)
        mk = lambda l: f"SELECT ST_Area(geom::geography) / 1e6 AS km2 FROM water_body WHERE name = {lit(l.name)} AND type IN ('lake','reservoir')"
        add(4, "da_luot", "followup_compare", f"Vậy {l2.say} rộng hơn (hoặc nhỏ hơn) hồ vừa hỏi bao nhiêu km²?",
            f"SELECT ({mk(l2)}) - ({mk(l1)}) AS chenh_lech_km2",
            context=[{"question_vi": f"Diện tích {l1.say} là bao nhiêu km²?", "gold_sql": mk(l1)}], entity=[l1.name, l2.name], tolerance={"rel": 0.01})
    # nhiều phép, nhiều bảng
    for _ in range(40):
        rv = pick([r for r in E["rivers"] if E["river_wards"].get(r)]); w = pick(E["river_wards"][rv])
        k = pick(["school", "hospital", "market", "restaurant", "hotel"]); vi, t, cond = POI[k]; r = pick([300, 500, 1000])
        add(4, "nhieu_phep", "pip_and_near_river", f"Trong {say_ward(w)}, có bao nhiêu {vi} cách {rv} không quá {r} m?",
            f"""WITH r AS (SELECT ST_Union(geom) AS geom FROM water_body WHERE name = {lit(rv)} AND type IN ('river','canal','stream'))
                SELECT COUNT(*) FROM poi x JOIN adm_ward w ON ST_Within(x.geom, w.geom), r
                WHERE w.name = {lit(w)} AND {xc(cond)} AND ST_DWithin(x.geom::geography, r.geom::geography, {r})""", entity=[w, rv])
    for w in rnd.sample(E["wards"], 30):
        add(4, "nhieu_phep", "water_ratio", pick([f"Phần mặt nước (hồ và ao) nằm trong {say_ward(w)} chiếm bao nhiêu phần trăm diện tích phường/xã?",
                                                  f"Tính riêng phần nằm trong ranh giới, hồ và ao chiếm bao nhiêu % diện tích {say_ward(w)}?"]),
            f"""SELECT 100 * COALESCE(SUM(ST_Area(ST_Intersection(x.geom, w.geom)::geography)), 0) / MAX(ST_Area(w.geom::geography))
                FROM adm_ward w LEFT JOIN water_body x ON ST_Intersects(x.geom, w.geom) AND x.type IN ('lake','reservoir','pond')
                WHERE w.name = {lit(w)}""", entity=w, tolerance={"rel": 0.01})
    for _ in range(30):
        w = pick(E["phuong"]); k = pick(["school", "bus_stop", "restaurant", "atm"]); vi, t, cond = POI[k]
        add(4, "nhieu_phep", "density", f"Mật độ {vi} ở {say_ward(w)} là bao nhiêu điểm trên mỗi km²?",
            f"""SELECT COUNT(x.*) / MAX(ST_Area(w.geom::geography) / 1e6) FROM adm_ward w
                LEFT JOIN poi x ON ST_Within(x.geom, w.geom) AND {xc(cond)} WHERE w.name = {lit(w)}""", entity=w, tolerance={"rel": 0.01})
    for _ in range(30):
        w = pick(E["wards"])
        add(4, "nhieu_phep", "park_area_in_ward", f"Tổng diện tích công viên (phần nằm trong ranh giới) của {say_ward(w)} là bao nhiêu m²?",
            f"""SELECT SUM(ST_Area(ST_Intersection(x.geom, w.geom)::geography)) FROM adm_ward w
                JOIN landuse_area x ON ST_Intersects(x.geom, w.geom) AND x.type = 'park' WHERE w.name = {lit(w)}""",
            entity=w, tolerance={"rel": 0.01})
    for _ in range(30):
        w = pick(E["wards"]); k = pick(["school", "hospital", "market"]); vi, t, cond = POI[k]
        add(4, "nhieu_phep", "poi_near_lake_in_ward", f"Trong {say_ward(w)}, có bao nhiêu {vi} cách bờ một hồ nào đó không quá 300 m?",
            f"""SELECT COUNT(DISTINCT x.id) FROM poi x JOIN adm_ward w ON ST_Within(x.geom, w.geom)
                JOIN water_body h ON h.type IN ('lake','reservoir') AND ST_DWithin(x.geom::geography, h.geom::geography, 300)
                WHERE w.name = {lit(w)} AND {xc(cond)}""", entity=w)


QUOTA = {
    1: {"thuoc_tinh_dem": 25, "thuoc_tinh_loc": 25, "thuoc_tinh_liet_ke": 25, "thuoc_tinh_tra_cuu": 25},
    2: {"diem_trong_vung": 35, "lan_can": 30, "do_dac": 35},
    3: {"khoang_cach": 30, "giao_cat": 25, "tong_hop": 30, "giap_ranh": 15},
    4: {"dinh_tuyen": 35, "da_luot": 30, "nhieu_phep": 35},
}
ALLOW_ZERO = {"count_unnamed", "neighbor_count", "pip_no_busstop", "len_oneway_class"}


def ok(c, rows):
    if not rows:
        return "rỗng"
    if len(rows) > 50:
        return "quá nhiều dòng"
    if len(rows) == 1 and len(rows[0]) == 1:
        v = rows[0][0]
        if v is None:
            return "NULL"
        if isinstance(v, (int, float, Decimal)) and not isinstance(v, bool) and v == 0 and c["intent"] not in ALLOW_ZERO:
            return "bằng 0"
    if c["intent"] == "ward_argmin" and rows[0][1] == 0 and len(rows) > 3:
        return "nhiều nơi cùng bằng 0"
    if c["intent"] == "pip_compare" and len(rows) > 1:
        return "hai nơi bằng nhau"
    return None


def main(dsn):
    db = DB(dsn)
    E = load(db)
    gen_L1(E); gen_L2(E); gen_L3(E); gen_L4(E)
    seen, cands = set(), []
    for c in C:
        key = (c["question_vi"], json.dumps(c.get("context", []), ensure_ascii=False))
        if key not in seen:
            seen.add(key); cands.append(c)
    rnd.shuffle(cands)
    by_group = defaultdict(list)
    for c in cands:
        by_group[(c["level"], c["group"])].append(c)
    per_intent, reasons, chosen = Counter(), Counter(), []
    for (lv, grp), lst in sorted(by_group.items()):
        quota = QUOTA[lv][grp]
        n_int = len({c["intent"] for c in lst})
        capn = max(4, -(-quota // n_int) + 4)
        got = []
        for c in lst:
            if len(got) >= quota:
                break
            if per_intent[(lv, grp, c["intent"])] >= capn:
                continue
            rows, cols, err, dt = db.run(c["gold_sql"])
            bad = ("lỗi: " + err[:50]) if err else ("chậm" if dt > 15 else ok(c, rows))
            if not bad:
                for ctx in c.get("context", []):
                    r2, _, e2, _ = db.run(ctx["gold_sql"])
                    if e2 or not r2:
                        bad = "ngữ cảnh lỗi/rỗng"
            if bad:
                reasons[bad] += 1; continue
            c["result_signature"] = {"columns": cols, "row_count": len(rows),
                                     "preview": [[round(float(v), 4) if isinstance(v, (float, Decimal)) else v for v in r] for r in rows[:5]]}
            c["exec_ms"] = round(dt * 1000)
            if "_route" in c:
                a, b = c.pop("_route")
                er, _, _, _ = db.run(route_core(a, b) + f""" SELECT array_agg(edge ORDER BY seq) FILTER (WHERE edge > 0), SUM(cost)
                    FROM pgr_dijkstra('{ROAD_GRAPH}', (SELECT id FROM s), (SELECT id FROM e), directed := true)""")
                if not er or er[0][0] is None:
                    reasons["không có đường"] += 1; continue
                c["expected_route"] = {"edge_ids": er[0][0], "length_m": round(er[0][1], 1)}
            c["tables"], c["spatial_operations"] = meta(c["gold_sql"] + " ".join(x["gold_sql"] for x in c.get("context", [])))
            per_intent[(lv, grp, c["intent"])] += 1
            got.append(c)
        print(f"L{lv} {grp}: {len(got)}/{quota}" + ("  !! THIẾU" if len(got) < quota else ""), flush=True)
        chosen += got
    chosen.sort(key=lambda c: (c["level"], c["group"], c["intent"]))
    cnt, out = Counter(), []
    for c in chosen:
        c.pop("_route", None)
        cnt[c["level"]] += 1
        rec = {"id": f"HN1-L{c['level']}-{cnt[c['level']]:03d}", "version": VERSION, "level": c["level"], "group": c["group"],
               "intent": c["intent"], "question_vi": c["question_vi"]}
        if c.get("context"):
            rec["context"] = c["context"]
        rec.update({"gold_sql": c["gold_sql"], "tables": c["tables"], "spatial_operations": c["spatial_operations"],
                    "result_signature": c["result_signature"], "schema_version": SCHEMA_VERSION})
        for k in ("answer_columns", "tolerance", "expected_route", "entity", "k", "exec_ms"):
            if k in c:
                rec[k] = c[k]
        out.append(rec)
    with open("output/bench_v01.jsonl", "w", encoding="utf-8") as f:
        for r in out:
            f.write(json.dumps(r, ensure_ascii=False, default=float) + "\n")
    print("bị loại:", dict(reasons.most_common(12)))
    print("tổng:", len(out), dict(Counter(r["level"] for r in out)))


if __name__ == "__main__":
    main(sys.argv[1])
