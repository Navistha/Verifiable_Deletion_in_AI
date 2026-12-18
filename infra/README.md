# Local services

[All roles](../README.md) · [Team rules](../DOCUMENTATION.md)

Copy [.env.example](.env.example) to the project root as `.env`. Choose the role and port block shown there. Check for collisions before starting services. Match changed ports in the apps. Keep credentials out of Git.

Run `docker compose --env-file .env -f infra/base.yml config -q` at the root. For Java 2 add `--profile java2` before `config`. The [root guide](../README.md) has startup and shutdown commands. Coordinate changes to the shared services with all owners. Record the changed image, port or volume and the test command in the pull request.
