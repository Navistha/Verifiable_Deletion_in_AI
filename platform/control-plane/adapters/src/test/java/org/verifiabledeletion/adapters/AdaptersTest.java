package org.verifiabledeletion.adapters;

import org.junit.jupiter.api.Test;
import org.springframework.core.io.ClassPathResource;
import org.springframework.jdbc.core.simple.JdbcClient;
import org.springframework.jdbc.datasource.DriverManagerDataSource;
import org.springframework.jdbc.datasource.init.ScriptUtils;
import org.testcontainers.junit.jupiter.Container;
import org.testcontainers.junit.jupiter.Testcontainers;
import org.testcontainers.mysql.MySQLContainer;
import org.testcontainers.postgresql.PostgreSQLContainer;
import org.verifiabledeletion.contracts.Contract;
import org.verifiabledeletion.contracts.ContractValidator;
import org.verifiabledeletion.lineage.DeletionPlan;
import org.verifiabledeletion.lineage.LineageEntry;
import org.verifiabledeletion.lineage.LineageService;
import org.verifiabledeletion.lineage.Piece;
import org.verifiabledeletion.lineage.Pseudonymizer;
import org.verifiabledeletion.lineage.UploadRecord;
import tools.jackson.databind.json.JsonMapper;

import javax.sql.DataSource;
import java.sql.Connection;
import java.util.List;

import static org.assertj.core.api.Assertions.assertThat;

/**
 * Each adapter against a real database holding the app's tables (only the columns the adapter
 * reads, same names and types as the pinned source) with two users' data. Checks the pieces,
 * that every upload is valid contract 11, and (Dify) that the lineage graph keeps what two users share.
 */
@Testcontainers
class AdaptersTest {

    @Container
    static PostgreSQLContainer postgres = new PostgreSQLContainer("pgvector/pgvector:pg16");

    @Container
    static MySQLContainer mysql = new MySQLContainer("mysql:8.4");

    private static final JsonMapper JSON = JsonMapper.builder().build();
    private static final ContractValidator VALIDATOR = new ContractValidator();

    private static JdbcClient database(String url, String user, String password, String schema, String fixture) throws Exception {
        DataSource ds = new DriverManagerDataSource(url, user, password);
        try (Connection c = ds.getConnection()) {
            if (schema != null) {
                c.createStatement().execute("create schema if not exists " + schema);
                c.createStatement().execute("set search_path to " + schema);
            }
            ScriptUtils.executeSqlScript(c, new ClassPathResource(fixture));
        }
        return JdbcClient.create(ds);
    }

    private static JdbcClient postgresSchema(String schema, String fixture) throws Exception {
        String url = postgres.getJdbcUrl() + (postgres.getJdbcUrl().contains("?") ? "&" : "?") + "currentSchema=" + schema;
        return database(url, postgres.getUsername(), postgres.getPassword(), schema, fixture);
    }

    private static void allValid(List<UploadRecord> uploads) {
        uploads.forEach(u -> VALIDATOR.requireValid(Contract.LINEAGE_UPLOAD, LineageJson.toJson(JSON, u)));
    }

    private static List<String> locators(UploadRecord u) {
        return u.derived().stream().map(Piece::locator).toList();
    }

    @Test
    void openWebUiFindsTheFileItsRowAndBothVectorCopies() throws Exception {
        OpenWebUiAdapter adapter = new OpenWebUiAdapter(postgresSchema("owui", "fixtures/openwebui.sql"));

        List<UploadRecord> alice = adapter.rebuild("u-alice");

        allValid(alice);
        assertThat(alice).hasSize(2);
        UploadRecord cv = alice.getFirst();
        assertThat(cv.document().locator()).isEqualTo("/app/backend/data/uploads/f1_cv.pdf");
        assertThat(cv.document().contentHash()).hasSize(64);
        // The file is in its own collection AND copied into the knowledge base's collection.
        assertThat(locators(cv)).containsExactly("file/f1", "file-f1?file_id=f1", "knowledge_file/kf1", "kb-team?file_id=f1");
        assertThat(adapter.rebuild("u-nobody")).isEmpty();
        assertThat(adapter.rebuild("u-bob")).singleElement()
                .satisfies(u -> assertThat(u.document().locator()).endsWith("f3_bob.txt"));
    }

