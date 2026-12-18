package org.verifiabledeletion.api;

import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.springframework.amqp.core.Message;
import org.springframework.amqp.core.MessageBuilder;
import org.springframework.amqp.rabbit.core.RabbitTemplate;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.boot.test.web.server.LocalServerPort;
import org.springframework.context.annotation.Import;
import org.springframework.http.MediaType;
import org.springframework.http.ResponseEntity;
import org.springframework.jdbc.core.simple.JdbcClient;
import org.springframework.test.context.ActiveProfiles;
import org.springframework.web.client.RestClient;
import org.verifiabledeletion.bus.BusProperties;
import org.verifiabledeletion.lineage.LineageService;
import tools.jackson.databind.JsonNode;
import tools.jackson.databind.json.JsonMapper;

import java.nio.charset.StandardCharsets;
import java.time.Duration;
import java.time.Instant;
import java.util.UUID;

import static org.assertj.core.api.Assertions.assertThat;
import static org.awaitility.Awaitility.await;

/**
 * Gate 1 of the plan, as a test: one fake request travels the whole path.
 *
 *   HTTP POST -> request saved + commands in outbox (one transaction)
 *             -> outbox relay -> RabbitMQ -> stub handler per store
 *             -> results queue -> verified-completion rule -> VERIFIED
 *             -> lineage cleaned, tombstone written
 *
 * Plus the failure paths: a store that keeps failing, a store that never answers,
 * a duplicate submit, a malformed request, and a malformed result message.
 */
@SpringBootTest(webEnvironment = SpringBootTest.WebEnvironment.RANDOM_PORT, properties = {
        "vd.bus.stores=postgres,pgvector,redis,minio,flaky,silent",
        "vd.bus.max-attempts=3",
        "vd.bus.first-retry-after=300ms",
        "vd.bus.relay-interval=100ms",
        "vd.deletion.jobs-interval=100ms",
        "vd.stub.failing-stores=flaky",
        "vd.stub.silent-stores=silent",
        "vd.stub.leaky-models=model-leaky",
        "spring.rabbitmq.listener.simple.retry.initial-interval=50ms",
        "spring.rabbitmq.listener.simple.concurrency=4", // results are handled in parallel, as in production
        "vd.allow-dev-defaults=true"
})
@ActiveProfiles("stub-handlers")
@Import(TestInfrastructure.class)
class EndToEndTest {

    private static final Duration WAIT = Duration.ofSeconds(30);

    @LocalServerPort
    int port;

    @Autowired
    JsonMapper json;

    @Autowired
    JdbcClient jdbc;

    @Autowired
    LineageService lineage;

    @Autowired
    RabbitTemplate rabbit;

    RestClient http;   // CLIENT key: files requests, reads status
    RestClient app;    // APP key: reports uploads
    RestClient admin;  // ADMIN key: retry and close
    RestClient nobody; // no key at all

    @BeforeEach
    void setUp() {
        http = client("dev-only-client-key");
        app = client("dev-only-app-key");
        admin = client("dev-only-admin-key");
        nobody = client(null);
    }

    private RestClient client(String apiKey) {
        RestClient.Builder builder = RestClient.builder()
                .baseUrl("http://localhost:" + port)
                .defaultStatusHandler(status -> true, (req, res) -> { }); // let tests look at 4xx/5xx themselves
        if (apiKey != null) {
            builder.defaultHeader("X-API-Key", apiKey);
        }
        return builder.build();
    }

    // ------------------------------------------------------------------ helpers

