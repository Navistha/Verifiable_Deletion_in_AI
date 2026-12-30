"""Rebuild ML1 vector figures with Python 3 and PyYAML."""
import csv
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


if __name__ == "__main__":
    observed()
    store_matrix()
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
    native_delete_flow()
