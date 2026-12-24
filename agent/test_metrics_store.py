import json
import time

import metrics_store as ms


def fill(m, start, minutes, cpu=lambda i: 10, disk=lambda i: 50):
    for i in range(minutes):
        for s in range(2):
            m.add({"cpu": cpu(i), "mem": 40, "rx": 100, "tx": 50, "temp": 40, "disks": [{"m": "/", "p": disk(i), "t": 1}]}, start + i * 60 + s * 5)
    m._flush(m._minute * 60)


def test_rows_per_minute_and_series(tmp_path):
    m = ms.Metrics(tmp_path / "m.db")
    now = time.time()
    fill(m, now - 3 * 3600, 180, cpu=lambda i: 10 if i < 170 else 90)
    n = m.db.execute("select count(*) from m").fetchone()[0]
    assert 178 <= n <= 181
    s = m.series(days=0.2, points=10)
    assert len(s["t"]) >= 6 and s["cpu"][0] == 10 and s["cpu_max"][-1] >= 90
    assert s["rx"][0] == 100


def test_prune(tmp_path):
    m = ms.Metrics(tmp_path / "m.db", keep_days=1)
    fill(m, time.time() - 5 * 86400, 5)
    m._pruned = 0
    fill(m, time.time() - 600, 2)
    assert m.db.execute("select count(*) from m where ts < ?", (time.time() - 2 * 86400,)).fetchone()[0] == 0


def test_disk_forecast(tmp_path):
    m = ms.Metrics(tmp_path / "m.db")
    start = time.time() - 10 * 86400
    # 1 % per day for 10 days: sample every 6 h -> run in coarse steps by adding rows directly
    for h in range(0, 240, 6):
        m.db.execute("INSERT INTO m (ts, cpu, mem, rx, tx, temp, dr, dw, gpu, disks) VALUES (?,?,?,?,?,?,?,?,?,?)", (int(start + h * 3600), 1, 1, 1, 1, 1, 0, 0, 0, json.dumps({"/": 50 + h / 24})))
    m.db.commit()
    f = m.disk_forecast(30)[0]
    assert 0.9 < f["per_day"] < 1.1 and 38 <= f["full_in_days"] <= 42


def test_anomaly(tmp_path):
    m = ms.Metrics(tmp_path / "m.db")
    now = int(time.time())
    for i in range(0, 6 * 86400, 600):
        m.db.execute("INSERT INTO m (ts, cpu, mem, rx, tx, temp, dr, dw, gpu, disks) VALUES (?,?,?,?,?,?,?,?,?,?)", (now - 86400 - i, 10 + (i // 600) % 3, 30, 0, 0, 40, 0, 0, 0, "{}"))
    for i in range(0, 3600, 60):
        m.db.execute("INSERT OR REPLACE INTO m (ts, cpu, mem, rx, tx, temp, dr, dw, gpu, disks) VALUES (?,?,?,?,?,?,?,?,?,?)", (now - i, 95, 30, 0, 0, 40, 0, 0, 0, "{}"))
    m.db.commit()
    a = m.anomalies()
    assert a and a[0]["what"] == "CPU"