    private void upload(String subject, String docId, String... stores) {
        StringBuilder derived = new StringBuilder();
        for (String store : stores) {
            if (!derived.isEmpty()) {
                derived.append(',');
            }
            derived.append("""
                    {"kind":"CHUNK","store":"%s","locator":"%s:%s","contentHash":null,"derivedFrom":null}"""
                    .formatted(store, store, docId));
        }
        String body = """
                {"schemaVersion":"0.1","subjectId":"%s",
                 "document":{"kind":"DOCUMENT","store":"minio","locator":"uploads/%s","contentHash":null,"derivedFrom":null},
                 "derived":[%s]}""".formatted(subject, docId, derived);
        ResponseEntity<Void> res = app.post().uri("/api/v1/lineage/uploads")
                .contentType(MediaType.APPLICATION_JSON).body(body).retrieve().toBodilessEntity();
        assertThat(res.getStatusCode().value()).isEqualTo(201);
    }

    private ResponseEntity<String> submit(String subject, String key) {
        String body = """
                {"schemaVersion":"0.1","subjectId":"%s","idempotencyKey":"%s"}""".formatted(subject, key);
        return http.post().uri("/api/v1/deletion-requests")
                .contentType(MediaType.APPLICATION_JSON).body(body).retrieve().toEntity(String.class);
    }

    private UUID submitNew(String subject) {
        ResponseEntity<String> res = submit(subject, "key-" + UUID.randomUUID());
        assertThat(res.getStatusCode().value()).isEqualTo(202);
        return UUID.fromString(json.readTree(res.getBody()).get("requestId").asString());
    }

    private JsonNode view(UUID id) {
        return json.readTree(http.get().uri("/api/v1/deletion-requests/{id}", id).retrieve().body(String.class));
    }

    private String status(UUID id) {
        return view(id).get("status").asString();
    }

    private JsonNode store(JsonNode view, String name) {
        for (JsonNode s : view.get("stores")) {
            if (s.get("store").asString().equals(name)) {
                return s;
            }
        }
        throw new AssertionError("no store " + name);
    }

    // ------------------------------------------------------------------ tests

    @Test
    void oneFakeRequestRunsEndToEndAndIsVerified() {
        upload("alice", "doc-1", "postgres", "pgvector", "redis");

        UUID id = submitNew("alice");

        await().atMost(WAIT).until(() -> status(id).equals("VERIFIED"));
        JsonNode view = view(id);
        assertThat(view.get("stores")).hasSize(4); // minio (the document) + the three derived stores
        view.get("stores").forEach(s -> assertThat(s.get("state").asString()).isEqualTo("REPORTED"));
        assertThat(view.get("history")).extracting(e -> e.get("to").asString())
                .containsExactly("RECEIVED", "FANNED_OUT", "VERIFIED");
        assertThat(lineage.reachable("alice")).isEmpty();
        assertThat(jdbc.sql("select count(*) from lineage_tombstone where request_id = :id")
                .param("id", id).query(Integer.class).single()).isEqualTo(1);
    }

    private void uploadTrainedOn(String subject, String docId, String model) {
        String body = """
                {"schemaVersion":"0.1","subjectId":"%s",
                 "document":{"kind":"DOCUMENT","store":"minio","locator":"uploads/%s"},
                 "derived":[{"kind":"MODEL_SHARD","store":"%s","locator":"train-set-1:%s"}]}"""
                .formatted(subject, docId, model, docId);
        assertThat(app.post().uri("/api/v1/lineage/uploads").contentType(MediaType.APPLICATION_JSON)
                .body(body).retrieve().toBodilessEntity().getStatusCode().value()).isEqualTo(201);
    }

    @Test
    void dataUsedForTrainingIsVerifiedOnlyAfterTheModelProvesItForgot() {
        uploadTrainedOn("trained-ok", "doc-t1", "model-good");
        UUID ok = submitNew("trained-ok");
        await().atMost(WAIT).until(() -> status(ok).equals("VERIFIED"));
        assertThat(view(ok).get("modelBranch").asString()).isEqualTo("REPORTED");
        assertThat(store(view(ok), "model:model-good").get("note").asString()).isEqualTo("proven");

        uploadTrainedOn("trained-leaky", "doc-t2", "model-leaky");
        UUID leaky = submitNew("trained-leaky");
        await().atMost(WAIT).until(() -> status(leaky).equals("PARTIALLY_DONE"));
        JsonNode view = view(leaky);
        assertThat(view.get("modelBranch").asString()).isEqualTo("NOT_COVERED");
        assertThat(store(view, "minio").get("state").asString()).isEqualTo("REPORTED");
        assertThat(store(view, "model:model-leaky").get("note").asString()).contains("membership-inference");
    }

