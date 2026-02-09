from fastapi import FastAPI, Request, Form, Query
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates
from apscheduler.schedulers.background import BackgroundScheduler
from pathlib import Path
from datetime import datetime, timedelta, timezone
import csv
import threading

# =====================
# ファイル設定
# =====================
CSV_FILE = Path("iriam_data.csv")
csv_lock = threading.Lock()  # CSV排他制御

# =====================
# テンプレート
# =====================
templates = Jinja2Templates(directory="templates")

# =====================
# グループ定義
# =====================
GROUPS = [
    "D","C1","C2","C3","C4","C5",
    "B1","B2","B3",
    "A1","A2","A3",
    "S1","S2","S3"
]

# =====================
# データ保持（グループ別）
# =====================
data_list: dict[str, list] = {g: [] for g in GROUPS}

# =====================
# 日本時間 3分スロット
# =====================
JST = timezone(timedelta(hours=9))

def get_current_slot():
    now = datetime.now(JST)
    midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
    minutes = int((now - midnight).total_seconds() // 180) * 3
    return midnight + timedelta(minutes=minutes)

# =====================
# CSV 初期化
# =====================
def init_csv():
    if not CSV_FILE.exists():
        with open(CSV_FILE, "w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(
                f,
                fieldnames=["group", "date", "time", "value"]
            )
            writer.writeheader()

# =====================
# CSV 読み込み（起動時のみ）
# =====================
def load_csv_data():
    global data_list
    data_list = {g: [] for g in GROUPS}

    if not CSV_FILE.exists():
        return

    with open(CSV_FILE, encoding="utf-8") as f:
        reader = csv.DictReader(f)
        for row in reader:
            g = row["group"]
            if g in data_list:
                data_list[g].append({
                    "date": row["date"],
                    "time": row["time"],
                    "value": float(row["value"])
                })

# =====================
# CSV 保存（増分）
# =====================
def save_csv_data(group, date_str, time_str, value):
    with open(CSV_FILE, "a", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(
            f,
            fieldnames=["group", "date", "time", "value"]
        )
        writer.writerow({
            "group": group,
            "date": date_str,
            "time": time_str,
            "value": value
        })

# =====================
# データ追加（重複スロット更新）
# =====================
def add_or_update_data(group, date_str, slot_time, value):
    items = data_list.setdefault(group, [])
    # 同じ3分スロットがあるか確認
    for item in reversed(items):
        if item["date"] == date_str and item["time"] == slot_time:
            item["value"] = value  # 最新値で上書き
            save_csv_data(group, date_str, slot_time, value)
            return
    # 新規追加
    items.append({
        "date": date_str,
        "time": slot_time,
        "value": value
    })
    save_csv_data(group, date_str, slot_time, value)

# =====================
# 自動追加（3分ごと）
# =====================
def auto_add_data():
    now = datetime.now(JST)
    date_str = now.strftime("%Y-%m-%d")
    slot = get_current_slot().strftime("%H:%M")

    for g, items in data_list.items():
        if not items:
            continue

        last = items[-1]

        # 日付が変わったらリセット
        value = 0.0 if last["date"] != date_str else last["value"]

        data_list[g].append({
            "date": date_str,
            "time": slot,
            "value": value
        })
        save_csv_data(g, date_str, slot, value)

    print(f"[AUTO] {date_str} {slot} 自動追加")

# =====================
# FastAPI 初期化
# =====================
app = FastAPI()

@app.on_event("startup")
def startup():
    init_csv()
    load_csv_data()  # 起動時のみ

    scheduler = BackgroundScheduler()
    scheduler.add_job(auto_add_data, "interval", minutes=3)
    scheduler.start()
    app.state.scheduler = scheduler

# =====================
# API: データ取得（任意日付対応）
# =====================
@app.get("/data")
def get_data(group: str | None = None, date: str | None = None):
    # 指定日付がある場合のみ絞り込み
    if group:
        items = data_list.get(group, [])
        if date:
            items = [i for i in items if i["date"] == date]
        return {"data": items}
    else:
        result = {}
        for g, items in data_list.items():
            filtered = items
            if date:
                filtered = [i for i in items if i["date"] == date]
            result[g] = filtered
        return {"data": result}

# =====================
# API: データ追加
# =====================
@app.post("/add-data")
async def add_data(
    group: str = Form(...),
    value: float = Form(...)
):
    now = datetime.now(JST)
    date_str = now.strftime("%Y-%m-%d")
    slot_dt = get_current_slot()
    slot_str = slot_dt.strftime("%H:%M")

    # data_list 内で同じスロットがあるか確認
    items = data_list.setdefault(group, [])
    found = False
    for item in items:
        if item["date"] == date_str and item["time"] == slot_str:
            item["value"] = value  # 上書き
            found = True
            break

    if not found:
        items.append({"date": date_str, "time": slot_str, "value": value})

    # CSV 更新（グループ内で同じスロットがある場合は上書き）
    if CSV_FILE.exists():
        # 一時的に全データ読み込み
        rows = []
        with open(CSV_FILE, encoding="utf-8") as f:
            reader = csv.DictReader(f)
            for r in reader:
                if r["group"] == group and r["date"] == date_str and r["time"] == slot_str:
                    r["value"] = str(value)  # 上書き
                rows.append(r)

        # 上書き保存
        with open(CSV_FILE, "w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=["group", "date", "time", "value"])
            writer.writeheader()
            writer.writerows(rows)
    else:
        # CSV が存在しない場合は新規作成
        save_csv_data(group, date_str, slot_str, value)

    return {"status": "ok"}


# =====================
# API: 高精度連続予測
# =====================
@app.get("/predict")
def predict_next(group: str = Query(...), slots: int = Query(5)):
    now = datetime.now(JST)
    current_slot = get_current_slot()
    predictions = []

    items = data_list.get(group, [])
    last_value = items[-1]["value"] if items else 0
    prev_value = last_value

    for i in range(slots):
        next_slot_time = current_slot + timedelta(minutes=3 * (i + 1))
        predicted_inc = predict_increment_high_precision(group, next_slot_time)
        predicted_value = prev_value + predicted_inc

        predictions.append({
            "time": next_slot_time.strftime("%H:%M"),
            "value": predicted_value
        })
        prev_value = predicted_value

    return {"predictions": predictions}

# =====================
# データ増分計算
# =====================
def compute_increments(group: str):
    items = data_list.get(group, [])
    increments = []

    for i in range(1, len(items)):
        prev = items[i - 1]
        curr = items[i]

        if prev["date"] != curr["date"]:
            continue

        inc = curr["value"] - prev["value"]
        if inc < 0:
            continue

        increments.append({
            "date": curr["date"],
            "time": curr["time"],
            "increment": inc
        })

    return increments

# =====================
# 高精度予測関数
# =====================
def predict_increment_high_precision(group: str, target_dt: datetime):
    items = data_list.get(group, [])
    if not items:
        return 0.0

    slot = target_dt.hour * 20 + target_dt.minute // 3
    weekday = target_dt.weekday()
    day_of_month = target_dt.day

    increments = []
    for i in range(1, len(items)):
        prev = items[i - 1]
        curr = items[i]
        if prev["date"] != curr["date"]:
            continue

        inc = curr["value"] - prev["value"]
        if inc < 0:
            continue

        dt = datetime.strptime(curr["date"] + " " + curr["time"], "%Y-%m-%d %H:%M")
        increments.append({
            "slot": dt.hour * 20 + dt.minute // 3,
            "weekday": dt.weekday(),
            "day_of_month": dt.day,
            "increment": inc
        })

    if not increments:
        return 0.0

    matched = [
        r["increment"] for r in increments
        if r["slot"] == slot and r["weekday"] == weekday and r["day_of_month"] == day_of_month
    ]
    if matched:
        return sum(matched) / len(matched)

    matched_weekday = [
        r["increment"] for r in increments
        if r["slot"] == slot and r["weekday"] == weekday
    ]
    if matched_weekday:
        return sum(matched_weekday) / len(matched_weekday)

    matched_slot = [r["increment"] for r in increments if r["slot"] == slot]
    if matched_slot:
        return sum(matched_slot) / len(matched_slot)

    return sum(r["increment"] for r in increments) / len(increments)

# =====================
# 画面
# =====================
@app.get("/", response_class=HTMLResponse)
def index(request: Request):
    return templates.TemplateResponse("index.html", {"request": request})
