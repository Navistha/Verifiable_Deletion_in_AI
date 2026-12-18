package org.verifiabledeletion.api.web;

import org.springframework.http.HttpStatus;
import org.springframework.http.MediaType;
import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RestController;
import org.verifiabledeletion.api.request.DeletionRequestRecord;
import org.verifiabledeletion.api.request.DeletionRequestRepository;
import org.verifiabledeletion.api.request.DeletionService;
import org.verifiabledeletion.api.request.RequestNotFoundException;
import org.verifiabledeletion.api.request.SubmitResult;

import tools.jackson.databind.json.JsonMapper;

import java.net.URI;
import java.util.List;
import java.util.Map;
import java.util.UUID;

/**
 * Step 4: the front desk.
 *
 *   POST /api/v1/deletion-requests       body = contract 1 JSON
 *        202 Accepted + Location header   new request
 *        200 OK                           same idempotency key as before: the earlier request
 *        400 Bad Request                  body breaks contract 1
 *        409 Conflict                     the subject already has an open request (body names it)
 *   GET  /api/v1/deletion-requests/{id}  status, per-store progress and history
 *
 *   Admin actions, only for a request stuck in PARTIALLY_DONE (otherwise 409):
 *   POST /api/v1/deletion-requests/{id}/retry   ask the failed stores again, with a fresh budget
 *   POST /api/v1/deletion-requests/{id}/close   body {"reason": "..."}: give up, status FAILED
 *
 * The body is taken as a raw String on purpose: we validate it against the JSON Schema
 * BEFORE turning it into Java objects, exactly as the plan requires.
 */
@RestController
@RequestMapping("/api/v1/deletion-requests")
public class DeletionRequestController {

    private final DeletionService deletions;
    private final DeletionRequestRepository repo;
    private final JsonMapper json;

    public DeletionRequestController(DeletionService deletions, DeletionRequestRepository repo, JsonMapper json) {
        this.deletions = deletions;
        this.repo = repo;
        this.json = json;
    }

    @PostMapping(consumes = MediaType.APPLICATION_JSON_VALUE)
    public ResponseEntity<Map<String, Object>> submit(@RequestBody String body) {
        SubmitResult result = deletions.submit(body);
        DeletionRequestRecord r = result.request();
        Map<String, Object> response = Map.of("requestId", r.id(), "status", r.status(), "created", result.created());
        if (!result.created()) {
            return ResponseEntity.ok(response);
        }
        return ResponseEntity.status(HttpStatus.ACCEPTED)
                .location(URI.create("/api/v1/deletion-requests/" + r.id()))
                .body(response);
    }

    @GetMapping("/{id}")
    public RequestView get(@PathVariable UUID id) {
        DeletionRequestRecord r = repo.findById(id).orElseThrow(() -> new RequestNotFoundException(id));
        return RequestView.of(r, repo.tasks(id), repo.retained(id), repo.events(id), json);
    }

    @PostMapping("/{id}/retry")
    public Map<String, Object> retry(@PathVariable UUID id) {
        List<String> stores = deletions.retry(id);
        return Map.of("requestId", id, "retriedStores", stores);
    }

    public record CloseBody(String reason) {
    }

    @PostMapping(path = "/{id}/close", consumes = MediaType.APPLICATION_JSON_VALUE)
    public RequestView close(@PathVariable UUID id, @RequestBody CloseBody body) {
        deletions.close(id, body.reason());
        return get(id);
    }
}