    @Test
    void sameIdempotencyKeyReturnsTheSameRequest() {
        upload("bob", "doc-2", "postgres");
        ResponseEntity<String> first = submit("bob", "bob-key-0001");
        ResponseEntity<String> second = submit("bob", "bob-key-0001");

        assertThat(first.getStatusCode().value()).isEqualTo(202);
        assertThat(second.getStatusCode().value()).isEqualTo(200);
        assertThat(json.readTree(second.getBody()).get("requestId"))
                .isEqualTo(json.readTree(first.getBody()).get("requestId"));

        // The same key for ANOTHER subject must not hand out bob's request.
        ResponseEntity<String> other = submit("mallory", "bob-key-0001");
        assertThat(other.getStatusCode().value()).isEqualTo(400);
        assertThat(other.getBody()).doesNotContain(json.readTree(first.getBody()).get("requestId").asString());
        // Keys of the retention release job are reserved.
        assertThat(submit("bob", "retention-release:" + UUID.randomUUID()).getStatusCode().value()).isEqualTo(400);
    }

    @Test
    void requestThatBreaksContractOneIsRejected() {
        ResponseEntity<String> res = http.post().uri("/api/v1/deletion-requests")
                .contentType(MediaType.APPLICATION_JSON)
                .body("""
                        {"schemaVersion":"0.1","subjectId":"carol","stores":["postgres"]}""")
                .retrieve().toEntity(String.class);

        assertThat(res.getStatusCode().value()).isEqualTo(400);
        assertThat(res.getBody()).contains("problems");
    }

    @Test
    void storeThatKeepsFailingIsRetriedThenRequestIsPartiallyDone() {
        upload("dave", "doc-4", "postgres", "flaky");

        UUID id = submitNew("dave");

        await().atMost(WAIT).until(() -> status(id).equals("PARTIALLY_DONE"));
        JsonNode flaky = store(view(id), "flaky");
        assertThat(flaky.get("state").asString()).isEqualTo("GAVE_UP");
        assertThat(flaky.get("attempts").asInt()).isEqualTo(3);
        assertThat(store(view(id), "postgres").get("state").asString()).isEqualTo("REPORTED");
        assertThat(lineage.reachable("dave")).isNotEmpty(); // not verified, so lineage is kept for a later retry
    }

    @Test
    void storeThatNeverAnswersIsRetriedByTimeoutThenGivenUp() {
        upload("erin", "doc-5", "silent");

        UUID id = submitNew("erin");

        await().atMost(WAIT).until(() -> status(id).equals("PARTIALLY_DONE"));
        JsonNode silent = store(view(id), "silent");
        assertThat(silent.get("state").asString()).isEqualTo("GAVE_UP");
        assertThat(silent.get("attempts").asInt()).isEqualTo(3);
    }

    @Test
    void subjectWithNoKnownDataIsVerifiedImmediatelyAndSaysWhy() {
        UUID id = submitNew("frank-never-uploaded");

        JsonNode view = view(id);
        assertThat(view.get("status").asString()).isEqualTo("VERIFIED");
        assertThat(view.get("history").get(1).get("reason").asString()).contains("no data");
    }

    @Test
    void uploadForASubjectBeingDeletedIsRefused() {
        upload("gina", "doc-7", "silent");
        submitNew("gina");

        ResponseEntity<Void> res = app.post().uri("/api/v1/lineage/uploads")
                .contentType(MediaType.APPLICATION_JSON)
                .body("""
                        {"schemaVersion":"0.1","subjectId":"gina","document":{"kind":"DOCUMENT","store":"minio","locator":"uploads/doc-8"},"derived":[]}""")
                .retrieve().toBodilessEntity();
        assertThat(res.getStatusCode().value()).isEqualTo(409);
    }

