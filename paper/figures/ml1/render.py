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
        [("Frozen T0: golden tar + 2 external volume-nocopy clones", "ml1-open-webui_data read-only; verify M0 == M0_after, MC0/MD0 per archive rules; cache/ SHA-256.")],
        [("Branch C · Control (1st, :8311)", "external vol; signin + GET; NO DELETE."), ("Branch D · Treatment (2nd, :8312)", "external vol; signin + GET; 1 DELETE.")],
        [("Hold to t_deadline = t_act0 + W_obs", "No DELETE; W_obs TBD Step E; stop."), ("1 DELETE -> max(t_deadline, +settle)", "No retry; skew flagged; stop (Exit 0).")],
        [("Quiesced scan (36c2fb6) + cache/ & docker diff + T0/C1/D1", "C1 preserves target+retained. Never run qualify_baseline.py on D1; file loss != DB row loss.")]],
        "C1 measures combined non-delete effects. Sequential pilot (order confound noted); not yet executed.",
        head_size=19, detail_size=14, note_size=14)
