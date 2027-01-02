"""Rebuild ML1 vector figures with Python 3 and PyYAML."""
import csv
import json
from pathlib import Path
from html import escape
import yaml

OUT = Path(__file__).resolve().parent
RUN = OUT.parents[2] / "experiments/ml1/open-webui-p05a-001/run.yaml"
CMP_CSV = OUT.parents[2] / "experiments/ml1/open-webui-p05c-001/comparison.csv"
INK, GREEN, BLUE, MUTED, AMBER = "#112d41", "#00695c", "#235895", "#5a6b78", "#8a5300"


def label(x, y, value, size=22, color=INK, weight=400, anchor="middle"):
    return (f'<text x="{x}" y="{y}" text-anchor="{anchor}" font-family="DejaVu Sans" '
            f'font-size="{size}" font-weight="{weight}" fill="{color}">{escape(str(value))}</text>')


def box(x, y, w, h, fill):
    return f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="9" fill="{fill}"/>'


def write(name, title, status, body, note, note_size=19):
    svg = ['<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1000 610" width="1000" height="610">',
           f'<title>{escape(title)}</title>', box(0, 0, 1000, 610, "white"),
           label(40, 39, status, 19, GREEN, 700, "start"),
           label(40, 85, title, 32, INK, 700, "start"), *body,
           label(500, 582, note, note_size), '</svg>']
    (OUT / name).write_text("\n".join(svg) + "\n", encoding="utf-8")