    @Test
    void malformedResultMessageEndsUpInTheDeadLetterQueue() {
        while (rabbit.receive(BusProperties.DEAD_LETTER_QUEUE) != null) {
            // drain anything left by other tests
        }
        Message junk = MessageBuilder.withBody("{\"not\":\"an envelope\"}".getBytes(StandardCharsets.UTF_8))
                .setContentType("application/json").build();

        rabbit.send(BusProperties.RESULTS_EXCHANGE, BusProperties.RESULTS_ROUTING_KEY, junk);

        Message dead = rabbit.receive(BusProperties.DEAD_LETTER_QUEUE, WAIT.toMillis());
        assertThat(dead).isNotNull();
        assertThat(new String(dead.getBody(), StandardCharsets.UTF_8)).contains("not");
    }

    @Test
    void storeWithoutAQueueIsNotRetriedAndTheRequestSaysWhy() {
        upload("hana", "doc-9", "postgres", "nowhere"); // "nowhere" is not in vd.bus.stores

        UUID id = submitNew("hana");

        await().atMost(WAIT).until(() -> status(id).equals("PARTIALLY_DONE"));
        JsonNode nowhere = store(view(id), "nowhere");
        assertThat(nowhere.get("state").asString()).isEqualTo("GAVE_UP");
        assertThat(nowhere.get("attempts").asInt()).isZero();
        assertThat(nowhere.get("note").asString()).contains("no queue configured");
    }

    @Test
    void secondOpenRequestForTheSameSubjectIsRefusedAndNamesTheFirst() {
        upload("ivan", "doc-10", "silent");
        UUID first = submitNew("ivan");

        ResponseEntity<String> second = submit("ivan", "ivan-other-key");

        assertThat(second.getStatusCode().value()).isEqualTo(409);
        assertThat(json.readTree(second.getBody()).get("existingRequestId").asString()).isEqualTo(first.toString());
    }

    @Test
    void deadlineInThePastIsRefused() {
        String body = """
                {"schemaVersion":"0.1","subjectId":"jo","idempotencyKey":"jo-key-0001","deadline":"%s"}"""
                .formatted(Instant.now().minusSeconds(60));
        ResponseEntity<String> res = http.post().uri("/api/v1/deletion-requests")
                .contentType(MediaType.APPLICATION_JSON).body(body).retrieve().toEntity(String.class);

        assertThat(res.getStatusCode().value()).isEqualTo(400);
        assertThat(res.getBody()).contains("not in the future");
    }

    @Test
    void requestWhoseDeadlinePassesIsExpired() {
        upload("kim", "doc-11", "silent");
        String body = """
                {"schemaVersion":"0.1","subjectId":"kim","idempotencyKey":"kim-key-0001","deadline":"%s"}"""
                .formatted(Instant.now().plusSeconds(2));
        ResponseEntity<String> res = http.post().uri("/api/v1/deletion-requests")
                .contentType(MediaType.APPLICATION_JSON).body(body).retrieve().toEntity(String.class);
        UUID id = UUID.fromString(json.readTree(res.getBody()).get("requestId").asString());

        await().atMost(WAIT).until(() -> status(id).equals("EXPIRED"));
        // The subject stays frozen: an expired deletion must not let new data in silently.
        assertThat(lineage.reachable("kim")).isNotEmpty();
    }