    @Test
    void difyFollowsSegmentsToVectorsAndTheSharedEmbeddingCache() throws Exception {
        JdbcClient jdbc = postgresSchema("dify", "fixtures/dify.sql");
        DifyAdapter adapter = new DifyAdapter(jdbc, JSON);
        String alice = "a11ce000-0000-0000-0000-000000000000";
        String bob = "b0b00000-0000-0000-0000-000000000000";

        List<UploadRecord> aliceUploads = adapter.rebuild(alice);

        allValid(aliceUploads);
        UploadRecord doc = aliceUploads.getFirst();
        assertThat(doc.document().locator()).isEqualTo("upload_files/t/alice.pdf");
        String collection = "Vector_index_da7a5e70_1234_5678_9abc_def012345678_Node";
        assertThat(locators(doc)).contains(
                "upload_files/11111111-1111-1111-1111-111111111111",
                "documents/d1111111-0000-0000-0000-000000000000",
                "document_segments/5e600001-0000-0000-0000-000000000000",
                collection + "?doc_id=node-a1",
                collection + "?doc_id=node-a2",
                "child_chunks/c0000001-0000-0000-0000-000000000000",
                collection + "?doc_id=node-a1-c1",
                "embeddings?hash=" + "2".repeat(64));

        // Feed both users into a real lineage graph: the shared cache row must be KEPT for Alice.
        LineageService lineage = lineageGraph();
        aliceUploads.forEach(lineage::recordUpload);
        adapter.rebuild(bob).forEach(lineage::recordUpload);
        DeletionPlan plan = lineage.plan(alice);
        assertThat(plan.keptShared()).extracting(LineageEntry::locator).containsExactly("embeddings?hash=" + "2".repeat(64));
        assertThat(plan.toDelete().get(DifyAdapter.DB)).extracting(LineageEntry::locator)
                .contains("embeddings?hash=" + "1".repeat(64))
                .doesNotContain("embeddings?hash=" + "2".repeat(64));
    }

    @Test
    void ragflowPointsAtTheSearchIndexByDocIdAndAtBothStoredCopies() throws Exception {
        RagflowAdapter adapter = new RagflowAdapter(database(mysql.getJdbcUrl(), mysql.getUsername(), mysql.getPassword(),
                null, "fixtures/ragflow.sql"));

        List<UploadRecord> userA = adapter.rebuild("userA");

        allValid(userA);
        UploadRecord doc = userA.getFirst();
        assertThat(doc.document().locator()).isEqualTo("kb1/a.pdf");
        assertThat(locators(doc)).containsExactly(
                "document/doc1", "ragflow_tenantA?doc_id=doc1", "file2document/fd1", "file/file1", "folderA/a.pdf");
        assertThat(adapter.rebuild("userB")).singleElement()
                .satisfies(u -> assertThat(locators(u)).containsExactly("document/doc2", "ragflow_tenantA?doc_id=doc2"));
    }

    @Test
    void everyAdapterStatesWhatItCannotSee() {
        for (AppAdapter a : List.of(new OpenWebUiAdapter(null), new DifyAdapter(null, JSON), new RagflowAdapter(null))) {
            assertThat(a.knownGaps()).as(a.app()).isNotEmpty();
            assertThat(a.assumedVersion()).as(a.app()).isNotBlank();
        }
    }

    /** The lineage tables (the real migration from the lineage module) in a schema of their own. */
    private static LineageService lineageGraph() throws Exception {
        JdbcClient lineageDb = postgresSchema("lineage", "db/migration/V100__lineage_graph.sql");
        return new LineageService(lineageDb, new Pseudonymizer("test-secret-at-least-16-chars"));
    }
}
