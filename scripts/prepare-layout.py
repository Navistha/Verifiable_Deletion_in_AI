"""Check the agreed work areas after extraction or cloning. No files are changed."""
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FOLDERS = (
    "contracts/openapi",
    "docs/checkpoints/month-01",
    "docs/checkpoints/month-02",
    "docs/checkpoints/month-03",
    "docs/checkpoints/month-04",
    "docs/checkpoints/month-05",
    "docs/checkpoints/month-06",
    "docs/checkpoints/month-07",
    "docs/checkpoints/month-08",
    "docs/checkpoints/month-09",
    "docs/checkpoints/month-final",
    "docs/java2",
    "docs/ml1",
    "docs/ml2",
    "docs/ml3",
    "experiments/java1",
    "experiments/java2",
    "experiments/ml1",
    "experiments/ml2",
    "experiments/ml3",
    "ml/apps-audit/audit-runs",
    "ml/apps-audit/canaries",
    "ml/apps-audit/deployments/dify",
    "ml/apps-audit/deployments/open-webui",
    "ml/apps-audit/deployments/ragflow",
    "ml/apps-audit/scanners",
    "ml/early-ml/embeddings",
    "ml/early-ml/neggrad",
    "ml/early-ml/output-check",
    "ml/early-ml/rep-probe",
    "ml/early-ml/scrub",
    "ml/early-ml/split",
    "ml/early-ml/twin",
    "ml/models/checks",
    "ml/models/data",
    "ml/models/tier1",
    "ml/models/tier2-lora",
    "ml/unlearning/gate",
    "ml/unlearning/ladder-study",
    "ml/unlearning/mediator",
    "ml/unlearning/methods",
    "ml/unlearning/worker",
    "paper/build",
    "paper/figures/java1",
    "paper/figures/java2",
    "paper/figures/ml1",
    "paper/figures/ml2",
    "paper/figures/ml3",
    "platform/audit",
    "platform/dashboard",
    "platform/graph-stores",
    "platform/handlers/minio",
    "platform/handlers/mysql",
    "platform/handlers/pgvector",
    "platform/handlers/postgres",
    "platform/handlers/redis",
    "platform/handlers/search-index",
    "platform/handlers/sqlite",
    "platform/verdict",
    "registry/java1",
    "registry/java2",
    "registry/ml1",
    "registry/ml2",
    "registry/ml3",
    "scripts/clean-clone",
    "scripts/java2",
    "scripts/ml1",
    "scripts/ml2",
    "scripts/ml3",
    "shared",
    "studies/reliability-control-plane",
    "studies/reliability-stores-log",
    "studies/storage-erasure",
)

def main():
    missing = []
    for name in FOLDERS:
        folder = ROOT / name
        if not folder.is_dir() or not any(
            p.is_file() and p.name != ".gitkeep" and p.stat().st_size
            for p in folder.iterdir()
        ):
            missing.append(name)
    if missing:
        raise SystemExit("Missing or empty work areas:\n" + "\n".join(missing))
    print(f"Checked {len(FOLDERS)} work areas. All contain files.")


if __name__ == "__main__":
    main()
