"""Drives one Fides erasure run against the reference app's PostgreSQL tables.

    python run_erasure.py --fides http://localhost:58080 --db-host localhost --db-port 55432 \
        --db-name app --subjects alice,bob --out <run folder>

Steps (Fides REST API, ethyca-fides 2.86.2): token -> postgres connection + secrets -> dataset
(fides/refapp-dataset.yml) -> erasure policy (fides/erasure-policy.md) -> one privacy request per
subject (identity external_id) -> wait -> write claims.csv rows and fides-requests.json.
Needs FIDES_CLIENT_ID / FIDES_CLIENT_SECRET (the server's root OAuth client) in the environment.
"""
import argparse, json, os, sys, time
from pathlib import Path

import requests
import yaml

HERE = Path(__file__).resolve().parent


def main():
    a = argparse.ArgumentParser()
    a.add_argument("--fides", required=True)
    a.add_argument("--db-host", required=True)
    a.add_argument("--db-port", type=int, default=5432)
    a.add_argument("--db-name", required=True)
    a.add_argument("--db-user", default="postgres")
    a.add_argument("--db-password", default=os.environ.get("APP_DB_PASSWORD", "dev"))
    a.add_argument("--subjects", required=True)
    a.add_argument("--out", required=True)
    a.add_argument("--dataset", default="refapp-dataset.yml", help="file in fides/ to load")
    args = a.parse_args()
    api = args.fides.rstrip("/") + "/api/v1"
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    tok = requests.post(f"{api}/oauth/token", data={
        "client_id": os.environ["FIDES_CLIENT_ID"], "client_secret": os.environ["FIDES_CLIENT_SECRET"],
        "grant_type": "client_credentials"}).json()["access_token"]
    s = requests.Session()
    s.headers["Authorization"] = f"Bearer {tok}"

    def call(method, path, body=None, ok=(200, 201)):
        r = s.request(method, f"{api}{path}", json=body)
        if r.status_code not in ok:
            sys.exit(f"{method} {path} -> {r.status_code}: {r.text[:2000]}")
        data = r.json() if r.content else None
        failed = data.get("failed") if isinstance(data, dict) else None
        if failed:
            sys.exit(f"{method} {path} partly failed: {json.dumps(failed)[:2000]}")
        return data

    call("PATCH", "/connection", [{"name": "refapp postgres", "key": "refapp_pg",
                                    "connection_type": "postgres", "access": "write"}])
    call("PUT", "/connection/refapp_pg/secret", {
        "host": args.db_host, "port": args.db_port, "dbname": args.db_name,
        "username": args.db_user, "password": args.db_password, "db_schema": "refapp"})

    dataset = yaml.safe_load((HERE / args.dataset).read_text())["dataset"][0]
    call("POST", "/dataset/upsert", [dataset])
    call("PATCH", "/connection/refapp_pg/datasetconfig",
         [{"fides_key": "refapp_postgres", "ctl_dataset_fides_key": "refapp_postgres"}])

    call("PATCH", "/dsr/policy", [{"name": "vd erasure", "key": "vd_erasure"}])
    call("PATCH", "/dsr/policy/vd_erasure/rule", [{
        "name": "erase user content", "key": "erase_user_content", "action_type": "erasure",
        "masking_strategy": {"strategy": "string_rewrite", "configuration": {"rewrite_value": "MASKED"}}}])
    call("PATCH", "/dsr/policy/vd_erasure/rule/erase_user_content/target", [
        {"name": "content", "key": "content", "data_category": "user.content"},
        {"name": "unique id", "key": "unique_id", "data_category": "user.unique_id"}])

    requests_made = {}
    for subject in args.subjects.split(","):
        r = call("POST", "/privacy-request", [{"identity": {"external_id": subject}, "policy_key": "vd_erasure"}])
        requests_made[subject] = r["succeeded"][0]["id"]

    final = {}
    deadline = time.time() + 600
    while time.time() < deadline and len(final) < len(requests_made):
        for subject, rid in requests_made.items():
            if subject in final:
                continue
            item = call("GET", f"/privacy-request?request_id={rid}&verbose=true")["items"][0]
            if item["status"] in ("complete", "error", "canceled", "denied"):
                final[subject] = item
        time.sleep(2)

    (out / "fides-requests.json").write_text(json.dumps(final, indent=2, default=str))
    with open(out / "claims.csv", "a") as f:
        if f.tell() == 0:
            f.write("tool,subject,claimed_complete,evidence\n")
        for subject in requests_made:
            status = final.get(subject, {}).get("status", "timeout")
            f.write(f"fides,{subject},{str(status == 'complete').lower()},query-log\n")
            print(f"{subject}: {status}")


if __name__ == "__main__":
    main()