    @Test
    void apiKeysAreRequiredAndRolesAreEnforced() {
        String request = """
                {"schemaVersion":"0.1","subjectId":"lee","idempotencyKey":"lee-key-0001"}""";

        assertThat(nobody.post().uri("/api/v1/deletion-requests").contentType(MediaType.APPLICATION_JSON)
                .body(request).retrieve().toBodilessEntity().getStatusCode().value()).isEqualTo(401);
        assertThat(client("wrong-key").get().uri("/api/v1/deletion-requests/{id}", UUID.randomUUID())
                .retrieve().toBodilessEntity().getStatusCode().value()).isEqualTo(401);
        // An app may report uploads but not file deletions.
        assertThat(app.post().uri("/api/v1/deletion-requests").contentType(MediaType.APPLICATION_JSON)
                .body(request).retrieve().toBodilessEntity().getStatusCode().value()).isEqualTo(403);
        // A client may file deletions but not report uploads, nor use admin actions.
        assertThat(http.post().uri("/api/v1/lineage/uploads").contentType(MediaType.APPLICATION_JSON)
                .body("{}").retrieve().toBodilessEntity().getStatusCode().value()).isEqualTo(403);
        assertThat(http.post().uri("/api/v1/deletion-requests/{id}/retry", UUID.randomUUID())
                .retrieve().toBodilessEntity().getStatusCode().value()).isEqualTo(403);
        // Health stays open for Docker and CI.
        assertThat(nobody.get().uri("/actuator/health").retrieve().toBodilessEntity().getStatusCode().value())
                .isEqualTo(200);
    }

    @Test
    void adminCanCloseAPartiallyDoneRequest() {
        upload("mia", "doc-12", "flaky");
        UUID id = submitNew("mia");
        await().atMost(WAIT).until(() -> status(id).equals("PARTIALLY_DONE"));

        ResponseEntity<String> noReason = admin.post().uri("/api/v1/deletion-requests/{id}/close", id)
                .contentType(MediaType.APPLICATION_JSON).body("{\"reason\":\" \"}").retrieve().toEntity(String.class);
        ResponseEntity<String> closed = admin.post().uri("/api/v1/deletion-requests/{id}/close", id)
                .contentType(MediaType.APPLICATION_JSON).body("{\"reason\":\"store decommissioned\"}")
                .retrieve().toEntity(String.class);
        ResponseEntity<String> again = admin.post().uri("/api/v1/deletion-requests/{id}/close", id)
                .contentType(MediaType.APPLICATION_JSON).body("{\"reason\":\"twice\"}").retrieve().toEntity(String.class);

        assertThat(noReason.getStatusCode().value()).isEqualTo(400);
        assertThat(closed.getStatusCode().value()).isEqualTo(200);
        assertThat(status(id)).isEqualTo("FAILED");
        assertThat(again.getStatusCode().value()).isEqualTo(409);
    }

    @Test
    void rejectedResultCarriesTheReasonIntoTheDeadLetterQueue() {
        while (rabbit.receive(BusProperties.DEAD_LETTER_QUEUE) != null) {
            // drain
        }
        String envelope = """
                {"schemaVersion":"0.1","messageId":"%s","idempotencyKey":"x:postgres:result:1","requestId":"%s",
                 "type":"STORE_RESULT","attempt":1,"createdAt":"2026-11-27T10:00:00Z",
                 "payload":{"requestId":"%s","store":"postgres","outcome":"NOT_FOUND","cleanupForced":false,
                            "scan":{"method":"CONTENT_HASH","clean":true,"locationsFound":[]}}}"""
                .formatted(UUID.randomUUID(), UUID.randomUUID(), UUID.randomUUID());

        rabbit.send(BusProperties.RESULTS_EXCHANGE, BusProperties.RESULTS_ROUTING_KEY,
                MessageBuilder.withBody(envelope.getBytes(StandardCharsets.UTF_8)).setContentType("application/json").build());

        Message dead = rabbit.receive(BusProperties.DEAD_LETTER_QUEUE, WAIT.toMillis());
        assertThat(dead).isNotNull();
        assertThat((String) dead.getMessageProperties().getHeader("x-vd-reject-reason")).contains("differs from payload");
    }
}
