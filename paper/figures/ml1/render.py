"""Rebuild ML1 vector figures with Python 3 and PyYAML."""
from pathlib import Path
from html import escape
import yaml

OUT = Path(__file__).resolve().parent
RUN = OUT.parents[2] / "experiments/ml1/open-webui-p05a-001/run.yaml"
INK, GREEN, BLUE = "#112d41", "#00695c", "#235895"


def label(x, y, value, size=22, color=INK, weight=400, anchor="middle"):
    return (f'<text x="{x}" y="{y}" text-anchor="{anchor}" font-family="DejaVu Sans" '
            f'font-size="{size}" font-weight="{weight}" fill="{color}">{escape(str(value))}</text>')


def box(x, y, w, h, fill):
    return f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="9" fill="{fill}"/>'


def write(name, title, status, body, note):
    svg = ['<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1000 610" width="1000" height="610">',
           f'<title>{escape(title)}</title>', box(0, 0, 1000, 610, "white"),
           label(40, 39, status, 19, GREEN, 700, "start"),
           label(40, 85, title, 32, INK, 700, "start"), *body,
           label(500, 582, note, 19), '</svg>']
    (OUT / name).write_text("\n".join(svg) + "\n", encoding="utf-8")


def flow(name, title, rows, note):
    body = []
    for i, row in enumerate(rows):
        y = 111 + 114*i
        w = 920 if len(row) == 1 else 444
        for j, (heading, detail) in enumerate(row):
            x = 40 + 476*j
            color = BLUE if j else GREEN
            body += [box(x, y, w, 82, "#edf3fa" if j else "#e6f4f1"),
                     label(x+w//2, y+32, heading, 23, color, 700),
                     label(x+w//2, y+62, detail, 19)]
        if i < len(rows)-1:
            for x in [262, 738]:
                body.append(f'<path d="M{x} {y+85}v22m-6 -6l6 6 6 -6" stroke="{INK}" fill="none" stroke-width="2"/>')
    write(name, title, "PROPOSED METHOD", body, note)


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
    flow("scanner.svg", "How the scanner will check a snapshot", [
        [("Stopped application snapshot and verified marker registry", "Keep the registry outside the scanned files.")],
        [("Raw bytes", "Search files, journals and segments."), ("Logical records", "Query SQLite copies with side files.")],
        [("Count exact matches", "Record unreadable files and exclusions."), ("Link records to documents", "Check Chroma text and vector records.")],
        [("Report hits and coverage separately for each store", "Keep unknown counts blank. Flag any match for the never-uploaded marker.")]],
        "A scan can find a marker even when some files could not be read.")
    flow("restart-control.svg", "Separating restart effects from deletion", [
        [("Preserve the populated baseline", "Verify two isolated copies from the same stopped state.")],
        [("Control copy", "Start and sign in as the target user."), ("Deletion copy", "Start and sign in as the target user.")],
        [("Wait without deleting", "Match timing and observation steps."), ("Delete the target file", "Record the API response and timing.")],
        [("Stop both copies and scan with the same scanner revision", "Compare each with the baseline, then compare the two branches.")]],
        "Check the retained file in both copies. Keep the negative control outside the application.")
