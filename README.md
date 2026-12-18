# verifiable-deletion

Trace each synthetic upload to its document, chunks, embeddings and cache. The control plane freezes uploads, groups exclusive pieces by store, queues deletion and evaluates the returned evidence.

**Research prototype.** This checkout contains Java 1 and shared interfaces. Java 2 handlers, audit and verdict services, and ML workers are separate team work. A stub can produce VERIFIED without erasing anything. Use synthetic data only.

## Find your work

Choose your role to see the folders you own, what to put in them and who needs the result. The [team rules](DOCUMENTATION.md) cover updates and review.

| Start here | Responsibility |
| --- | --- |
| [Java 1 · Amaan](docs/java1/README.md) | Control plane, lineage, reference app and comparison |
| [Java 2 · Mahi](docs/java2/README.md) | Store handlers, audit, verdict and dashboard |
| [ML 1 · Nehal](docs/ml1/README.md) | App deployments, independent scans and early ML |
| [ML 2 · Mridul](docs/ml2/README.md) | Models, retained-data twins and forgetting checks |
| [ML 3 · Navistha](docs/ml3/README.md) | Unlearning methods, escalation and worker |

## How the pieces fit

- [Follow one deletion](docs/architecture/README.md) for the workflow, owner map, implementation status and integration milestones.
- [Decisions](decisions/README.md) explain build choices and unresolved interfaces.
- [Java modules](platform/README.md), [ML](ml/README.md), [studies](studies/README.md) and [paper](paper/README.md) describe planned outputs and how to validate them.

A planned component starts with a short guide or a template. Suggested filenames are examples. Files ending in `.example` are blank forms to copy. Only modules listed in the Maven POMs are built. A fresh Git clone includes every work area. See [shared service setup](infra/README.md) and [local data storage](shared/README.md).

## Test with Docker

With a running Linux Docker engine, JDK 25 and network access, run `.\scripts\java1\verify.ps1` in PowerShell from the root (file `scripts/java1/verify.ps1`). It starts the Maven tests via Testcontainers, checks all eleven required integration suites ran without skips, and runs the scorer. No existing app database is required. On Bash run `cd platform && bash mvnw -B clean verify` and check the Surefire reports for skipped tests.

V3 adds migrations V201 and V202. Apply them together on a disposable environment first. Use the new services with the upgraded schema. V2 inserts targeting the previous unique constraint are incompatible with the new locator index.

## Database time zone

Maven starts the test JVMs in UTC. For an IDE launch of a test or service, use `-Duser.timezone=UTC` in the Java VM options. Use the same option before `-jar` when launching the adapters. A PostgreSQL startup error about `Asia/Calcutta` happens before Flyway runs. Setting the JVM zone avoids the unsupported alias without changing the Windows clock.

## Run locally

Use JDK 25, Docker with Linux containers and Compose v2. The first build downloads Maven, dependencies and test images. On Windows use a short path such as C:\vd and run these commands in PowerShell at the project root.

```powershell
if (!(Test-Path .env)) { Copy-Item infra/.env.example .env }
docker compose --env-file .env -f infra/base.yml up -d postgres rabbitmq redis minio
Set-Location platform
.\mvnw.cmd -B verify
java "-Duser.timezone=UTC" -jar control-plane/api/target/api-0.1.0-SNAPSHOT.jar "--spring.profiles.active=local,stub-handlers"
```

On Bash use `cp -n`, `cd` and `bash mvnw -B verify`. Keep the default java1 ports for this demo. Compose reads .env. Export changed settings separately for the Java processes. Wait for the database and broker to start. From a second terminal at the root run the reference app with offline hashing.

```powershell
java "-Duser.timezone=UTC" -jar platform/reference-app/target/reference-app-0.1.0-SNAPSHOT.jar --spring.profiles.active=local
```

Check `http://127.0.0.1:8100/actuator/health` and `http://127.0.0.1:8110/actuator/health`. The reference app has no user authentication. Keep it local. Both apps must use the same PostgreSQL database for the upload lock. Stop each JVM with Ctrl+C and run `docker compose --env-file .env -f infra/base.yml down` from the root. Volumes persist.

## Working alongside other roles

Use a separate checkout or environment file per role. Set `ID`, `COMPOSE_PROJECT_NAME` and every relevant published port in your local `.env`. Port ranges are 8100–8199 for java1, 8200–8299 for java2, 8300–8399 for ml1, 8400–8499 for ml2 and 8500–8599 for ml3. A different project name alone cannot prevent port collisions. Match service URLs, ports and credentials in each app. Keep `--env-file .env` on Compose commands from the root.

The Java 2 profile adds MySQL and Elasticsearch. After choosing unused ports, check the resolved configuration with `docker compose --env-file .env -f infra/base.yml --profile java2 config -q`. Use `up -d` in place of `config -q` to start it. ML setup belongs to each runnable package in the [ML guide](ml/README.md).

## Smoke test

From PowerShell, submit a fresh synthetic ID with no known data. Expect an immediate VERIFIED response explaining the empty plan. Repeating the identical request must return the same request ID.

```powershell
$id = [guid]::NewGuid().ToString()
$body = @{schemaVersion='0.1'; subjectId="demo-$id"; idempotencyKey=$id} | ConvertTo-Json
Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8100/api/v1/deletion-requests -Headers @{'X-API-Key'='dev-only-client-key'} -ContentType application/json -Body $body
```

Use the public keys only with the local profile. Outside local set distinct random VD_CLIENT_KEY, VD_APP_KEY, VD_ADMIN_KEY and VD_PSEUDONYM_SECRET values of at least 32 characters. Never combine stub handlers with real workers.

## Team interfaces

- `contracts/schemas` and `contracts/examples` hold draft messages. Contract 11 currently means lineage upload. Resolve its numbering with ML before signing. See [locator formats](docs/java1/LOCATORS.md).
- [Request states](docs/java1/state-machine.md), [retention](docs/java1/retention.md) and [unlearning](docs/java1/unlearning.md) describe the control plane. A 409 during an active reference upload means retry after it finishes.
- Start in [DOCUMENTATION.md](DOCUMENTATION.md) for owners and change rules. Run [the comparison](studies/fides-comparison/README.md) only with independent scans.
