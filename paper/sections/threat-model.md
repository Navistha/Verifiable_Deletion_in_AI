# Threat model and scope (java1 draft)

Owner: java1. Status: DRAFT. It states what "verified deletion" protects against in *this* system
and what it does not. A claim the paper makes must fit inside this page.

## What we claim

A VERIFIED decision records accepted evidence for eligible, reported locations. Shared and held pieces may remain. A DELETED report requires forced cleanup and a clean scan. NOT_FOUND requires a clean scan. With STRICT model policy, applicable model checks must pass. An empty plan or simulated worker can yield VERIFIED without a physical deletion. Report the plan, policy, worker identity and independent scans alongside the status.

This is a claim about verifiable deletion in a research prototype. It is **not** a claim of legal
compliance with any regulation.

## Actors and trust

| Actor | Trusted for | Not trusted for | Control |
| --- | --- | --- | --- |
| Client filing requests (CLIENT key) | naming the subject to delete | other subjects' requests | API key, one open request per subject, key bound to subject and reason |
| App reporting lineage (APP key) | describing what it wrote | anything else | API key; contract 11 validation; app cannot read or delete |
| Operator (ADMIN key) | retrying or closing a stuck request, with a reason | rewriting history | inspect request history and verify separate audit coverage |
| Store handlers (java2) | executing deletion and reporting evidence | being right without evidence | completion rule requires a scan; malformed results dead-lettered |
| ML worker (ml3) | unlearning and running checks | claiming success without checks | at least one check, all passed |
| Message bus | delivery, eventually | exactly-once, ordering | idempotent consumers, attempt numbers, outbox |
| Network peers | nothing | anything | all API calls need a key; dev-only keys refused outside the `local` profile |

## Failures in scope to exercise

Crashes between saving and sending, duplicate and late messages, concurrent results, uploads racing a
deletion, silent stores, stores without a queue, malformed or misaddressed results, a model that
stays silent for hours, and data a retention rule must keep. See the [method](method-control-plane.md) for test targets.

## Out of scope (the limits a reviewer should hear from us first)

1. **Unreported data.** A component that writes user data without reporting lineage, or an app table
   an adapter does not know, is invisible to planning. The study *measures* this gap against
   independent scanners. It does not close it.
2. **Copies outside the system:** backups, replicas, logs, exports, a user's own downloads,
   third-party processors. Deleting these needs policy and tooling we do not model.
3. **Malicious stores or handlers.** A handler that lies about its scan defeats the proof. The audit
   log and verdict (java2) can make lies detectable after the fact but cannot prevent them.
4. **Physical remanence.** "Gone" means not readable through the store's interface after its own
   cleanup. We do not claim the bytes are overwritten on disk.
5. **Model memorisation beyond the checks.** A passed forgetting check is evidence against the chosen
   attacks at the chosen threshold, not proof that no attack can recover the data.
6. **Compromised keys.** One key per role (several for rotation). A leaked APP key can write false
   lineage. Per-app identity is future work.
7. **Pseudonym secrecy.** Tombstones use an HMAC of the subject id. If the secret leaks, the pseudonym
   can be linked back to a known id by brute force over candidate ids.