def flow(name, title, rows, note, status="PROPOSED METHOD", head_size=23, detail_size=19, note_size=19):
    body = []
    for i, row in enumerate(rows):
        y = 111 + 114*i
        w = 920 if len(row) == 1 else 444
        for j, (heading, detail) in enumerate(row):
            x = 40 + 476*j
            color = BLUE if j else GREEN
            body += [box(x, y, w, 82, "#edf3fa" if j else "#e6f4f1"),
                     label(x+w//2, y+32, heading, head_size, color, 700),
                     label(x+w//2, y+62, detail, detail_size)]
        if i < len(rows)-1:
            for x in [262, 738]:
                body.append(f'<path d="M{x} {y+85}v22m-6 -6l6 6 6 -6" stroke="{INK}" fill="none" stroke-width="2"/>')
    write(name, title, status, body, note, note_size=note_size)


def store_matrix():
    with CMP_CSV.open("r", encoding="utf-8", newline="") as handle:
        rows_by_key = {(r["store"], r["artifact_or_table"], r["canary_role"]): r for r in csv.DictReader(handle)}

    def p05c(store, artifact, role):
        return rows_by_key[(store, artifact, role)]["p05c_observation"]

    # Verified unit-specific rows directly from comparison.csv (never subtract across units).
    matrix_rows = [
        ("uploads/ (2 files, raw bytes)", p05c("uploads", "target_uploaded_file", "target"),
         p05c("uploads", "retained_uploaded_file", "retained"), p05c("uploads", "store_aggregate", "negative_control"), "bytes_ok"),
        ("webui.db (main file, raw bytes)", p05c("webui_db", "webui.db", "target"),
         p05c("webui_db", "webui.db", "retained"), p05c("webui_db", "webui.db", "negative_control"), "zero_ok"),
        ("webui.db-wal (raw bytes)", p05c("webui_db", "webui.db-wal", "target"),
         p05c("webui_db", "webui.db-wal", "retained"), p05c("webui_db", "webui.db-wal", "negative_control"), "raw"),
        ("webui.db file.data (logical rows)", p05c("webui_db", "file.data", "target"),
         p05c("webui_db", "file.data", "retained"), p05c("webui_db", "file.data", "negative_control"), "log"),
        ("chroma.sqlite3 (raw bytes)", p05c("vector_db", "chroma.sqlite3", "target"),
         p05c("vector_db", "chroma.sqlite3", "retained"), p05c("vector_db", "chroma.sqlite3", "negative_control"), "raw"),
        ("Chroma 3 SQLite storages (sum)", p05c("vector_db", "chroma_logical_sum_across_3_storages", "target"),
         p05c("vector_db", "chroma_logical_sum_across_3_storages", "retained"), p05c("vector_db", "chroma_logical_sum_across_3_storages", "negative_control"), "log"),
        ("HNSW data_level0.bin (all-zero)", "0", "0", "0", "hnsw"),
        ("cache/ (excluded in P05C copy)", "OOS", "OOS", "OOS", "oos"),
    ]
    hnsw_obs = p05c("vector_db", "hnsw_data_level0.bin", "all")
    if "0/0/0 hits" not in hnsw_obs or "all_zero=true" not in hnsw_obs:
        raise ValueError("HNSW row mismatch in comparison.csv")
    cache_obs = p05c("cache", "cache_directory", "all")
    if "out_of_scope" not in cache_obs:
        raise ValueError("cache row mismatch in comparison.csv")

    body = [
        label(42, 128, "Store / artifact (measurement unit)", 18, INK, 700, "start"),
        label(552, 128, "Target", 18, INK, 700),
        label(712, 128, "Retained", 18, INK, 700),
        label(872, 128, "Never uploaded", 18, INK, 700),
    ]
    for i, (name, t, r, n, kind) in enumerate(matrix_rows):
        y = 142 + i * 50
        body.append(label(42, y + 29, name, 17, MUTED if kind == "oos" else INK, 400, "start"))
        for j, val in enumerate((t, r, n)):
            x = 482 + j * 160
            if kind == "oos":
                fill, fg = "#f4efe6", AMBER
            elif val == "0":
                fill, fg = "#edf2f5", INK
            else:
                fill, fg = (BLUE if kind == "log" else GREEN), "white"
            body += [box(x, y + 3, 140, 38, fill), label(x + 70, y + 28, val, 19, fg, 700)]
    body += [
        label(500, 554, "Green = raw byte occ.; blue = distinct logical records (Chroma 3 = 1+1+1 sum, FTS5 view excluded).", 15, INK),
    ]
    write("p05c-store-matrix.svg", "Populated baseline store matrix (P05C validation)",
          "OBSERVED (NO DELETION)   /   OPEN WEBUI 0.13.5   /   SCANNER v0", body,
          "Source: open-webui-p05c-001 (P05A copy) · cache/ OOS (prior P05A: 83 files, 0 hits) · HNSW all-zero (1 vec/col)",
          note_size=14)


def observed():
    run = yaml.safe_load(RUN.read_text(encoding="utf-8"))
    if run["run_id"] != RUN.parent.name:
        raise ValueError("Check run identity")
    obs = run["measurements"]["independent_marker_observations"]
    rows = [("Main database", "webui_db_main_file"), ("Write-ahead log", "webui_db_wal"),
            ("Chroma SQLite file", "chroma_sqlite3_raw")]
    body = [label(42, 138, "Raw UTF-8 matches", 20, INK, 700, "start")]
    for j, title in enumerate(["Target", "Retained", "Never uploaded"]):
        body.append(label(408+j*219, 138, title, 20, INK, 700))
    for i, (title, key) in enumerate(rows):
        y = 158 + 92*i
        body.append(label(42, y+46, title, 22, INK, 400, "start"))
        for j, kind in enumerate(["target", "retained", "negative_control"]):
            n = obs[key]["raw_hits"][kind]
            if type(n) is not int or n < 0:
                raise ValueError("Missing or invalid count")
            body += [box(310+219*j, y, 196, 76, GREEN if n else "#edf2f5"),
                     label(408+219*j, y+50, n, 33, "white" if n else INK, 700)]
    logical = obs["webui_db_logical_file_data"]
    if logical != dict(target=1, retained=1, negative_control=0):
        raise ValueError("Revisit the interpretation")
    body += [label(500, 480, "The logical file query found one matching record per uploaded document.", 22),
             label(500, 520, "A marker can appear several times in the bytes of one database.", 21)]
    write("p05a-markers.svg", "Where did the markers appear before deletion?",
          "OBSERVED   /   OPEN WEBUI 0.13.5   /   ONE PILOT", body,
          "Source  ·  open-webui-p05a-001   /   Stopped instance   /   Selected files only")


def native_delete_flow():
    """Sequential source-derived call flow of DELETE /api/v1/files/{id} (v0.13.5)."""
    title = "Normal DELETE /api/v1/files/{id} Execution Order"
    status = "SOURCE-DERIVED   /   NOT YET EXECUTED   /   OPEN WEBUI v0.13.5"
    note = "Source: commit 926f826e (v0.13.5). Runtime deletion NOT executed; hypotheses H1-H5 await Step F."

    def styled_box(x, y, w, h, fill, stroke, dash=None, sw=1.8):
        extra = f' stroke-dasharray="{dash}"' if dash else ""
        return (f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="8" fill="{fill}" '
                f'stroke="{stroke}" stroke-width="{sw}"{extra}/>')

    def down_arrow(x, y1, y2, color=INK):
        return (f'<path d="M{x} {y1}V{y2}m-5 -6l5 6 5 -6" '
                f'stroke="{color}" fill="none" stroke-width="2"/>')

    def right_dashed(x1, x2, y, color=AMBER):
        return (f'<path d="M{x1} {y}H{x2}m-6 -5l6 5 -6 5" '
                f'stroke="{color}" fill="none" stroke-width="1.8" stroke-dasharray="5,4"/>')

    # Legend (y=92..114)
    body = [
        styled_box(40, 95, 22, 16, "#e6f4f1", GREEN, sw=1.5),
        label(70, 108, "Sequential inline / awaited", 13, INK, 400, "start"),
        styled_box(270, 95, 22, 16, "#edf3fa", BLUE, dash="4,3", sw=1.5),
        label(300, 108, "Conditional (0x standalone)", 13, INK, 400, "start"),
        styled_box(508, 95, 22, 16, "#fdf5e6", AMBER, dash="4,3", sw=1.5),
        label(538, 108, "Unawaited background task", 13, INK, 400, "start"),
        styled_box(736, 95, 22, 16, "#e9edf2", INK, sw=2.2),
        label(766, 108, "HTTP response boundary", 13, INK, 400, "start"),
    ]

    steps = [
        ("1. Auth & verified user  (utils/auth.py:398, 573)",
         "JWT / cookie; role in {'user', 'admin'}. Missing/invalid -> HTTP 401.",
         "inline"),
        ("2. File lookup & write check  (routers/files.py:1061-1069)",
         "get_file_by_id + owner/admin/write check. Missing/denied -> HTTP 404.",
         "inline"),
        ("3. Conditional KB unlink loop  (routers/files.py:1071-1081)",
         "Per linked KB: unlink + vector delete (0x for standalone P05A).",
         "cond"),
        ("4. SQLite row delete & commit FIRST  (models/files.py:452-460)",
         "DELETE FROM file; separate session; err -> HTTP 400.",
         "inline"),
        ("5. Local file remove, thread  (storage/provider.py:63-87)",
         "os.remove(uploads/...); missing -> warn; err -> HTTP 400.",
         "inline"),
        ("6. Vector-store delete call, thread  (routers/files.py:1087)",
         "ASYNC_VECTOR_DB_CLIENT.delete(file-{id}); effect unverified.",
         "inline"),
        ("7. Dispatch file.deleted event  (events.py:1275-1301)",
         "Awaits orchestrator; SocketSession & Notification sinks are no-ops.",
         "inline"),
        ("8. HTTP 200 OK  ·  {\"message\": \"File deleted successfully\"}",
         "routers/files.py:1102  ·  API status != app ops != physical erasure.",
         "resp"),
    ]

    x, w, h, gap = 40, 594, 58, 18
    cx = x + w // 2
    y0 = 132
    for i, (head, detail, kind) in enumerate(steps):
        y = y0 + i * (h + gap)
        if kind == "inline":
            body += [styled_box(x, y, w, h, "#e6f4f1", GREEN, sw=1.6),
                     label(x + 16, y + 23, head, 14, GREEN, 700, "start"),
                     label(x + 16, y + 45, detail, 12, INK, 400, "start")]
        elif kind == "cond":
            body += [styled_box(x, y, w, h, "#edf3fa", BLUE, dash="6,4", sw=1.7),
                     label(x + 16, y + 23, head, 14, BLUE, 700, "start"),
                     label(x + 16, y + 45, detail, 12, INK, 400, "start")]
        else:
            body += [styled_box(x, y, w, h, "#e9edf2", INK, sw=2.4),
                     label(cx, y + 23, head, 14, INK, 700),
                     label(cx, y + 45, detail, 12, MUTED, 400)]
        if i < len(steps) - 1:
            body.append(down_arrow(cx, y + h, y + h + gap))

    # Side callouts (x=672..960, w=288)
    sx, sw_side = 672, 288
    # Step 1 background task
    y1 = y0
    body += [
        right_dashed(x + w, sx, y1 + h // 2, AMBER),
        styled_box(sx, y1, sw_side, h, "#fdf5e6", AMBER, dash="5,4", sw=1.6),
        label(sx + 14, y1 + 23, "Unawaited task (auth.py:485)", 13, AMBER, 700, "start"),
        label(sx + 14, y1 + 45, "update_last_active_by_id (-wal)", 12, INK, 400, "start"),
    ]
    # Step 6 contrast note (dotted border, NO execution arrow!)
    y6 = y0 + 5 * (h + gap)
    body += [
        styled_box(sx, y6, sw_side, h, "#f6f8fa", MUTED, dash="2,3", sw=1.4),
        label(sx + 14, y6 + 23, "Runtime effect unverified", 13, MUTED, 700, "start"),
        label(sx + 14, y6 + 45, "To be tested in Step F (hypothesis H3)", 11.5, MUTED, 400, "start"),
    ]
    # Step 7 background event sinks
    y7 = y0 + 6 * (h + gap)
    body += [
        right_dashed(x + w, sx, y7 + h // 2, AMBER),
        styled_box(sx, y7, sw_side, h, "#fdf5e6", AMBER, dash="5,4", sw=1.6),
        label(sx + 14, y7 + 23, "2 unawaited tasks (events.py)", 13, AMBER, 700, "start"),
        label(sx + 14, y7 + 45, "EventFunction (:1252) & Webhook", 12, INK, 400, "start"),
    ]

    height = 770
    svg = ['<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1000 ' + str(height) + '" width="1000" height="' + str(height) + '">',
           f'<title>{escape(title)}</title>', box(0, 0, 1000, height, "white"),
           label(40, 34, status, 16, GREEN, 700, "start"),
           label(40, 74, title, 28, INK, 700, "start"), *body,
           label(500, 748, note, 13.5, MUTED), '</svg>']
    (OUT / "open-webui-native-delete.svg").write_text("\n".join(svg) + "\n", encoding="utf-8")


def calibration_plot():
    cal_csv = OUT.parents[2] / "experiments/ml1/open-webui-p05f-r1-r2-001/calibration-samples.csv"
    with cal_csv.open("r", encoding="utf-8", newline="") as handle:
        rows = list(csv.DictReader(handle))
    if len(rows) < 5:
        raise ValueError("Expected at least 5 calibration samples")

    max_startup = max(float(r["startup_s"]) for r in rows)
    y_top = 175
    chart_h = 265
    y_base = y_top + chart_h
    scale_max = 30.0
    if max_startup > scale_max:
        scale_max = float(int(max_startup) + 5)

    body = [
        label(42, 130, "Container startup-to-healthy duration (s) across 6 non-deletion cycles (0 DELETE requests)", 17, INK, 700, "start"),
    ]
    # Grid lines and y-axis ticks
    for tick in (0, 5, 10, 15, 20, 25, 30):
        yy = y_base - (tick / scale_max) * chart_h
        body.append(f'<line x1="88" y1="{yy:.1f}" x2="940" y2="{yy:.1f}" stroke="#dfe6ec" stroke-width="1"/>')
        body.append(label(78, yy + 5, str(tick), 13, MUTED, 400, "end"))

    # Bars
    slot_w = 820 / len(rows)
    bar_w = 78
    for i, r in enumerate(rows):
        val = float(r["startup_s"])
        bar_h = (val / scale_max) * chart_h
        cx = 104 + slot_w * i + slot_w / 2
        x = cx - bar_w / 2
        y = y_base - bar_h
        if r["clone_id"] == "cal2":
            fill = BLUE
            tag = "fresh clone"
        elif r["cycle_index"] == "1":
            fill = AMBER
            tag = "cold boot"
        else:
            fill = GREEN
            tag = "warm restart"
        body += [
            f'<rect x="{x:.1f}" y="{y:.1f}" width="{bar_w}" height="{bar_h:.1f}" rx="5" fill="{fill}"/>',
            label(cx, y - 9, f"{val:.2f}s", 14, INK, 700),
            label(cx, y_base + 22, r["sample_id"], 13, INK, 700),
            label(cx, y_base + 40, tag, 11.5, MUTED, 400),
        ]

    # Bottom summary strip (spans, HC provenance count, and memory labels derived from CSV)
    signin_vals = [float(r["signin_s"]) for r in rows]
    get_vals = [float(r["get_file_s"]) for r in rows]
    shut_vals = [float(r["shutdown_s"]) for r in rows]
    hc_fallback_n = sum(1 for r in rows if r.get("healthcheck_interval_source") == "configured_default_fallback")
    cal1_c1 = next(r for r in rows if r["sample_id"] == "cal1-c01")
    cal1_warm_mem = [float(r["mem_usage"].split("MiB")[0]) for r in rows if r["clone_id"] == "cal1" and r["cycle_index"] != "1"]
    cal2_c1 = next(r for r in rows if r["sample_id"] == "cal2-c01")
    c1_ram = cal1_c1["mem_usage"].split(" / ")[0]
    c1_io = cal1_c1["block_io"].split(" / ")[0]
    c2_ram = cal2_c1["mem_usage"].split(" / ")[0]
    summary_y = 502
    body += [
        box(42, summary_y, 916, 52, "#f4f7f9"),
        label(500, summary_y + 21,
              f"Other spans (n={len(rows)}): signin {min(signin_vals):.3f}-{max(signin_vals):.3f}s  |  "
              f"GET file {min(get_vals):.3f}-{max(get_vals):.3f}s  |  "
              f"shutdown {min(shut_vals):.2f}-{max(shut_vals):.2f}s",
              14, INK, 700),
        label(500, summary_y + 42,
              f"amber = cal1-c01 ({c1_io} read, {c1_ram}) | green = cal1 c02-c05 ({min(cal1_warm_mem):.1f}-{max(cal1_warm_mem):.1f}MiB) | blue = cal2-c01 ({c2_ram}); causes not isolated",
              11.5, MUTED, 400),
    ]
    write("p05f-r2-calibration.svg",
          "Non-deletion timing calibration (Open WebUI 0.13.5, n=6)",
          "HISTORICAL NON-DELETION DATA   /   OPEN WEBUI 0.13.5   /   ZERO DELETE REQUESTS",
          body,
          f"Source: open-webui-p05f-r1-r2-001 ({hc_fallback_n}/{len(rows)} HC=15s fallback). F3 W_obs=30s; NOT frozen, NOT deletion latency.",
          note_size=13.5)


def fresh_calibration_plot() -> None:
    """Plot the 5 strictly eligible fresh-clone non-deletion cycles beside historical medians."""
    fcal_csv = OUT.parents[2] / "experiments/ml1/open-webui-p05f-fcal-001/calibration-samples.csv"
    hist_csv = OUT.parents[2] / "experiments/ml1/open-webui-p05f-r1-r2-001/calibration-samples.csv"
    with fcal_csv.open("r", encoding="utf-8", newline="") as handle:
        frows = list(csv.DictReader(handle))
    with hist_csv.open("r", encoding="utf-8", newline="") as handle:
        hrows = list(csv.DictReader(handle))
    if len(frows) != 5:
        raise ValueError("Expected exactly 5 fresh calibration samples")

    hist_cold = float(next(r for r in hrows if r["sample_id"] == "cal1-c01")["startup_s"])
    hist_cal2 = float(next(r for r in hrows if r["sample_id"] == "cal2-c01")["startup_s"])
    hist_warm_vals = [float(r["startup_s"]) for r in hrows if r["clone_id"] == "cal1" and r["cycle_index"] != "1"]
    hist_warm_mid = sum(hist_warm_vals) / len(hist_warm_vals)

    y_top = 175
    chart_h = 265
    y_base = y_top + chart_h
    scale_max = 30.0

    body = [
        label(42, 130, "Fresh five-clone startup-to-healthy duration (s) vs historical reference lines (0 DELETE)", 16.5, INK, 700, "start"),
    ]
    for tick in (0, 5, 10, 15, 20, 25, 30):
        yy = y_base - (tick / scale_max) * chart_h
        body.append(f'<line x1="88" y1="{yy:.1f}" x2="940" y2="{yy:.1f}" stroke="#dfe6ec" stroke-width="1"/>')
        body.append(label(78, yy + 5, str(tick), 13, MUTED, 400, "end"))

    # Descriptive dashed reference lines from historical run (NOT pooled into fcal calculation).
    for val, col, tag in (
        (hist_cold, AMBER, f"hist cal1-c01 ({hist_cold:.2f}s)"),
        (hist_cal2, "#4c6a82", f"hist cal2-c01 ({hist_cal2:.2f}s)"),
        (hist_warm_mid, GREEN, f"hist cal1 warm avg ({hist_warm_mid:.2f}s)"),
    ):
        yy = y_base - (val / scale_max) * chart_h
        dy = -6 if val > 22 else (13 if val < 18 else -6)
        body.append(f'<line x1="88" y1="{yy:.1f}" x2="940" y2="{yy:.1f}" stroke="{col}" stroke-width="1.4" stroke-dasharray="6,5"/>')
        body.append(label(936, yy + dy, tag, 11, col, 700, "end"))

    slot_w = 640 / len(frows)
    bar_w = 72
    for i, r in enumerate(frows):
        val = float(r["startup_s"])
        bar_h = (val / scale_max) * chart_h
        cx = 104 + slot_w * i + slot_w / 2
        x = cx - bar_w / 2
        y = y_base - bar_h
        body += [
            f'<rect x="{x:.1f}" y="{y:.1f}" width="{bar_w}" height="{bar_h:.1f}" rx="5" fill="{BLUE}"/>',
            label(cx, y - 9, f"{val:.2f}s", 13.5, INK, 700),
            label(cx, y_base + 22, r["sample_id"], 13, INK, 700),
            label(cx, y_base + 40, f":{r['port']} | ino {r['clone_root_ino']}", 10.5, MUTED, 400),
        ]

    signin_vals = [float(r["signin_s"]) for r in frows]
    get_vals = [float(r["get_file_s"]) for r in frows]
    shut_vals = [float(r["shutdown_s"]) for r in frows]
    hc_vals = [float(r["healthcheck_interval_s_used"]) for r in frows]
    ram_vals = [float(r["mem_usage"].split("MiB")[0]) for r in frows]
    summary_y = 502
    body += [
        box(42, summary_y, 916, 52, "#f4f7f9"),
        label(500, summary_y + 21,
              f"Fresh n=5: signin {min(signin_vals):.3f}-{max(signin_vals):.3f}s | "
              f"GET {min(get_vals):.3f}-{max(get_vals):.3f}s | "
              f"stop {min(shut_vals):.2f}-{max(shut_vals):.2f}s | "
              f"HC obs {min(hc_vals):.2f}-{max(hc_vals):.2f}s",
              13.5, INK, 700),
        label(500, summary_y + 42,
              f"RAM {min(ram_vals):.1f}-{max(ram_vals):.1f}MiB | 5/5 strictly eligible v2 (shared warm host/VM cache; order 1-5; hist lines NOT pooled)",
              11.5, MUTED, 400),
    ]
    write("p05f-fresh-calibration.svg",
          "Fresh five-clone non-deletion calibration (Open WebUI 0.13.5)",
          "MEASURED V2 ADAPTERS   /   OPEN WEBUI 0.13.5   /   ZERO DELETE REQUESTS",
          body,
          "Source: open-webui-p05f-fcal-001 (af5cf85). Unmodified F3 W_obs=20.08s; proposed freeze 40/15s (NOT frozen).",
          note_size=13.5)


def control_relocation_plot() -> None:
    """Plot T0 vs C1 (zero DELETE) physical WAL-to-main-DB relocation vs unchanged logical counts."""
    comp_csv = OUT.parents[2] / "experiments/ml1/open-webui-p05f-r3-control-001/t0-vs-c1-comparison.csv"
    with comp_csv.open("r", encoding="utf-8", newline="") as handle:
        rows = list(csv.DictReader(handle))

    def _pair(artifact: str, metric: str, kind: str) -> tuple[int, int]:
        r = next(x for x in rows if x["artifact"] == artifact and x["metric"] == metric and x["canary_kind"] == kind)
        return int(r["t0_value"]), int(r["c1_value"])

    groups = [
        ("webui.db\n(main file)", *_pair("webui.db", "physical_occurrences", "target"), AMBER),
        ("webui.db-wal\n(WAL file)", *_pair("webui.db-wal", "physical_occurrences", "target"), BLUE),
        ("webui_db\n(combined raw)", *_pair("webui_db_combined", "physical_occurrences", "target"), "#6d597a"),
        ("webui_db\n(logical rows)", *_pair("webui.db_logical_file_data", "logical_records", "target"), GREEN),
        ("vector_db\n(combined raw)", *_pair("vector_db_combined", "physical_occurrences", "target"), "#4c6a82"),
        ("vector_db\n(logical 3-store)", *_pair("chroma_3_sqlite_storages", "logical_records", "target"), GREEN),
    ]

    scale_max = 12.0
    y_top = 185
    chart_h = 250
    y_base = y_top + chart_h

    body = [
        label(42, 130, "Target marker counts: T0 (baseline) vs C1 (ordinary restart + 40s window, 0 DELETE)", 16.5, INK, 700, "start"),
        label(42, 152, "Solid light bar = T0   |   Solid dark bar = C1   |   All retained controls likewise stayed logical=1/3; neg control=0", 12, MUTED, 400, "start"),
    ]
    for tick in (0, 2, 4, 6, 8, 10, 12):
        yy = y_base - (tick / scale_max) * chart_h
        body.append(f'<line x1="78" y1="{yy:.1f}" x2="950" y2="{yy:.1f}" stroke="#dfe6ec" stroke-width="1"/>')
        body.append(label(68, yy + 5, str(tick), 13, MUTED, 400, "end"))

    slot_w = 840 / len(groups)
    bw = 34
    for i, (gname, t0_v, c1_v, col) in enumerate(groups):
        cx = 96 + slot_w * i + slot_w / 2
        h0 = (t0_v / scale_max) * chart_h
        h1 = (c1_v / scale_max) * chart_h
        x0 = cx - bw - 4
        x1 = cx + 4
        body += [
            f'<rect x="{x0:.1f}" y="{y_base - h0:.1f}" width="{bw}" height="{h0:.1f}" rx="4" fill="{col}" fill-opacity="0.38" stroke="{col}" stroke-width="1.5"/>',
            f'<rect x="{x1:.1f}" y="{y_base - h1:.1f}" width="{bw}" height="{h1:.1f}" rx="4" fill="{col}"/>',
            label(x0 + bw / 2, y_base - h0 - 8, str(t0_v), 12.5, INK, 700),
            label(x1 + bw / 2, y_base - h1 - 8, str(c1_v), 12.5, INK, 700),
        ]
        line1, line2 = gname.split("\n")
        body += [
            label(cx, y_base + 22, line1, 11.8, INK, 700),
            label(cx, y_base + 38, line2, 10.8, MUTED, 400),
        ]

    wal_t0, wal_c1 = _pair("webui.db-wal", "file_bytes", "all")
    summary_y = 502
    body += [
        box(42, summary_y, 916, 52, "#f4f7f9"),
        label(500, summary_y + 21,
              f"Zero DELETE: webui.db-wal shrank {wal_t0:,} -> {wal_c1:,} B (-96.8%) | raw target dropped 10 -> 1 (-90%) | logical stayed 1 -> 1",
              13.5, INK, 700),
        label(500, summary_y + 42,
              "Storage control_valid=true (cache 83/83 identical) | Timing INELIGIBLE (+5.154 ms > 1 ms tol; descriptive only, NOT deletion).",
              11.5, MUTED, 400),
    ]
    write("p05f-r3-control-relocation.svg",
          "Non-deletion restart relocation (T0 vs C1, 0 DELETE)",
          "DESCRIPTIVE CONTROL C1   /   OPEN WEBUI 0.13.5   /   ZERO DELETE REQUESTS",
          body,
          "Source: open-webui-p05f-r3-c-001 (4f1040c; 40/15/2/15s). Storage valid; timing unmatched (excluded from primary matched comparison).",
          note_size=12.8)


def clock_jitter_plot() -> None:
    """Plot measured non-application monotonic sleep overshoot (n=150) vs candidate tolerances."""
    bench_csv = OUT.parents[2] / "experiments/ml1/open-webui-p05f-r3-control-002/monotonic-sleep-benchmark.csv"
    with bench_csv.open("r", encoding="utf-8", newline="") as handle:
        brows = list(csv.DictReader(handle))
    if len(brows) != 150:
        raise ValueError(f"Expected 150 benchmark rows, got {len(brows)}")
    vals = [float(r["overshoot_ms"]) for r in brows]
    c1_ms = 5.154
    c2_ms = 0.651

    # Horizontal summary bins across 0..6 ms overshoot (raw distribution, plus candidate tolerance lines).
    bins = [(0.0, 1.0, "0-1 ms"), (1.0, 2.0, "1-2 ms"), (2.0, 3.0, "2-3 ms"),
            (3.0, 4.0, "3-4 ms"), (4.0, 5.0, "4-5 ms"), (5.0, 6.0, "5-6 ms")]
    counts = [sum(1 for v in vals if lo <= v < hi) for lo, hi, _ in bins]
    max_cnt = max(counts)
    y_top, chart_h = 175, 215
    y_base = y_top + chart_h
    scale_y = float(((max_cnt // 10) + 1) * 10)

    body = [
        label(42, 128, "Non-application macOS monotonic time.sleep overshoot (n=150; 0 Docker / 0 app)", 16.5, INK, 700, "start"),
        label(42, 150, "Bar height = sample count in 1 ms bin (poll 0.25s n=120, sleep 1.0s n=20, chunked 3.0s n=10); max=5.10 ms", 11.8, MUTED, 400, "start"),
    ]
    for tick in range(0, int(scale_y) + 1, 20):
        yy = y_base - (tick / scale_y) * chart_h
        body.append(f'<line x1="78" y1="{yy:.1f}" x2="950" y2="{yy:.1f}" stroke="#dfe6ec" stroke-width="1"/>')
        body.append(label(68, yy + 5, str(tick), 12.5, MUTED, 400, "end"))

    # Histogram area x=90..606 (6 ms -> 86 px/ms)
    x_hist, px_per_ms = 90.0, 86.0
    for i, ((lo, hi, lbl_t), cnt) in enumerate(zip(bins, counts)):
        bh = (cnt / scale_y) * chart_h
        bx = x_hist + i * px_per_ms + 7
        bw = px_per_ms - 14
        col = "#b05a3a" if lo >= 1.0 else GREEN
        body += [
            f'<rect x="{bx:.1f}" y="{y_base - bh:.1f}" width="{bw:.1f}" height="{bh:.1f}" rx="4" fill="{col}" fill-opacity="0.82"/>',
            label(bx + bw / 2, y_base - bh - 7, str(cnt), 12.5, INK, 700),
            label(bx + bw / 2, y_base + 21, lbl_t, 11.2, INK, 700),
        ]

    # Mark 1 ms old SimClock threshold, C1 (+5.154 ms), and C2 (+0.651 ms) on the 0-6 ms axis.
    for xval, col, tag, dy in (
        (1.0, "#a02c2c", "v1 tol 1.0 ms (135/150 fail)", -8),
        (c2_ms, GREEN, "C2 +0.65 ms", 36),
        (c1_ms, AMBER, "C1 +5.15 ms", 36),
    ):
        xx = x_hist + xval * px_per_ms
        body.append(f'<line x1="{xx:.1f}" y1="{y_top - 4}" x2="{xx:.1f}" y2="{y_base + 2}" stroke="{col}" stroke-width="2" stroke-dasharray="5,4"/>')
        anchor = "start" if xval <= 1.0 else "middle"
        dx = 4 if xval <= 1.0 else 0
        body.append(label(xx + dx, y_top + dy if dy < 0 else y_base + dy, tag, 10.6, col, 700, anchor))

    # Right comparison panel: candidate tolerances vs idle max headroom (wide gutters, zero overlap).
    px_panel, pw_panel = 626, 330
    body += [
        box(px_panel, y_top - 6, pw_panel, 260, "#f4f7f9"),
        label(px_panel + pw_panel / 2, y_top + 20, "Candidate tolerances (v2)", 14, INK, 700),
    ]
    cands = [
        ("1 ms (v1)", "135/150 fail", "rejected", "#a02c2c"),
        ("10 ms", "1.96x max", "rejected", AMBER),
        ("50 ms", "9.8x max", "viable, tight", BLUE),
        ("100 ms (v2)", "19.6x max, 5% d", "SELECTED", GREEN),
        ("250 ms", "12.5% of delta", "rejected", MUTED),
    ]
    for idx, (cname, metric, disp, col) in enumerate(cands):
        cy = y_top + 52 + idx * 40
        fill_row = "#e6f4f1" if disp == "SELECTED" else "white"
        body += [
            box(px_panel + 12, cy - 16, pw_panel - 24, 32, fill_row),
            label(px_panel + 22, cy + 5, cname, 11.4, INK, 700, "start"),
            label(px_panel + 122, cy + 5, metric, 10.4, MUTED, 400, "start"),
            label(px_panel + pw_panel - 22, cy + 5, disp, 10.4, col, 700, "end"),
        ]

    # Bottom summary strip
    summary_y = 496
    body += [
        box(42, summary_y, 916, 56, "#f4f7f9"),
        label(500, summary_y + 22,
              "v2 policy: W_obs=40s | t_settle_min=15s | delta_max=2s | numeric_tol=1 ms (arithmetic/skew/settle) | sched_tol=100 ms (OS wake only)",
              12.5, INK, 700),
        label(500, summary_y + 44,
              "C1 (v1, +5.154 ms) stays descriptive & EXCLUDED from primary matched timing | C2 (v2, +0.651 ms) eligible (0 DELETE; NOT independent replicates)",
              11.2, MUTED, 400),
    ]
    write("p05f-r3-clock-jitter.svg",
          "Monotonic sleep jitter and v2 scheduling tolerance",
          "NON-APP BENCHMARK (n=150)   /   PROSPECTIVE V2 POLICY   /   ZERO DELETE",
          body,
          "Source: open-webui-p05f-r3-control-002 (idle loadavg 2.24-3.48; mach_absolute_time). 100 ms never widens 2 s skew or 15 s settle.",
          note_size=12.4)


def t0_c1_c2_consistency_plot() -> None:
    """Plot T0 vs descriptive C1 (v1) vs candidate C2 (v2) physical vs logical target counts."""
    comp_csv = OUT.parents[2] / "experiments/ml1/open-webui-p05f-r3-control-002/t0-c1-c2-comparison.csv"
    with comp_csv.open("r", encoding="utf-8", newline="") as handle:
        rows = list(csv.DictReader(handle))

    def _triple(artifact: str, metric: str, kind: str) -> tuple[str, str, str]:
        r = next(x for x in rows if x["artifact"] == artifact and x["metric"] == metric and x["canary_kind"] == kind)
        return r["t0_value"], r["c1_value_descriptive_v1"], r["c2_value_candidate_v2"]

    groups = [
        ("webui.db\n(main raw)", *[int(x) for x in _triple("webui.db", "physical_occurrences", "target")], AMBER),
        ("webui.db-wal\n(WAL raw)", *[int(x) for x in _triple("webui.db-wal", "physical_occurrences", "target")], BLUE),
        ("webui_db\n(comb. raw)", *[int(x) for x in _triple("webui_db_combined", "physical_occurrences", "target")], "#6d597a"),
        ("webui_db\n(logical)", *[int(x) for x in _triple("webui.db_logical_file_data", "logical_records", "target")], GREEN),
        ("vector_db\n(comb. raw)", *[int(x) for x in _triple("vector_db_combined", "physical_occurrences", "target")], "#4c6a82"),
        ("vector_db\n(logical 3)", *[int(x) for x in _triple("chroma_3_sqlite_storages", "logical_records", "target")], GREEN),
    ]
    scale_max = 12.0
    y_top, chart_h = 185, 250
    y_base = y_top + chart_h

    body = [
        label(42, 130, "Target marker counts across T0, descriptive C1 (v1), and candidate C2 (v2) — 0 DELETE", 15.8, INK, 700, "start"),
        label(42, 152, "Light = T0   |   Mid-hatched/outline = C1 (descriptive, timing-excluded)   |   Solid dark = C2 (matched-control candidate)", 11.4, MUTED, 400, "start"),
    ]
    for tick in (0, 2, 4, 6, 8, 10, 12):
        yy = y_base - (tick / scale_max) * chart_h
        body.append(f'<line x1="78" y1="{yy:.1f}" x2="950" y2="{yy:.1f}" stroke="#dfe6ec" stroke-width="1"/>')
        body.append(label(68, yy + 5, str(tick), 13, MUTED, 400, "end"))

    slot_w = 840 / len(groups)
    bw = 26
    gap = 4
    for i, (gname, v0, v1, v2, col) in enumerate(groups):
        cx = 96 + slot_w * i + slot_w / 2
        x0 = cx - 1.5 * bw - gap
        x1 = cx - 0.5 * bw
        x2 = cx + 0.5 * bw + gap
        for xv, val, fill_op, stroke_w, dash in (
            (x0, v0, 0.28, 1.2, ""),
            (x1, v1, 0.58, 1.5, ' stroke-dasharray="3,2"'),
            (x2, v2, 1.0, 0.0, ""),
        ):
            hh = (val / scale_max) * chart_h
            stroke_attr = f' stroke="{col}" stroke-width="{stroke_w}"{dash}' if stroke_w > 0 else ""
            body += [
                f'<rect x="{xv:.1f}" y="{y_base - hh:.1f}" width="{bw}" height="{hh:.1f}" rx="3" fill="{col}" fill-opacity="{fill_op}"{stroke_attr}/>',
                label(xv + bw / 2, y_base - hh - 7, str(val), 11.2, INK, 700),
            ]
        line1, line2 = gname.split("\n")
        body += [
            label(cx, y_base + 22, line1, 11.4, INK, 700),
            label(cx, y_base + 38, line2, 10.4, MUTED, 400),
        ]

    wt0, wc1, wc2 = _triple("webui.db-wal", "file_bytes", "all")
    summary_y = 500
    body += [
        box(42, summary_y, 916, 54, "#f4f7f9"),
        label(500, summary_y + 21,
              f"0 DELETE: webui.db-wal {int(wt0):,} -> {int(wc1):,} (C1) / {int(wc2):,} (C2) B | C1==C2 byte-identical webui.db & chroma.sqlite3",
              12.8, INK, 700),
        label(500, summary_y + 42,
              "Cache 83/83 SHA-256 identical T0==C1==C2 | Sequential runs on same host/VM/baseline (NOT statistically independent replicates); NOT deletion.",
              11.0, MUTED, 400),
    ]
    write("p05f-r3-t0-c1-c2-consistency.svg",
          "Non-deletion control consistency (T0 vs C1 vs C2)",
          "TWO SEQUENTIAL CONTROLS (0 DELETE)   /   OPEN WEBUI 0.13.5",
          body,
          "Source: open-webui-p05f-r3-control-002/t0-c1-c2-comparison.csv. C1 stays descriptive (v1 excluded); C2 is v2 matched-control candidate.",
          note_size=12.4)


def p08b_real_model_smoke_plot() -> None:
    """Plot observed CPU float32 warm latency and throughput directly from validation-summary.json."""
    summary_path = OUT.parents[2] / "experiments/ml1/gtr-t5-base-p08b-001/validation-summary.json"
    doc = json.loads(summary_path.read_text(encoding="utf-8"))
    perf = doc["performance"]
    batches = perf["batches"]
    keys = ("1", "8", "16")
    labels = ["Batch 1\n(cfg: 1 chunk)", "Batch 8\n(cfg: 1 chunk)", "Batch 16\n(cfg: 2×8 chunks)"]
    med_ms = [float(batches[k]["median_ms"]) for k in keys]
    p95_ms = [float(batches[k]["p95_ms"]) for k in keys]
    tput = [float(batches[k]["throughput_items_per_s"]) for k in keys]
    idle_rss = round(float(doc["initialization"]["idle_rss_mib"]))
    rss_vals = [float(batches[k]["rss_after_mib"]) for k in keys]
    rss_min, rss_max = round(min(rss_vals)), round(max(rss_vals))
    warmup_n = int(perf["warmup_calls_per_batch_size"])
    meas_n = int(perf["measured_calls_per_batch_size"])
    y_top, chart_h = 185, 240
    y_base = y_top + chart_h

    # Left panel: median & p95 latency (ms)
    body = [
        label(270, 146, f"Warm latency (ms, CPU FP32, n={meas_n})", 14.2, INK, 700),
        label(730, 146, "Throughput (items/s; cfg encode_batch_size=8)", 13.8, INK, 700),
    ]
    lat_max = 160.0
    for tick in (0, 40, 80, 120, 160):
        yy = y_base - (tick / lat_max) * chart_h
        body.append(f'<line x1="78" y1="{yy:.1f}" x2="460" y2="{yy:.1f}" stroke="#dfe6ec" stroke-width="1"/>')
        body.append(label(68, yy + 5, str(tick), 11.8, MUTED, 400, "end"))
    for i, (lbl, m_val, p_val) in enumerate(zip(labels, med_ms, p95_ms)):
        cx = 142 + i * 128
        h_m = (m_val / lat_max) * chart_h
        h_p = (p_val / lat_max) * chart_h
        body += [
            f'<rect x="{cx - 32:.1f}" y="{y_base - h_m:.1f}" width="28" height="{h_m:.1f}" rx="3" fill="{BLUE}"/>',
            label(cx - 18, y_base - h_m - 6, f"{m_val:.1f}", 10.6, INK, 700),
            f'<rect x="{cx + 4:.1f}" y="{y_base - h_p:.1f}" width="28" height="{h_p:.1f}" rx="3" fill="{AMBER}"/>',
            label(cx + 18, y_base - h_p - 6, f"{p_val:.1f}", 10.6, INK, 700),
        ]
        l1, l2 = lbl.split("\n")
        body += [label(cx, y_base + 22, l1, 11.2, INK, 700), label(cx, y_base + 38, l2, 10.2, MUTED, 400)]

    # Right panel: throughput (items/s)
    tp_max = 150.0
    for tick in (0, 50, 100, 150):
        yy = y_base - (tick / tp_max) * chart_h
        body.append(f'<line x1="540" y1="{yy:.1f}" x2="928" y2="{yy:.1f}" stroke="#dfe6ec" stroke-width="1"/>')
        body.append(label(530, yy + 5, str(tick), 11.8, MUTED, 400, "end"))
    for i, (lbl, t_val) in enumerate(zip(labels, tput)):
        cx = 606 + i * 128
        h_t = (t_val / tp_max) * chart_h
        body += [
            f'<rect x="{cx - 24:.1f}" y="{y_base - h_t:.1f}" width="48" height="{h_t:.1f}" rx="3" fill="{GREEN}"/>',
            label(cx, y_base - h_t - 6, f"{t_val:.1f}", 11.2, INK, 700),
        ]
        l1, l2 = lbl.split("\n")
        body += [label(cx, y_base + 22, l1, 11.2, INK, 700), label(cx, y_base + 38, l2, 10.2, MUTED, 400)]

    ch = doc["checks"]
    body += [
        box(42, 496, 916, 58, "#f4f7f9"),
        label(500, 518,
              f"Exact 0.0 diff: repeat, reorder, dup, b64, direct ST, restart | single-vs-batch={ch['single_vs_batch_max_abs_diff']:.2e} | norm dev<={ch['norm_max_dev_from_1']:.1e}",
              12.0, INK, 700),
        label(500, 540,
              f"Blue = median, Amber = p95 ({warmup_n} warm-ups discarded, n={meas_n}) | Idle RSS {idle_rss} MiB, post-infer {rss_min}-{rss_max} MiB | Synthetic ONLY (not a benchmark).",
              10.6, MUTED, 400),
    ]
    write("p08b-real-model-smoke.svg",
          "gtr-t5-base local endpoint smoke check (CPU FP32)",
          "SYNTHETIC SENTENCES ONLY   /   OFFLINE LOOPBACK   /   NOT A BENCHMARK",
          body,
          "Source: gtr-t5-base-p08b-001/validation-summary.json (plateau cause not isolated). No app integration.",
          note_size=11.4)


def p08b_owui_integration_plot():
    """Plot verified live Open WebUI v0.13.5 <-> local gtr-t5-base functional integration."""
    int_path = OUT.parents[2] / "experiments/ml1/open-webui-gtr-t5-base-int-001/integration-summary.json"
    sp_path = OUT.parents[2] / "experiments/ml1/open-webui-gtr-t5-base-int-001/store-probe-summary.json"
    integ = json.loads(int_path.read_text(encoding="utf-8"))
    sp_doc = json.loads(sp_path.read_text(encoding="utf-8"))

    docs = integ["documents"]
    phases = []
    for d in docs:
        short = "Astro" if d["doc_key"] == "astronomy" else d["doc_key"].capitalize()
        phases.append((f"Ingest\n{short}", d["ingest"]["latency_ms"], d["ingest"]["prompt_tokens"], BLUE))
        phases.append((f"Query\n{short}", d["query"]["latency_ms"], d["query"]["prompt_tokens"], GREEN))

    max_lat = max(p[1] for p in phases)
    y_max = 200.0 if max_lat <= 200.0 else float(int(max_lat / 50.0) + 1) * 50.0
    y_base = 428.0
    chart_h = 228.0

    # Left panel: verified isolated architecture & quiesced store check
    body = [
        label(245, 134, "Isolated live path (0 DELETE)", 14.5, INK, 700),
        box(42, 152, 406, 52, "#e6f4f1"),
        label(245, 173, f"Open WebUI v0.13.5 (127.0.0.1:{integ['owui_port']})", 13.0, GREEN, 700),
        label(245, 192, f"digest-pinned arm64 | fresh vol | {integ['mutations_sent']} mutations", 10.8, MUTED, 400),
        f'<path d="M245 207v24m-6 -6l6 6 6 -6" stroke="{INK}" fill="none" stroke-width="2"/>',
        label(256, 223, "host.docker.internal:8340/v1", 10.2, MUTED, 400, "start"),
        box(42, 236, 406, 58, "#edf3fa"),
        label(245, 258, f"gtr-t5-base endpoint (127.0.0.1:8340)", 13.0, BLUE, 700),
        label(245, 276, f"CPU {integ['expected_dtype']} | bearer auth | output dim={integ['endpoint_output_dim']}", 10.8, MUTED, 400),
        f'<path d="M245 297v24m-6 -6l6 6 6 -6" stroke="{INK}" fill="none" stroke-width="2"/>',
        label(256, 313, "stop container -> quiesced volume", 10.2, MUTED, 400, "start"),
        box(42, 326, 406, 58, "#f4f7f9"),
        label(245, 348, f"store_probe.py (ro, {sp_doc['observation']['completeness']})", 13.0, INK, 700),
        label(245, 366, f"Chroma: {sp_doc['collections_count']} collections, dim={integ['stored_vector_dim_quiesced_probe']}, n={sp_doc['embeddings_total']} vec", 10.8, MUTED, 400),
        box(42, 402, 406, 58, "#fdf6e7"),
        label(245, 424, f"Batch sizes observed: {integ['observed_batch_sizes_all']}", 12.2, AMBER, 700),
        label(245, 444, f"Multi-input batching observed: {str(integ['multi_input_batching_observed']).lower()}", 10.8, MUTED, 400),

        # Right panel: measured per-phase endpoint latency (ms)
        label(718, 134, "Endpoint latency (ms) & prompt tokens", 14.5, INK, 700),
    ]
    for tick in range(0, int(y_max) + 1, 50):
        yy = y_base - (tick / y_max) * chart_h
        body.append(f'<line x1="518" y1="{yy:.1f}" x2="948" y2="{yy:.1f}" stroke="#dfe6ec" stroke-width="1"/>')
        body.append(label(508, yy + 4, str(tick), 11.4, MUTED, 400, "end"))

    for i, (lbl, lat_ms, tok, color) in enumerate(phases):
        cx = 576 + i * 106
        bh = (lat_ms / y_max) * chart_h
        body += [
            f'<rect x="{cx - 26:.1f}" y="{y_base - bh:.1f}" width="52" height="{bh:.1f}" rx="3" fill="{color}"/>',
            label(cx, round(y_base - bh - 7, 1), f"{lat_ms:.1f}", 11.0, INK, 700),
            label(cx, round(y_base - bh - 22, 1), f"{tok} tok", 9.6, MUTED, 400),
        ]
        l1, l2 = lbl.split("\n")
        body += [label(cx, y_base + 20, l1, 11.0, INK, 700), label(cx, y_base + 36, l2, 10.2, MUTED, 400)]

    n_req = len(integ["observed_request_ids"])
    body += [
        box(42, 496, 916, 58, "#f4f7f9"),
        label(500, 518,
              f"Functional pass: {len(docs)}/2 docs retrieved | {n_req} unique request_ids | 0 PrivacyLogger leaks | Blue=ingest, Green=query (batch=1).",
              11.8, INK, 700),
        label(500, 540,
              "Attribution: temporal byte-offset window only (no correlation header). NOT retrieval quality, deletion, or Dify/RAGFlow/Java 1 compatibility.",
              10.5, MUTED, 400),
    ]
    write("p08b-owui-integration.svg",
          "Live Open WebUI v0.13.5 <-> local gtr-t5-base integration",
          "FUNCTIONAL COMPATIBILITY ONLY   /   2 SYNTHETIC DOCS   /   0 DELETE",
          body,
          "Source: open-webui-gtr-t5-base-int-001/{integration-summary,store-probe-summary}.json (upstream_revision_verified=false).",
          note_size=11.0)


if __name__ == "__main__":
    observed()
    store_matrix()
    calibration_plot()
    fresh_calibration_plot()
    control_relocation_plot()
    clock_jitter_plot()
    t0_c1_c2_consistency_plot()
    p08b_real_model_smoke_plot()
    p08b_owui_integration_plot()
    flow("scanner.svg", "Offline Open WebUI scanner (v0, schema 2)", [
        [("Verified inputs & InspectionScope", "Snapshot copy + full registry (incl. neg control) + optional mappings.")],
        [("Raw bytes (streaming)", "All files, WAL, segments; SHA-256 + all_zero."), ("SQLite copies (mode=ro)", "webui.db + Chroma 1.5.9 (no FTS5 double).")],
        [("Separate units & null unknowns", "Bytes, files, text, records; no subtract."), ("Contamination & privacy guard", "All hits checked; names hashed; 0700/0600.")],
        [("quiesced_snapshot_eligible vs qualify_baseline.py", "Generic scanner stays valid post-deletion; HNSW decode & API check pending.")]],
        "Validated on P05A copy (open-webui-p05c-001; r1/r2/r3 identical); no deletion executed.",
        status="IMPLEMENTED & P05C-VALIDATED   /   OFFLINE ONLY   /   NO DELETION",
        head_size=21, detail_size=15, note_size=17)
    flow("restart-control.svg", "Separating restart effects from deletion", [
        [("Frozen T0: golden tar + 2 external volume-nocopy clones", "ml1-open-webui_data read-only; verify M0, MC0/MD0 (+root mode/uid/gid); cache/ SHA-256.")],
        [("Branch C · Control (1st, :8311)", "external vol; signin + GET; NO DELETE."), ("Branch D · Treatment (2nd, :8312)", "external vol; signin + GET; 1 DELETE.")],
        [("Hold to t_deadline = t_act0 + W_obs", "No DELETE; W_obs TBD calibration; stop."), ("1 DELETE -> max(t_deadline, +settle)", "No retry; skew flagged; stop (Exit 0).")],
        [("Quiesced scan (36c2fb6) + cache/ & docker diff + T0/C1/D1", "C1 preserves target+retained. Never run qualify_baseline.py on D1; file loss != DB row loss.")]],
        "C1 measures combined non-delete effects. Sequential pilot (order confound noted); not yet executed.",
        head_size=19, detail_size=14, note_size=14)
    flow("p05-offline-pipeline.svg", "Integrated offline P05 engineering pipeline (F1-F7, v4)", [
        [("F1 Preservation (published 6c9fef3)", "PAX/ustar + v2 root/interior manifests."), ("F2 Preparation (draft, schema 2)", "Shared validator, state, resource status.")],
        [("F3 Calibration (schema 4, offline)", "p95 heuristic; completed=False default."), ("F5/F6 Simulation (schema 4, fake clock)", "F2+F3 handoff; fail-closed defaults.")],
        [("F4 Evaluation (schema 4, internal)", "delete=unknown default; shared validator."), ("F7 Reporting (schema 4, internal)", "Cross-field check; Wilson score CI.")],
        [("Strict offline boundary (ZERO Docker / HTTP / real data / survival.csv writes)", "All verdicts carry execution_authorized=false; real runtime checks deferred to authorized execution.")]],
        "Implemented & synthetically tested offline only. Not measured deletion evidence; source_run_id blank.",
        status="OFFLINE INFRASTRUCTURE   /   SYNTHETIC ONLY   /   NOT EXECUTED",
        head_size=19, detail_size=14, note_size=14)
    flow("p05f-r3-measured-evidence-verification.svg", "Measured-evidence verification path (M1-M6)", [
        [("External expected SHA-256 pins (M2, M6)", "Parent & nested scan manifests pinned outside dir."), ("Single-read bounded byte buffer (M1)", "O_NOFOLLOW, no symlinks/dups, hash before parse.")],
        [("Verified supplemental & cache JSON (M3)", "Uploads, DB counts, Chroma, exec, 1 MiB tar stream."), ("Historical wrapper & null honesty", "Null files_sha256 kept None; explicit wrapper ID.")],
        [("Mandatory 0700/0600 attempt ledger (M5)", "Read-only create=False check; fail closed if absent."), ("No mutable caller bundle boundary (M4)", "Public view frozen; private parse -> evaluator.")],
        [("Combined load_and_evaluate_measured_pair() -> F4 validation -> F7 safe reporting", "Zero live DELETE, zero ledger created, zero survival.csv writes; historical R1/C2 verified read-only.")]],
        "Offline hardening of 9e72d91 (synthetic tests + R1/C2 read-only compat). Not live deletion evidence; source_run_id blank.",
        status="OFFLINE HARDENING (M1-M6)   /   NO LIVE DELETE",
        head_size=18, detail_size=13.5, note_size=13.2)
    flow("p08b-embedding-endpoint.svg", "Local gtr-t5-base embedding endpoint (P08b v3)", [
        [("Callers (Open WebUI / Dify / RAGFlow)", "/v1/embeddings & /v1/models (Java 1: Ollama)"), ("Loopback & Auth (127.0.0.1:8340)", "Bearer on serve; offline CLI needs no key")],
        [("Request Validator (protocol.py)", "No dup keys/NaN/token-IDs; measured L2 norm"), ("HTTP & Lifecycle (service.py)", "HTTP=16 vs infer=1; bounded load; drain")],
        [("Manifest v2 & dir_fd (backends.py)", "12 files; canonical ID+SHA; create-manifest"), ("Synthetic Backend (dev/tests ONLY)", "SHA-256 unit vecs; refused in research")],
        [("gtr-t5-base (9801579c, Apache-2.0)", "T5Enc->Pool->Dense->3_Norm (CPU FP32 OK)"), ("PrivacyLogger (allowlist JSON only)", "Scalars only; 0 leaks (stderr warns mixed)")]],
        "Offline real-model smoke validated (gtr-t5-base-p08b-001, CPU FP32, synthetic text); no app integration claimed.",
        status="IMPLEMENTED (V3)   /   OFFLINE CPU FP32 SMOKE VERIFIED   /   NO APP INTEGRATION",
        head_size=17.5, detail_size=12.6, note_size=12.6)
    native_delete_flow()
